"""Patch only selected weight payloads in the APK GGUF, preserving its layout."""
import argparse
from ctypes import CDLL, c_bool, c_int, c_int64, c_size_t, c_void_p
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile

from gguf import GGMLQuantizationType, GGUFReader
import numpy as np
from safetensors import safe_open

PROJECTIONS = {
    "self_attn.q_proj": "attn_q", "self_attn.k_proj": "attn_k",
    "self_attn.v_proj": "attn_v", "self_attn.o_proj": "attn_output",
    "mlp.gate_proj": "ffn_gate", "mlp.up_proj": "ffn_up", "mlp.down_proj": "ffn_down",
}


def tensors(path):
    return {item.name: item for item in GGUFReader(path, "r").tensors}


def apk_tensors(path):
    reader = GGUFReader(path, "r")
    rope = reader.get_field("qwen3.rope.freq_base")
    if rope is None or rope.parts[-1].item() != 1_000_000:
        raise ValueError("Expected the APK Qwen3 GGUF with a RoPE frequency of 1,000,000")
    items = {item.name: item for item in reader.tensors}
    expected_heads = {"token_embd.weight": GGMLQuantizationType.Q4_K, "output.weight": GGMLQuantizationType.Q6_K}
    if any(name not in items or items[name].tensor_type != kind for name, kind in expected_heads.items()):
        raise ValueError("APK input embeddings and output head must have their original quantization types")
    return items


def compatible(target, replacement):
    return (target.tensor_type == replacement.tensor_type and target.n_bytes == replacement.n_bytes
            and np.array_equal(target.shape, replacement.shape))


def restore_heads(apk, tied):
    """Use the old re-export backbone with the APK's distinct input and output tensors."""
    heads = {"output.weight", "token_embd.weight"}
    if set(apk) - set(tied) != {"output.weight"} or set(tied) - set(apk):
        raise ValueError("Expected a matched Qwen3 GGUF with only the output head omitted")
    for name in sorted(set(apk) - heads):
        target, replacement = apk[name], tied[name]
        if not compatible(target, replacement):
            raise ValueError(f"Backbone tensor layout differs: {name}")
        if not np.array_equal(target.data, replacement.data):
            yield target, replacement.data


class Quantizer:
    def __init__(self, library):
        self.lib = CDLL(str(library.resolve()))
        self.quantize = self.lib.ggml_quantize_chunk
        self.quantize.argtypes = [c_int, c_void_p, c_void_p, c_int64, c_int64, c_int64, c_void_p]
        self.quantize.restype = c_size_t
        self.validate = self.lib.ggml_validate_row_data
        self.validate.argtypes = [c_int, c_void_p, c_size_t]
        self.validate.restype = c_bool

    def __call__(self, matrix, target):
        if target.tensor_type not in (GGMLQuantizationType.Q4_K, GGMLQuantizationType.Q6_K):
            raise ValueError(f"Unsupported APK quantization for {target.name}: {target.tensor_type}")
        size = target.n_bytes
        output = np.empty(size, dtype=np.uint8)
        count = self.quantize(int(target.tensor_type), matrix.ctypes.data, output.ctypes.data,
                              0, *matrix.shape, None)
        if count != size or not self.validate(int(target.tensor_type), output.ctypes.data, count):
            raise ValueError(f"Invalid quantized tensor for {target.name}")
        return output


def dense_float32(tensor, shape):
    if tensor.tensor_type == GGMLQuantizationType.BF16:
        words = tensor.data.view(np.uint16).astype(np.uint32)
        return (words << 16).view(np.float32).reshape(shape)
    if tensor.tensor_type in (GGMLQuantizationType.F16, GGMLQuantizationType.F32):
        return tensor.data.astype(np.float32).reshape(shape)
    raise ValueError(f"Dense source tensor has unsupported type: {tensor.name}")


def merge_adapter(apk, dense, adapter, library, strength):
    quantize = Quantizer(library)
    config = json.loads((adapter.parent / "adapter_config.json").read_text())
    scale = float(config["lora_parameters"]["scale"]) * strength
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("Adapter strength must be finite and positive")
    with safe_open(str(adapter), framework="numpy") as weights:
        keys = set(weights.keys())
        for key in sorted(keys):
            match = re.fullmatch(r"model\.layers\.(\d+)\.(.+)\.lora_([ab])", key)
            if not match or match[2] not in PROJECTIONS:
                raise ValueError(f"Unsupported adapter tensor {key}")
            other = key[:-1] + ("b" if match[3] == "a" else "a")
            if other not in keys:
                raise ValueError(f"Incomplete adapter pair for {key}")
            if match[3] == "b":
                continue
            name = f"blk.{match[1]}.{PROJECTIONS[match[2]]}.weight"
            target, source = apk[name], dense[name]
            if not np.array_equal(target.shape, source.shape):
                raise ValueError(f"Base tensor shape differs for {name}")
            shape = tuple(int(d) for d in reversed(target.shape))
            a, b = (weights.get_tensor(k).astype(np.float32) for k in (key, other))
            if a.shape != (shape[1], b.shape[0]) or b.shape[1] != shape[0]:
                raise ValueError(f"Adapter shape differs for {name}")
            matrix = dense_float32(source, shape) + (b.T @ a.T) * scale
            yield target, quantize(matrix, target)


def write_patch(apk, output, replacements):
    if output.exists():
        raise FileExistsError(output)
    with NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        shutil.copyfile(apk, temporary_path)
        changed = 0
        with temporary_path.open("r+b") as out:
            for tensor, data in replacements:
                out.seek(tensor.data_offset)
                out.write(memoryview(data).cast("B"))
                changed += 1
        if not changed:
            raise ValueError("No tensors changed")
        os.replace(temporary_path, output)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(f"{output}: patched {changed} tensors, all other APK bytes kept")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--restore-heads-from-apk", type=Path, metavar="TIED_GGUF")
    mode.add_argument("--adapter", type=Path)
    parser.add_argument("--dense", type=Path)
    parser.add_argument("--ggml-library", type=Path)
    parser.add_argument("--strength", type=float, default=1)
    args = parser.parse_args()
    apk = apk_tensors(args.apk)
    if args.adapter:
        if not args.dense or not args.ggml_library:
            parser.error("--adapter needs --dense and --ggml-library")
        replacements = merge_adapter(apk, tensors(args.dense), args.adapter, args.ggml_library, args.strength)
    else:
        replacements = restore_heads(apk, tensors(args.restore_heads_from_apk))
    write_patch(args.apk, args.output, replacements)

if __name__ == "__main__":
    main()

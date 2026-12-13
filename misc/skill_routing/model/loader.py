"""Load a Hugging Face Qwen3 backbone and the routing LoRA checkpoints."""
import json
import math
from pathlib import Path

import torch
from torch import nn
from safetensors.torch import load_file, save_file
from transformers import AutoModelForCausalLM, AutoTokenizer


def load_model(path):
    device = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
    model = AutoModelForCausalLM.from_pretrained(
        path, dtype=torch.float32 if device == "cpu" else "auto", attn_implementation="sdpa"
    )
    if model.config.model_type != "qwen3":
        raise ValueError("Routing training expects a dense Qwen3 causal language model")
    model.config.use_cache = False
    return model.to(device), AutoTokenizer.from_pretrained(path)


class LoRALinear(nn.Module):
    """Keep A[in, rank], B[rank, out] and the direct scale used by align_gguf."""
    def __init__(self, linear, rank, scale, dropout):
        super().__init__()
        self.linear = linear
        self.scale = scale
        self.dropout = nn.Dropout(dropout)
        device = linear.weight.device
        self.lora_a = nn.Parameter(torch.empty(linear.in_features, rank, device=device))
        self.lora_b = nn.Parameter(torch.zeros(rank, linear.out_features, device=device))
        bound = 1 / math.sqrt(linear.in_features)
        nn.init.uniform_(self.lora_a, -bound, bound)

    def forward(self, x):
        base = self.linear(x)
        delta = self.dropout(x.float()) @ self.lora_a @ self.lora_b
        return base + (self.scale * delta).to(base.dtype)


def attach_lora(model, config, adapter=None):
    model.requires_grad_(False)
    layers = model.model.layers
    params = config["lora_parameters"]
    keys = params.get("keys")
    for layer in layers[-config["num_layers"]:]:
        for name, module in list(layer.named_modules()):
            if isinstance(module, nn.Linear) and (keys is None or name in keys):
                layer.set_submodule(name, LoRALinear(module, params["rank"], params["scale"], params["dropout"]))
    trainable = {k: v for k, v in model.named_parameters() if v.requires_grad}
    if not trainable:
        raise ValueError("No matching LoRA projections")
    if adapter is not None:
        state = load_file(str(adapter))
        if state.keys() != trainable.keys():
            raise ValueError(f"LoRA tensor names differ: {sorted(state.keys() ^ trainable.keys())}")
        model.load_state_dict(state, strict=False)
    model.activation_checkpointing_enable(activation_checkpointing_kwargs={"use_reentrant": False})
    model.train()


def load_policy(path, adapter, seed):
    torch.manual_seed(seed)
    model, tokenizer = load_model(path)
    config = json.loads((adapter.parent / "adapter_config.json").read_text())
    attach_lora(model, config, adapter)
    return model, tokenizer, config


def save_adapter(model, path: Path):
    state = {k: v.detach().cpu().contiguous() for k, v in model.named_parameters() if v.requires_grad}
    save_file(state, str(path))
    print(f"Saved {path}", flush=True)

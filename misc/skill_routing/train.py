"""Fit Qwen3 LoRA on the frozen benchmark's training split, masking prompt tokens."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from check_data import ROOT, sha, validate
from protocol import END, completion, prompt, read_rows


class RoutingDataset:
    def __init__(self, rows, catalog, instruction, tokenizer, context):
        self.samples = []
        for row in rows:
            prefix = tokenizer.encode(prompt(row, catalog, instruction), add_special_tokens=False)
            suffix = tokenizer.encode(completion(row) + END, add_special_tokens=False)
            if len(prefix) + len(suffix) > context:
                raise ValueError(f"Training context overflow: {row['id']}")
            self.samples.append((prefix + suffix, len(prefix)))

    def __getitem__(self, index):
        return self.samples[index]

    def __len__(self):
        return len(self.samples)

    def process(self, datum):
        return datum


def main():
    import numpy as np
    from mlx_lm import load
    from mlx_lm.lora import CONFIG_DEFAULTS, train_model

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--iters", type=int, default=160)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--extra-train", type=Path)
    parser.add_argument("--learning-rate", type=float, default=1e-4)
    parser.add_argument("--checkpoint-every", type=int, default=40)
    opts = parser.parse_args()
    if not 0 < opts.learning_rate < float("inf") or opts.checkpoint_every < 1:
        parser.error("--learning-rate must be finite and positive, and --checkpoint-every must be positive")
    frozen = json.loads((ROOT / "frozen.json").read_text())
    for file, digest in frozen["files"].items():
        if sha(ROOT / file) != digest:
            raise ValueError(f"Frozen input changed: {file}")
    catalog = {skill["name"]: skill for skill in json.loads((ROOT / "catalog.json").read_text())["skills"]}
    rows = read_rows(ROOT / "cases.jsonl")
    if opts.extra_train:
        extra = read_rows(opts.extra_train)
        if not extra or any(row["split"] != "train" for row in extra):
            raise ValueError("Supplemental data must contain only training rows")
        rows.extend(extra)
    validate(rows, catalog)
    seed = 3812
    np.random.seed(seed)
    model, tokenizer = load(str(opts.model))
    max_context = 512
    def dataset(split):
        return RoutingDataset(
            [row for row in rows if row["split"] == split],
            catalog, frozen["protocol"]["selection_instruction"], tokenizer, max_context,
        )
    args = SimpleNamespace(**(CONFIG_DEFAULTS | {
        "model": str(opts.model),
        "seed": seed,
        "num_layers": 12,
        "batch_size": opts.batch_size,
        "iters": opts.iters,
        "val_batches": 20,
        "learning_rate": opts.learning_rate,
        "steps_per_report": 10,
        "steps_per_eval": opts.checkpoint_every,
        "save_every": opts.checkpoint_every,
        "adapter_path": str(opts.adapter),
        "resume_adapter_file": str(opts.resume) if opts.resume else None,
        "max_seq_length": max_context,
        "grad_checkpoint": True,
        "lora_parameters": {"rank": 8, "dropout": 0.0, "scale": 16.0},
    }))
    train_model(args, model, dataset("train"), dataset("dev"))

if __name__ == "__main__":
    main()

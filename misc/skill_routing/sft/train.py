"""Fit a Qwen3 LoRA on final skill IDs using the exported Android prompts."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from types import SimpleNamespace

from ..data.io import END, read_rows
from ..data.samples import generate, load_prompts, render
from ..model.loader import load_model


class TerminalDataset:
    def __init__(self, rows, tokenizer, context):
        self.samples = []
        for row in rows:
            prefix = tokenizer.encode(row["prompt"], add_special_tokens=False)
            completion = json.dumps(row["expected"], separators=(",", ":")) + END
            suffix = tokenizer.encode(completion, add_special_tokens=False)
            if len(prefix) + len(suffix) > context:
                raise ValueError(f"Training context overflow: {row['id']}")
            self.samples.append((prefix + suffix, len(prefix)))

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, index):
        return self.samples[index]

    def process(self, datum):
        return datum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--iters", type=int, default=120)
    parser.add_argument("--checkpoint-every", type=int, default=40)
    recipes = parser.add_mutually_exclusive_group()
    recipes.add_argument("--focus", action="store_true", help="Add paired recruitment and collection requests")
    recipes.add_argument("--expanded", action="store_true", help="Add balanced hard negatives and dialogue pairs")
    recipes.add_argument("--prepared-data", type=Path, help="Directory with rendered train.jsonl and dev.jsonl")
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--learning-rate", type=float, default=8e-5)
    args = parser.parse_args()
    if args.iters < 1 or args.checkpoint_every < 1:
        parser.error("Training and checkpoint intervals must be positive")
    if not math.isfinite(args.learning_rate) or args.learning_rate <= 0:
        parser.error("Learning rate must be finite and positive")

    import numpy as np
    from mlx_lm.lora import CONFIG_DEFAULTS, train_model

    frozen, systems, grammar = load_prompts(args.prompts)
    if args.prepared_data:
        splits = {split: read_rows(args.prepared_data / f"{split}.jsonl") for split in ("train", "dev")}
        for items in splits.values():
            for row in items:
                if row["grammar"] != grammar or row["prompt"] != render(systems[row["anchor"]], row["history"]):
                    raise ValueError(f"Prepared prompt differs from the Android protocol: {row['id']}")
    else:
        rows = generate(frozen, systems, grammar, focus=args.focus, expanded=args.expanded)
        splits = {
            "train": [row for row in rows if row["split"] != "dev"],
            "dev": [row for row in rows if row["split"] == "dev"],
        }
    args.output.mkdir(parents=True, exist_ok=False)
    for split, items in splits.items():
        with (args.output / f"{split}.jsonl").open("x") as output:
            for row in items:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{split}: {len(items)} examples {Counter(row['expected']['decision'] for row in items)}", flush=True)

    np.random.seed(3812)
    model, tokenizer = load_model(args.model)
    params = SimpleNamespace(**(CONFIG_DEFAULTS | {
        "model": str(args.model), "seed": 3812, "num_layers": 12, "batch_size": 2,
        "iters": args.iters, "val_batches": 12 if args.focus or args.expanded or args.prepared_data else 6,
        "learning_rate": args.learning_rate,
        "steps_per_report": 10,
        "steps_per_eval": args.checkpoint_every, "save_every": args.checkpoint_every,
        "resume_adapter_file": str(args.resume) if args.resume else None,
        "adapter_path": str(args.output / "adapter"), "max_seq_length": 1024,
        "grad_checkpoint": True, "lora_parameters": {"rank": 8, "dropout": 0.0, "scale": 16.0},
    }))
    train_model(params, model, *(TerminalDataset(splits[split], tokenizer, params.max_seq_length)
                                 for split in ("train", "dev")))


if __name__ == "__main__":
    main()

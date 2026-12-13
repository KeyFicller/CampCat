"""Fit Qwen3 LoRA on the frozen benchmark's training split, masking prompt tokens."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from .check_data import ROOT, sha, validate
from .protocol import END, completion, graph_context_source, prompt, read_rows
from .generate_target_benchmark import validate_targets
from . import target_protocol as target


class RoutingDataset:
    def __init__(self, rows, catalog, protocol, tokenizer, context, graph=None):
        self.samples = []
        for row in rows:
            if "target" in protocol:
                rendered = target.prompt(row, catalog, graph, protocol["target"])
                answer = target.completion(row)
            else:
                rendered = prompt(row, catalog, protocol["selection_instruction"], graph, protocol.get("graph"))
                answer = completion(row)
            prefix = tokenizer.encode(rendered, add_special_tokens=False)
            suffix = tokenizer.encode(answer + END, add_special_tokens=False)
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
    parser.add_argument("--manifest", type=Path, default=ROOT / "frozen.json")
    parser.add_argument("--replay-manifest", type=Path)
    parser.add_argument("--mine", nargs=2, type=Path, metavar=("STUDENT_JSONL", "TEACHER_JSONL"))
    opts = parser.parse_args()
    if not 0 < opts.learning_rate < float("inf") or opts.checkpoint_every < 1:
        parser.error("--learning-rate must be finite and positive, and --checkpoint-every must be positive")
    def frozen_inputs(path):
        root = path.parent
        snapshot = json.loads(path.read_text())
        for file, digest in snapshot["files"].items():
            if sha(root / file) != digest:
                raise ValueError(f"Frozen input changed: {file}")
        return snapshot, read_rows(root / snapshot.get("cases_file", "cases.jsonl"))

    frozen, rows = frozen_inputs(opts.manifest)
    catalog = {skill["name"]: skill for skill in json.loads(
        (opts.manifest.parent / "catalog.json").read_text())["skills"]}
    graph = None
    if frozen.get("graph_file"):
        if frozen["protocol"]["graph"] != graph_context_source():
            raise ValueError("APK graph prompt configuration changed")
        graph = json.loads((opts.manifest.parent / frozen["graph_file"]).read_text())
    primary_train = [row for row in rows if row["split"] == "train"]
    if opts.replay_manifest:
        _, replay = frozen_inputs(opts.replay_manifest)
        rows.extend(row for row in replay if row["split"] == "train")
    if opts.extra_train:
        extra = read_rows(opts.extra_train)
        if not extra or any(row["split"] != "train" for row in extra):
            raise ValueError("Supplemental data must contain only training rows")
        rows.extend(extra)
    target_mode = "target" in frozen["protocol"]
    if target_mode:
        if opts.replay_manifest or opts.extra_train or opts.mine:
            parser.error("Target manifests must supply their own paired training rows")
        if frozen["protocol"]["target"] != target.settings_source():
            raise ValueError("APK target prompt configuration changed")
        validate_targets(rows, catalog, graph)
    else:
        validate(rows, catalog)
    hard = []
    if opts.mine:
        small, teacher = (training_predictions(path, primary_train) for path in opts.mine)
        for row in primary_train:
            before, reference = small[row["id"]], teacher[row["id"]]
            gold = decision_key(row["expected"])
            if decision_key(reference["predicted"]) == gold and decision_key(before["predicted"]) != gold:
                hard.append(row)
        if not hard:
            raise ValueError("No verified teacher/student disagreements available for training")
        print(f"Mining {len(hard)} verified training disagreements, with three extra draws per example.",
              flush=True)
    seed = 3812
    np.random.seed(seed)
    model, tokenizer = load(str(opts.model))
    max_context = 1024 if target_mode else 1280 if graph else 512
    def dataset(split):
        return RoutingDataset(
            [row for row in rows if row["split"] == split] + (hard * 3 if split == "train" else []),
            catalog, frozen["protocol"], tokenizer, max_context, graph,
        )
    args = SimpleNamespace(**(CONFIG_DEFAULTS | {
        "model": str(opts.model),
        "seed": seed,
        "num_layers": 12,
        "batch_size": opts.batch_size,
        "iters": opts.iters,
        "val_batches": 12 if target_mode else 20,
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


def training_predictions(path, cases):
    predictions = [row for row in read_rows(path) if row["split"] == "train"]
    by_id = {row["id"]: row for row in predictions}
    if len(by_id) != len(predictions) or by_id.keys() != {row["id"] for row in cases}:
        raise ValueError(f"Expected one prediction per frozen training case in {path}")
    for case in cases:
        if any(by_id[case["id"]].get(key) != value for key, value in case.items()):
            raise ValueError(f"{path} disagrees with frozen training case {case['id']}")
    return by_id


def decision_key(decision):
    return decision["decision"], decision.get("skill")


if __name__ == "__main__":
    main()

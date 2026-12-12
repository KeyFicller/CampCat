"""Fit candidate classifiers on identical data and score only the dev-selected model."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path

import numpy as np

from evaluate_terminal import frozen_prompts
from evaluate_terminal_reward import metrics
from protocol import read_rows
from terminal_acceptance_head import ACTIONS, extract, fit, predict, represent, resolve_scores, variants
from terminal_dialogue_data import key
from terminal_reward import render_source, selection_key
from train_terminal import load_prompts


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def outputs(rows, matrix, mean, weights):
    logits = represent(matrix, mean) @ weights
    return {row["id"]: values for row, values in zip(rows, logits, strict=True)}


def rank(values):
    recall = [correct / count for correct, count in values["per_skill"].values()]
    return (sum(recall) / len(recall), values["selection_accuracy"][0],
            -values["false_action_when_abstention_expected"][0], -values["any_false_recruit"], values["all_decisions"][0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, action="append", required=True)
    parser.add_argument("--extractor", type=Path, required=True)
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--development", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if len({path.name for path in args.model}) != len(args.model):
        parser.error("Model filenames must be distinct")
    original, systems, grammar = load_prompts(args.prompts)

    def rerender(rows):
        rendered = []
        for row in rows:
            content = row.copy()
            content.pop("choices", None)
            rendered.append(render_source(content, systems, grammar))
        return rendered

    training = rerender(read_rows(args.train))
    dev = rerender(read_rows(args.development)) + [r for r in original if r["expected"]["decision"] != "run"]
    holdout = frozen_prompts(args.holdout, args.manifest)
    holdout_keys = {key(row["history"])[-1] for row in holdout}
    if not holdout_keys.isdisjoint(key(row["history"])[-1] for row in training + dev):
        raise ValueError("Training or development contains a held-out utterance")
    train_labels = [ACTIONS.index(selection_key(row)) for row in training]
    dev_input = dev + variants(dev)
    args.output.mkdir(parents=True, exist_ok=True)
    records = []
    for model in args.model:
        print(f"Extracting training and development features for {model.name}", flush=True)
        matrix = extract(training + dev_input, model, args.extractor)
        mean, weights = fit(matrix[:len(training)], train_labels)
        scores = resolve_scores(dev, outputs(dev_input, matrix[len(training):], mean, weights))
        stats = metrics(dev, predict(dev, scores))
        records.append((model, mean, weights, stats))
        print(model.name, json.dumps(stats, ensure_ascii=False), flush=True)

    model, mean, weights, _ = max(records, key=lambda record: rank(record[3]))
    with (args.output / "head.npz").open("xb") as stream:
        np.savez(stream, mean=mean, weights=weights, actions=ACTIONS)
    selection = {
        "selected_model": str(model),
        "model_sha256": digest(model),
        "head_sha256": digest(args.output / "head.npz"),
        "classifier_rows": len(training),
        "manifest_sha256": digest(args.manifest),
        "development": {model.name: stats for model, _, _, stats in records},
    }
    (args.output / "selection.json").write_text(json.dumps(selection, indent=2) + "\n")
    print("Development selected", model.name, flush=True)
    held_input = holdout + variants(holdout)
    raw = outputs(held_input, extract(held_input, model, args.extractor), mean, weights)
    decisions = predict(holdout, resolve_scores(holdout, raw))
    result = selection | {
        "heldout": metrics(holdout, decisions),
        "predictions": {key: value["predicted"] for key, value in decisions.items()},
    }
    (args.output / "accuracy.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["heldout"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

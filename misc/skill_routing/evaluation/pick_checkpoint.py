"""Rank checkpoint predictions using only frozen development cases."""
import argparse
import json
from pathlib import Path

from .metrics import score
from ..data.io import read_rows


def dev_score(path, cases):
    rows = [row for row in read_rows(path) if row["split"] == "dev"]
    if len(rows) != len(cases):
        raise ValueError(f"Incorrect development sample count: {path}")
    for row, case in zip(rows, cases, strict=True):
        if any(row[key] != value for key, value in case.items()):
            raise ValueError(f"{path} disagrees with frozen development case {case['id']}")
    return score(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("training_data/skill_routing/cases.jsonl"))
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("candidates", nargs="+", type=Path)
    args = parser.parse_args()
    cases = [row for row in read_rows(args.cases) if row["split"] == "dev"]
    baseline = dev_score(args.apk, cases)
    scores = {path.stem: dev_score(path, cases) for path in args.candidates}

    def ranking(result):
        accuracy = result["selection_accuracy"][0]
        errors = result["false_execution_rate"][0]
        clarifications = result["clarification_accuracy"][0]
        safe = errors <= baseline["false_execution_rate"][0]
        passes = (safe and accuracy > baseline["selection_accuracy"][0] and
                  clarifications >= baseline["clarification_accuracy"][0])
        return (passes, safe, accuracy if safe else -errors, -errors if safe else accuracy, clarifications)

    selected = max(scores, key=lambda name: ranking(scores[name]))
    print(json.dumps({"baseline": baseline, "candidates": scores, "selected": selected,
                      "passes_development_gate": ranking(scores[selected])[0]}, indent=2))

if __name__ == "__main__":
    main()

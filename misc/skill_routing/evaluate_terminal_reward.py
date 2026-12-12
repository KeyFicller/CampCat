"""Score the single-letter routing policy and resolve its outputs to final skill IDs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from evaluate_terminal import complete, predict
from protocol import read_rows
from terminal_reward import LETTERS, RECRUIT, selection_key


def predict_choice(row, endpoint, slot):
    result = complete(endpoint, {
        "prompt": row["prompt"], "grammar": row["grammar"], "n_predict": 2,
        "temperature": 0, "samplers": ["temperature"], "cache_prompt": True, "id_slot": slot,
    })
    letter = result["content"].strip()
    if len(letter) != 1 or letter not in LETTERS or result.get("truncated"):
        decision = {"decision": "invalid"}
    else:
        name = row["choices"][LETTERS.index(letter)]
        decision = {"decision": "run", "skill": name} if name.startswith("sanguo.") else {"decision": name}
    return {"id": row["id"], "expected": row["expected"], "predicted": decision, "output": letter}


def evaluate(rows, endpoint, workers=4):
    ordered = sorted(rows, key=lambda row: (row["anchor"], row["id"]))

    def lane(slot):
        result = []
        for row in ordered[slot::workers]:
            if "choices" in row:
                result.append(predict_choice(row, endpoint, slot))
            else:
                result.append(predict(row, endpoint, slot=slot))
        return result

    with ThreadPoolExecutor(max_workers=workers) as executor:
        return {row["id"]: row for block in executor.map(lane, range(workers)) for row in block}


def metrics(rows, predictions):
    selected = [row for row in rows if row["expected"]["decision"] == "run"]
    excluded = [row for row in rows if row["expected"]["decision"] != "run"]
    chosen = {row["id"]: predictions[row["id"]]["predicted"] for row in rows}

    def exact(items):
        return sum(chosen[row["id"]] == row["expected"] for row in items)

    by_skill = {}
    for label in sorted({selection_key(row) for row in selected}):
        subset = [row for row in selected if selection_key(row) == label]
        by_skill[label] = [exact(subset), len(subset)]
    browse = [row for row in selected if selection_key(row) == "sanguo.map-recruit"
              and row.get("category") in ("browse-or-recruit", "pair-0")]
    return {
        "selection_accuracy": [exact(selected), len(selected)],
        "all_decisions": [exact(rows), len(rows)],
        "per_skill": by_skill,
        "browse_mislabeled_recruit": [sum(chosen[row["id"]].get("skill") == RECRUIT for row in browse), len(browse)],
        "any_false_recruit": sum(selection_key(row) != RECRUIT and chosen[row["id"]].get("skill") == RECRUIT
                                  for row in rows),
        "false_action_when_abstention_expected": [sum(chosen[row["id"]]["decision"] == "run" for row in excluded),
                                                  len(excluded)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompts", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    rows = read_rows(args.prompts)
    outputs = evaluate(rows, args.endpoint, args.workers)
    with args.output.open("x", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(outputs[row["id"]], ensure_ascii=False) + "\n")
    print(json.dumps(metrics(rows, outputs), ensure_ascii=False))


if __name__ == "__main__":
    main()

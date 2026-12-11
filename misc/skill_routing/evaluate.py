"""Score frozen cases against a local llama.cpp completion endpoint."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import random
from urllib.request import Request, urlopen

from check_data import ROOT, sha, validate
from protocol import grammar, parse, prompt, read_rows

def score(rows):
    counts = Counter()
    for row in rows:
        want, got = row["expected"], row["predicted"]
        label, result = want["decision"], got["decision"]
        counts[label] += 1
        counts["invalid"] += result == "invalid"
        if label == "run":
            counts["correct_selection"] += want == got
            counts["wrong_skill"] += result == "run" and want != got
        else:
            counts["false_execution"] += result == "run"
            counts[f"correct_{label}"] += result == label
    return {
        "selection_accuracy": [counts["correct_selection"], counts["run"]],
        "false_execution_rate": [counts["false_execution"], counts["clarify"] + counts["no_match"]],
        "wrong_skill_rate": [counts["wrong_skill"], counts["run"]],
        "any_wrong_execution_rate": [counts["wrong_skill"] + counts["false_execution"], len(rows)],
        "clarification_accuracy": [counts["correct_clarify"], counts["clarify"]],
        "no_match_recall": [counts["correct_no_match"], counts["no_match"]],
        "invalid": counts["invalid"],
    }

def predict(row, catalog, frozen, endpoint):
    settings = frozen["protocol"]
    payload = {
        "prompt": prompt(row, catalog, settings["selection_instruction"]),
        "grammar": grammar(len(row["candidates"])),
        "n_predict": settings["max_output_tokens"],
        "temperature": settings["temperature"],
        "samplers": ["temperature"],
        "cache_prompt": False,
        "stream": False,
    }
    request = Request(endpoint + "/completion", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=180) as response:
        output = json.load(response)
    if output.get("truncated"):
        raise ValueError(f"Context truncated for {row['id']}")
    content = output["content"]
    parsed = parse(content, row["candidates"]) if output.get("stop_type") != "limit" else {"decision": "invalid"}
    return row | {"output": content, "predicted": parsed}

def pct(pair):
    return 100 * pair[0] / pair[1] if pair[1] else 0

def combine(base, tuned, metric, seed=3812):
    """Paired bootstrap, resampling intent groups within each holdout."""
    groups = defaultdict(list)
    for before, after in zip(base, tuned, strict=True):
        assert before["id"] == after["id"] and before["expected"] == after["expected"]
        groups[before["intent_group"]].append((before, after))
    strata = []
    for items in groups.values():
        left, right = zip(*items)
        x, n = score(left)[metric]
        y, _ = score(right)[metric]
        strata.append((y - x, n))
    rng = random.Random(seed)
    samples = []
    for _ in range(2000):
        draw = rng.choices(strata, k=len(strata))
        n = sum(item[1] for item in draw)
        if n:
            samples.append(100 * sum(item[0] for item in draw) / n)
    samples.sort()
    return [round(samples[int((len(samples)-1) * p)], 2) for p in (0.025, 0.975)]

def compare(base, tuned):
    if len(base) != len(tuned):
        raise ValueError("Prediction files have different lengths")
    fields = ("id", "split", "intent_group", "anchor", "history", "candidates", "expected")
    for before, after in zip(base, tuned, strict=True):
        if any(before[field] != after[field] for field in fields):
            raise ValueError(f"Prediction inputs disagree for {before['id']}")
    report = {}
    for split in ("test", "test_new_skill"):
        left = [r for r in base if r["split"] == split]
        right = [r for r in tuned if r["split"] == split]
        if not left:
            continue
        before, after = score(left), score(right)
        report[split] = {
            "n": len(left),
            "groups": len({r["intent_group"] for r in left}),
            "baseline": before,
            "fine_tuned": after,
            "delta_pp": {key: round(pct(after[key]) - pct(before[key]), 4)
                         for key in before if key != "invalid"},
            "paired_group_bootstrap_95_ci_pp": {
                key: combine(left, right, key)
                for key in ("selection_accuracy", "false_execution_rate")
            },
        }
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="http://127.0.0.1:18242")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--split", nargs="+", default=["test", "test_new_skill"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--diagnostic-per-decision", type=int, help="Deterministically subsample each label")
    parser.add_argument("--compare", nargs=2, type=Path)
    args = parser.parse_args()
    if args.compare:
        left, right = ([row for row in read_rows(path) if row["split"] in args.split]
                       for path in args.compare)
        print(json.dumps(compare(left, right), indent=2))
        return
    if args.output is None:
        parser.error("--output is required when evaluating")
    frozen = json.loads((ROOT / "frozen.json").read_text())
    for name, digest in frozen["files"].items():
        if sha(ROOT / name) != digest:
            raise ValueError(f"Frozen input changed: {name}")
    catalog = {skill["name"]: skill for skill in json.loads((ROOT / "catalog.json").read_text())["skills"]}
    rows = read_rows(ROOT / "cases.jsonl")
    validate(rows, catalog)
    cases = [row for row in rows if row["split"] in args.split]
    if args.diagnostic_per_decision is not None:
        if args.diagnostic_per_decision < 1:
            parser.error("--diagnostic-per-decision must be positive")
        strata = defaultdict(list)
        for case in cases:
            strata[case["split"], case["expected"]["decision"]].append(case)
        chosen = {row["id"] for group in strata.values()
                  for row in sorted(group, key=lambda row: sha256(row["id"].encode()).digest())
                  [:args.diagnostic_per_decision]}
        cases = [case for case in cases if case["id"] in chosen]
    with args.output.open("x") as out, ThreadPoolExecutor(max_workers=args.workers) as pool:
        predictions = []
        for row in pool.map(lambda item: predict(item, catalog, frozen, args.endpoint), cases):
            predictions.append(row)
            out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            out.flush()
            if len(predictions) % 25 == 0:
                print(f"{len(predictions)}/{len(cases)}", flush=True)
    print(json.dumps({split: score([r for r in predictions if r["split"] == split]) for split in args.split}))

if __name__ == "__main__":
    main()

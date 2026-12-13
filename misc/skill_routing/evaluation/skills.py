"""Score terminal skill selection from prompts exported by Android's production renderer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from urllib.request import Request, urlopen

from ..data.io import DEFAULT_MANIFEST, frozen_prompts
from .metrics import score


def complete(endpoint, payload):
    request = Request(endpoint + "/completion", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=120) as response:
        return json.load(response)


def predict(row, endpoint, slot=None):
    payload = {
        "prompt": row["prompt"],
        "grammar": row["grammar"],
        "n_predict": 96,
        "temperature": 0,
        "samplers": ["temperature"],
        "cache_prompt": True,
    }
    if slot is not None:
        payload["id_slot"] = slot
    result = complete(endpoint, payload)
    output = result["content"]
    try:
        decision = json.loads(output)
    except ValueError:
        decision = {"decision": "invalid"}
    if not isinstance(decision, dict) or result.get("truncated") or result.get("stop_type") == "limit":
        decision = {"decision": "invalid"}
    fields = ("id", "anchor", "history", "expected")
    return {key: row[key] for key in fields} | {"output": output, "predicted": decision}


def evaluate(rows, endpoint, output_path, workers=4):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        predictions = list(pool.map(lambda row: predict(row, endpoint), rows))
    with output_path.open("x") as output:
        for row in predictions:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
    return score(predictions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompts", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--selection-only", action="store_true", help="Score exact IDs on cases with an expected skill")
    args = parser.parse_args()
    rows = frozen_prompts(args.prompts, args.manifest)
    if args.selection_only:
        rows = [row for row in rows if row["expected"]["decision"] == "run"]
    metrics = evaluate(rows, args.endpoint, args.output, args.workers)
    print(json.dumps({"selection_accuracy": metrics["selection_accuracy"]} if args.selection_only else metrics))


if __name__ == "__main__":
    main()

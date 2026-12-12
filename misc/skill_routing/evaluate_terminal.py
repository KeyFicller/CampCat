"""Score terminal skill selection from prompts exported by Android's production renderer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import Request, urlopen

from evaluate import score
from protocol import read_rows


DEFAULT_MANIFEST = Path(__file__).resolve().parents[2] / "training_data/skill_routing/terminal-frozen.json"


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


def frozen_prompts(path, manifest_path=DEFAULT_MANIFEST):
    root = manifest_path.parent
    manifest = json.loads(manifest_path.read_text())
    for name, expected in manifest["files"].items():
        if sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Frozen file changed: {name}")
    rendered = manifest.get("rendered_prompts_sha256")
    if rendered and sha256(path.read_bytes()).hexdigest() != rendered:
        raise ValueError("Rendered prompts changed after freezing")
    rows = read_rows(path)
    frozen = read_rows(root / manifest.get("cases_file", "terminal-cases.jsonl"))
    if len(rows) != manifest["cases"]:
        raise ValueError("Export has a different number of cases")
    for row, case in zip(rows, frozen, strict=True):
        if any(row.get(key) != value for key, value in case.items()):
            raise ValueError(f"Export differs from the frozen case: {case['id']}")
    return rows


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

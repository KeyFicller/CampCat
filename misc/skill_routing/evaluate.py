"""Score frozen cases against a local llama.cpp completion endpoint."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import random
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from check_data import ROOT, sha, validate
from generate_target_benchmark import validate_targets
from protocol import graph_context_source, grammar, parse, prompt, read_rows, selection_messages
import target_protocol as target

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def deepseek_key(path):
    entries = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            name, value = line.split("=", 1)
            entries[name.strip()] = value.strip().strip("'\"")
    if entries.get("OPENAI_BASE_URL", "").rstrip("/") != "https://api.deepseek.com":
        raise ValueError("The teacher runner only accepts credentials configured for api.deepseek.com")
    return entries["OPENAI_API_KEY"]

def deepseek_predict(row, catalog, frozen, graph, key, target_page=False):
    settings = frozen["protocol"]
    messages = (target.messages(row, catalog, graph, settings["target"]) if target_page else
                selection_messages(row, catalog, settings["selection_instruction"], graph, settings.get("graph")))
    payload = {"model": "deepseek-v4-pro", "messages": messages, "max_tokens": 1536,
               "reasoning_effort": "low", "thinking": {"type": "enabled"},
               "response_format": {"type": "json_object"}}
    request = Request("https://api.deepseek.com/chat/completions", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    for attempt in range(3):
        try:
            with build_opener(NoRedirect()).open(request, timeout=90) as response:
                answer = json.load(response)
            break
        except HTTPError as error:
            if attempt == 2 or error.code not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"DeepSeek request failed (HTTP {error.code})") from None
            time.sleep(2 ** attempt)
    choice = answer["choices"][0]
    content = choice["message"].get("content") or ""
    return interpret(row, catalog, content, choice["finish_reason"] != "stop", target_page) | {"model": answer.get("model")}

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

def predict(row, catalog, frozen, endpoint, graph=None, target_page=False, cache_prompt=False):
    settings = frozen["protocol"]
    if target_page:
        rendered = target.prompt(row, catalog, graph, settings["target"])
        constrained = target.grammar(row, catalog)
    else:
        rendered = prompt(row, catalog, settings["selection_instruction"], graph, settings.get("graph"))
        constrained = grammar(len(row["candidates"]))
    payload = {
        "prompt": rendered,
        "grammar": constrained,
        "n_predict": settings["max_output_tokens"],
        "temperature": settings["temperature"],
        "samplers": ["temperature"],
        "cache_prompt": cache_prompt,
        "stream": False,
    }
    request = Request(endpoint + "/completion", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=180) as response:
        output = json.load(response)
    if output.get("truncated"):
        raise ValueError(f"Context truncated for {row['id']}")
    return interpret(row, catalog, output["content"], output.get("stop_type") == "limit", target_page)


def interpret(row, catalog, content, incomplete, target_page):
    page = None
    if incomplete:
        parsed = {"decision": "invalid"}
    elif target_page:
        parsed, page = target.resolve(content, row, catalog)
    else:
        parsed = parse(content, row["candidates"])
        if "skill" in parsed:
            page = catalog[parsed["skill"]]["to"]
    prediction = row | {"output": content, "predicted": parsed}
    if "target_page" in row:
        prediction["predicted_page"] = page
    return prediction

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
    parser.add_argument("--manifest", type=Path, default=ROOT / "frozen.json")
    parser.add_argument("--summary-only", action="store_true", help="Omit graph information for an ablation")
    parser.add_argument("--target-page", action="store_true", help="Resolve linked dialogue options or graph page IDs")
    parser.add_argument("--deepseek-pro-env", type=Path, metavar="ENV_FILE")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--split", nargs="+", default=["test", "test_new_skill"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--cache-prompt", action="store_true", help="Reuse identical llama.cpp prompt prefixes")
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
    frozen = json.loads(args.manifest.read_text())
    if args.summary_only and (args.target_page or "target" in frozen["protocol"]):
        parser.error("Target benchmarks compare the APK graph prompt and the target-page graph prompt")
    root = args.manifest.parent
    for name, digest in frozen["files"].items():
        if sha(root / name) != digest:
            raise ValueError(f"Frozen input changed: {name}")
    graph = None
    if frozen.get("graph_file") and not args.summary_only:
        if frozen["protocol"]["graph"] != graph_context_source():
            raise ValueError("APK graph prompt configuration changed")
        graph = json.loads((root / frozen["graph_file"]).read_text())
    if args.target_page and frozen["protocol"].get("target") != target.settings_source():
        raise ValueError("The manifest must contain the current APK target prompt")
    catalog = {skill["name"]: skill for skill in json.loads((root / "catalog.json").read_text())["skills"]}
    rows = read_rows(root / frozen.get("cases_file", "cases.jsonl"))
    if "target" in frozen["protocol"]:
        validate_targets(rows, catalog, graph)
    else:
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
    key = deepseek_key(args.deepseek_pro_env) if args.deepseek_pro_env else None
    def run(item):
        if key:
            return deepseek_predict(item, catalog, frozen, graph, key, args.target_page)
        return predict(item, catalog, frozen, args.endpoint, graph, args.target_page, args.cache_prompt)

    with args.output.open("x") as out, ThreadPoolExecutor(max_workers=args.workers) as pool:
        predictions = []
        for row in pool.map(run, cases):
            predictions.append(row)
            out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            out.flush()
            if len(predictions) % 25 == 0:
                print(f"{len(predictions)}/{len(cases)}", flush=True)
    print(json.dumps({split: score([r for r in predictions if r["split"] == split]) for split in args.split}))

if __name__ == "__main__":
    main()

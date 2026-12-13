"""Compare Qwen3 thinking and non-thinking on one frozen skill-selection benchmark."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from statistics import median
from time import monotonic

from ..data.io import frozen_prompts
from .skills import complete, predict
from ..data.io import PREFIX


ASSISTANT_PREFIX = "<|im_start|>assistant\n"
START_THINKING = "<think>\n"
END_THINKING = "</think>"
REASONING_CUE = "先判断最后一句是否要求打开页面，还是要求实际执行动作。\n"


def think_then_select(row, endpoint, budget, slot, guided=False):
    prompt = row["prompt"].removesuffix(PREFIX)
    if prompt == row["prompt"]:
        raise ValueError(f"Unexpected Qwen chat template: {row['id']}")
    prompt += ASSISTANT_PREFIX
    prefill = START_THINKING + REASONING_CUE if guided else ""
    result = complete(endpoint, {
        "prompt": prompt + prefill,
        "n_predict": budget,
        "temperature": 0,
        "samplers": ["temperature"],
        "stop": [END_THINKING],
        "cache_prompt": True,
        "id_slot": slot,
    })
    if result.get("truncated"):
        raise ValueError(f"Thinking prompt exceeded context: {row['id']}")
    reason = result["content"].strip().removesuffix(END_THINKING).rstrip()
    tagged = reason.startswith("<think>")
    if tagged:
        reason = reason.removeprefix("<think>").lstrip()
    try:
        direct = json.loads(reason)
    except ValueError:
        direct = None
    direct_decision = isinstance(direct, dict) and "decision" in direct
    used_thinking = bool(reason and not direct_decision and (guided or tagged or result["stop_type"] == "word"))
    answer_prompt = row["prompt"]
    if used_thinking:
        answer_prompt = (prompt + (prefill or START_THINKING) + reason + "\n" + END_THINKING + "\n\n")
    answer = predict(row | {"prompt": answer_prompt}, endpoint, slot=slot)
    return answer | {
        "thinking_tokens": result["tokens_predicted"],
        "thinking_stop": result["stop_type"],
        "used_thinking": used_thinking,
    }


def evaluate(rows, endpoint, budget, workers, guided=False):
    def lane(slot):
        outputs = []
        for row in rows[slot::workers]:
            start = monotonic()
            if budget:
                result = think_then_select(row, endpoint, budget, slot, guided)
            else:
                result = predict(row, endpoint, slot=slot)
            outputs.append(result | {"duration_seconds": round(monotonic() - start, 3)})
        return outputs

    started = monotonic()
    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = [row for output in executor.map(lane, range(workers)) for row in output]
    return {row["id"]: row for row in results}, monotonic() - started


def metrics(rows, outputs):
    accuracy = Counter()
    totals = Counter()
    browse_errors = 0
    observed = []
    for row in rows:
        output = outputs[row["id"]]
        group = row.get("category", "all")
        totals[group] += 1
        accuracy[group] += row["expected"] == output["predicted"]
        if group == "browse-or-recruit" and row["expected"].get("skill") == "sanguo.map-recruit":
            browse_errors += output["predicted"].get("skill") == "sanguo.recruit.free"
        if output.get("used_thinking"):
            observed.append(output["thinking_tokens"])
    return {
        "accuracy": [sum(accuracy.values()), len(rows)],
        "by_category": {group: [accuracy[group], n] for group, n in totals.items()},
        "browse_only_misclassified_as_recruit": browse_errors,
        "median_seconds_per_request_at_test_concurrency": median(row["duration_seconds"] for row in outputs.values()),
        "invalid_count": sum(row["predicted"]["decision"] == "invalid" for row in outputs.values()),
    } | ({
        "generated_thinking_count": len(observed),
        "median_thinking_tokens": median(observed) if observed else None,
        "thinking_attempt_stop_counts": dict(Counter(row["thinking_stop"] for row in outputs.values())),
    } if any("used_thinking" in row for row in outputs.values()) else {})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompts", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--thinking-tokens", type=int, default=128)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.thinking_tokens < 1 or args.workers < 1:
        parser.error("Use positive thinking token and worker counts")
    rows = sorted(frozen_prompts(args.prompts, args.manifest), key=lambda row: (row["anchor"], row["id"]))
    results, elapsed = {}, {}
    for label, budget, guided in (("non_thinking", 0, False), ("thinking", args.thinking_tokens, False),
                                  ("guided_thinking", args.thinking_tokens, True)):
        results[label], elapsed[label] = evaluate(rows, args.endpoint, budget, args.workers, guided)
        print(label, json.dumps(metrics(rows, results[label])), flush=True)
    report = {
        "max_thinking_tokens": args.thinking_tokens,
        "workers": args.workers,
        "reasoning_cue": REASONING_CUE.rstrip(),
        "results": {label: metrics(rows, output) | {"wall_seconds": round(elapsed[label], 3)}
                    for label, output in results.items()},
        "predictions": {row["id"]: {label: output[row["id"]]["predicted"] for label, output in results.items()}
                        for row in rows},
    }
    with args.output.open("x", encoding="utf-8") as out:
        out.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()

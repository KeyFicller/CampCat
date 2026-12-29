import json
import time

import harness

ROUNDS = 10
WARM_ROUNDS = 5

openai = harness.OpenAIClient()
print("openai model", openai.model, flush=True)
calls = harness.make_calls(openai)
results = {"cold": {name: [] for name in harness.MODE_NAMES},
           "warm": {name: [] for name in harness.MODE_NAMES}}

try:
    for conn_kind, rounds in (("cold", ROUNDS), ("warm", WARM_ROUNDS)):
        for round_no in range(rounds + 1):
            offset = round_no % len(harness.MODE_NAMES)
            rotated = harness.MODE_NAMES[offset:] + harness.MODE_NAMES[:offset]
            for name in rotated:
                try:
                    row = calls[name](conn_kind)
                except Exception as error:
                    row = {"ok": False, "error": f"{type(error).__name__}: {error}"[:240]}
                if round_no > 0:
                    results[conn_kind][name].append(row)
                print(f"conn={conn_kind} round={round_no} {name} "
                      f"{json.dumps(row, ensure_ascii=False)}", flush=True)
                time.sleep(0.2)
finally:
    openai.close()

for conn_kind in ("cold", "warm"):
    print(f"\n################ {conn_kind} connections ################")
    for name in harness.MODE_NAMES:
        harness.summarize(name, results[conn_kind][name])

harness.RESULTS.mkdir(parents=True, exist_ok=True)
(harness.RESULTS / "bench_decision_results.json").write_text(
    json.dumps(results, indent=2, ensure_ascii=False))

import json
import time

import harness

ROUNDS = 10

openai = harness.OpenAIClient()
print("openai model", openai.model, flush=True)
calls = harness.make_calls(openai)
results = {name: [] for name in harness.MODE_NAMES}

try:
    for round_no in range(ROUNDS + 1):
        offset = round_no % len(harness.MODE_NAMES)
        rotated = harness.MODE_NAMES[offset:] + harness.MODE_NAMES[:offset]
        for name in rotated:
            try:
                row = calls[name]()
            except Exception as error:
                row = {"ok": False, "error": f"{type(error).__name__}: {error}"[:240]}
            if round_no > 0:
                results[name].append(row)
            print(f"round={round_no} {name} {json.dumps(row, ensure_ascii=False)}", flush=True)
            time.sleep(0.2)
finally:
    openai.close()

for name in harness.MODE_NAMES:
    harness.summarize(name, results[name])

harness.RESULTS.mkdir(parents=True, exist_ok=True)
(harness.RESULTS / "bench_decision_results.json").write_text(
    json.dumps(results, indent=2, ensure_ascii=False))

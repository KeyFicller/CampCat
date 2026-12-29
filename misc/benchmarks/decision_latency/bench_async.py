import concurrent.futures
import json
import time

import harness

COUNT = 40
INTERVAL_S = 0.05
BASELINE_N = 4
WARMUP_N = 2


def run_sequential(fn, n):
    rows = []
    for _ in range(n):
        rows.append(fn("cold"))
        time.sleep(0.2)
    return rows


def run_burst(fn, count=COUNT, interval=INTERVAL_S):
    start = time.perf_counter()
    results = [None] * count
    futures = []
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=count + 10)

    def worker(idx, sent_at):
        row = fn("cold")
        row["id"] = idx
        row["scheduled_ms"] = idx * interval * 1000
        row["send_lag_ms"] = (sent_at - (start + idx * interval)) * 1000
        row["received_ms"] = (time.perf_counter() - start) * 1000
        row["e2e_ms"] = (time.perf_counter() - sent_at) * 1000
        return row

    for idx in range(count):
        target = start + idx * interval
        while True:
            remaining = target - time.perf_counter()
            if remaining <= 0:
                break
            if remaining > 0.002:
                time.sleep(remaining - 0.001)
            else:
                time.sleep(0)
        sent_at = time.perf_counter()
        futures.append(executor.submit(worker, idx, sent_at))
    for future in futures:
        row = future.result()
        results[row["id"]] = row
    executor.shutdown(wait=True)
    return results


def main():
    openai = harness.OpenAIClient()
    print("openai model", openai.model, flush=True)
    calls = harness.make_calls(openai)
    baselines = {}
    burst_results = {}
    try:
        for name in harness.MODE_NAMES:
            for _ in range(WARMUP_N):
                calls[name]("cold")
            baselines[name] = run_sequential(calls[name], BASELINE_N)
            print(f"\nburst {name} ...", flush=True)
            burst_results[name] = run_burst(calls[name])
            time.sleep(1.0)
    finally:
        openai.close()

    for name in harness.MODE_NAMES:
        ok = [row["decision_ms"] for row in baselines[name]
              if row.get("ok") and row.get("decision_ms") is not None]
        if ok:
            ok.sort()
            print(f"baseline {name}: median={ok[len(ok) // 2]:.0f} "
                  f"min={ok[0]:.0f} max={ok[-1]:.0f} n={len(ok)}")
        harness.summarize(name, burst_results[name], extra_keys=("send_lag_ms", "e2e_ms"))

    harness.RESULTS.mkdir(parents=True, exist_ok=True)
    (harness.RESULTS / "bench_async_results.json").write_text(
        json.dumps({"baselines": baselines, "burst": burst_results}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

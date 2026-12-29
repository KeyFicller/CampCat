import concurrent.futures
import http.client
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RESULTS = Path(__file__).resolve().parent / "results"
sys.path.insert(0, str(REPO / "misc/data_cleaning"))
import jev_ui_probe as jp

PROMPT = "判断下面这句话是否成立：命令行工具在参数错误时应当返回非零退出码。只回答「是」或「否」。"
SYSTEM = "你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。"
IMAGE = Path(os.environ.get("BENCH_IMAGE", REPO / "reversed_ui_resources/ui--08998-e989217b--jpg.png"))

COUNT = 40
INTERVAL_S = 0.05
BASELINE_N = 4
WARMUP_N = 2


def load_env():
    env = {}
    for line in (REPO / ".env").read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        s = s.removeprefix("export ")
        k, _, v = s.partition("=")
        env[k.strip()] = v.strip().strip('"\'')
    return env


env = load_env()
jp.load_langfuse_env()
prompt = jp.fetch_prompt(jp.langfuse_client(), "production")
jev_payload = jp.request_payload(IMAGE, env.get("JEV_MODEL", jp.DEFAULT_MODEL), prompt.prompt)

ds_body = json.dumps({
    "model": env["OPENAI_MODEL"],
    "messages": [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": PROMPT},
    ],
    "max_tokens": 256,
    "stream": True,
}).encode("utf-8")


def call_jev():
    t0 = time.perf_counter()
    try:
        result = jp.classify(jp.DEFAULT_ENDPOINT, env["OPENROUTER_API_KEY"], jev_payload)
        total = (time.perf_counter() - t0) * 1000
        score = result["answers"]["is_ui_element"]["noul"]
        return {"ok": True, "decision_ms": total, "total_ms": total,
                "decision": "是" if score >= 0.8 else "否", "score": score}
    except Exception as error:
        return {"ok": False, "error": f"{type(error).__name__}: {error}"[:160],
                "total_ms": (time.perf_counter() - t0) * 1000}


def call_deepseek():
    t0 = time.perf_counter()
    first_any = None
    first_content = None
    content = ""
    reasoning = 0
    status = None
    error = None
    conn = http.client.HTTPSConnection("api.deepseek.com", timeout=120)
    try:
        conn.request("POST", "/chat/completions", ds_body, headers={
            "Authorization": "Bearer " + env["OPENAI_API_KEY"],
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        })
        resp = conn.getresponse()
        status = resp.status
        if status != 200:
            raw = resp.read()[:300].decode("utf-8", "replace")
            error = f"HTTP {status}: {raw}"
        else:
            while True:
                line = resp.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if not text.startswith("data:"):
                    continue
                data = text[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                now = time.perf_counter()
                if delta.get("reasoning_content"):
                    reasoning += len(delta["reasoning_content"])
                    if first_any is None:
                        first_any = now
                if delta.get("content"):
                    if first_any is None:
                        first_any = now
                    if first_content is None:
                        first_content = now
                    content += delta["content"]
            total = (time.perf_counter() - t0) * 1000
            return {
                "ok": True,
                "decision_ms": (first_content - t0) * 1000 if first_content else None,
                "ttft_ms": (first_any - t0) * 1000 if first_any else None,
                "total_ms": total,
                "decision": content.strip()[:20],
                "reasoning_chars": reasoning,
            }
    except Exception as error_obj:
        error = f"{type(error_obj).__name__}: {error_obj}"[:160]
    finally:
        conn.close()
    return {"ok": False, "error": error, "status": status,
            "total_ms": (time.perf_counter() - t0) * 1000}


class OpenAIBurstClient:
    def __init__(self):
        self.proc = subprocess.Popen(
            ["node", str(Path(__file__).with_name("openai_burst_helper.mjs"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
        )
        ready = json.loads(self.proc.stdout.readline())
        self.model = ready["model"]
        self.responses = {}
        self.cv = threading.Condition()
        self.write_lock = threading.Lock()
        self.counter = 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except Exception:
                continue
            with self.cv:
                self.responses[msg["id"]] = msg
                self.cv.notify_all()

    def call(self):
        with self.write_lock:
            self.counter += 1
            req_id = f"r{self.counter}"
            self.proc.stdin.write(json.dumps({"id": req_id, "prompt": PROMPT}) + "\n")
            self.proc.stdin.flush()
        with self.cv:
            found = self.cv.wait_for(lambda: req_id in self.responses, timeout=180)
            if not found:
                return {"ok": False, "error": "helper timeout"}
            msg = self.responses.pop(req_id)
        msg.pop("id", None)
        if msg.get("ok"):
            msg["decision"] = msg.get("text")
            msg["decision_ms"] = msg.get("ttft_ms")
        return msg


openai = OpenAIBurstClient()
print("openai model", openai.model, flush=True)


def run_sequential(name, fn, n):
    rows = []
    for _ in range(n):
        row = fn()
        rows.append(row)
        time.sleep(0.2)
    print(f"baseline {name}: " + ", ".join(
        f"{r.get('decision_ms') or 0:.0f}ms/{'ok' if r.get('ok') else r.get('error')}" for r in rows), flush=True)
    return rows


def run_burst(name, fn, count=COUNT, interval=INTERVAL_S):
    start = time.perf_counter()
    results = [None] * count
    futures = []
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=count + 10)

    def worker(idx, sent_at):
        row = fn()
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


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
    return ordered[idx]


def summarize(name, baseline, rows, decision_key="decision_ms"):
    print(f"\n=== {name} ===", flush=True)
    base_vals = [r[decision_key] for r in baseline if r.get("ok") and r.get(decision_key) is not None]
    if base_vals:
        print(f"baseline decision_ms median={statistics.median(base_vals):.0f} "
              f"min={min(base_vals):.0f} max={max(base_vals):.0f} n={len(base_vals)}")
    ok_rows = [r for r in rows if r.get("ok")]
    errors = [r for r in rows if not r.get("ok")]
    print(f"scheduled={len(rows)} ok={len(ok_rows)} errors={len(errors)}")
    if errors:
        from collections import Counter
        counts = Counter(str(r.get("error", ""))[:80] for r in errors)
        for msg, n in counts.most_common(5):
            print(f"  error x{n}: {msg}")
    vals = [r["decision_ms"] for r in ok_rows if r.get(decision_key) is not None]
    if vals:
        print(f"decision_ms: median={statistics.median(vals):.0f} mean={statistics.mean(vals):.0f} "
              f"min={min(vals):.0f} p90={pct(vals, 0.9):.0f} max={max(vals):.0f}")
    missing = [r for r in ok_rows if r.get(decision_key) is None]
    if missing:
        print(f"ok but no decision: {len(missing)}")
    e2e = [r["e2e_ms"] for r in rows if r.get("e2e_ms") is not None]
    if e2e:
        print(f"e2e_ms: median={statistics.median(e2e):.0f} p90={pct(e2e, 0.9):.0f} max={max(e2e):.0f}")
    lags = [r["send_lag_ms"] for r in rows]
    if lags:
        print(f"send_lag_ms: median={statistics.median(lags):.1f} max={max(lags):.1f}")
    decisions = [r.get("decision") for r in ok_rows]
    print(f"decisions: {decisions}")


def main():
    calls = {"jev": call_jev, "deepseek": call_deepseek, "openai": openai.call}
    baselines = {}
    for name in calls:
        for _ in range(WARMUP_N):
            calls[name]()
        baselines[name] = run_sequential(name, calls[name], BASELINE_N)
        time.sleep(0.5)

    burst_results = {}
    for name in ["deepseek", "jev", "openai"]:
        print(f"\nburst {name} ...", flush=True)
        burst_results[name] = run_burst(name, calls[name])
        time.sleep(1.0)

    for name in ["jev", "deepseek", "openai"]:
        summarize(name, baselines[name], burst_results[name])

    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "bench_async_results.json").write_text(
        json.dumps({"baselines": baselines, "burst": burst_results}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

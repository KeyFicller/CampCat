import http.client
import json
import os
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RESULTS = Path(__file__).resolve().parent / "results"
sys.path.insert(0, str(REPO / "misc/data_cleaning"))
import jev_ui_probe as jp

IMAGE = Path(os.environ.get("BENCH_IMAGE", REPO / "reversed_ui_resources/ui--08998-e989217b--jpg.png"))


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
jev_bytes = json.dumps(jev_payload).encode("utf-8")
print(f"jev payload bytes={len(jev_bytes)} prompt_chars={len(prompt.prompt)}", flush=True)


def bench_jev(n=5):
    rows = []
    for i in range(n + 1):
        t0 = time.perf_counter()
        result = jp.classify(jp.DEFAULT_ENDPOINT, env["OPENROUTER_API_KEY"], jev_payload)
        ms = (time.perf_counter() - t0) * 1000
        score = result["answers"]["is_ui_element"]["noul"]
        row = {"ms": ms, "score": score}
        print(f"jev run={i} ms={ms:.0f} score={score}", flush=True)
        if i > 0:
            rows.append(row)
        time.sleep(0.3)
    return rows


def bench_deepseek(n=5, max_tokens=64):
    body = json.dumps({
        "model": env["OPENAI_MODEL"],
        "messages": [{"role": "user", "content": "只回复 pong"}],
        "max_tokens": max_tokens,
        "stream": True,
    }).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + env["OPENAI_API_KEY"],
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    rows = []
    for i in range(n + 1):
        t0 = time.perf_counter()
        first_delta = None
        first_content = None
        content = ""
        reasoning = ""
        conn = http.client.HTTPSConnection("api.deepseek.com", timeout=120)
        try:
            conn.request("POST", "/chat/completions", body, headers=headers)
            resp = conn.getresponse()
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
                if (delta.get("content") or delta.get("reasoning_content")) and first_delta is None:
                    first_delta = now
                if delta.get("content"):
                    if first_content is None:
                        first_content = now
                    content += delta["content"]
                if delta.get("reasoning_content"):
                    reasoning += delta["reasoning_content"]
            total = (time.perf_counter() - t0) * 1000
            row = {
                "ttft_ms": (first_delta - t0) * 1000 if first_delta else None,
                "first_content_ms": (first_content - t0) * 1000 if first_content else None,
                "total_ms": total,
                "status": resp.status,
                "content": content.strip()[:30],
                "reasoning_chars": len(reasoning),
            }
            print(f"deepseek run={i} {json.dumps(row, ensure_ascii=False)}", flush=True)
            if i > 0:
                rows.append(row)
        finally:
            conn.close()
        time.sleep(0.3)
    return rows


def summarize(name, rows, keys):
    print(f"--- {name} ---")
    for key in keys:
        vals = [r[key] for r in rows if r.get(key) is not None]
        if vals:
            print(f"{key}: median={statistics.median(vals):.0f} mean={statistics.mean(vals):.0f} "
                  f"min={min(vals):.0f} max={max(vals):.0f} n={len(vals)}")


jev_rows = bench_jev()
ds_rows = bench_deepseek()
summarize("jev", jev_rows, ["ms"])
summarize("deepseek", ds_rows, ["ttft_ms", "first_content_ms", "total_ms"])
RESULTS.mkdir(parents=True, exist_ok=True)
(RESULTS / "bench_jd_results.json").write_text(json.dumps({"jev": jev_rows, "deepseek": ds_rows}, indent=2))

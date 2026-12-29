import http.client
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RESULTS = Path(__file__).resolve().parent / "results"
sys.path.insert(0, str(REPO / "misc/data_cleaning"))
import jev_ui_probe as jp

PROMPT = "判断下面这句话是否成立：命令行工具在参数错误时应当返回非零退出码。只回答「是」或「否」。"
IMAGE = Path(os.environ.get("BENCH_IMAGE", REPO / "reversed_ui_resources/ui--08998-e989217b--jpg.png"))
ROUNDS = 10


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
        {"role": "system", "content": "你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。"},
        {"role": "user", "content": PROMPT},
    ],
    "max_tokens": 256,
    "stream": True,
}).encode("utf-8")


def call_jev():
    t0 = time.perf_counter()
    result = jp.classify(jp.DEFAULT_ENDPOINT, env["OPENROUTER_API_KEY"], jev_payload)
    total = (time.perf_counter() - t0) * 1000
    score = result["answers"]["is_ui_element"]["noul"]
    return {"ok": True, "total_ms": total, "decision": "是" if score >= 0.8 else "否", "score": score}


def call_deepseek():
    t0 = time.perf_counter()
    first_any = None
    first_content = None
    content = ""
    reasoning = 0
    conn = http.client.HTTPSConnection("api.deepseek.com", timeout=120)
    try:
        conn.request("POST", "/chat/completions", ds_body, headers={
            "Authorization": "Bearer " + env["OPENAI_API_KEY"],
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        })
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
            "ok": resp.status == 200,
            "ttft_ms": (first_any - t0) * 1000 if first_any else None,
            "first_content_ms": (first_content - t0) * 1000 if first_content else None,
            "total_ms": total,
            "decision": content.strip()[:20],
            "reasoning_chars": reasoning,
        }
    finally:
        conn.close()


helper = subprocess.Popen(
    ["node", str(Path(__file__).with_name("openai_decision_helper.mjs"))],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
)
ready = json.loads(helper.stdout.readline())
print("helper", ready, flush=True)


def call_openai():
    helper.stdin.write(json.dumps({"prompt": PROMPT}) + "\n")
    helper.stdin.flush()
    line = helper.stdout.readline()
    if not line:
        raise RuntimeError("openai helper closed: " + helper.stderr.read()[:300])
    out = json.loads(line)
    if out.get("ok"):
        out["decision"] = out.get("text")
    return out


calls = {"jev": call_jev, "deepseek": call_deepseek, "openai": call_openai}
results = {name: [] for name in calls}
order = ["jev", "deepseek", "openai"]

try:
    for round_no in range(ROUNDS + 1):
        rotated = order[round_no % 3:] + order[:round_no % 3]
        for name in rotated:
            try:
                row = calls[name]()
            except Exception as error:
                row = {"ok": False, "error": f"{type(error).__name__}: {error}"[:200]}
            if round_no > 0:
                results[name].append(row)
            print(f"round={round_no} {name} {json.dumps(row, ensure_ascii=False)}", flush=True)
            time.sleep(0.2)
finally:
    helper.stdin.close()
    helper.terminate()
    helper.wait(timeout=10)


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
    return ordered[idx]


def summary(name, rows, keys):
    print(f"\n=== {name} (n={len([r for r in rows if r.get('ok')])}) ===")
    for key in keys:
        vals = [r[key] for r in rows if r.get("ok") and r.get(key) is not None]
        if not vals:
            continue
        print(f"{key}: median={statistics.median(vals):.0f} mean={statistics.mean(vals):.0f} "
              f"min={min(vals):.0f} p90={pct(vals, 0.9):.0f} max={max(vals):.0f}")
    bad = [r for r in rows if not r.get("ok")]
    if bad:
        print("failures:", bad)
    answers = [r.get("decision") for r in rows if r.get("ok")]
    print("decisions:", answers)


summary("jev", results["jev"], ["total_ms"])
summary("deepseek", results["deepseek"], ["ttft_ms", "first_content_ms", "total_ms"])
summary("openai", results["openai"], ["ttft_ms", "total_ms"])
RESULTS.mkdir(parents=True, exist_ok=True)
(RESULTS / "bench_decision_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))

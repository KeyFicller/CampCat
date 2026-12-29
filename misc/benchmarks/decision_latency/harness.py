"""Shared provider calls for the identical decision-latency benchmark.

All providers receive the same 280x280 padded PNG and the same yes/no question.
Thinking variants are explicit:
  jev                     single-pass System One decision model (no thinking switch)
  deepseek-thinking       deepseek-flash, thinking enabled
  deepseek-nothinking     deepseek-flash, thinking disabled
  openai-thinking         gpt-6-luna, reasoning.effort=high
  openai-nothinking       gpt-6-luna, reasoning.effort=none
"""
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
BENCH_DIR = Path(__file__).resolve().parent
RESULTS = BENCH_DIR / "results"
sys.path.insert(0, str(REPO / "misc/data_cleaning"))
import jev_ui_probe as jp

SYSTEM = "你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。"
QUESTION = "这张图是游戏界面的前景 UI 元素吗？只回答「是」或「否」一个字。"
IMAGE = Path(os.environ.get("BENCH_IMAGE", REPO / "reversed_ui_resources/ui--08998-e989217b--jpg.png"))
MODE_NAMES = [
    "jev",
    "deepseek-thinking",
    "deepseek-nothinking",
    "openai-thinking",
    "openai-nothinking",
]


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


ENV = load_env()
_JEV_BASE = jp.request_payload(IMAGE, ENV.get("JEV_MODEL", jp.DEFAULT_MODEL), "")
_JEV_REF = _JEV_BASE["state"]["asset"]
IMAGE_B64 = _JEV_BASE["assets"][_JEV_REF]["data_base64"]
JEV_PAYLOAD = {
    "model": _JEV_BASE["model"],
    "state": {"asset": _JEV_REF},
    "assets": _JEV_BASE["assets"],
    "questions": {"answer": {"type": "noul", "instructions": f"{SYSTEM}\n\n{QUESTION}"}},
}

DEEPSEEK_BODIES = {}
for _thinking in ("enabled", "disabled"):
    DEEPSEEK_BODIES[_thinking] = json.dumps({
        "model": ENV["OPENAI_MODEL"],
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": QUESTION},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + IMAGE_B64}},
            ]},
        ],
        "thinking": {"type": _thinking},
        "max_tokens": 1024,
        "stream": True,
    }).encode("utf-8")


def call_jev():
    t0 = time.perf_counter()
    try:
        result = jp.classify(jp.DEFAULT_ENDPOINT, ENV["OPENROUTER_API_KEY"], JEV_PAYLOAD)
        total = (time.perf_counter() - t0) * 1000
        score = result["answers"]["answer"]["noul"]
        return {"ok": True, "decision_ms": total, "total_ms": total,
                "decision": "是" if score >= 0.5 else "否", "score": score}
    except Exception as error:
        return {"ok": False, "error": f"{type(error).__name__}: {error}"[:240],
                "total_ms": (time.perf_counter() - t0) * 1000}


def call_deepseek(thinking):
    body = DEEPSEEK_BODIES[thinking]
    t0 = time.perf_counter()
    first_any = None
    first_content = None
    content = ""
    reasoning = 0
    status = None
    try:
        conn = http.client.HTTPSConnection("api.deepseek.com", timeout=120)
        try:
            conn.request("POST", "/chat/completions", body, headers={
                "Authorization": "Bearer " + ENV["OPENAI_API_KEY"],
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            })
            resp = conn.getresponse()
            status = resp.status
            if status != 200:
                raw = resp.read()[:300].decode("utf-8", "replace")
                return {"ok": False, "status": status, "error": f"HTTP {status}: {raw}",
                        "total_ms": (time.perf_counter() - t0) * 1000}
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
        finally:
            conn.close()
        total = (time.perf_counter() - t0) * 1000
        return {
            "ok": True,
            "decision_ms": (first_content - t0) * 1000 if first_content else None,
            "first_token_ms": (first_any - t0) * 1000 if first_any else None,
            "total_ms": total,
            "decision": content.strip()[:40],
            "reasoning_chars": reasoning,
        }
    except Exception as error:
        return {"ok": False, "status": status, "error": f"{type(error).__name__}: {error}"[:240],
                "total_ms": (time.perf_counter() - t0) * 1000}


class OpenAIClient:
    def __init__(self):
        self.proc = subprocess.Popen(
            ["node", str(BENCH_DIR / "openai_helper.mjs")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )
        self.proc.stdin.write(json.dumps({
            "system": SYSTEM, "question": QUESTION, "image_b64": IMAGE_B64,
        }) + "\n")
        self.proc.stdin.flush()
        ready_line = self.proc.stdout.readline()
        if not ready_line:
            raise RuntimeError("openai helper failed to start: " + self.proc.stderr.read()[:300])
        ready = json.loads(ready_line)
        if not ready.get("ready"):
            raise RuntimeError("openai helper error: " + str(ready.get("error")))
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

    def call(self, thinking):
        with self.write_lock:
            self.counter += 1
            req_id = f"r{self.counter}"
            self.proc.stdin.write(json.dumps({
                "id": req_id, "effort": "high" if thinking else "none",
            }) + "\n")
            self.proc.stdin.flush()
        with self.cv:
            found = self.cv.wait_for(lambda: req_id in self.responses, timeout=180)
            if not found:
                return {"ok": False, "error": "helper timeout"}
            msg = self.responses.pop(req_id)
        msg.pop("id", None)
        return msg

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        self.proc.terminate()
        self.proc.wait(timeout=10)


def make_calls(openai):
    return {
        "jev": call_jev,
        "deepseek-thinking": lambda: call_deepseek("enabled"),
        "deepseek-nothinking": lambda: call_deepseek("disabled"),
        "openai-thinking": lambda: openai.call(True),
        "openai-nothinking": lambda: openai.call(False),
    }


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
    return ordered[idx]


def summarize(name, rows, extra_keys=()):
    ok_rows = [r for r in rows if r.get("ok")]
    errors = [r for r in rows if not r.get("ok")]
    print(f"\n=== {name} scheduled={len(rows)} ok={len(ok_rows)} errors={len(errors)} ===", flush=True)
    if errors:
        from collections import Counter
        for msg, count in Counter(str(r.get("error", ""))[:100] for r in errors).most_common(5):
            print(f"  error x{count}: {msg}")
    for key in ("decision_ms", "first_token_ms", "first_event_ms", "total_ms", *extra_keys):
        vals = [r[key] for r in ok_rows if r.get(key) is not None]
        if vals:
            print(f"{key}: median={statistics.median(vals):.0f} mean={statistics.mean(vals):.0f} "
                  f"min={min(vals):.0f} p90={pct(vals, 0.9):.0f} max={max(vals):.0f} n={len(vals)}")
    decisions = [r.get("decision") for r in ok_rows]
    print(f"decisions: {decisions}")
    missing = [r for r in ok_rows if r.get("decision_ms") is None]
    if missing:
        print(f"ok but no decision_ms: {len(missing)}")

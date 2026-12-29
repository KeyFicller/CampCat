"""Shared provider calls for the identical decision-latency benchmark.

All providers receive the same 280x280 padded PNG and the same yes/no question.
Thinking variants are explicit:
  jev                     single-pass System One decision model (no thinking switch)
  jev-text                control: same Jev prompt without the image (isolates image/vision cost)
  deepseek-thinking       deepseek-flash, thinking enabled
  deepseek-nothinking     deepseek-flash, thinking disabled
  openai-thinking         gpt-6-luna, reasoning.effort=high
  openai-nothinking       gpt-6-luna, reasoning.effort=none

Each call records timing phases. `conn` selects a fresh connection ("cold") or a
reused keep-alive connection ("warm") so connection setup is separable from server
and generation time.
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
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[3]
BENCH_DIR = Path(__file__).resolve().parent
RESULTS = BENCH_DIR / "results"
sys.path.insert(0, str(REPO / "misc/data_cleaning"))
import jev_ui_probe as jp

SYSTEM = "你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。"
QUESTION = "这张图是游戏界面的前景 UI 元素吗？只回答「是」或「否」一个字。"
INSTRUCTIONS = f"{SYSTEM}\n\n{QUESTION}"
IMAGE = Path(os.environ.get("BENCH_IMAGE", REPO / "reversed_ui_resources/ui--08998-e989217b--jpg.png"))
MODE_NAMES = [
    "jev",
    "jev-text",
    "deepseek-thinking",
    "deepseek-nothinking",
    "openai-thinking",
    "openai-nothinking",
]
CONTROL_MODES = {"jev-text"}
PHASE_KEYS = (
    "connect_ms", "upload_ms", "server_ttfb_ms", "generation_ms",
    "tail_ms", "body_read_ms", "first_token_ms", "first_event_ms",
    "decision_ms", "total_ms",
)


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
JEV_PAYLOADS = {
    "jev": {
        "model": _JEV_BASE["model"],
        "state": {"asset": _JEV_REF},
        "assets": _JEV_BASE["assets"],
        "questions": {"answer": {"type": "noul", "instructions": INSTRUCTIONS}},
    },
    "jev-text": {
        "model": _JEV_BASE["model"],
        "state": {},
        "assets": {},
        "questions": {"answer": {"type": "noul", "instructions": INSTRUCTIONS}},
    },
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


class TimedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that records how long connection setup took."""

    connect_ms = 0.0

    def connect(self):
        start = time.perf_counter()
        super().connect()
        self.connect_ms = (time.perf_counter() - start) * 1000


_PERSISTENT = {}
_PERSIST_LOCK = threading.Lock()


def _new_connection(host, timeout):
    return TimedHTTPSConnection(host, timeout=timeout)


def _drop_persistent(key):
    with _PERSIST_LOCK:
        conn = _PERSISTENT.pop(key, None)
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass


def _open(key, host, timeout, conn_kind, fresh):
    if conn_kind == "cold":
        return _new_connection(host, timeout)
    with _PERSIST_LOCK:
        conn = None if fresh else _PERSISTENT.get(key)
    if conn is None or conn.sock is None:
        conn = _new_connection(host, timeout)
        with _PERSIST_LOCK:
            _PERSISTENT[key] = conn
    else:
        conn.connect_ms = 0.0
    return conn


def call_jev(kind="jev", conn_kind="cold"):
    payload = JEV_PAYLOADS[kind]
    key = f"jev-{kind}"
    url = jp.https_url(jp.DEFAULT_ENDPOINT)
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {ENV['OPENROUTER_API_KEY']}",
        "Content-Type": "application/json",
        "TypeSafe-Danger-Zone-Images": "true",
    }
    for attempt in range(2):
        connection = _open(key, url.hostname, 45, conn_kind, attempt > 0)
        t0 = time.perf_counter()
        try:
            connection.request("POST", url.path or "/", body, headers=headers)
            sent = time.perf_counter()
            response = connection.getresponse()
            first_byte = time.perf_counter()
            raw = response.read()
            ended = time.perf_counter()
        except (OSError, http.client.HTTPException) as error:
            _drop_persistent(key)
            if conn_kind == "warm" and attempt == 0:
                continue
            return {"ok": False, "error": f"{type(error).__name__}: {error}"[:240],
                    "total_ms": (time.perf_counter() - t0) * 1000}
        if conn_kind == "cold":
            connection.close()
        total = (ended - t0) * 1000
        if response.status != 200:
            _drop_persistent(key)
            detail = raw[:300].decode("utf-8", "replace")
            return {"ok": False, "status": response.status,
                    "error": f"Jev HTTP {response.status}: {detail}", "total_ms": total}
        try:
            result = json.loads(raw)
            score = result["answers"]["answer"]["noul"]
        except (ValueError, KeyError, TypeError) as error:
            _drop_persistent(key)
            return {"ok": False, "error": f"invalid Jev response: {error}"[:240], "total_ms": total}
        connect_ms = connection.connect_ms
        upload_ms = (sent - t0) * 1000 - connect_ms
        ttfb_ms = (first_byte - sent) * 1000
        return {
            "ok": True,
            "streaming": False,
            "connect_ms": connect_ms,
            "upload_ms": upload_ms,
            "server_ttfb_ms": ttfb_ms,
            "body_read_ms": (ended - first_byte) * 1000,
            "generation_ms": None,
            "tail_ms": None,
            "decision_ms": total,
            "total_ms": total,
            "decision": "是" if score >= 0.5 else "否",
            "score": score,
        }
    return {"ok": False, "error": "unreachable"}


def call_deepseek(thinking, conn_kind="cold"):
    body = DEEPSEEK_BODIES[thinking]
    key = f"deepseek-{thinking}"
    headers = {
        "Authorization": "Bearer " + ENV["OPENAI_API_KEY"],
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    for attempt in range(2):
        connection = _open(key, "api.deepseek.com", 120, conn_kind, attempt > 0)
        t0 = time.perf_counter()
        try:
            connection.request("POST", "/chat/completions", body, headers=headers)
            sent = time.perf_counter()
            response = connection.getresponse()
            first_byte = time.perf_counter()
        except (OSError, http.client.HTTPException) as error:
            _drop_persistent(key)
            if conn_kind == "warm" and attempt == 0:
                continue
            return {"ok": False, "error": f"{type(error).__name__}: {error}"[:240],
                    "total_ms": (time.perf_counter() - t0) * 1000}
        if response.status != 200:
            raw = response.read()[:300].decode("utf-8", "replace")
            _drop_persistent(key)
            return {"ok": False, "status": response.status,
                    "error": f"HTTP {response.status}: {raw}",
                    "total_ms": (time.perf_counter() - t0) * 1000}
        first_token = None
        first_content = None
        content = ""
        reasoning = 0
        try:
            while True:
                line = response.readline()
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
                    if first_token is None:
                        first_token = now
                if delta.get("content"):
                    if first_token is None:
                        first_token = now
                    if first_content is None:
                        first_content = now
                    content += delta["content"]
            response.read()
        except (OSError, http.client.HTTPException) as error:
            _drop_persistent(key)
            if conn_kind == "warm" and attempt == 0:
                continue
            return {"ok": False, "error": f"{type(error).__name__}: {error}"[:240],
                    "total_ms": (time.perf_counter() - t0) * 1000}
        ended = time.perf_counter()
        if conn_kind == "cold":
            connection.close()
        connect_ms = connection.connect_ms
        upload_ms = (sent - t0) * 1000 - connect_ms
        ttfb_ms = (first_byte - sent) * 1000
        total = (ended - t0) * 1000
        decision = (first_content - t0) * 1000 if first_content else None
        return {
            "ok": True,
            "streaming": True,
            "connect_ms": connect_ms,
            "upload_ms": upload_ms,
            "server_ttfb_ms": ttfb_ms,
            "generation_ms": decision - connect_ms - upload_ms - ttfb_ms if decision is not None else None,
            "tail_ms": total - decision if decision is not None else None,
            "first_token_ms": (first_token - t0) * 1000 if first_token else None,
            "decision_ms": decision,
            "total_ms": total,
            "decision": content.strip()[:40],
            "reasoning_chars": reasoning,
        }
    return {"ok": False, "error": "unreachable"}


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

    def call(self, thinking, conn_kind="cold"):
        with self.write_lock:
            self.counter += 1
            req_id = f"r{self.counter}"
            self.proc.stdin.write(json.dumps({
                "id": req_id, "effort": "high" if thinking else "none", "conn": conn_kind,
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
        "jev": lambda conn="cold": call_jev("jev", conn),
        "jev-text": lambda conn="cold": call_jev("jev-text", conn),
        "deepseek-thinking": lambda conn="cold": call_deepseek("enabled", conn),
        "deepseek-nothinking": lambda conn="cold": call_deepseek("disabled", conn),
        "openai-thinking": lambda conn="cold": openai.call(True, conn),
        "openai-nothinking": lambda conn="cold": openai.call(False, conn),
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
    tag = " [control]" if name in CONTROL_MODES else ""
    print(f"\n=== {name}{tag} scheduled={len(rows)} ok={len(ok_rows)} errors={len(errors)} ===",
          flush=True)
    if errors:
        from collections import Counter
        for msg, count in Counter(str(r.get("error", ""))[:100] for r in errors).most_common(5):
            print(f"  error x{count}: {msg}")
    for key in (*PHASE_KEYS, *extra_keys):
        vals = [r[key] for r in ok_rows if r.get(key) is not None]
        if vals:
            print(f"{key}: median={statistics.median(vals):.0f} mean={statistics.mean(vals):.0f} "
                  f"min={min(vals):.0f} p90={pct(vals, 0.9):.0f} max={max(vals):.0f} n={len(vals)}")
    decisions = [r.get("decision") for r in ok_rows]
    print(f"decisions: {decisions}")

#!/usr/bin/env python3
"""Ask Jev whether one still asset is a standalone game UI element.

Run from the repo with `.venv/bin/python misc/data_cleaning/jev_ui_probe.py IMAGE`.
Set OPENROUTER_API_KEY in the environment or the repo's .env. JEV_MODEL
can override the model alias. Requests go to OpenRouter's System One API.
Both the single image and a labeled batch read LANGFUSE_PUBLIC_KEY,
LANGFUSE_SECRET_KEY, and LANGFUSE_BASE_URL from the same .env. The
question text is fetched from the jev-ui-foreground prompt; it is not
stored in this file. A batch also posts accuracy for that prompt label.
"""
from __future__ import annotations

import argparse
import base64
import csv
import http.client
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps


ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_ENDPOINT = "https://openrouter.ai/api/v1/systemone"
DEFAULT_MODEL = "jev-latest"
KEEP_SCORE = 0.8
PROMPT_NAME = "jev-ui-foreground"
DECIDED_LABELS = {"前景", "不是"}
KNOWN_LABELS = DECIDED_LABELS | {"不确定", ""}
LANGFUSE_KEYS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")


def apply_env(names: tuple[str, ...]) -> None:
    """Fill missing names from the repo `.env`. Existing process env wins."""
    if not ROOT_ENV.is_file():
        return
    for line in ROOT_ENV.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, _, value = stripped.removeprefix("export ").partition("=")
        name = name.strip()
        if name not in names or name in os.environ:
            continue
        parts = shlex.split(value, comments=True)
        if parts:
            os.environ[name] = parts[0]


def jev_settings() -> dict[str, str]:
    names = ("OPENROUTER_API_KEY", "JEV_MODEL")
    apply_env(names)
    return {name: os.environ[name] for name in names if os.environ.get(name)}


def request_payload(image_path: Path, model: str, instructions: str) -> dict:
    with Image.open(image_path) as image:
        icon = ImageOps.exif_transpose(image).convert("RGBA")
        icon = ImageOps.contain(icon, (252, 252), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", (280, 280), (35, 49, 62))
    position = ((canvas.width - icon.width) // 2, (canvas.height - icon.height) // 2)
    canvas.paste(icon, position, icon.getchannel("A"))
    png = io.BytesIO()
    canvas.save(png, format="PNG")

    ref = uuid.uuid4().hex
    return {
        "model": model,
        "state": {"asset": ref},
        "assets": {
            ref: {
                "type": "image",
                "format": "png",
                "data_base64": base64.b64encode(png.getvalue()).decode("ascii"),
            }
        },
        "questions": {"is_ui_element": {"type": "noul", "instructions": instructions}},
    }


def https_url(endpoint: str):
    url = urlsplit(endpoint)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("endpoint must be an HTTPS URL without embedded credentials")
    return url


def parse_response(status: int, body: bytes) -> dict:
    try:
        result = json.loads(body)
    except ValueError:
        result = None
    if status != 200:
        detail = result.get("detail") if isinstance(result, dict) else None
        code = detail.get("error_type") if isinstance(detail, dict) else None
        if not code and isinstance(result, dict):
            code = result.get("code")
        suffix = f" ({code})" if isinstance(code, str) and code.replace("_", "").isalnum() else ""
        raise RuntimeError(f"Jev HTTP {status}{suffix}")
    if not isinstance(result, dict):
        raise ValueError("Jev returned an invalid response")
    return result


def classify(endpoint: str, key: str, payload: dict) -> dict:
    url = https_url(endpoint)
    connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=45)
    try:
        connection.request(
            "POST", url.path or "/", json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "TypeSafe-Danger-Zone-Images": "true",
            },
        )
        response = connection.getresponse()
        return parse_response(response.status, response.read())
    finally:
        connection.close()


def classify_http3(endpoint: str, key: str, payload: dict, curl: str) -> dict:
    https_url(endpoint)
    with tempfile.NamedTemporaryFile() as body_file:
        body_file.write(json.dumps(payload).encode("utf-8"))
        body_file.flush()
        result = subprocess.run(
            [curl, "-q", "--http3-only", "--proto", "=https", "--silent", "--show-error",
             "--max-time", "45", "--request", "POST", "--header", "Content-Type: application/json",
             "--header", "TypeSafe-Danger-Zone-Images: true", "--header", "@-",
             "--data-binary", f"@{body_file.name}", "--write-out", "\n%{http_code}", endpoint],
            input=f"Authorization: Bearer {key}\n".encode("utf-8"), capture_output=True, check=False,
        )
    if result.returncode:
        raise RuntimeError(f"curl HTTP/3 request failed (exit {result.returncode})")
    body, _, status = result.stdout.rpartition(b"\n")
    return parse_response(int(status), body)


def load_langfuse_env() -> None:
    apply_env(LANGFUSE_KEYS)


def langfuse_client():
    load_langfuse_env()
    missing = [name for name in LANGFUSE_KEYS if not os.environ.get(name)]
    if missing:
        raise RuntimeError("set " + ", ".join(missing) + " in the environment or the repo's .env")
    from langfuse import get_client
    return get_client()


def fetch_prompt(client, label: str):
    prompt = client.get_prompt(PROMPT_NAME, label=label)
    text = prompt.prompt
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError(f"{PROMPT_NAME}@{label} is empty")
    return prompt


def read_labels(path: Path, source: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        header = [name.strip() for name in (reader.fieldnames or [])]
        if header[:3] != ["number", "file", "label"]:
            raise ValueError("labels.tsv must start with number, file, label")
        rows = []
        for raw in reader:
            filename = (raw.get("file") or "").strip()
            label = (raw.get("label") or "").strip()
            if label not in KNOWN_LABELS:
                raise ValueError(f"unknown label for {filename or '(blank)'}")
            if not filename:
                raise ValueError("labels.tsv has a row without a file")
            if label == "不确定":
                label = "不是"
            if label in DECIDED_LABELS:
                if not (source / filename).is_file():
                    raise ValueError(f"labeled file is missing: {filename}")
                rows.append({"file": filename, "label": label})
    if not rows:
        raise ValueError("no 前景 or 不是 labels")
    return rows


def accuracy(rows: list[dict]) -> tuple[int, int]:
    decided = []
    for row in rows:
        if "score" not in row:
            continue
        label = "不是" if row.get("label") == "不确定" else row.get("label")
        if label in DECIDED_LABELS:
            decided.append((label, row["score"]))
    correct = sum((score >= KEEP_SCORE) == (label == "前景") for label, score in decided)
    return correct, len(decided)


def publish_accuracy(client, prompt, correct: int, labeled: int, prompt_label: str) -> None:
    value = correct / labeled
    observation = client.start_observation(
        name="jev-ui-foreground-batch",
        as_type="generation",
        model="jev",
        prompt=prompt,
        input={"prompt": PROMPT_NAME, "label": prompt_label, "labeled": labeled},
    )
    trace_id = observation.trace_id
    try:
        observation.update(output={
            "labeled": labeled,
            "correct": correct,
            "accuracy": value,
            "prompt_version": prompt.version,
        })
    finally:
        observation.end()
    client.create_score(
        name="accuracy",
        value=float(value),
        trace_id=trace_id,
        data_type="NUMERIC",
        comment=f"{correct}/{labeled}，prompt {PROMPT_NAME} v{prompt.version}",
    )
    client.flush()


def score_value(result: dict) -> float:
    score = result["answers"]["is_ui_element"]["noul"]
    if type(score) not in (int, float) or not 0 <= score <= 1:
        raise ValueError("Jev returned an invalid probability")
    return float(score)


def run_batch(source: Path, labels_path: Path, output: Path, prompt_label: str) -> dict:
    if not source.is_dir():
        raise ValueError(f"source directory does not exist: {source}")
    if output.exists():
        raise ValueError("output must be a new directory")
    client = langfuse_client()
    prompt = fetch_prompt(client, prompt_label)
    rows = read_labels(labels_path, source)
    settings = jev_settings()
    key = settings.get("OPENROUTER_API_KEY")
    if not key:
        raise ValueError("set OPENROUTER_API_KEY in the environment or the repo's .env")
    endpoint = DEFAULT_ENDPOINT
    model = settings.get("JEV_MODEL", DEFAULT_MODEL)
    output.mkdir(parents=True)
    kept = output / "png"
    kept.mkdir()
    written = []
    for index, row in enumerate(rows, start=1):
        path = source / row["file"]
        payload = request_payload(path, model, prompt.prompt)
        last = None
        for attempt in range(3):
            try:
                row["score"] = score_value(classify(endpoint, key, payload))
                row["correct"] = (row["score"] >= KEEP_SCORE) == (row["label"] == "前景")
                last = None
                break
            except (OSError, http.client.HTTPException, RuntimeError, ValueError, KeyError, TypeError) as error:
                last = error
                time.sleep(1 + attempt)
        if last is not None:
            row["error"] = str(last)
        elif row["score"] >= KEEP_SCORE:
            shutil.copy2(path, kept / row["file"])
        written.append({name: row[name] for name in ("file", "label", "score", "correct", "error") if name in row})
        if index % 25 == 0:
            print(f"{index}/{len(rows)}", file=sys.stderr, flush=True)
    with (output / "scores.jsonl").open("w", encoding="utf-8") as stream:
        for row in written:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    correct, labeled = accuracy(written)
    if labeled == 0:
        raise RuntimeError("no labeled image was scored")
    try:
        publish_accuracy(client, prompt, correct, labeled, prompt_label)
    except Exception as error:
        raise RuntimeError(
            f"accuracy {correct}/{labeled} was computed but not sent to Langfuse: {error}"
        ) from error
    summary = {
        "prompt": PROMPT_NAME,
        "prompt_version": prompt.version,
        "prompt_label": prompt_label,
        "correct": correct,
        "labeled": labeled,
        "accuracy": correct / labeled,
        "output": str(output),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask Jev one binary question about one local UI asset.")
    parser.add_argument("image", nargs="?", type=Path)
    parser.add_argument("--batch", type=Path, help="score every decided row in --labels")
    parser.add_argument("--labels", type=Path, help="TSV with number, file, label")
    parser.add_argument("--prompt-label", default="production")
    parser.add_argument("--output", type=Path, help="new directory for scores.jsonl and kept images")
    parser.add_argument("--http3", metavar="CURL", help="use an HTTP/3-capable curl for the one request")
    args = parser.parse_args()
    if args.batch:
        if args.image is not None or args.http3:
            parser.error("--batch scores labeled files and does not take an image")
        if args.labels is None or args.output is None:
            parser.error("--batch needs --labels and --output")
        try:
            run_batch(args.batch, args.labels, args.output, args.prompt_label)
        except Exception as error:
            print(f"Jev probe failed: {error}", file=sys.stderr)
            return 1
        return 0
    if args.image is None:
        parser.error("pass an image, or --batch with --labels and --output")
    try:
        settings = jev_settings()
        key = settings.get("OPENROUTER_API_KEY")
        if not key:
            parser.error("set OPENROUTER_API_KEY in the environment or the repo's .env")
        if "\n" in key or "\r" in key:
            raise ValueError("OPENROUTER_API_KEY must be a single line")
        prompt = fetch_prompt(langfuse_client(), args.prompt_label)
        payload = request_payload(
            args.image, settings.get("JEV_MODEL", DEFAULT_MODEL), prompt.prompt,
        )
        endpoint = DEFAULT_ENDPOINT
        start = time.perf_counter()
        result = classify_http3(endpoint, key, payload, args.http3) if args.http3 else classify(endpoint, key, payload)
        elapsed_ms = round((time.perf_counter() - start) * 1000)
        score = result["answers"]["is_ui_element"]["noul"]
        if type(score) not in (int, float) or not 0 <= score <= 1:
            raise ValueError("Jev returned an invalid probability")
        print(json.dumps({
            "filename": args.image.name,
            "model": result.get("model"),
            "is_ui_element": score >= KEEP_SCORE,
            "score": score,
            "usage": result.get("usage"),
            "elapsed_ms": elapsed_ms,
        }, ensure_ascii=False, indent=2))
    except Exception as error:
        print(f"Jev probe failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

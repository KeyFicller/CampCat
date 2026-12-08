#!/usr/bin/env python3
"""Optional YOLO / PyTorch HTTP vision worker for CampCat's real-time pipeline.

Accepts raw JPEG bytes on POST /detect and returns structured UI/object boxes:
    {
      "elements": [
        {"id": 1, "label": "button", "confidence": 0.92, "bbox": [x, y, w, h], "source": "yolo"}
      ]
    }

Usage:
    python3 misc/realtime/yolo_vision_server.py --model yolov8n.pt --port 8090
"""

from __future__ import annotations

import argparse
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image


def load_detector(model_path: str, conf: float):
    try:
        from ultralytics import YOLO  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "ultralytics is not installed. Run: pip install ultralytics torch"
        ) from exc
    model = YOLO(model_path)

    def detect(img: Image.Image) -> list[dict]:
        results = model.predict(img, conf=conf, verbose=False)
        elements: list[dict] = []
        if not results:
            return elements
        r0 = results[0]
        names = r0.names or {}
        next_id = 1
        for box in r0.boxes:
            x1, y1, x2, y2 = [int(round(v)) for v in box.xyxy[0].tolist()]
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            elements.append(
                {
                    "id": next_id,
                    "label": str(names.get(cls_id, cls_id)),
                    "confidence": round(score, 4),
                    "bbox": [x1, y1, max(1, x2 - x1), max(1, y2 - y1)],
                    "source": "yolo",
                }
            )
            next_id += 1
        return elements

    return detect


def main() -> None:
    parser = argparse.ArgumentParser(description="CampCat YOLO/PyTorch vision worker")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--model", default="yolov8n.pt")
    parser.add_argument("--conf", type=float, default=0.35)
    args = parser.parse_args()

    detect_fn = load_detector(args.model, args.conf)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/detect":
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                elements = detect_fn(img)
                body = json.dumps({"elements": elements}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                err = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)

        def log_message(self, fmt: str, *msg_args) -> None:
            return

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"YOLO vision worker listening on http://{args.host}:{args.port}/detect (model={args.model})")
    server.serve_forever()


if __name__ == "__main__":
    main()

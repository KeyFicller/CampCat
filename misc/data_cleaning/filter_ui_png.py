#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow==12.3.0"]
# ///
"""Triage a flat STZB PNG directory for standalone match templates.

uv run filter_ui_png.py /path/to/ui-png-clean /path/to/new-output
Candidates are copied into png/. Each original has a reason in decisions.tsv.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import shutil
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from PIL import Image, ImageOps


@dataclass
class Decision:
    filename: str
    width: int
    height: int
    bytes: int
    decision: str = "keep"
    reason: str = "candidate"
    duplicate_of: str = ""


def has_many_sprites(alpha: Image.Image) -> bool:
    """Detect many separate solid patches spread across a large image."""
    mask = alpha.point(lambda value: 1 if value >= 96 else 0)
    work = bytearray(ImageOps.expand(mask, border=1).tobytes())
    stride = mask.width + 2
    count = 0
    quadrants = set()
    for start, value in enumerate(work):
        if not value:
            continue
        work[start] = 0
        queue = [start]
        area = sum_x = sum_y = 0
        while queue:
            here = queue.pop()
            y, x = divmod(here, stride)
            sum_x += x
            sum_y += y
            area += 1
            for other in (here - 1, here + 1, here - stride, here + stride):
                if work[other]:
                    work[other] = 0
                    queue.append(other)
        if area >= 8:
            count += 1
            quadrants.add((sum_x / area > mask.width / 2, sum_y / area > mask.height / 2))
            if count >= 16 and len(quadrants) >= 3:
                return True
    return False


def inspect(path: Path) -> Decision:
    with Image.open(path) as image:
        width, height = image.size
        row = Decision(path.name, width, height, path.stat().st_size)
        if getattr(image, "is_animated", False):
            return row
        if max(width, height) <= 12 or min(width, height) <= 3:
            row.decision, row.reason = "set_aside", "tiny_or_thin"
            return row

        large_backdrop = width >= 640 and height >= 400
        large_sheet = min(width, height) >= 520 and max(width, height) >= 880
        if not (large_backdrop or large_sheet):
            return row
        if "A" in image.getbands():
            alpha = image.getchannel("A")
        elif "transparency" in image.info:
            alpha = image.convert("RGBA").getchannel("A")
        else:
            if large_backdrop:
                row.decision, row.reason = "set_aside", "large_nearly_opaque"
            return row
        alpha.thumbnail((192, 192), Image.Resampling.LANCZOS)
        opaque = sum(alpha.histogram()[224:]) / (alpha.width * alpha.height)
        if large_backdrop and opaque >= 0.98:
            row.decision, row.reason = "set_aside", "large_nearly_opaque"
        elif large_sheet and has_many_sprites(alpha):
            row.decision, row.reason = "set_aside", "multi_sprite_sheet"
        return row


def mark_duplicates(rows: list[Decision], source: Path) -> None:
    sizes = Counter(row.bytes for row in rows if row.decision == "keep")
    seen = {}
    for row in rows:
        if row.decision != "keep" or sizes[row.bytes] < 2:
            continue
        with (source / row.filename).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").digest()
        if digest in seen:
            row.decision, row.reason = "set_aside", "exact_duplicate"
            row.duplicate_of = seen[digest]
        else:
            seen[digest] = row.filename


def main() -> int:
    parser = argparse.ArgumentParser(description="Screen extracted game assets for standalone UI matching templates.")
    parser.add_argument("source", type=Path, help="flat directory containing PNG files")
    parser.add_argument("output", type=Path, help="new output directory")
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if not source.is_dir():
        parser.error(f"source directory does not exist: {source}")
    if output.exists() or output.is_relative_to(source):
        parser.error("output must be a new path outside the source directory")
    paths = sorted(path for path in source.iterdir() if path.is_file() and path.suffix.lower() == ".png")
    if not paths:
        parser.error("source directory contains no PNG files")

    rows = []
    with ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        for row in pool.map(inspect, paths, chunksize=32):
            rows.append(row)
            if len(rows) % 3000 == 0:
                print(f"Scanned {len(rows):,} / {len(paths):,}", flush=True)
    mark_duplicates(rows, source)
    output.mkdir(parents=True, exist_ok=False)
    images = output / "png"
    images.mkdir()
    for row in rows:
        if row.decision == "keep":
            shutil.copy2(source / row.filename, images / row.filename)

    with (output / "decisions.tsv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(asdict(rows[0])), delimiter="\t")
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)
    for name, count in Counter(row.reason for row in rows).most_common():
        print(name, f"{count:,}")
    print(images)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

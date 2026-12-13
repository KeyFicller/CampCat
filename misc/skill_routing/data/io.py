"""Read routing data and check Android exports against the frozen inputs."""
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "training_data/skill_routing"
DEFAULT_MANIFEST = ROOT / "terminal-frozen.json"
PREFIX = "<|im_start|>assistant\n<think>\n\n</think>\n\n"
END = "<|im_end|>"


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def frozen_prompts(path, manifest_path=DEFAULT_MANIFEST):
    root = manifest_path.parent
    manifest = json.loads(manifest_path.read_text())
    for name, expected in manifest["files"].items():
        if sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Frozen file changed: {name}")
    rendered = manifest.get("rendered_prompts_sha256")
    if rendered and sha256(path.read_bytes()).hexdigest() != rendered:
        raise ValueError("Rendered prompts changed after freezing")
    rows = read_rows(path)
    frozen = read_rows(root / manifest.get("cases_file", "terminal-cases.jsonl"))
    if len(rows) != manifest["cases"]:
        raise ValueError("Export has a different number of cases")
    for row, case in zip(rows, frozen, strict=True):
        if any(row.get(key) != value for key, value in case.items()):
            raise ValueError(f"Export differs from the frozen case: {case['id']}")
    return rows

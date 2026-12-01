"""Centralized prompt loader, template composer, and version fingerprinter.

All system prompts, shared rules, and auxiliary judge instructions live as
Markdown files in this directory. `load(rel_path)` reads a file and recursively
expands `{{include:path/to/file.md}}` and `{{gold.ccat}}` directives.

`fingerprint()` produces a human-readable Scheme-1 identifier
(`<label>-<7char_sha256>`, e.g. `v2-tech-spec-a4f91c2`) for Langfuse tags and
A/B comparison across prompt iterations.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = PROMPTS_DIR.parents[3]

# Default human-readable baseline label for Scheme 1 (`<label>-<hash7>`).
# Override at runtime with `CAMPCAT_PROMPT_LABEL` in `.env` or the shell.
PROMPT_LABEL = "v2-tech-spec"

_INCLUDE_RE = re.compile(r"\{\{include:([a-zA-Z0-9_./-]+)\}\}")

ALL_PROMPTS: tuple[str, ...] = (
    "operator.md",
    "solo.md",
    "scripter.md",
    "shared/region.md",
    "shared/reply.md",
    "aux/region_review.md",
    "aux/template_rules.md",
    "aux/region_pick.md",
    "aux/template_pick.md",
    "aux/diagnoser.md",
    "aux/reflector.md",
    "aux/memorier_operator.md",
    "aux/memorier_scripter.md",
    "aux/consult.md",
)


def read_gold_script() -> str:
    """Read `gold.ccat` from the repository root, or empty string if missing."""
    path = REPO_ROOT / "gold.ccat"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@lru_cache(maxsize=64)
def _raw(rel_path: str) -> str:
    target = (PROMPTS_DIR / rel_path).resolve()
    if not str(target).startswith(str(PROMPTS_DIR)):
        raise ValueError(f"prompt path escapes prompts directory: {rel_path}")
    return target.read_text(encoding="utf-8").strip()


def load(rel_path: str, *, _stack: tuple[str, ...] = ()) -> str:
    """Load a Markdown prompt by relative path and expand `{{include:...}}`."""
    if rel_path in _stack:
        chain = " -> ".join((*_stack, rel_path))
        raise ValueError(f"cyclic prompt include: {chain}")
    text = _raw(rel_path)

    def _replace(match: re.Match[str]) -> str:
        inc = match.group(1)
        return load(inc, _stack=(*_stack, rel_path))

    text = _INCLUDE_RE.sub(_replace, text)
    if "{{gold.ccat}}" in text:
        gold = read_gold_script()
        if gold:
            block = "## 示例\n\n下面这些完整的例子照着它们的写法写：\n\n" + gold
        else:
            block = ""
        text = text.replace("{{gold.ccat}}", block).strip()
    return text


def _normalize(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").splitlines()).strip()


def content_hash(rel_path: str | None = None) -> str:
    """7-char SHA-256 content hash of one expanded prompt or the whole suite."""
    h = hashlib.sha256()
    targets = (rel_path,) if rel_path else ALL_PROMPTS
    for name in targets:
        h.update(name.encode("utf-8"))
        h.update(b"\0")
        h.update(_normalize(load(name)).encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()[:7]


def label() -> str:
    """Human-readable prompt label from `CAMPCAT_PROMPT_LABEL` or `PROMPT_LABEL`."""
    raw = (os.environ.get("CAMPCAT_PROMPT_LABEL") or "").strip()
    return raw or PROMPT_LABEL


def fingerprint(rel_path: str | None = None) -> str:
    """Scheme-1 prompt identifier: `<label>-<7char_sha256>` (e.g. `v2-tech-spec-a4f91c2`)."""
    return f"{label()}-{content_hash(rel_path)}"


def metadata() -> dict[str, object]:
    """Structured prompt metadata attached to Langfuse traces and smoke reports."""
    return {
        "prompt_version": fingerprint(),
        "prompt_label": label(),
        "prompt_hash": content_hash(),
        "operator_hash": content_hash("operator.md"),
        "scripter_hash": content_hash("scripter.md"),
        "region_hash": content_hash("shared/region.md"),
        "operator_chars": len(load("operator.md")),
        "scripter_chars": len(load("scripter.md")),
    }


def clear_cache() -> None:
    """Clear the raw file cache (useful in tests)."""
    _raw.cache_clear()


if __name__ == "__main__":
    # Quick CLI preview: `python -m prompts [rel_path]`
    print(f"Prompt Fingerprint: {fingerprint()} (metadata={metadata()})\n")
    targets = sys.argv[1:] or [
        "operator.md",
        "solo.md",
        "scripter.md",
    ]
    for name in targets:
        rendered = load(name)
        print(f"=== {name} ({len(rendered)} chars, sha={content_hash(name)}) ===")
        print(rendered)
        print()

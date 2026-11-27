"""Centralized prompt loader and template composer.

All system prompts, shared rules, and auxiliary judge instructions live as
Markdown files in this directory. `load(rel_path)` reads a file and recursively
expands `{{include:path/to/file.md}}` and `{{gold.ccat}}` directives.
"""

from __future__ import annotations

import re
import sys
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = PROMPTS_DIR.parents[3]

_INCLUDE_RE = re.compile(r"\{\{include:([a-zA-Z0-9_./-]+)\}\}")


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


def clear_cache() -> None:
    """Clear the raw file cache (useful in tests)."""
    _raw.cache_clear()


if __name__ == "__main__":
    # Quick CLI preview: `python -m prompts [rel_path]`
    targets = sys.argv[1:] or [
        "operator.md",
        "solo.md",
        "scripter.md",
    ]
    for name in targets:
        rendered = load(name)
        print(f"=== {name} ({len(rendered)} chars) ===")
        print(rendered)
        print()

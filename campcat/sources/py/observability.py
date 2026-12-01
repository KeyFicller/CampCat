"""Langfuse assembly. Optional: no credentials, no client, no network.

Langfuse reads its credentials when the client is built, and `main` imports
this module before `load_env_file` runs, so nothing here may touch the client
at import time -- every entry point resolves it lazily.
"""

from __future__ import annotations

import contextlib
import os
import sys
import uuid
from typing import Iterator

import prompts
from pydantic import BaseModel, Field

_client = None       # The langfuse client, resolved once.
_disabled = False    # Credentials missing or the SDK refused: stop retrying.
_session_id = ""
_last_trace_id = ""


def _client_or_none():
    global _client, _disabled
    if _client is not None or _disabled:
        return _client
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY")
            and os.environ.get("LANGFUSE_SECRET_KEY")):
        _disabled = True
        return None
    try:
        from langfuse import get_client
        _client = get_client()
    except Exception as exc:  # noqa: BLE001 - tracing never breaks a turn
        print(f"[sidecar] langfuse disabled: {exc}", file=sys.stderr)
        _disabled = True
    return _client


def start() -> None:
    """Build the client and open the first session. Call after load_env_file."""
    if _client_or_none() is not None and not _session_id:
        new_session()


def new_session() -> str:
    """Start a new conversation id, so its turns group in Langfuse Sessions."""
    global _session_id, _last_trace_id
    _session_id = uuid.uuid4().hex
    _last_trace_id = ""
    return _session_id


def session_id() -> str:
    return _session_id


def prompt_tags(extra: list[str] | None = None) -> list[str]:
    """Tags propagated to every Langfuse trace (`prompt:<label>-<hash7>`)."""
    tags = [f"prompt:{prompts.fingerprint()}"]
    if extra:
        for tag in extra:
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def prompt_metadata(extra: dict | None = None) -> dict[str, str]:
    """String-valued metadata dict for Langfuse `propagate_attributes`."""
    meta = {k: str(v) for k, v in prompts.metadata().items()}
    if extra:
        for k, v in extra.items():
            if v is not None:
                meta[str(k)] = str(v)
    return meta


def score(name: str, value: float | int, *, comment: str = "",
          obs: object | None = None, trace_id: str = "") -> None:
    """Record a numeric score on the given observation, current trace, or session.

    Safe no-op when Langfuse is disabled or if the SDK raises.
    """
    client = _client_or_none()
    if client is None:
        return
    try:
        val = float(value)
        note = comment or None
        if obs is not None and hasattr(obs, "score"):
            obs.score(name=name, value=val, comment=note)
            return
        tid = trace_id or _last_trace_id
        if tid and hasattr(client, "create_score"):
            client.create_score(name=name, value=val, trace_id=tid,
                                comment=note)
            return
        if _session_id and hasattr(client, "create_score"):
            client.create_score(name=name, value=val, session_id=_session_id,
                                comment=note)
    except Exception as exc:  # noqa: BLE001 - scoring never breaks a turn
        print(f"[sidecar] langfuse score({name}) failed: {exc}", file=sys.stderr)


class SmokeReport(BaseModel):
    """Mirrors `campcat::llm_protocol::smoke_report` serialized by C++26 reflection."""
    passed: bool = False
    turns: int = 0
    wall_seconds: float = 0.0
    anchors: int = 0
    edges: int = 0
    actions: int = 0
    verified: int = 0
    required: int = 0
    problems: list[str] = Field(default_factory=list)
    expectations: str = ""


def record_smoke_report(raw: dict) -> dict[str, object]:
    """Attach end-of-run smoke acceptance and graph metrics to Langfuse.

    Consumes the reflected `smoke_report` struct from C++ and creates a
    `smoke-summary` observation under the session so prompt A/B runs can be
    filtered and aggregated directly in the Langfuse Scores dashboard.
    """
    r = SmokeReport.model_validate(raw)
    problems = [p for p in r.problems if p.strip()]
    required = r.required or (r.edges + r.actions)
    ratio = (r.verified / required) if required > 0 else (1.0 if r.passed else 0.0)
    comment = "; ".join(problems[:10]) if problems else "all checks passed"

    summary = {
        **r.model_dump(),
        "prompt_version": prompts.fingerprint(),
        "wall_seconds": round(r.wall_seconds, 2),
        "required": required,
        "verified_ratio": round(ratio, 4),
        "problems_count": len(problems),
        "problems": problems,
    }

    client = _client_or_none()
    if client is None:
        return summary

    try:
        from langfuse import propagate_attributes
        with client.start_as_current_observation(
            as_type="span", name="smoke-summary"
        ) as obs:
            with propagate_attributes(
                session_id=_session_id or None,
                tags=prompt_tags(["mode:smoke"]),
                metadata=prompt_metadata({"mode": "smoke"}),
            ):
                obs.update(input={"expectations": r.expectations},
                           output=summary)
                for name, val, note in (
                    ("smoke_acceptance", 1.0 if r.passed else 0.0, comment),
                    ("smoke_verified_ratio", round(ratio, 4), f"{r.verified}/{required} verified"),
                    ("smoke_problems_count", len(problems), comment),
                    ("smoke_wall_seconds", round(r.wall_seconds, 2), ""),
                    ("smoke_turns", r.turns, ""),
                    ("smoke_anchors", r.anchors, ""),
                    ("smoke_edges", r.edges, ""),
                    ("smoke_actions", r.actions, ""),
                ):
                    score(name, val, comment=note, obs=obs)
    except Exception as exc:  # noqa: BLE001 - never fail smoke on telemetry
        print(f"[sidecar] langfuse smoke_report failed: {exc}", file=sys.stderr)
    return summary


@contextlib.contextmanager
def span(name: str, input_text: str = "") -> Iterator[tuple[list, object]]:
    """A span under the current trace, with a handler bound to it.

    Yields `(callbacks, observation)`. The observation is None when tracing
    is off, and `callbacks` is then empty. The handler is built inside this
    span, so the runs it sees nest here rather than on the surrounding turn.
    """
    client = _client_or_none()
    if client is None:
        yield [], None
        return
    from langfuse import propagate_attributes
    from langfuse.langchain import CallbackHandler
    with client.start_as_current_observation(as_type="span", name=name) as obs:
        if input_text:
            obs.update(input={"instruction": input_text})
        with propagate_attributes(
            session_id=_session_id or None,
            tags=prompt_tags(),
            metadata=prompt_metadata(),
        ):
            yield [CallbackHandler()], obs


@contextlib.contextmanager
def turn(name: str, input_text: str = "") -> Iterator[list]:
    """One named trace, with a handler bound to it. Yields the callbacks.

    The handler must be built inside `propagate_attributes`, or it does not
    inherit this trace and starts a second one.
    """
    global _last_trace_id
    client = _client_or_none()
    if client is None:
        yield []
        return
    from langfuse import propagate_attributes
    from langfuse.langchain import CallbackHandler
    with client.start_as_current_observation(as_type="span", name=name) as obs:
        tid = getattr(obs, "trace_id", "") or ""
        if tid:
            _last_trace_id = str(tid)
        if input_text:
            obs.update(input={"instruction": input_text})
        with propagate_attributes(
            session_id=_session_id or None,
            tags=prompt_tags(),
            metadata=prompt_metadata(),
        ):
            yield [CallbackHandler()]


def flush() -> None:
    """Send what is still buffered. Called once, on the way out."""
    client = _client_or_none()
    if client is None:
        return
    try:
        client.flush()
    except Exception as exc:  # noqa: BLE001 - never block shutdown
        print(f"[sidecar] langfuse flush failed: {exc}", file=sys.stderr)

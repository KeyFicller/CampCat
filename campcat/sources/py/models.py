"""OpenAI-compatible model configuration, `.env` loading, and client construction.

All model configuration lives in `.env` (or real shell environment variables):
  - `OPENAI_API_KEY`: required API key
  - `OPENAI_BASE_URL`: optional OpenAI-compatible base URL (default: OpenAI v1)
  - `OPENAI_MODEL`: optional model identifier (default: `qwen4-max`)
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler
from langchain_openai import ChatOpenAI

import session
import subagent
import transport


DEFAULT_MAX_TOKENS = 8192 * 16
DEFAULT_MEMORY_MAX_TOKENS = 8192 * 16
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "qwen4-max"
# Measured: a 1080x2400 emulator screenshot costs ~985 input tokens. The
# summarization counter never sees the image bytes, so it needs this constant.
TOKENS_PER_IMAGE = 950


def load_env_file(path: Path) -> int:
    """Load `KEY=VALUE` lines into os.environ, without clobbering real env vars.

    The shell wins over the file, so `OPENAI_MODEL=... python3 main.py`
    behaves as expected. Returns the number of variables applied.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0

    applied = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if not key or key in os.environ:
            continue
        os.environ[key] = value
        applied += 1
    return applied


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _setting(name: str, default: str) -> str:
    return _env(name) or default


class _UsageHandler(BaseCallbackHandler):
    """Counts one completion when the model call returns.

    Hung on the model itself. The summarizer calls `with_retry().invoke`,
    which still runs this model's callbacks; a proxy around `invoke` would
    not see that call. This LangChain ends that run with `on_llm_end` and an
    `LLMResult`; it never calls `on_chat_model_end`.
    """

    def __init__(self, *, context: bool) -> None:
        super().__init__()
        self._context = context

    def on_llm_end(self, response, **kwargs) -> None:
        msg = None
        gens = getattr(response, "generations", None) or []
        if gens and gens[0]:
            msg = getattr(gens[0][0], "message", None)
        session.note_llm(msg, context=self._context)


class _ReasoningChatOpenAI(ChatOpenAI):
    """Keeps the provider's reasoning deltas, which `ChatOpenAI` drops.

    `reasoning_content` is not part of the OpenAI schema, so the base class
    strips it on purpose. OpenAI-compatible endpoints (Qwen, DeepSeek, etc.)
    send it, and during a call that thinks for a minute it is the only sign
    of progress.
    """

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class,
                                           base_generation_info):
        out = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        choices = chunk.get("choices") or []
        if out is not None and choices:
            text = (choices[0].get("delta") or {}).get("reasoning_content")
            if text:
                out.message.additional_kwargs["reasoning_content"] = text
        return out


def bind_schema(model, schema):
    """Bind one structured schema via tool calling."""
    bind_tools = getattr(model, "bind_tools", None)
    if bind_tools is None:
        return model
    return bind_tools([schema], tool_choice="any")


def schema_args(reply) -> dict | None:
    """The schema payload: a tool call, or a JSON object in the content."""
    calls = getattr(reply, "tool_calls", None) or []
    if calls:
        args = calls[0].get("args") or {}
        return args if isinstance(args, dict) else None
    raw = session.content_text(getattr(reply, "content", "") or "").strip()
    if not raw.startswith("{"):
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return None
        raw = raw[start:end + 1]
    try:
        got = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return got if isinstance(got, dict) else None


def _strip_prefix(name: str) -> str:
    prefix, sep, bare = name.partition(":")
    if sep and prefix == "openai" and bare:
        return bare
    return name


def _chat_model(name: str, max_tokens: int, *, context: bool = False):
    """Build an OpenAI-compatible chat model."""
    api_key = _env("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set (put it in .env)")
    base_url = _setting("OPENAI_BASE_URL", DEFAULT_BASE_URL)
    model = _ReasoningChatOpenAI(
        model=_strip_prefix(name),
        api_key=api_key,
        base_url=base_url,
        max_tokens=max_tokens,
    )
    if hasattr(model, "callbacks"):
        model.callbacks = [_UsageHandler(context=context)]
    return model


def build_chat_model(*, context: bool = False):
    """Build the OpenAI-compatible chat model configured in `.env`.

    `context` is true only for a conversation request: that response's
    `input_tokens` is the status bar's context length. Other callers leave it
    false so their own prompts do not overwrite it.
    """
    model_name = _env("OPENAI_MODEL") or _env("CAMPCAT_LLM_MODEL") or DEFAULT_MODEL
    return _chat_model(
        model_name,
        int(_env("CAMPCAT_LLM_MAX_TOKENS") or DEFAULT_MAX_TOKENS),
        context=context,
    )


_trace_state = threading.local()


def _trace(is_answer: bool, delta: str) -> None:
    """Echo one streamed delta to stderr when `CAMPCAT_LLM_TRACE` is set.

    Every model call in this process goes through `streamed`, so this is the one
    place a smoke run's reasoning can be read back: timings say a run was slow,
    only its words say where it went in circles. Text only -- a picture is the
    one thing a log cannot carry -- and every line is tagged with who thought it.

    The pending line is per thread: template checks run several model calls at
    once, and one shared buffer would splice their sentences together.
    """
    if not delta or not _env("CAMPCAT_LLM_TRACE"):
        return
    who = subagent.current.get() or "operator"
    head = "[" + ("say" if is_answer else "think") + "][" + who + "] "
    # The stream turns from reasoning to answer without a newline between them,
    # so the line pending under the old tag has to be settled before the new one
    # writes its first word -- otherwise the reasoning is logged as an answer.
    if head != getattr(_trace_state, "head", ""):
        _trace_flush()
        _trace_state.head = head
    lines = (getattr(_trace_state, "partial", "") + delta).split("\n")
    _trace_state.partial = lines.pop()
    for text in lines:
        print(_stamp() + _trace_state.head + text, file=sys.stderr, flush=True)
    # A reasoning paragraph can run on for hundreds of tokens without a newline.
    # Holding all of it until the answer starts is how a run that gets killed
    # loses the very thinking that explains it, so a long pending line is
    # printed early.
    if len(_trace_state.partial) > 400:
        _trace_flush()


def _stamp() -> str:
    """Wall clock on every trace line, so one log reads as a timeline.

    Without it a run's shape has to be guessed from line counts: a round that
    took 90 seconds and one that took two look the same.
    """
    return time.strftime("%H:%M:%S ")


def _trace_flush() -> None:
    """The last line of a call, which no newline ended."""
    if getattr(_trace_state, "partial", ""):
        print(_stamp() + getattr(_trace_state, "head", "") + _trace_state.partial,
              file=sys.stderr, flush=True)
        _trace_state.partial = ""


def _tool_calls(reply):
    """The assembled tool calls, or none if a malformed stream cannot be read.

    Reading them parses the arguments, which a cut-off stream can leave invalid;
    that must not turn into a failed turn just because the trace wanted a log.
    """
    try:
        return reply.tool_calls or []
    except (ValueError, TypeError):
        return []


def _trace_call(call) -> None:
    """Echo one tool call the reply asked for, without the pictures in it."""
    if not _env("CAMPCAT_LLM_TRACE"):
        return
    _trace_flush()
    who = subagent.current.get() or "operator"
    args = {k: v for k, v in (call.get("args") or {}).items() if k != "image"}
    line = json.dumps(args, ensure_ascii=False, default=str)
    print(_stamp() + f"[call][{who}] {call.get('name')} {line}",
          file=sys.stderr, flush=True)


def streamed(model, messages, on_chunk=None):
    """One model call, abandoned as soon as the host stops the turn.

    `invoke` blocks until the provider has finished thinking, and with a
    reasoning model that is tens of seconds during which a stop could only be
    noticed afterwards. Streaming gives the loop a point to look between
    chunks, so a stop costs one chunk instead of one reply.

    `on_chunk(is_answer, delta)` sees every non-empty delta as it arrives: the
    subagent window is built from it. A plain operator call passes none.

    A model that cannot stream still works: LangChain's own `stream` falls back
    to a single `invoke` and yields one chunk, so there is simply nothing to
    stop early in that case.
    """
    if transport.stop_requested():
        raise transport.TurnInterrupted()
    if not hasattr(model, "stream"):
        # Only a stand-in handed in by a test has no `stream` at all; a real
        # LangChain model always has one and falls back to a single `invoke`
        # inside it.
        return model.invoke(messages)
    chunks = []
    for chunk in model.stream(messages):
        if transport.stop_requested():
            raise transport.TurnInterrupted()
        reasoning = session.reasoning_text(chunk)
        if reasoning:
            _trace(False, reasoning)
            if on_chunk is not None:
                on_chunk(False, reasoning)
        else:
            text = session.content_text(getattr(chunk, "content", ""))
            if text:
                _trace(True, text)
                if on_chunk is not None:
                    on_chunk(True, text)
        chunks.append(chunk)
    _trace_flush()
    if not chunks:
        raise RuntimeError("model stream ended without a reply")
    reply = chunks[0]
    for chunk in chunks[1:]:
        reply = reply + chunk
    for call in _tool_calls(reply):
        # The calls, not just the words: a loop is visible as the same call
        # repeated, and the narration alone will not say which one.
        _trace_call(call)
    # Reasoning belongs to this call's display, not to the conversation: some
    # providers reject it on the way back, and the next turn does not need it.
    reply.additional_kwargs.pop("reasoning_content", None)
    return reply


def build_memory_model():
    """Build the model that rewrites the memory notes."""
    default_model = _env("OPENAI_MODEL") or _env("CAMPCAT_LLM_MODEL") or DEFAULT_MODEL
    return _chat_model(
        _setting("CAMPCAT_LLM_MEMORY_MODEL", default_model),
        int(_env("CAMPCAT_LLM_MEMORY_MAX_TOKENS") or DEFAULT_MEMORY_MAX_TOKENS),
    )

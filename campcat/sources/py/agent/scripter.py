"""The scripter: bundle writing, and the handoff subgraph.

Imported by `graph.py`. This module does not import `graph` at load time;
the subgraph nodes do, once `graph` has finished loading.
"""

from __future__ import annotations

import contextvars
import os
import re
import sys
from pathlib import Path
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field, ValidationError

import agent.diagnoser as diagnoser
import agent.memorier as memorier
import agent.reflector as reflector
import observability
import prompts
import session
import runner
import subagent
import tools
import tool_policy
from agent.region_rules import REGION_RULES


# Kept as module names for callers that already use the agent's tool table.
from tool_policy import SCRIPTER_ONLY, SHARED, HIDDEN


class Handoff(BaseModel):
    """这次交接的结果。干完再调用，调用后这一轮就结束。"""

    status: Literal["saved", "updated", "failed"] = Field(
        description=(
            "saved 写好了新的，updated 改好了已有的，failed 没做成。"
            "取值照抄英文。"
        ))
    summary: str = Field(
        default="",
        description="一到三句：做了什么，这次运行最后怎么样。")
    ui_style: str = Field(
        default="",
        description=(
            "供长期记忆使用。根据本次看过的截图，记一两条当前应用可复用的 UI 规律，"
            "如按钮形状、配色、文字底色、导航位置或弹窗布局。写清应用或图名，附观察帧号。"
            "只在一页看到的就注明页面。已有笔记覆盖或证据不足时留空。"))


HANDOFF_TOOL = convert_to_openai_tool(Handoff)


def scripter_tools(host_tools: list) -> list:
    """Host tools the scripter may call, then diagnose_template and Handoff."""
    offered = SCRIPTER_ONLY | SHARED
    return [tool for tool in host_tools if tool_policy.name_of(tool) in offered] + [
        diagnoser.diagnose_template, HANDOFF_TOOL]


# The order the renderer writes a step in; the legend quotes it.
_STEP_FIELDS = ("shot", "screen", "did", "region", "expect", "result")
_STEP_LEGEND = ("steps（每行：帧号 | 界面 | 做了什么 | 最终区域 | 该有什么 | 结果；"
                "`-` 表示没填）:")
_SHOT_NUMBER = re.compile(r"\d+")


def _cell(value: object) -> str:
    """One table cell. Whitespace is collapsed: a newline would break the row."""
    text = " ".join(str(value if value is not None else "").split())
    return text or "-"


def _shot_cell(value: object) -> str:
    """A frame number as `#N`, or `-` when the model wrote nothing readable."""
    if isinstance(value, bool):
        return "-"
    if isinstance(value, int):
        return f"#{value}"
    found = _SHOT_NUMBER.search(str(value if value is not None else ""))
    return f"#{found[0]}" if found else "-"


def _step_lines(steps: object) -> tuple[bool, list[str]]:
    """`(structured, lines)` for the scripter's brief.

    A model that sends free text where rows were asked for is not an error: one
    step written awkwardly is far cheaper than a handoff refused. Its lines go
    through as they are, and the six-column legend is left off with them,
    because quoting a legend over free text would contradict it.
    """
    if isinstance(steps, str):
        return False, [line.strip() for line in steps.splitlines() if line.strip()]
    if not isinstance(steps, list):
        return False, []
    rows, raw = [], []
    for item in steps:
        if isinstance(item, dict):
            if all(_cell(item.get(key)) == "-" for key in _STEP_FIELDS):
                continue                      # an empty object the model padded
            cells = [_shot_cell(item.get("shot"))] + [
                _cell(item.get(key)) for key in _STEP_FIELDS[1:]]
            rows.append(f"{len(rows) + 1}. " + " | ".join(cells))
        elif str(item).strip():
            raw.append(str(item).strip())
    if raw:                                   # a mixed list: rows, then verbatim
        return False, rows + raw
    return bool(rows), rows


def brief_of(args: dict) -> str:
    """The scripter's one user message. Empty optional fields are left out."""
    lines = [f"goal: {args.get('goal', '')}"]
    structured, step_lines = _step_lines(args.get("steps"))
    if step_lines:
        lines.append(_STEP_LEGEND if structured else "steps:")
        lines.extend(step_lines)
    bundle = args.get("bundle") or ""
    if bundle:
        lines.append(f"bundle: {bundle}")
    shots = args.get("shots")
    if isinstance(shots, list) and shots:
        lines.append("shots: " + " ".join(str(shot) for shot in shots))
    if args.get("fix") is True:
        lines.append("fix: true")
    last_error = args.get("last_error") or ""
    if last_error:
        lines.append(f"last_error: {last_error}")
    return "\n".join(lines) + session.ASK_IN_CHINESE


def handoff_may_change(args: dict) -> bool:
    """Whether the handoff requests a repair; its bundle still limits the scope."""
    if str(args.get("last_error") or "").strip():
        return True
    return args.get("fix") is True


def repair_targets(args: dict) -> frozenset[str]:
    """Only the explicit bundle grants repair access, never goal or error prose."""
    bundle = args.get("bundle")
    if handoff_may_change(args) and isinstance(bundle, str) and bundle.strip():
        return frozenset({bundle.strip()})
    return frozenset()


def bundle_names_of(listing: str) -> set[str]:
    """Bundle names from a `list_scripts` reply. `none yet` is an empty set."""
    if listing.strip() == "none yet":
        return set()
    names = set()
    for line in listing.splitlines():
        name = line.split(" -- ", 1)[0].strip()
        if name:
            names.add(name)
    return names


def refuse_existing(tool: str, args: dict, frozen: set[str]) -> str | None:
    """The refusal the model sees, or None when the call may reach the host."""
    for target in tool_policy.write_targets(tool, args):
        if target in frozen:
            return f"error: {target} 已存在；这次交接不能改它。要改它得让交接带上 fix: true，请把这一句写进你的总结。"
    return None


# None means this handoff may change existing bundles. A set is the names
# that existed when it started.
_frozen: contextvars.ContextVar[frozenset[str] | None] = contextvars.ContextVar(
    "scripter_frozen", default=None)

# This handoff's tool calls, for the reflection that runs when it ends. Cleared
# at the start of every run: the note is about one handoff, not the session.
_CALLS: list[dict] = []


def calls() -> list[dict]:
    """What the last handoff called, in the order it called it."""
    return _CALLS


def arm_freeze(names: frozenset[str] | None):
    """Remember `names` until `disarm_freeze`. None leaves existing bundles writable."""
    return _frozen.set(names)


def disarm_freeze(token) -> None:
    _frozen.reset(token)

def scripter_prompt() -> str:
    """Who the scripter is, plus the language reference the operator no longer carries."""
    return prompts.load("scripter.md")


def _no_summary(messages: list) -> str:
    """What the operator hears when the scripter stops without a sentence."""
    last = ""
    for message in messages:
        if isinstance(message, ToolMessage):
            last = session.content_text(message.content)
    if not last:
        return "failed: 写脚本的 agent 没有给出总结"
    return "failed: 写脚本的 agent 没有给出总结\n" + last


# A handoff past this is the loop a repeated failure also stops. The observed
# p90 is 44 rounds; the turn cap is 1000 and starts over on every handoff.
HANDOFF_MAX_ROUNDS = 60


def run_scripter(args: dict, host_tools: list,
                 max_model_rounds: int | None = None) -> runner.ToolResult:
    """Run the scripter to the end and return the text the operator should see.

    A failure here is a tool result, not a failed operator turn.
    """
    goal = str(args.get("goal") or "").strip()
    if not goal:
        return runner.ToolResult("error: goal 为空", error_code="invalid_args")
    _CALLS.clear()
    brief = brief_of(args)
    with observability.span("author-script", brief) as (callbacks, obs):
        def note(text: str, error_code: str = "") -> runner.ToolResult:
            if obs is not None:
                obs.update(output={"reply": text})
                m = reflector.metrics(_CALLS, 0)
                repeats = sum(n - 1 for _, n in m["repeat"])
                ok = 0.0 if (error_code or text.startswith(("error:", "failed"))) else 1.0
                observability.score("handoff_status", ok, comment=error_code or "ok", obs=obs)
                observability.score("handoff_tool_calls", m["calls"], obs=obs)
                observability.score("handoff_failed_calls", m["failed"], obs=obs)
                observability.score("handoff_repeated_calls", repeats, obs=obs)
            return runner.ToolResult(text, error_code=error_code)

        token = None
        scope_token = None
        begun = False
        entered = False
        try:
            import graph
            runner.begin_fail_counts()
            begun = True
            allowed = repair_targets(args)
            scope_token = tools.arm_write_scope(allowed)
            listed = tools.call_cpp("list_scripts", {})
            if not listed.get("ok"):
                return note("error: " + str(listed.get("error", "")),
                            str(listed.get("error_code") or "host_error"))
            token = arm_freeze(frozenset(
                bundle_names_of(str(listed.get("text") or ""))) - allowed)
            if max_model_rounds is None:
                max_model_rounds = graph.MAX_MODEL_ROUNDS
            max_model_rounds = min(max_model_rounds, HANDOFF_MAX_ROUNDS)
            state = {
                "text": brief,
                "tools": scripter_tools(host_tools),
                "tool_rounds": 0,
                "max_model_rounds": max_model_rounds,
            }
            # This span's callbacks, not the parent's whole config: joining the
            # two Pregel runs makes a picture coming back stall the parent's
            # stream.
            entered = True
            out = graph.run_subgraph(
                _scripter_graph(), state, callbacks or None)
        except tools.TurnInterrupted:
            note("interrupted")
            raise
        except Exception as exc:  # noqa: BLE001 - the operator hears it as a tool error
            # Traced as well as returned: the operator's next sentence calls this
            # a "structural error" whoever caused it, and the log otherwise
            # shows only that the handoff came back with nothing.
            if os.environ.get("CAMPCAT_LLM_TRACE"):
                print(f"[handoff] error: {exc}", file=sys.stderr, flush=True)
            return note("error: " + str(exc), "handoff_error")
        finally:
            if token is not None:
                disarm_freeze(token)
            if scope_token is not None:
                tools.disarm_write_scope(scope_token)
            if begun:
                runner.end_fail_counts()
            if entered:
                import agent.region_review as region_review
                region_review.end_handoff()
        if out.get("interrupted"):
            note("interrupted")
            raise tools.TurnInterrupted()
        if out.get("error"):
            # The model raised inside the scripter; the operator only sees the
            # text, and calls it a "400" whoever caused it. The role sequence
            # is what a provider's complaint about `tool` is really about.
            if os.environ.get("CAMPCAT_LLM_TRACE"):
                print(f"[handoff] scripter error: {out['error']}",
                      file=sys.stderr, flush=True)
                print("[handoff] roles: " + _roles(out.get("messages") or []),
                      file=sys.stderr, flush=True)
            return note("error: " + str(out["error"]), "model_error")
        reply = (out.get("reply") or "").strip()
        if not reply:
            own = session.own_since(out.get("messages") or [],
                                    out.get("turn_mark"))
            return note(_no_summary(own), "handoff_failed")
        # Older model histories end with a bare status instead of Handoff.
        legacy_failed = reply.split(None, 1)[0].rstrip(":") == "failed"
        return note(reply, out.get("failure_code") or (
            "handoff_failed" if legacy_failed else ""))


def _roles(messages: list) -> str:
    """One token per message, with the tool ids that make the pairing legal.

    The first `tool` message whose question is not the message just above it is
    marked, because that is the one a provider names in a 400.
    """
    pending: set[str] = set()
    out: list[str] = []
    broken = ""
    for i, m in enumerate(messages):
        calls = getattr(m, "tool_calls", None) or []
        ids = [str(c.get("id")) for c in calls]
        pending = set(ids) if ids else pending
        if ids:
            out.append(f"A{i}({','.join(ids)})")
            continue
        if isinstance(m, ToolMessage):
            out.append(f"T{i}({m.tool_call_id})")
            if str(m.tool_call_id) not in pending:
                if not broken:
                    broken = f"  <-- T{i} follows {out[-2] if len(out) > 1 else 'nothing'}"
            else:
                pending.discard(str(m.tool_call_id))
            continue
        out.append(f"{type(m).__name__}{i}")
    return " ".join(out) + (broken or "")


def _scripter_build(state: dict) -> dict:
    """The scripter's request: its own prompt and history, plus the brief."""
    memorier.compact_scripter()
    messages: list[object] = [SystemMessage(content=(
        scripter_prompt() + memorier.scripter_memory_block(session.scripter_memory())
    ))]
    messages.extend(memorier._paired(session.scripter_history()))
    frame = session.latest_frame()
    if frame is not None:
        messages.append(frame)
    mark = session.new_mark("scripter-turn")
    # Lessons ride on the brief, not the system prefix: a new note would
    # otherwise make every earlier handoff miss the provider's cache.
    messages.append(HumanMessage(
        content=state.get("text", "") + reflector.ledger_block(session.lessons()),
        id=mark))
    return {"messages": messages, "turn_mark": mark}


def _scripter_invoke(state: dict) -> dict:
    """One scripter round. Only this round's text is kept.

    The operator accumulates text because the UI streams every round. The
    handoff result is the last round alone: an announcement before a tool
    call must not prefix `saved`, and must not hide an empty ending.
    """
    fresh = dict(state)
    fresh["reply"] = ""
    return runner.invoke(fresh, state.get("tools") or [], subagent.chunk_sink)


def _apply_scripter_tools(state: dict) -> dict:
    messages = list(state.get("messages") or [])
    calls = getattr(messages[-1], "tool_calls", None) or []

    done: list[runner.ToolResult] = []

    def run_one(call: dict) -> runner.ToolResult:
        name = call.get("name", "")
        args = call.get("args") or {}
        if name == "Handoff":
            # The host has no such tool. A valid call is the handoff's result;
            # a bad one is an error the model can correct on the next round.
            try:
                got = Handoff.model_validate(args)
            except ValidationError:
                return runner.ToolResult(
                    "error: Handoff 的 status 只能是 saved、updated 或 failed",
                    error_code="invalid_handoff")
            text = got.status if not got.summary.strip() else (
                got.status + "\n" + got.summary.strip())
            outcome = runner.ToolResult(
                text, error_code="handoff_failed" if got.status == "failed" else "")
            done.append(outcome)
            return outcome
        if name == diagnoser.DIAGNOSE_TEMPLATE_NAME:
            # The shot this diagnosis takes is the one a re-cut is checked
            # against, so it has to stay in the scripter's messages.
            before = session.latest_shot()
            with subagent.working(
                    "diagnoser",
                    f"{args.get('bundle', '')}/{args.get('template', '')}") as run:
                outcome = diagnoser.run_diagnoser(args)
                run.settle(outcome.content, ok=not outcome.failed)
            pics: list = []
            if session.latest_shot() != before:
                frame = session.latest_frame()
                if frame is not None:
                    pics.append(frame)
            return runner.ToolResult(outcome.content, pics, outcome.error_code)
        frozen = _frozen.get()
        if frozen is not None:
            refusal = refuse_existing(name, args, frozen)
            if refusal:
                return runner.ToolResult(refusal, error_code="write_scope")
        return runner.host_result(name, args)

    def record(call: dict) -> runner.ToolResult:
        """`run_one`, plus a line in the trajectory the reflection reads.

        Recorded after the call so a failure is recorded as one. An interrupt
        raises before reaching this, which is right: the handoff never finished.
        """
        out = run_one(call)
        text = str(out.content)
        _CALLS.append({
            "name": call.get("name", ""),
            "args": call.get("args") or {},
            "failed": out.failed,
            "error": text[:150] if out.failed else "",
            "error_code": out.error_code,
        })
        return out

    results, pictures, interrupted = runner.run_calls(calls, record)
    out = {
        "messages": session.demote_pictures(messages + results + pictures),
        "tool_rounds": state.get("tool_rounds", 0) + 1,
    }
    if done:
        out["reply"] = done[-1].content
        out["failure_code"] = done[-1].error_code
        out["finished"] = True
    if interrupted:
        out["interrupted"] = True
    return out


def _route_after_scripter_tools(state: dict) -> str:
    if state.get("interrupted") or state.get("finished"):
        return "scripter_commit"
    return "scripter_invoke"


def _scripter_commit(state: dict) -> dict:
    """Keep the rounds that finished. A handoff that died before any did not."""
    import graph
    own = session.own_since(state.get("messages") or [], state.get("turn_mark"))
    if state.get("error"):
        kept = memorier._paired(own)
        if kept:
            session.append_scripter_turn(
                state.get("text", ""),
                kept + [AIMessage(content=graph.stopped_note(state["error"]))],
                mark=state.get("turn_mark"))
        return {}
    session.append_scripter_turn(state.get("text", ""), own, mark=state.get("turn_mark"))
    return {}


def build_scripter_graph():
    import graph
    compiled = StateGraph(graph.TurnState)
    compiled.add_node("scripter_build", _scripter_build)
    compiled.add_node("scripter_invoke", _scripter_invoke)
    compiled.add_node("scripter_tools", _apply_scripter_tools)
    compiled.add_node("scripter_commit", _scripter_commit)
    compiled.set_entry_point("scripter_build")
    compiled.add_edge("scripter_build", "scripter_invoke")
    compiled.add_conditional_edges(
        "scripter_invoke",
        graph.route_after_invoke,
        {"run_tools": "scripter_tools", "commit": "scripter_commit"},
    )
    compiled.add_conditional_edges(
        "scripter_tools",
        _route_after_scripter_tools,
        {"scripter_invoke": "scripter_invoke", "scripter_commit": "scripter_commit"},
    )
    compiled.add_edge("scripter_commit", END)
    return compiled.compile()


_SCRIPTER = None


def _scripter_graph():
    global _SCRIPTER
    if _SCRIPTER is None:
        _SCRIPTER = build_scripter_graph()
    return _SCRIPTER

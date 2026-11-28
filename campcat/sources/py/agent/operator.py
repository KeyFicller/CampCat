"""The operator: device actions, and the handoff into the scripter.

The host sends one flat tool list. Filtering happens here, so C++ never learns
that two agents exist.
"""

from __future__ import annotations

from typing import Annotated

from langchain_core.tools import tool
from pydantic import BaseModel, Field

import agent.scripter as scripter
import models
import prompts
import tool_policy
from agent.region_rules import REGION_RULES


# Fields rather than a paragraph: the free-text version carried three region
# spellings in one handoff (`{x,y,w,h}`, `box x,y wxh`, and a bare centre point)
# and put two regions on one line, so the scripter had to guess which one landed.
# No class docstring on purpose -- pydantic copies it into the schema, and it is
# sent to the model on every request.
class HandoffStep(BaseModel):
    shot: Annotated[int, Field(description=(
        "当时停在哪个界面：那一帧的编号。一步只写一帧；看过好几帧就拆成好几步。"))]
    screen: Annotated[str, Field(description=(
        "这个界面的名字：标题文字，或者你给它的叫法。"))]
    did: Annotated[str, Field(default="", description=(
        "你在这个界面上做了什么：点了哪个控件、滑了哪里。只是看了一眼就写「观察」。"))] = ""
    region: Annotated[str, Field(default="", description=(
        "那个控件的最终区域，照工具结果的写法原样抄：`box x,y wxh`、"
        "`circle cx,cy,r` 或 `diamond cx,cy,rx,ry`。没有点击就留空。"
        "工具结果里写着 `已经改用` 时抄那一个，不要抄你提议的。"))] = ""
    expect: Annotated[str, Field(default="", description=(
        "这个区域里应该有什么，一句。"))] = ""
    result: Annotated[str, Field(default="", description=(
        "做完之后看到什么：哪个数字变了、哪个按钮变灰、弹出了什么。"))] = ""


# Not in the C++ registry. `run_tools` intercepts this name and runs the
# scripter; this body is not called. Defaults keep every argument but `goal`
# out of the schema's `required`.
@tool
def author_script(
    goal: Annotated[str, Field(description=(
        "分两段。第一段只说本次交付——一个新锚点、一个动作，或者同图已知 page "
        "之间的 2–3 条简单新边（列明每条起终点），"
        "用祈使句，说清本次界面和移动。第二段以「上下文（不是这次要做的）」开头，"
        "放用户的整体要求和他说的每一条约束：写脚本的 agent 看不到这段对话，"
        "少了它就不知道边界。整张图的目标写进第一段，一次交接就会把整张图做完。"))],
    steps: Annotated[list[HandoffStep], Field(description=(
        "你已经在设备上做过的事，一个控件一项。写脚本的 agent 看不到这段对话。"))] = [],
    bundle: Annotated[str, Field(description=(
        "要新建或修改的 bundle；新建时可留空让写脚本的 agent 自己选，修已有的必须填写。"))] = "",
    shots: Annotated[list[int], Field(description=(
        "能说明涉及到的界面的截图编号。"))] = [],
    last_error: Annotated[str, Field(description=(
        "上一次 run_script 的报错原文，修故障时用。"))] = "",
    fix: Annotated[bool, Field(description=(
        "仅当你确认用户要改的 bundle 已经存在时为 true。新脚本、新界面、"
        "新的边都不要填。"))] = False,
) -> str:
    """把写、修、管理 .ccat bundle 的活交给写脚本的 agent，包括给某个应用的
    状态图添加界面和移动。它能读写 bundle、切模板、跑脚本来验证，然后回报。
    把用户说过的每一条约束原样放进 `goal` 的第二段：写脚本的 agent 看不到这段
    对话的其他内容，第一段只留本次交付。没有 `fix: true`
    也没有 `last_error` 时，它改不动已经存在的 bundle。修已有的 bundle 时必须
    明确填写 `bundle`；修复权限只覆盖这个名字。`steps` 是你自己在设备
    上已经做过的事：一个控件一项——见过的界面、每点过的控件、它的最终区域和
    那里应该出现的东西。少了它，写脚本的 agent 会把每个控件重新找一遍。
    """
    raise RuntimeError("author_script is dispatched by run_tools")


AUTHOR_SCRIPT_NAME = author_script.name

# The operator drives the device and hands bundle work off. It does not see
# `read_script` or the language reference; those belong to the scripter.
def shared_rules() -> str:
    """The shared reply rules appended after either persona."""
    return prompts.load("shared/reply.md")


def _operator_persona() -> str:
    full = prompts.load("operator.md")
    tail = "\n\n" + shared_rules()
    return full[:-len(tail)] if full.endswith(tail) else full


OPERATOR_PERSONA = _operator_persona()


def operator_tools(host_tools: list) -> list:
    """Host tools the operator may call, plus the handoff tool."""
    hidden = scripter.SCRIPTER_ONLY | scripter.HIDDEN
    kept = [tool for tool in host_tools if tool_policy.name_of(tool) not in hidden]
    return kept + [author_script]


def operator_prompt() -> str:
    """Who the operator is. An env override replaces the whole thing, cheatsheet included."""
    override = models._env("CAMPCAT_LLM_SYSTEM_PROMPT")
    if override:
        return override
    return prompts.load("operator.md")

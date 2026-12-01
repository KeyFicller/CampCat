"""The operator while the host records training samples.

One agent, and only the tools a sample may contain: look at the screen, act on
a region, boot a device that is down, get back to a known screen. No handoff
and no saved script, so a second agent never lands in the sample.
"""

from __future__ import annotations

import agent.operator as operator
import models
import prompts
import tool_policy
from agent.region_rules import REGION_RULES


# Named here rather than derived: this list is what a training sample may contain.
SOLO = tool_policy.SOLO


def _solo_persona() -> str:
    full = prompts.load("solo.md")
    tail = "\n\n" + operator.shared_rules()
    return full[:-len(tail)] if full.endswith(tail) else full


SOLO_PERSONA = _solo_persona()


def tools(host_tools: list) -> list:
    """The host tools a sample may call, in the host's order."""
    return [tool for tool in host_tools if tool_policy.name_of(tool) in SOLO]


def prompt() -> str:
    """Who drives a sample. The same env override as the operator replaces it."""
    override = models._env("CAMPCAT_LLM_SYSTEM_PROMPT")
    if override:
        return override
    return prompts.load("solo.md")

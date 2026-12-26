"""The one line that says what a running conversation turn is doing.

The runtime reports a step, never words. The words are fixed here and stored in
the conversation's notice, so every client reads the same sentence and no text
from a model or a tool result can appear in it.
"""

import re
from datetime import UTC, datetime
from typing import Any, Literal

from preloop.models import models

Activity = Literal["connecting", "thinking", "tool", "writing"]

#: Clients recognise a routine working notice by this beginning.
PREFIX = "The agent is working. "
CONNECTING = "Connecting Preloop\u2019s tools"
THINKING = "Thinking"
WRITING = "Writing the answer"
STOPPING = "Stopping"
USING = "Using a tool: "

STARTING = "Starting the workspace"
QUEUED = "Waiting for a free workspace. This account is at its limit of running work"

#: Plain names for the tools of the built-in agent.
TOOL_NAMES = {
    "preloop_find_operations": "find what Preloop can do",
    "preloop_call": "read or change this account",
    "preloop_code_mode": "work through several steps",
    "preloop_lookup": "look up what Preloop does",
    "preloop_assess": "check what is possible here",
    "preloop_guide": "prepare the steps for you",
    "preloop_propose_contribution": "draft a public issue",
}
_TOOL = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")


def tool_name(tool: str | None) -> str | None:
    """Name a tool in plain words, or None for a name nobody should read.

    Args:
        tool: The name the harness reports, with its server as a prefix.

    Returns:
        A fixed phrase for a known tool, else the name with spaces.
    """
    if not tool or not _TOOL.match(tool):
        return None
    for known, words in TOOL_NAMES.items():
        if tool == known or tool.endswith("_" + known):
            return words
    return tool.removeprefix("preloop_").replace("_", " ").strip() or None


def working_notice(activity: Activity | None, tool: str | None = None) -> str:
    """Build the stored notice for the step the runtime reports."""
    if activity == "tool" and (name := tool_name(tool)):
        return f"{PREFIX}{USING}{name}."
    words = {"connecting": CONNECTING, "writing": WRITING}.get(activity or "", THINKING)
    return f"{PREFIX}{words}."


def progress(
    row: models.FlowConversation,
    message: models.FlowConversationMessage | None,
    *,
    queued: bool = False,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Project the open turn's current step for a client.

    Args:
        row: The conversation.
        message: Its latest turn.
        queued: The run waits because the account is at its running limit.
        now: Current time, for tests.

    Returns:
        The phase, its label, whether a workspace start is part of this turn
        and how long the turn has run, or None when no turn is open.
    """
    if (
        message is None
        or message.status not in {"pending", "working", "stopping"}
        or row.state not in {"starting", "working"}
    ):
        return None
    phase, label = "thinking", THINKING
    if row.state == "starting":
        phase, label = ("queued", QUEUED) if queued else ("starting", STARTING)
    elif row.notice.startswith(PREFIX):
        step = row.notice.removeprefix(PREFIX).removesuffix(".")
        if step.startswith(USING):
            phase, label = "tool", step
        elif step in {CONNECTING, WRITING}:
            phase = "connecting" if step == CONNECTING else "writing"
            label = step
    if message.status == "stopping":
        phase, label = "stopping", STOPPING
    now = now or datetime.now(UTC)
    created = message.created_at.replace(tzinfo=UTC) if message.created_at else now
    elapsed = (now - created).total_seconds()
    return {
        "phase": phase,
        "label": label,
        "cold": phase in {"queued", "starting", "connecting"},
        "elapsed_seconds": max(0, int(elapsed)),
    }

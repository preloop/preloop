"""The step a person reads while a turn is open."""

from datetime import UTC, datetime, timedelta

import pytest
from preloop.models import models
from preloop.services.builtin_conversation import TOOLS
from preloop.services.conversation_progress import (
    PREFIX,
    TOOL_NAMES,
    progress,
    tool_name,
    working_notice,
)
from preloop.tools.builtin_defs import COMPANIONS

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def turn(status: str = "working") -> models.FlowConversationMessage:
    """Build an open turn that is 12 seconds old."""
    created = (NOW - timedelta(seconds=12)).replace(tzinfo=None)
    return models.FlowConversationMessage(turn=1, status=status, created_at=created)


def row(state: str, notice: str = "") -> models.FlowConversation:
    """Build a conversation in one state."""
    return models.FlowConversation(state=state, notice=notice, turns=1)


@pytest.mark.parametrize(
    ("activity", "tool", "phase", "label", "cold"),
    [
        ("connecting", None, "connecting", "Connecting Preloop’s tools", True),
        ("thinking", None, "thinking", "Thinking", False),
        ("writing", None, "writing", "Writing the answer", False),
        (None, None, "thinking", "Thinking", False),
        (
            "tool",
            "preloop_preloop_find_operations",
            "tool",
            "Using a tool: find what Preloop can do",
            False,
        ),
        ("tool", "preloop_list_issues", "tool", "Using a tool: list issues", False),
        (
            "tool",
            "preloop_source",
            "tool",
            "Using a tool: read Preloop’s source",
            False,
        ),
        ("tool", "Ignore <b>this</b>", "thinking", "Thinking", False),
    ],
)
def test_stored_step_is_read_back(
    activity: str | None, tool: str | None, phase: str, label: str, cold: bool
) -> None:
    """The runtime's step survives as fixed words in the stored notice."""
    notice = working_notice(activity, tool)  # type: ignore[arg-type]
    assert notice.startswith(PREFIX)
    assert progress(row("working", notice), turn(), now=NOW) == {
        "phase": phase,
        "label": label,
        "cold": cold,
        "elapsed_seconds": 12,
    }


def test_before_the_container_runs() -> None:
    """Starting and waiting for a slot are told apart."""
    starting = progress(row("starting"), turn("pending"), now=NOW)
    queued = progress(row("starting"), turn("pending"), queued=True, now=NOW)
    assert starting and starting["label"] == "Starting the workspace"
    assert queued and queued["phase"] == "queued" and queued["cold"]
    assert "limit" in queued["label"]


@pytest.mark.parametrize(
    ("state", "status"),
    [("waiting", "completed"), ("working", "completed"), ("failed", "pending")],
)
def test_nothing_moves_when_no_turn_is_open(state: str, status: str) -> None:
    """A finished or failed turn shows no step."""
    assert progress(row(state), turn(status), now=NOW) is None
    assert progress(row(state), None, now=NOW) is None


def test_every_tool_of_the_agent_has_plain_words() -> None:
    """No internal name reaches the person, with or without its server."""
    for name in (*TOOLS, *COMPANIONS):
        assert name in TOOL_NAMES
        assert tool_name(f"preloop_{name}") == TOOL_NAMES[name]


def test_a_strange_tool_name_is_not_shown() -> None:
    """Only a plain identifier can reach the person."""
    assert tool_name("bad name; drop") is None
    assert tool_name("x" * 90) is None
    assert tool_name("bash") == "bash"


def test_a_stopped_turn_says_so_until_the_runtime_confirms() -> None:
    """Stopping wins over the last reported step."""
    notice = working_notice("writing")
    step = progress(row("working", notice), turn("stopping"), now=NOW)
    assert step and (step["phase"], step["label"]) == ("stopping", "Stopping")

"""What the agent prepares is what the person asked for, and it says so.

Same rig and conventions as ``test_agent_guiding.py``: the test is the model
and calls the tools a conversation really has.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from preloop.models import models
from preloop.services import agent_answer, agent_openers, capabilities
from preloop.services.console_destinations import registry

from .agent_acting_support import Desk, _flow, desk  # noqa: F401
from .test_agent_exact_choice import _tracker, _values
from .test_agent_guiding import (
    GUIDE,
    _agent,
    _audit,  # noqa: F401 - fixture import
    _finish,
    _guide,
    _open,
    _opening,
    _public,  # noqa: F401 - fixture import
    _reader_must_rest,
    _sent,
    _step,
)

RULE = "draft.rule.create"


def _tool(
    desk: Desk,  # noqa: F811
    name: str = "update_ticket",
    server: str = "tickets",
    **arguments: str,
) -> str:
    """List one tool of a connected server and return its id in the editor."""
    db = desk.rig.db
    row = models.MCPServer(
        account_id=desk.rig.user.account_id,
        name=f"{server}-{uuid4().hex[:6]}",
        url="https://mcp.example.test",
        transport="http-streaming",
        auth_type="none",
        status="active",
    )
    db.add(row)
    db.flush()
    db.add(
        models.MCPTool(
            mcp_server_id=row.id,
            name=name,
            description="Example tool",
            discovered_at="2026-01-01T00:00:00Z",
            input_schema={
                "type": "object",
                "properties": {
                    key: {"type": kind}
                    for key, kind in (
                        arguments or {"state": "string", "priority": "integer"}
                    ).items()
                },
            },
        )
    )
    db.commit()
    return f"{row.id}/{name}"


# -- A rule draft is as narrow as the request --------------------------------


@pytest.mark.asyncio
async def test_a_stated_condition_is_in_the_draft_with_its_tool(
    desk: Desk,  # noqa: F811
) -> None:
    """ "Only when it closes a ticket" reaches the form, not "Every call"."""
    tool = _tool(desk)
    _open(desk, "Ask me before an agent closes a ticket, other updates are fine.")
    result = await desk.tool(
        GUIDE,
        steps=[
            _step(RULE, tool="update_ticket", condition="state == closed"),
        ],
    )
    guide = _guide(desk)
    assert guide is not None
    (step,) = guide["steps"]
    assert step["chosen"] == {"tool": tool}
    values = _values(step)
    assert values["condition"] == "state == closed"
    assert "not_covered" not in values
    assert "Review rule" in str(result) and "Save rule" in str(result)
    read = _finish(desk, "The rule holds a call that closes a ticket. Check it.")
    assert read == "The rule holds a call that closes a ticket. Check it."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "read"),
    [
        (
            "I drafted a rule that asks you first.",
            "I drafted a rule that asks you first.\n\nAs drafted, this rule covers "
            "every call to the tool. Not in the draft: only landline numbers.",
        ),
        (
            "It covers every call to this tool, not only landline numbers.",
            "It covers every call to this tool, not only landline numbers.",
        ),
    ],
)
async def test_what_the_editor_cannot_say_is_on_the_form_and_in_the_answer(
    desk: Desk,  # noqa: F811
    said: str,
    read: str,
) -> None:
    """A wider draft is never silent."""
    _tool(desk)
    _open(desk, "Ask me before an agent calls a landline number.")
    await desk.tool(
        GUIDE,
        steps=[
            _step(RULE, tool="update_ticket", not_covered="only landline numbers"),
        ],
    )
    guide = _guide(desk)
    assert guide is not None
    assert _values(guide["steps"][0])["not_covered"] == "only landline numbers"
    assert _finish(desk, said) == read


@pytest.mark.asyncio
async def test_a_rule_without_a_condition_always_says_so(
    desk: Desk,  # noqa: F811
) -> None:
    """The note is the server's, also when the agent forgets it."""
    _open(desk, "Hold risky calls for me.")
    await desk.tool(GUIDE, steps=[_step(RULE)])
    guide = _guide(desk)
    assert guide is not None
    assert _values(guide["steps"][0])["not_covered"] == "a condition"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"condition": "state == closed"}, "needs the tool"),
        ({"tool": "update_tickets"}, "Close names: .*update_ticket"),
        (
            {"tool": "update_ticket", "condition": "title == Example"},
            "It has: priority, state",
        ),
        (
            {"tool": "update_ticket", "condition": "state > 3"},
            "This argument is a string",
        ),
        (
            {"tool": "update_ticket", "condition": "priority == high"},
            "The value is not",
        ),
    ],
)
async def test_a_condition_the_tool_cannot_have_is_sent_back(
    desk: Desk,  # noqa: F811
    fields: dict[str, str],
    said: str,
) -> None:
    """Nothing is drafted, and the agent learns what would work."""
    _tool(desk)
    _open(desk, "Hold a call that closes a ticket or has a priority over 3.")
    with pytest.raises(ToolError, match=said):
        await desk.tool(GUIDE, steps=[_step(RULE, **fields)])
    assert _guide(desk) is None


@pytest.mark.asyncio
async def test_a_name_two_servers_share_is_not_guessed(
    desk: Desk,  # noqa: F811
) -> None:
    """The person chooses between two tools of one name."""
    _tool(desk)
    _tool(desk, server="other")
    _open(desk, "Ask me before an agent updates a ticket.")
    with pytest.raises(ToolError, match="More than one source"):
        await desk.tool(GUIDE, steps=[_step(RULE, tool="update_ticket")])


@pytest.mark.asyncio
async def test_a_limit_in_a_condition_is_the_persons_own_number(
    desk: Desk,  # noqa: F811
) -> None:
    """A number nobody typed is left for the person, and the draft says so."""
    _tool(desk)
    _open(desk, "Ask me when the priority is over 3.")
    wanted = {"tool": "update_ticket", "condition": "priority > 5"}
    await desk.tool(GUIDE, steps=[_step(RULE, **wanted)])
    guide = _guide(desk)
    assert guide is not None
    values = _values(guide["steps"][0])
    assert "condition" not in values and values["not_covered"] == "a condition"
    await desk.tool(
        GUIDE, steps=[_step(RULE, **{**wanted, "condition": "priority > 3"})]
    )
    guide = _guide(desk)
    assert guide is not None
    assert _values(guide["steps"][-1])["condition"] == "priority > 3"


# -- Buttons are named as the form names them --------------------------------


@pytest.mark.parametrize(
    ("said", "read"),
    [
        ("Check the amounts, then press **Save**.", "press **Review**."),
        ("Nothing is saved until you press Save.", "until you press Edit budget."),
        ('Click the "Review" button.', 'Click the "Review" button.'),
        ("Press Save in Slack.", "Press Save in Slack."),
        ("Press Enter in the amount field.", "Press Enter in the amount field."),
    ],
)
def test_an_answer_names_the_button_the_form_has(said: str, read: str) -> None:
    """Names from the registry replace invented ones."""
    assert agent_answer.named(said, registry()["draft.budget.edit"]).endswith(read)


@pytest.mark.asyncio
async def test_a_stored_answer_names_the_real_button(
    desk: Desk,  # noqa: F811
) -> None:
    """The check runs on the way to the person, with the form just prepared."""
    _open(desk, "Set a budget for the account.")
    await desk.tool(GUIDE, steps=[_step("draft.budget.set")])
    read = _finish(desk, "Type the amounts and press Create budget to finish.")
    assert read == "Type the amounts and press Review to finish."


# -- Ask before narrating ----------------------------------------------------


def test_an_unnamed_pause_is_a_question_whatever_the_model_wrote(
    desk: Desk,  # noqa: F811
) -> None:
    """The choices and their state come from the account, never a log."""
    _flow(desk.rig, "Nightly triage")
    _flow(desk.rig, "Old import", enabled=False)
    _open(desk, "Pause a flow")
    log = "I'll look up your flows. Let me check their state. I'll read the list."
    assert _finish(desk, log, finished=False) == ""
    read = _finish(desk, f"{log} You have some flows.")
    assert read.startswith("Which flow do you want to pause?")
    assert "- Nightly triage" in read and "running" in read
    assert "Old import" not in read and "look up" not in read


@pytest.mark.asyncio
async def test_a_written_out_call_goes_before_buttons_are_named(
    desk: Desk,  # noqa: F811
) -> None:
    """The markup check runs first, and what is left is still checked."""
    call = '<tool_call>\n{"name": "x", "arguments": {}}\n</tool_call>'
    _open(desk, "Set a budget for the account.")
    await desk.tool(GUIDE, steps=[_step("draft.budget.set")])
    read = _finish(desk, f"Type the amounts, then press Save.\n{call}")
    assert read == "Type the amounts, then press Review."
    desk.row = None
    # A question the server answers itself does not depend on the model.
    _flow(desk.rig, "Nightly triage")
    _open(desk, "Pause a flow")
    assert _finish(desk, call).startswith("Which flow do you want to pause?")


@pytest.mark.parametrize(
    ("said", "finished", "read"),
    [
        (
            "I'll look up the flows. Let me check their runs. I'll read the logs.",
            False,
            "I'll read the logs.",
        ),
        (
            "I'll look up the flows. Two flows failed today.",
            True,
            "Two flows failed today.",
        ),
        (
            "I'll check it again once you connect the tracker.",
            True,
            "I'll check it again once you connect the tracker.",
        ),
        (
            "- I'll look at runs.\n- Nightly triage failed twice today.",
            True,
            "- Nightly triage failed twice today.",
        ),
    ],
)
def test_lookup_notes_are_one_line_at_most(
    said: str, finished: bool, read: str
) -> None:
    """While working one note shows. An answer has none."""
    assert agent_answer.unnarrated(said, finished) == read


def test_a_short_answer_stands_without_its_lookup_note(
    desk: Desk,  # noqa: F811
) -> None:
    """Leaving out a note never replaces the answer behind it."""
    _open(desk, "How did my flows do?")
    read = _finish(desk, "I'll look up the flows. Two failed today.")
    assert read == "Two failed today."
    assert "replaced" not in desk.usage()


def test_notes_alone_are_no_answer(desk: Desk) -> None:  # noqa: F811
    """An answer that only says what it looks up is replaced."""
    _open(desk, "How did my flows do?")
    read = _finish(desk, "I'll look up the flows. Let me check their runs.")
    assert read and "look up" not in read and "check their runs" not in read


# -- The same question gets the same answer ----------------------------------


def test_settled_facts_are_in_the_first_message(desk: Desk) -> None:  # noqa: F811
    """What a report can do is told once, before the model answers."""
    _open(desk, "Can you post a weekly report to Microsoft Teams?")
    sent = _sent(desk)
    assert all(line in sent for line in capabilities.settled())
    reports = capabilities.capabilities()["reports"].exactly
    assert reports and "email" in reports.lower() and "Teams" in reports


def test_the_settled_budget_fact_names_every_scope_and_who_only_warns() -> None:
    """A scope the budget editor offers is never denied by the fact."""
    said = capabilities.capabilities()["budgets"].exactly
    assert said
    for scope in ("account", "agent", "API key", "model", "person", "team"):
        assert scope in said
    assert "team only warns" in said


@pytest.mark.parametrize(
    "said",
    [
        "Is anything waiting for me?",
        "What needs my approval?",
        "Is there anything pending",
        "What is waiting for my decision?",
    ],
)
def test_waiting_is_counted_the_way_home_counts(
    desk: Desk,  # noqa: F811
    said: str,
) -> None:
    """An access request counts too, also later in a conversation."""
    db = desk.rig.db
    colleague = models.User(
        id=uuid4(),
        account_id=desk.rig.user.account_id,
        username=f"colleague-{uuid4().hex[:8]}",
        email=f"{uuid4().hex[:8]}@example.com",
        hashed_password="unused",
        is_active=True,
    )
    db.add(colleague)
    db.flush()
    request = models.AccessRequest(
        account_id=desk.rig.user.account_id,
        requester_id=colleague.id,
        case_id=uuid4(),
        tool_name="update_ticket",
        reason="Example reason",
    )
    db.add(request)
    db.flush()
    db.add(
        models.AccessNotice(
            request_id=request.id,
            revision=request.revision,
            state="pending",
            actor_id=colleague.id,
        )
    )
    db.commit()
    _open(desk, said)
    line = "(approvals, questions and access requests): 1."
    sent = _sent(desk)
    assert line in sent and "Example reason" not in sent
    assert agent_openers.asks_what_waits(said)
    assert "1 access request waits for your decision." in sent
    assert "Decide in your Inbox. (page.inbox)" in sent


def test_other_questions_are_not_read_as_what_waits() -> None:
    """A request that names something specific goes to the model alone."""
    for said in ("Is the deploy waiting?", "Approve the waiting request"):
        assert not agent_openers.asks_what_waits(said)


# -- The welcome fits the person ---------------------------------------------


def test_the_first_steps_follow_what_the_person_came_for(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviews chosen at sign-up come before rules nobody set."""
    _reader_must_rest(monkeypatch)
    _agent(desk)
    _tracker(desk, "example-org/web")
    _open(desk, "hi")
    assert _opening(desk)["steps"][0]["id"] == "rules"
    desk.rig.db.add(
        models.ConsoleOutcome(
            account_id=desk.rig.user.account_id,
            choice="review",
            chosen_by_id=desk.rig.user.id,
            chosen_at=datetime.now(UTC),
        )
    )
    desk.rig.db.commit()
    desk.say("What should I do next?")
    steps = desk.events().json()["openings"][-1]["steps"]
    assert steps[0]["id"] == "review"
    assert "This person came to: have pull requests reviewed." in _sent(desk)

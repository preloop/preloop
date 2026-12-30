"""What the agent says about a draft is what the draft holds.

Same rig and conventions as ``test_agent_guiding.py``: the test is the model
and calls the tools a conversation really has.
"""

import pytest
from fastmcp.exceptions import ToolError
from preloop.services import agent_draft, capabilities
from preloop.services.console_destinations import registry

from .agent_acting_support import Desk, desk  # noqa: F401
from .test_agent_exact_choice import _tracker, _values
from .test_agent_guiding import (
    ASSESS,
    GUIDE,
    LOOKUP,
    _audit,  # noqa: F401 - fixture import
    _finish,
    _guide,
    _issues,
    _open,
    _public,  # noqa: F401 - fixture import
    _sent,
    _step,
)

RULE, INVITE = "draft.rule.create", "draft.person.invite"
REVIEW, BUDGET = "draft.review.setup", "draft.budget.set"
CLOSES = "Let my agent read issues but ask me before it closes one."
ASSIGNS = "Ask me before an agent assigns an issue."
SHELL = "My agents keep running shell commands I never approved."


# -- The first rule draft is as narrow as the request ------------------------


@pytest.mark.parametrize(
    ("said", "tool", "argument"),
    [(CLOSES, "update_issue", "status"), (SHELL, "Bash", "command")],
)
def test_the_tools_that_fit_go_with_the_first_message(
    desk: Desk,  # noqa: F811
    said: str,
    tool: str,
    argument: str,
) -> None:
    """The agent does not have to know the account's tools by heart."""
    _open(desk, said)
    sent = _sent(desk)
    assert sent.endswith(said)
    line = next(part for part in sent.split("\n\n") if part.startswith("Tools a rule"))
    assert argument in line.split(f"{tool} (")[1].split(")")[0]


def test_a_message_about_something_else_brings_no_tools(
    desk: Desk,  # noqa: F811
) -> None:
    """Only a request to hold calls reads the tools."""
    _open(desk, "How much did we spend on issues this month?")
    assert "Tools a rule can name" not in _sent(desk)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "fields", "names"),
    [
        (CLOSES, {}, "update_issue .*status"),
        (
            CLOSES,
            {"tool": "update_issue"},
            "condition on status, like status == <value>",
        ),
        (
            ASSIGNS,
            {"tool": "update_issue"},
            "condition on assignee, like assignee == <value>",
        ),
        (SHELL, {}, "Bash .*command"),
    ],
)
async def test_a_draft_wider_than_the_request_is_sent_back_once(
    desk: Desk,  # noqa: F811
    said: str,
    fields: dict[str, str],
    names: str,
) -> None:
    """The agent gets what fits. Its second try stands and says what is missing."""
    _open(desk, said)
    with pytest.raises(ToolError, match=names):
        await desk.tool(GUIDE, steps=[_step(RULE, **fields)])
    assert _guide(desk) is None
    await desk.tool(GUIDE, steps=[_step(RULE, **fields)])
    guide = _guide(desk)
    assert guide is not None
    left = guide["steps"][0]["left"]
    assert left == [*(() if fields else ("the tool",)), "when it applies"] + [
        "the approvers"
    ]


@pytest.mark.asyncio
async def test_a_request_for_every_call_is_not_narrowed(
    desk: Desk,  # noqa: F811
) -> None:
    """A whole tool is what this person asked for."""
    _open(desk, "Ask me before every call that updates or closes an issue.")
    await desk.tool(GUIDE, steps=[_step(RULE, tool="update_issue")])
    assert _guide(desk) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claim",
    [
        "Choose the approvers—the one thing left for you—then press Review rule.",
        "The rule applies to every call to the tool. You still choose the "
        "approvers, then press Review rule.",
        "The only thing left is the approvers.\n\nPress Review rule.",
    ],
)
async def test_an_answer_names_everything_a_rule_still_misses(
    desk: Desk,  # noqa: F811
    claim: str,
) -> None:
    """Nothing is called the last thing while the tool is missing too."""
    _open(desk, "Hold the risky things for me.")
    await desk.tool(GUIDE, steps=[_step(RULE)])
    read = _finish(desk, claim)
    assert "one thing" not in read and "only thing" not in read
    assert "every call" not in read
    assert "Review rule" in read
    assert read.endswith("Left for you: the tool, when it applies and the approvers.")


# -- The draft decides what it covers ----------------------------------------


@pytest.mark.asyncio
async def test_what_the_condition_covers_is_never_called_missing(
    desk: Desk,  # noqa: F811
) -> None:
    """The restriction is in the draft, so neither card nor answer denies it."""
    _open(desk, "Show me the rule for update_issue, only when closing an issue.")
    held = 'Only update_issue calls with status == "closed" are held.'
    other = "Closing an issue through another tool is not covered."
    await desk.tool(
        GUIDE,
        steps=[
            _step(
                RULE,
                tool="update_issue",
                condition="status == closed",
                not_covered=f"{held} {other}",
            )
        ],
    )
    guide = _guide(desk)
    assert guide is not None
    assert _values(guide["steps"][0])["not_covered"] == other
    read = _finish(
        desk,
        "The draft holds update_issue when status is closed. Choose the approvers."
        f"\n\nNot in the draft: {held}",
    )
    assert read == (
        "The draft holds update_issue when status is closed. Choose the approvers."
        f"\n\nNot in the draft: {other}"
    )


@pytest.mark.asyncio
async def test_a_draft_with_a_condition_never_covers_every_call(
    desk: Desk,  # noqa: F811
) -> None:
    """A claim the draft contradicts is left out."""
    _open(desk, CLOSES)
    await desk.tool(
        GUIDE,
        steps=[
            _step(
                RULE,
                tool="update_issue",
                condition="status == closed",
                not_covered="a condition",
            )
        ],
    )
    guide = _guide(desk)
    assert guide is not None
    assert "not_covered" not in _values(guide["steps"][0])
    assert guide["steps"][0]["left"] == ["the approvers"]
    read = _finish(
        desk, "As drafted, this rule covers every call to it. Choose the approvers."
    )
    assert read == "Choose the approvers."


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Limiting it to closed issues.", ""),
        ("Only calls that close an issue.", ""),
        ("Issues closed through a different tool.",) * 2,
        ("Call my landline.",) * 2,
        ("The repository of the issue.",) * 2,
    ],
)
def test_only_a_repeated_condition_is_dropped(text: str, kept: str) -> None:
    """What is really outside the draft stays, word for word."""
    fields = {"tool": "update_issue", "condition": "status == closed"}
    assert agent_draft.uncovered(text, fields) == kept
    assert agent_draft.uncovered(text, {"tool": "update_issue"}) == text


@pytest.mark.parametrize(
    ("said", "stays"),
    [
        ("The draft applies only to the update_issue tool.", True),
        ("The draft applies only to update_issue.", True),
        ("The rule only holds update_issue calls.", True),
        ("The draft applies only to update_issue calls that close an issue.", False),
        ("The rule only covers closing an issue.", False),
    ],
)
def test_a_rule_for_a_whole_tool_may_say_which_tool(said: str, stays: bool) -> None:
    """Only a claim about some of the calls contradicts the draft."""
    from preloop.models import models

    row = models.AgentGuideStep(
        destination=RULE,
        fields={"tool": "update_issue", "not_covered": agent_draft.NO_CONDITION},
        withheld=[],
    )
    read = agent_draft.true_to(said, row)
    assert (said in read) is stays
    assert "covers every call" in read


def test_the_last_thing_is_dropped_only_when_more_is_left() -> None:
    """What is dropped is replaced with everything that is left."""
    from preloop.models import models

    row = models.AgentGuideStep(
        destination=RULE, fields={"tool": "update_issue"}, withheld=[]
    )
    read = agent_draft.true_to("Only the approvers are left.", row)
    assert "Only the approvers" not in read
    assert read.endswith("Left for you: when it applies and the approvers.")
    row.fields = {"tool": "update_issue", "condition": "status == closed"}
    said = "Only the approvers are left."
    assert agent_draft.true_to(said, row) == said


# -- Only a screen the person has, with every empty field --------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("destination", "said", "left"),
    [
        (
            INVITE,
            "Choose the role, then press Continue.",
            "the email address and the role",
        ),
        (
            REVIEW,
            "Pick the model for the reviewer and give your OK, then press Continue.",
            "the repositories, the reviewer’s model and your OK for posting reviews",
        ),
        (
            BUDGET,
            "Choose the period, then press Review.",
            "the limit, the period and the effect",
        ),
    ],
)
async def test_card_and_answer_name_every_empty_field(
    desk: Desk,  # noqa: F811
    destination: str,
    said: str,
    left: str,
) -> None:
    """A required field that is empty is as much left as one it never fills."""
    _open(desk, "Take me through the setup.")
    result = await desk.tool(GUIDE, steps=[_step(destination)])
    assert result["steps"][0]["left_for_the_person"] == left
    guide = _guide(desk)
    assert guide is not None
    assert agent_draft.joined(guide["steps"][0]["left"]) == left
    assert _finish(desk, said) == f"{said}\n\nLeft for you: {left}."


@pytest.mark.asyncio
async def test_a_filled_field_is_not_left(
    desk: Desk,  # noqa: F811
) -> None:
    """With the repository chosen, only the reviewer's parts remain."""
    _tracker(desk, "example/web")
    _open(desk, "Review every pull request in example/web.")
    await desk.tool(GUIDE, steps=[_step(REVIEW, repository="example/web")])
    guide = _guide(desk)
    assert guide is not None
    assert "the repositories" not in guide["steps"][0]["left"]
    said = "Pick the model for the reviewer, then press Continue."
    assert _finish(desk, said) == said


def test_an_address_that_was_left_out_is_named_once() -> None:
    """The empty field and the kind of value it takes are one thing."""
    from preloop.models import models

    row = models.AgentGuideStep(
        destination=INVITE, fields={}, withheld=["an email address"]
    )
    assert agent_draft.left(row) == ["the email address", "the role"]


def test_a_form_without_a_step_is_not_promised(
    desk: Desk,  # noqa: F811
) -> None:
    """Nothing opened, so the answer offers to open it instead."""
    _open(desk, "How much did agents spend? Explain a cap of $50 and a $40 warning.")
    read = _finish(
        desk,
        "This account spent $0.13 this month.\n\nHere is the form for a new budget "
        "with limit $50.00. A warning never stops a call.",
    )
    assert "Here is the form" not in read
    assert "This account spent $0.13 this month." in read
    assert "A warning never stops a call." in read
    assert read.endswith("Say “open the form” and I will.")


def test_an_answer_without_a_promise_is_left_alone(
    desk: Desk,  # noqa: F811
) -> None:
    """Talking about forms in general promises none."""
    _open(desk, "How do budgets work?")
    said = "A budget has a limit and a warning. The budget form asks for both."
    assert _finish(desk, said) == said


# -- What nothing covers is always offered as a proposal ---------------------

LANDLINE = "Ask me before an agent closes an issue and call my landline for it."
OFFER = "Do you want me to draft a public issue that proposes it?"


@pytest.mark.asyncio
async def test_the_part_a_rule_cannot_do_is_offered(
    desk: Desk,  # noqa: F811
) -> None:
    """The agent named the gap and stopped. The server asks the question."""
    _open(desk, LANDLINE)
    await desk.tool(
        GUIDE,
        steps=[
            _step(
                RULE,
                tool="update_issue",
                condition="status == closed",
                not_covered="Call my landline",
            )
        ],
    )
    read = _finish(desk, "Preloop cannot call a landline. Choose the approvers.")
    assert read.endswith(f"Preloop does not cover “Call my landline” yet. {OFFER}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outside", ["Closing an issue in a shell", "only issues with a label"]
)
async def test_what_preloop_can_do_or_nobody_asked_for_is_not_offered(
    desk: Desk,  # noqa: F811
    outside: str,
) -> None:
    """A limit of the draft is no missing feature."""
    _open(desk, LANDLINE)
    await desk.tool(
        GUIDE,
        steps=[
            _step(
                RULE,
                tool="update_issue",
                condition="status == closed",
                not_covered=outside,
            )
        ],
    )
    assert OFFER not in _finish(desk, "Choose the approvers, then press Review rule.")


@pytest.mark.parametrize(
    ("answer", "asks"),
    [
        ("The draft holds update_issue when the issue is closed.", False),
        ("A draft issue is not published.", False),
        ("Preloop cannot open the issue for you.", False),
        ("Should the agent ask before it opens an issue?", False),
        ("Want me to draft a public issue for it?", True),
        ("I can also open a feature request for that.", True),
        ("Nothing public asks for it. Shall I draft one?", True),
        ("Do you want to propose it?", True),
    ],
)
def test_only_an_offer_counts_as_an_offer(answer: str, asks: bool) -> None:
    """The word "issue" in an answer does not replace the question."""
    assert (agent_draft.offering(answer, "Call me") == answer) is asks


async def _partly(desk: Desk) -> dict[str, object]:  # noqa: F811
    """Judge a report to a chat channel, with chat named beside the reports."""
    _issues(desk, "Export the audit log as CSV")
    _open(desk, "Send the weekly report to Microsoft Teams")
    await desk.tool(LOOKUP, query="weekly report")
    await desk.tool(LOOKUP, query="report to a chat channel")
    chosen = ["reports", "chat"]
    found = {key for e in desk.usage()["lookups"] for key in e["answer_for"]}
    return dict(
        await desk.tool(
            ASSESS,
            served="partly",
            scope="in",
            capabilities=chosen,
            missing="to Microsoft Teams",
            documentation=["chat-connections"],
            ruled_out=sorted(found - set(chosen)),
        )
    )


@pytest.mark.asyncio
async def test_a_partly_served_goal_always_ends_in_the_offer(
    desk: Desk,  # noqa: F811
) -> None:
    """With the offer written once, whoever wrote it."""
    result = await _partly(desk)
    assert "ask whether" in str(result["offer"])
    read = _finish(desk, "Weekly reports go out by email, not to Teams.")
    assert read.endswith(f"“to Microsoft Teams” yet. {OFFER}")


@pytest.mark.asyncio
async def test_an_offer_the_agent_made_is_not_repeated(
    desk: Desk,  # noqa: F811
) -> None:
    """Its own words are enough."""
    await _partly(desk)
    said = (
        "Weekly reports go out by email, not to Teams. Would you like me to draft "
        "an issue proposing it?"
    )
    assert _finish(desk, said) == said


@pytest.mark.asyncio
async def test_a_button_that_does_not_serve_the_request_stays_out(
    desk: Desk,  # noqa: F811
) -> None:
    """Connecting chat sends no report there, so the card does not suggest it."""
    result = await _partly(desk)
    assert result["offered"] == ["page.flows"]
    (entry,) = desk.events().json()["verdicts"]
    assert [a["destination"] for a in entry["card"]["actions"]] == ["page.flows"]
    assert capabilities.capabilities()["chat"].title not in str(entry["card"])


def test_every_form_field_the_card_names_is_empty_when_named() -> None:
    """A choice with a default of its own is never listed as missing."""
    for spec in registry().values():
        for field in spec.fields.values():
            assert not (field.left and field.required)

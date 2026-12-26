"""A tool call the model wrote as text is no answer; markup asked for is one."""

import pytest
from preloop.api.endpoints import flow_conversations as conversations
from preloop.models.crud import flow_conversation as threads
from preloop.schemas.flow_conversation import RuntimeTurnUpdate
from preloop.services.agent_tool_text import usable, without_calls

from tests.services.test_agent_injection import (  # noqa: F401 - fixture import
    Fixture,
    rig,
)
from tests.services.test_agent_workspace import (  # noqa: F401 - fixture import
    START,
    open_turn,
    ready,
)

BAR = "\uff5c"
DSML = (
    f"<{BAR}{BAR}DSML{BAR}{BAR} calls>\n"
    f'<{BAR}{BAR}DSML{BAR}{BAR} invoke name="preloop_find_operations">\n'
    f'<{BAR}{BAR}DSML{BAR}{BAR} parameter name="query" string="true">list'
    f"</{BAR}{BAR}DSML{BAR}{BAR} parameter>\n"
    f"</{BAR}{BAR}DSML{BAR}{BAR} invoke>\n"
    f"</{BAR}{BAR}DSML{BAR}{BAR} calls>"
)
QUESTION = "Which agents have no approval rules here?"
CALLS = [
    DSML,
    DSML.replace(BAR, "|"),
    '<tool_call>\n{"name": "x", "arguments": {}}\n</tool_call>',
    '<function_calls>\n<invoke name="x">\n<parameter name="q">a</parameter>\n'
    "</invoke>\n</function_calls>",
    '[TOOL_CALLS][{"name": "x"}]',
    "<|python_tag|>x.call(q=1)",
    f"<{BAR}tool\u2581calls\u2581begin{BAR}>function",
    "<tool_call>\n<function=preloop_lookup>\n<parameter=q>\na",
]


@pytest.mark.parametrize("call", CALLS)
def test_a_written_call_is_no_answer(call: str) -> None:
    """A promise to look is not one either. An answer before the call stays."""
    promise = "Let me look up the rules you have and which agents they cover."
    for before, kept in [
        ("", ""),
        (promise, ""),
        ("Two agents have no rule: Atlas and Birch.",) * 2,
    ]:
        text, called = without_calls(f"{before}\n\n{call}", QUESTION, finished=True)
        assert called
        assert usable(text) == kept


@pytest.mark.parametrize(
    ("before", "kept"),
    [
        ("Yes.", "Yes."),
        ("Done.", "Done."),
        ("3.", "3."),
        ("Deleted 3 flows. Let me check the rest.", "Deleted 3 flows."),
        ("Sure.", ""),
        ("Okay. I'll look at the rules.", ""),
        ("Here are the rules:", ""),
    ],
)
def test_a_short_answer_before_a_call_is_one(before: str, kept: str) -> None:
    """Its length does not matter. A word that only leads on is no answer."""
    text, called = without_calls(f"{before}\n\n{DSML}", QUESTION, finished=True)
    assert called and usable(text) == kept


def test_an_indented_example_is_code_for_who_asked() -> None:
    """Also with one of the agent's own tools. Nobody else gets the markup."""
    call = "\n".join("    " + line for line in DSML.splitlines())
    answer = f"Example:\n\n{call}\n\nThat is the format."
    asked = "Show me a DSML markup example"
    assert without_calls(answer, asked, finished=True) == (answer, False)
    assert without_calls(answer, QUESTION, finished=True) == ("Example:", True)
    # A real call after the example is still found.
    text, called = without_calls(f"{answer}\n\n{DSML}", asked, finished=True)
    assert (text, called) == (answer, True)


@pytest.mark.parametrize(
    ("answer", "typed"),
    [
        (
            'An example:\n<function_calls>\n<invoke name="get">\n</invoke>\n'
            "</function_calls>",
            "What does a tool call look like in XML?",
        ),
        ('```xml\n<tool_call>{"name": "x"}</tool_call>\n```\nThat is all.', QUESTION),
        (f"DeepSeek writes `<{BAR}{BAR}DSML{BAR}{BAR} calls>` as text.", QUESTION),
        ("It starts with <|python_tag|> and then the call.", "Which markup is it?"),
        ("Preloop checks every tool call. a < b | c", QUESTION),
        ("<note>\n  <to>Ann</to>\n</note>", "Write me a short XML note"),
    ],
)
def test_markup_somebody_asked_about_is_an_answer(answer: str, typed: str) -> None:
    """Examples and code reach the person unchanged."""
    assert without_calls(answer, typed, finished=True) == (answer, False)


def report(
    fx: Fixture, row: threads.models.FlowConversation, text: str, done: bool
) -> threads.models.FlowConversationMessage:
    """Send an answer snapshot through the runtime's own route."""
    conversations.runtime_update(
        RuntimeTurnUpdate(turn=row.turns, answer=text, finished=done, error=False),
        row=row,
        db=fx.db,
    )
    return threads.messages(fx.db, row.id)[-1]


def test_a_turn_with_only_a_call_fails_and_can_be_asked_again(
    ready: Fixture,  # noqa: F811
) -> None:
    """The person never sees the markup, not even while it streams."""
    row = open_turn(ready)
    for end in range(0, len(DSML), 7):
        assert (
            "<" not in report(ready, row, "I'll look.\n\n" + DSML[:end], False).answer
        )
    message = report(ready, row, "I'll look.\n\n" + DSML, True)
    assert (message.status, message.answer) == ("failed", "")
    assert (row.state, row.stop_reason) == ("waiting", "no_answer")
    assert row.notice == "The agent stopped before it had an answer. Ask again."
    again = ready.client.post(
        f"{START}/{row.id}/messages",
        json={
            "model_id": str(ready.model.id),
            "request_id": "6f1f7a52-6f55-4c63-b4d4-7a1d3d3b0b11",
            "message": QUESTION,
        },
    )
    assert again.status_code == 200, again.text


def test_an_answer_before_the_call_is_kept(ready: Fixture) -> None:  # noqa: F811
    """What was said stands, and the turn completed."""
    row = open_turn(ready)
    said = "Two agents have no rule: Atlas and Birch."
    message = report(ready, row, f"{said}\n\n{DSML}", True)
    assert (message.status, message.answer) == ("completed", said)


def test_a_card_beside_the_call_is_pointed_to(ready: Fixture) -> None:  # noqa: F811
    """The work is there, so the turn did not fail."""
    row = open_turn(ready)
    message = threads.messages(ready.db, row.id)[-1]
    message.agent_usage = {**(message.agent_usage or {}), "cards": 1}
    ready.db.flush()
    message = report(ready, row, DSML, True)
    assert message.status == "completed"
    assert message.answer.startswith("Here is what I have for you.")

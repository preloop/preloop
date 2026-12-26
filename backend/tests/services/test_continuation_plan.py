"""The continuation plan: which action applies, in which order, with fallbacks.

These tests are pure. They cover every action, every fallback and the rules
for wording; the database-backed rules (consent, host match, grants and
exactly-once) are in ``test_continuation_rules.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from preloop.services import continuation as c


def target(**values: object) -> c.Target:
    """A session of an agent on a known machine."""
    fields: dict[str, object] = {
        "session_id": uuid4(),
        "name": "docs",
        "host": "example-host",
        "agent_id": uuid4(),
        "agent_name": "Example agent",
        "directory": "/work/example",
        **values,
    }
    return c.Target(**fields)  # type: ignore[arg-type]


def running(**values: object) -> c.Target:
    """An open session that a prompt or a note reaches."""
    return target(
        **{
            "reachable": True,
            "resume_blocked": "The session has not ended.",
            "start_blocked": "The session has not ended.",
            **values,
        }
    )


def ended(**values: object) -> c.Target:
    """An ended session that can be resumed and restarted."""
    return target(ended=True, **values)


def actions(plan: c.Plan) -> list[str]:
    """The default and the alternatives, in order."""
    return [plan.default.action, *(step.action for step in plan.alternatives)]


def test_a_waiting_asker_gets_the_reply_and_nothing_else_is_offered() -> None:
    """Rule 1: the asker is waiting, so the decision reaches it by itself."""
    plan = c.decide(c.Facts("approval", waiting=True, asker=ended()))
    assert actions(plan) == ["reply", "hold"]
    assert plan.default.reason == "The agent is waiting for this."


def test_a_running_asker_reads_the_decision_itself() -> None:
    """Rule 1: running counts as well, when something reaches the session."""
    asker = running()
    plan = c.decide(c.Facts("question", asker=asker))
    assert actions(plan) == ["reply", "hold"]
    assert plan.default.session_id == asker.session_id


def test_a_parent_that_takes_a_prompt_comes_before_resuming_the_worker() -> None:
    """Rule 2 before rules 3 and 4, which stay available as alternatives."""
    parent = running(name="conductor", prompts_now=True)
    plan = c.decide(c.Facts("worker", asker=ended(), parent=parent))
    assert actions(plan) == ["prompt_parent", "resume", "start", "hold"]
    assert plan.default.session_id == parent.session_id


def test_a_parent_in_a_plain_terminal_is_not_prompted() -> None:
    """Somebody would have to type there, so the worker is resumed instead."""
    parent = running(prompts_now=False)
    plan = c.decide(c.Facts("worker", asker=ended(), parent=parent))
    assert actions(plan) == ["resume", "start", "hold"]


def test_only_a_worker_question_prompts_a_parent() -> None:
    """An approval of a worker's call is for the worker, not for its parent."""
    parent = running(prompts_now=True)
    plan = c.decide(c.Facts("approval", asker=ended(), parent=parent))
    assert "prompt_parent" not in actions(plan)


def test_an_ended_session_is_resumed_with_start_as_the_alternative() -> None:
    """Rule 3, naming the session and its machine."""
    asker = ended()
    plan = c.decide(c.Facts("approval", asker=asker))
    assert actions(plan) == ["resume", "start", "hold"]
    assert plan.to_dict() == {
        "action": "resume",
        "session_id": str(asker.session_id),
        "name": "docs",
        "host": "example-host",
        "reason": "The session that asked has ended and is resumed.",
        "until": None,
        "alternatives": [
            {"action": "start", "session_id": None, "name": "Example agent"},
            {"action": "hold", "session_id": None, "name": "Record only"},
        ],
    }


def test_a_session_that_cannot_be_resumed_is_started_again() -> None:
    """Rule 4: the same agent, the same directory, a new session."""
    asker = ended(resume_blocked="This harness cannot resume a session by its id.")
    plan = c.decide(c.Facts("question", asker=asker))
    assert actions(plan) == ["start", "hold"]
    assert plan.default.session_id is None
    assert plan.default.directory == "/work/example"
    assert "cannot be resumed" in (plan.default.reason or "")


def test_nothing_can_start_so_the_decision_is_held_and_says_why() -> None:
    """Rule 5, with what the decision waits for and until when."""
    until = datetime(2026, 12, 26, 13, tzinfo=UTC)
    asker = ended(
        resume_blocked="Only the owner of Example agent may start its sessions.",
        start_blocked="Only the owner of Example agent may start its sessions.",
    )
    plan = c.decide(
        c.Facts(
            "approval",
            asker=asker,
            hold_reason="It is allowed once if the session comes back.",
            hold_until=until,
            hold_session=asker,
        )
    )
    assert actions(plan) == ["hold", "hold"]
    described = plan.to_dict()
    assert described["reason"] == (
        "Only the owner of Example agent may start its sessions. "
        "It is allowed once if the session comes back."
    )
    assert described["until"] == until.isoformat()
    assert described["session_id"] == str(asker.session_id)
    assert described["alternatives"] == [
        {"action": "hold", "session_id": None, "name": "Record only"}
    ]


def test_an_open_session_nothing_reaches_is_held() -> None:
    """Running is not enough: the decision must be able to get there."""
    plan = c.decide(c.Facts("question", asker=running(reachable=False)))
    assert actions(plan) == ["hold", "hold"]
    assert "cannot reach it" in (plan.default.reason or "")


def test_a_vanished_session_is_held() -> None:
    """No session row is left to resume or to start beside."""
    plan = c.decide(c.Facts("approval"))
    assert actions(plan) == ["hold", "hold"]
    assert plan.default.reason.startswith("The session that asked is gone.")


def test_the_default_is_used_without_a_choice() -> None:
    """One tap on a notification sends no ``continue_with``."""
    plan = c.decide(c.Facts("approval", asker=ended()))
    assert plan.choose(None) is plan.default
    assert plan.choose({}) is plan.default


def test_a_person_may_choose_an_alternative_and_only_an_offered_one() -> None:
    """``continue_with`` names an action of the plan, optionally its session."""
    asker = ended()
    plan = c.decide(c.Facts("approval", asker=asker))
    assert plan.choose({"action": "start", "session_id": None}).action == "start"
    assert (
        plan.choose({"action": "resume", "session_id": str(asker.session_id)}).action
        == "resume"
    )
    with pytest.raises(c.ChoiceError):
        plan.choose({"action": "prompt_parent", "session_id": None})
    with pytest.raises(c.ChoiceError):
        plan.choose({"action": "resume", "session_id": str(uuid4())})


def test_hold_chosen_by_a_person_records_only() -> None:
    """Also when the default would have kept the decision for a session."""
    asker = ended(resume_blocked="no", start_blocked="no")
    plan = c.decide(c.Facts("approval", asker=asker, hold_session=asker))
    assert plan.default.record_only is False
    chosen = plan.choose({"action": "hold", "session_id": None})
    assert chosen.record_only is True and chosen.name == "Record only"


class Sent:
    """Records what a continuation sent, and fails where it is told to."""

    def __init__(self, *, fail: set[str] | None = None, queued: bool = False) -> None:
        self.fail = fail or set()
        self.queued = queued
        self.calls: list[tuple[str, UUID | None, str]] = []
        self.held: list[c.Step] = []
        self.new_session = uuid4()

    def delivery(self) -> c.Delivery:
        def to_session(session_id: UUID, text: str) -> tuple[str, bool, str | None]:
            self._maybe_fail("session")
            self.calls.append(("session", session_id, text))
            return "cmd-1", self.queued, "Queued" if self.queued else None

        def started(kind: str):  # type: ignore[no-untyped-def]
            def send(
                step: c.Step, text: str
            ) -> tuple[str, bool, str | None, UUID | None]:
                self._maybe_fail(kind)
                self.calls.append((kind, step.session_id, text))
                session = step.session_id if kind == "resume" else None
                return f"cmd-{kind}", self.queued, None, session

            return send

        def hold(step: c.Step) -> tuple[str | None, datetime | None]:
            self._maybe_fail("hold")
            self.held.append(step)
            return "Kept for later.", None

        return c.Delivery(to_session, started("resume"), started("start"), hold)

    def _maybe_fail(self, kind: str) -> None:
        if kind in self.fail:
            raise c.DeliveryError(f"{kind} is not possible")


WORDS = c.Words(
    reply="reply text", resume="resume text", start="start text", parent="p"
)


def run(plan: c.Plan, sent: Sent, choice: dict | None = None, **kwargs: object):  # type: ignore[no-untyped-def]
    """Carry out the plan's default or a choice."""
    return c.carry_out(plan, plan.choose(choice), WORDS, sent.delivery(), **kwargs)  # type: ignore[arg-type]


def test_a_waiting_asker_is_sent_nothing() -> None:
    """Its own call returns the decision; a second copy would be noise."""
    sent = Sent()
    plan = c.decide(c.Facts("approval", waiting=True, asker=running()))
    receipt = run(plan, sent, waiting=True)
    assert (receipt.action, receipt.state) == ("reply", "sent")
    assert sent.calls == []


def test_a_running_asker_is_sent_the_reply() -> None:
    """Queued when the prompt waits for the running turn."""
    asker = running()
    sent = Sent(queued=True)
    receipt = run(c.decide(c.Facts("question", asker=asker)), sent)
    assert sent.calls == [("session", asker.session_id, "reply text")]
    assert (receipt.action, receipt.state, receipt.reason) == (
        "reply",
        "queued",
        "Queued",
    )


def test_a_resume_reports_the_session_it_started() -> None:
    """The receipt names the session and the machine."""
    asker = ended()
    sent = Sent()
    receipt = run(c.decide(c.Facts("approval", asker=asker)), sent)
    assert sent.calls == [("resume", asker.session_id, "resume text")]
    assert receipt.to_dict() == {
        "action": "resume",
        "session_id": str(asker.session_id),
        "name": "docs",
        "host": "example-host",
        "state": "started",
        "reason": None,
        "fallback_from": [],
        "until": None,
        "command_id": "cmd-resume",
    }


def test_a_failed_resume_falls_back_to_start_once() -> None:
    """The directory is gone or the session is unknown: start a new one."""
    asker = ended()
    sent = Sent(fail={"resume"})
    receipt = run(c.decide(c.Facts("approval", asker=asker)), sent)
    assert [call[0] for call in sent.calls] == ["start"]
    assert (receipt.action, receipt.state) == ("start", "started")
    assert receipt.fallback_from == ["resume"]
    assert receipt.reason == "resume is not possible."


def test_a_failed_resume_and_start_end_in_hold() -> None:
    """Start is tried once, then the decision is kept."""
    asker = ended()
    sent = Sent(fail={"resume", "start"})
    hold = c.Step("hold", session_id=asker.session_id, reason="Kept.")
    receipt = run(c.decide(c.Facts("approval", asker=asker)), sent, hold_step=hold)
    assert sent.calls == [] and sent.held == [hold]
    assert (receipt.action, receipt.state) == ("hold", "queued")
    assert receipt.fallback_from == ["resume", "start"]
    assert receipt.reason == (
        "resume is not possible. start is not possible. Kept for later."
    )


def test_a_failed_start_ends_in_hold_without_a_second_start() -> None:
    """Only a resume falls back to a start."""
    asker = ended()
    sent = Sent(fail={"start"})
    receipt = run(
        c.decide(c.Facts("approval", asker=asker)),
        sent,
        {"action": "start", "session_id": None},
    )
    assert sent.calls == []
    assert (receipt.action, receipt.fallback_from) == ("hold", ["start"])


def test_a_parent_that_refuses_the_prompt_ends_in_hold() -> None:
    """A failed delivery is reported, never hidden as sent."""
    parent = running(prompts_now=True)
    sent = Sent(fail={"session"})
    receipt = run(c.decide(c.Facts("worker", asker=ended(), parent=parent)), sent)
    assert receipt.action == "hold" and receipt.fallback_from == ["prompt_parent"]


def test_nothing_left_to_try_is_a_failure() -> None:
    """When keeping the decision fails as well, the receipt says failed."""
    asker = ended(resume_blocked="no", start_blocked="no")
    sent = Sent(fail={"hold"})
    receipt = run(c.decide(c.Facts("approval", asker=asker)), sent)
    assert (receipt.action, receipt.state) == ("hold", "failed")


def test_record_only_sends_and_keeps_nothing() -> None:
    """Neither a prompt nor a note nor a kept answer."""
    sent = Sent()
    plan = c.decide(c.Facts("approval", asker=ended()))
    receipt = run(plan, sent, {"action": "hold", "session_id": None})
    assert sent.calls == [] and sent.held == []
    assert (receipt.action, receipt.state, receipt.reason) == (
        "hold",
        "queued",
        "Recorded. Nothing was started.",
    )


def request(**values: object) -> SimpleNamespace:
    """An approval request as the words need it."""
    fields: dict[str, object] = {
        "id": UUID("00000000-0000-4000-8000-000000000001"),
        "tool_name": "Bash",
        "tool_args": {
            "command": 'echo "done" && git push',
            "_preloop_session_grant": {"fingerprint": "f"},
            "_preloop_origin": {"session": "s"},
        },
        "item_kind": None,
        "asks_question": False,
        **values,
    }
    return SimpleNamespace(**fields)


JANE = SimpleNamespace(full_name="Jane Doe", username="jane")


@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("comment", [None, "  ", "Only on the release branch"])
def test_the_person_is_never_given_words_they_did_not_write(
    approved: bool, comment: str | None
) -> None:
    """Approve and decline, with and without a comment."""
    words = c.approval_words(
        request(), user=JANE, approved=approved, comment=comment, granted=approved
    )
    for text in (words.reply, words.resume, words.start):
        assert ("Jane Doe approved it." in text) is approved
        assert ("Jane Doe declined it." in text) is not approved
        if comment and comment.strip():
            assert (
                "The person's comment, in their own words: Only on the release branch"
                in text
            )
        else:
            assert "The person left no comment." in text
            assert "in their own words" not in text


def test_agent_text_is_quoted_and_cannot_close_its_quotes() -> None:
    """The call is the agent's text; bookkeeping keys are not shown."""
    words = c.approval_words(
        request(), user=JANE, approved=True, comment=None, granted=True
    )
    assert "not written by the person" in words.resume
    assert "_preloop" not in words.resume
    quote = words.resume.split('with arguments "', 1)[1].split('" (approval', 1)[0]
    assert '"' not in quote and "git push" in quote


def test_a_late_approval_says_exactly_what_is_allowed() -> None:
    """Once, the same call, within the hour; a new session is asked again."""
    words = c.approval_words(
        request(), user=JANE, approved=True, comment=None, granted=True
    )
    assert "You may run exactly that call once within the next hour" in words.resume
    assert "You may run exactly that call once" not in words.start
    assert "Preloop asks again when this session makes the call" in words.start
    declined = c.approval_words(
        request(), user=JANE, approved=False, comment=None, granted=False
    )
    assert "Do not run it." in declined.resume


@pytest.mark.parametrize("approved", [True, False])
def test_a_question_carries_the_answer_or_says_there_was_none(approved: bool) -> None:
    """An answer and a refusal to answer, with and without text."""
    asked = request(
        tool_name="ask_user",
        tool_args={"question": 'Ship "today"?', "is_question": True},
        asks_question=True,
    )
    with_text = c.approval_words(
        asked, user=JANE, approved=approved, comment="After lunch", granted=False
    )
    without = c.approval_words(
        asked, user=JANE, approved=approved, comment=None, granted=False
    )
    assert "\"Ship 'today'?\"" in with_text.resume
    if approved:
        assert "The person's answer, in their own words: After lunch" in with_text.reply
        assert "The person left no answer." in without.reply
    else:
        assert "Jane Doe declined to answer." in with_text.reply
        assert (
            "The person's comment, in their own words: After lunch" in with_text.reply
        )
        assert "The person left no comment." in without.reply


def test_a_worker_reads_its_question_as_its_own_and_how_to_report() -> None:
    """The new invocation is named, so that the worker can report again."""
    spawn = SimpleNamespace(id=uuid4(), alias="docs", task="Refresh the docs")
    outcome = SimpleNamespace(question='Which "branch"?')
    fresh = uuid4()
    words = c.worker_words(spawn, outcome, "Use main", report_as=fresh)
    assert words.reply == "Use main"
    assert "\"Which 'branch'?\"" in words.resume
    assert "not written by the person" in words.resume
    assert "The person's answer, in their own words: Use main" in words.resume
    assert f"preloop sessions complete --session {fresh}" in words.resume
    assert 'quoted from the supervisor\'s record: "Refresh the docs"' in words.start
    assert words.parent.endswith("My answer: Use main")


def test_caller_waits_follows_the_rule_of_the_inbox() -> None:
    """Stopped, handed off and ended callers do not wait; a flow run does."""
    now = datetime(2026, 12, 26, 12)

    def waits(ended: bool = False, **values: object) -> bool:
        row = SimpleNamespace(
            rule_context=values.pop("context", {}),
            execution_id=None,
            runtime_session_id=values.pop("runtime_session_id", "session-1"),
            item_kind=None,
            last_polled_at=None,
            **values,
        )
        return c.caller_waits(row, ended, now)

    assert waits()
    assert not waits(ended=True)
    assert waits(ended=True, runtime_session_id=None), "no session to have ended"
    assert not waits(context={"caller_stopped_at": "2026-12-26T11:00:00+00:00"})
    assert not waits(context={"wait_ended_at": "2026-12-26T11:00:00+00:00"})
    assert not waits(context={"mcp_execution": "poll"})
    parked = SimpleNamespace(rule_context={}, execution_id="run-1")
    assert c.caller_waits(parked, True, now)
    filed = SimpleNamespace(
        rule_context={},
        execution_id=None,
        runtime_session_id=None,
        item_kind="decide",
        last_polled_at=now - timedelta(seconds=30),
    )
    assert c.caller_waits(filed, False, now)
    filed.last_polled_at = now - timedelta(seconds=90)
    assert not c.caller_waits(filed, False, now)

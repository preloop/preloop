"""A run stopped for lack of memory says so wherever its failure is shown."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.agents.runner_launch import validate_runner_completion
from preloop.models import models
from preloop.models.crud import console_inbox
from preloop.models.crud.flow_execution import failure_cause_expression
from preloop.models.schemas.flow_execution import FlowExecutionResponse
from preloop.services.delivery_report_failure import failure_reason
from preloop.services.flow_conversations import _failure_notice, start_failure
from preloop.services.flow_failure_category import derive_failure_category
from preloop.services.flow_failure_messages import (
    PRIVATE_RUNNER_KILLED,
    out_of_memory_message,
)
from preloop.services.run_limits import OUT_OF_MEMORY, cause_key, cause_label
from tests.api.test_console_advisories import fail, flow

KNOWN = out_of_memory_message(limit_bytes=4 * 1024**3, exit_code=137, hosted=True)
#: What runs stopped before this change have stored.
EARLIER = (
    "Agent container was OOMKilled (out of memory; exit code 137). Reduce the "
    "workload's memory use or increase the runner's memory allocation before "
    "retrying."
)
MESSAGES = [KNOWN, PRIVATE_RUNNER_KILLED, EARLIER]


@pytest.mark.parametrize("message", MESSAGES)
def test_lists_inbox_and_api_name_memory_not_a_runner_error(
    db_session: Session, test_user: models.User, message: str
) -> None:
    """Python, SQL, the Inbox and the API agree, also for earlier runs."""
    category = derive_failure_category(status="FAILED", error_message=message)
    assert category == "runner_error"
    assert cause_key(category, message) == OUT_OF_MEMORY
    target = flow(db_session, test_user)
    run = fail(db_session, target, category)
    run.error_message = message
    db_session.flush()
    assert (
        db_session.scalar(
            select(failure_cause_expression()).where(models.FlowExecution.id == run.id)
        )
        == OUT_OF_MEMORY
    )
    rows, _ = console_inbox.read_page(
        db_session,
        test_user,
        console_inbox.InboxAccess(view_flows=True),
        kind="failures",
    )
    assert rows[0]["detail"] == cause_label(OUT_OF_MEMORY) == "Out of memory"
    assert rows[0]["evidence"]["cause"] == OUT_OF_MEMORY
    detail = FlowExecutionResponse.model_validate(run, from_attributes=True)
    assert detail.failure_cause == OUT_OF_MEMORY
    # Not a limit of the flow: nothing on the flow raises it.
    assert detail.stop_limit is None


def test_other_runner_errors_and_quoted_text_stay_as_they_are() -> None:
    quoted = f"Failed to start agent container: {EARLIER}"
    assert cause_key("runner_error", quoted) == "runner_error"
    assert cause_key("runner_error", None) == "runner_error"
    assert cause_key("agent_error", KNOWN) == "agent_error"


def completion(**changes: object) -> tuple[str, str | None, dict | None]:
    """Validate one private Docker runner's completion frame."""
    message = {
        "status": "FAILED",
        "error": "exit status 137",
        "exit_code": 137,
        "completion_protocol": "docker_v1",
        "launch_version": 1,
        **changes,
    }
    return validate_runner_completion(
        message, leased_job={"launch_version": 1, "agent_type": "codex"}
    )


def test_a_hosted_message_does_not_blame_the_work() -> None:
    """The agent program alone can use this much, so neither is accused."""
    assert "did not record which of them used it" in KNOWN
    assert "If this flow runs tests" in KNOWN
    assert "If it runs nothing like that, run it again" in KNOWN


def test_private_runner_kill_is_explained_without_a_false_certainty() -> None:
    status, error, _ = completion()
    assert (status, error) == ("FAILED", PRIVATE_RUNNER_KILLED)
    assert error.splitlines()[0] == (
        "The run was stopped, most likely because it ran out of memory."
    )
    assert "your private runner" in error
    assert "stops the container by hand" in error
    assert "AGENT_MEMORY_LIMIT" not in error


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "STOPPED"},
        {"exit_code": 1, "error": "exit status 1"},
        # The runner already said something more specific.
        {"error": "isolated publication was not confirmed"},
        {"status": "SUCCEEDED", "exit_code": 137, "error": None},
    ],
)
def test_private_runner_keeps_every_other_outcome(changes: dict[str, object]) -> None:
    assert completion(**changes)[1] != PRIVATE_RUNNER_KILLED


@pytest.mark.parametrize("message", MESSAGES)
def test_conversation_says_memory_instead_of_a_limit(message: str) -> None:
    assert _failure_notice(message) == (
        "The agent ran out of memory. Start a new conversation. If it "
        "happens again, ask for less at once."
    )
    assert _failure_notice(message, private=True) == (
        "The agent ran out of memory. Ask again. If it happens again, ask for less "
        "at once."
    )


def test_conversation_that_ran_out_of_memory_at_startup_says_so(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = models.FlowExecution(
        status="FAILED", failure_category="runner_error", error_message=KNOWN
    )
    monkeypatch.setattr(
        "preloop.services.flow_conversations.crud.current_execution",
        lambda db, row: run,
    )
    assert start_failure(db_session, models.FlowConversation()) == (
        "The agent ran out of memory. Ask again. If it happens again, ask for less "
        "at once."
    )


@pytest.mark.parametrize("message", MESSAGES)
def test_scheduled_report_notice_names_memory(message: str) -> None:
    assert failure_reason("runner_error", message) == (
        "This Delivery Report could not finish because the agent ran out of "
        "memory. Open the run to see what to change."
    )
    assert failure_reason("runner_error", "lost") == (
        "This Delivery Report could not finish because the runner could not "
        "complete the run."
    )

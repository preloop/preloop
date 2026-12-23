"""Retries preserve a previous GitHub check only on explicit opt-in."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud import crud_flow_execution
from preloop.models.schemas.flow import ReviewPublication
from preloop.services import flow_orchestrator
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

HEAD = "a" * 40


def event(number: int) -> dict:
    return {
        "source": "github",
        "payload": {
            "pull_request": {
                "html_url": f"https://github.com/org/repo/pull/{number}",
                "head": {"sha": HEAD},
            }
        },
    }


@pytest.fixture
def retry(monkeypatch: pytest.MonkeyPatch) -> FlowExecutionOrchestrator:
    orch = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
    orch.db = Mock()
    orch.flow = SimpleNamespace(
        account_id="account",
        git_clone_config={
            "review_publication": {"required": True, "preserve_success_on_retry": True}
        },
    )
    orch.trigger_event_data = event(2)
    orch.execution_log = SimpleNamespace(
        id="new",
        flow_id="flow",
        retry_of_execution_id="old",
        status="FAILED",
        error_message="review_publication_incomplete: no_receipt",
        result={
            "review_publication": {"status": "not_published", "reason": "no_receipt"}
        },
    )
    original = SimpleNamespace(
        flow_id="flow",
        status="SUCCEEDED",
        trigger_event_details=event(2),
        startup_receipt={
            crud_flow_execution.COMMIT_STATUS_KEY: {
                "pending": {"sha": HEAD, "context": "preloop"},
                "final": {"state": "success", "posted_at": "earlier"},
            }
        },
    )
    monkeypatch.setattr(
        crud_flow_execution, "get_without_workspace", Mock(return_value=original)
    )
    orch._commit_sha = HEAD
    orch._status_context = "preloop"
    orch._is_recovered = False
    orch.flow_id = "flow"
    monkeypatch.setattr(orch, "_recorded_pending_status", lambda: None)
    return orch


@pytest.mark.asyncio
async def test_retry_leaves_github_untouched_but_keeps_failure(
    retry: FlowExecutionOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = AsyncMock()
    monkeypatch.setattr(retry, "_get_tracker_client_for_status", client)
    await retry._update_commit_status("pending")
    await retry._update_commit_status("failure")
    client.assert_not_awaited()
    assert retry.execution_log.status == "FAILED"
    assert retry.execution_log.result["review_publication"]["status"] == "not_published"


def test_default_is_strict(retry: FlowExecutionOrchestrator) -> None:
    retry.flow.git_clone_config["review_publication"] = ReviewPublication(
        required=True
    ).model_dump()
    for state in ("pending", "failure"):
        assert not retry._preserve_review_status(state, "preloop")


def test_retry_database_error_logs_no_payload(
    retry: FlowExecutionOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    warning = Mock()
    monkeypatch.setattr(flow_orchestrator.logger, "warning", warning)
    monkeypatch.setattr(
        crud_flow_execution,
        "get_without_workspace",
        Mock(side_effect=SQLAlchemyError("sensitive database details")),
    )

    assert not retry._preserve_review_status("pending", "preloop")
    retry.db.rollback.assert_called_once_with()
    warning.assert_called_once_with("Cannot verify the original review status")


@pytest.mark.parametrize(
    "case",
    [
        "first",
        "another_head",
        "another_pr",
        "another_flow",
        "other_error",
        "integrity",
        "blocker",
        "findings_count",
        "review_action",
        "review",
        "success",
        "context",
        "unposted",
        "read_only",
    ],
)
def test_other_outcomes_still_update_github(
    retry: FlowExecutionOrchestrator, case: str
) -> None:
    state = "failure"
    if case == "first":
        retry.execution_log.retry_of_execution_id = None
    elif case == "another_head":
        retry._commit_sha = "b" * 40
    elif case == "another_pr":
        retry.trigger_event_data = event(3)
    elif case == "another_flow":
        retry.execution_log.flow_id = "other"
    elif case == "other_error":
        retry.execution_log.error_message = "timeout"
    elif case == "integrity":
        retry.execution_log.result["_review_integrity"] = {}
    elif case in {"blocker", "findings_count", "review_action"}:
        retry.execution_log.result[case] = (
            1 if case == "findings_count" else "request_changes"
        )
    elif case == "review":
        retry.execution_log.result["review"] = {"findings": 2}
    elif case == "success":
        state = "success"
    elif case == "unposted":
        original = crud_flow_execution.get_without_workspace(
            retry.db, id="old", account_id="account"
        )
        original.startup_receipt = {}
    elif case == "read_only":
        retry.flow.git_clone_config["publication_mode"] = "read_only"
    assert not retry._preserve_review_status(
        state, "other" if case == "context" else "preloop"
    )

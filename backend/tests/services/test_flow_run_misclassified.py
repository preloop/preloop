# ruff: noqa: F811 (fixtures imported from the hand-over tests)
"""Successful no-change runs stay successful; refused pushes say why.

Covers three regressions seen on a scheduled CI review flow run by hosted
Codex: a run whose result.json reported success ended FAILED because the
agent's own tool output (failing CI logs it was asked to read) tripped the
log heuristic, and the stored error was that log line; a push refused for a
missing workflow permission surfaced as noise; and the failure-streak alert
counted those runs.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.agents.base import AgentExecutionResult, AgentStatus
from preloop.agents.container import ContainerAgentExecutor, _log_override_analysis
from preloop.agents.failure_analysis import (
    AgentFailureAnalysis,
    analyze_agent_failure,
    runtime_log_text,
)
from preloop.agents.publication_failure import (
    PUBLICATION_FAILED_MARKER,
    PUSH_REASON_APP_WORKFLOWS,
    PUSH_REASON_REJECTED,
    scan_publication_failure,
)
from preloop.models.crud import crud_flow
from preloop.models.models import Account, Flow
from preloop.models.models.user import User
from preloop.models.schemas.flow import FlowCreate
from preloop.services import flow_failure_alerts as alerts
from preloop.services.flow_failure_category import derive_failure_category
from preloop.services.publication_preflight import (
    installation_lacks_workflows_write,
    workflow_restriction_prompt,
)
from tests.services.test_native_result_after_handover import (  # noqa: F401
    _no_tracker,
    account,
    fake_container,
    finish_on_peer,
    start,
    user,
)

SESSION = "agent-session-ref"

# A Codex --json command item whose output is a failing CI job's log: the
# agent's subject matter, not a harness failure. The token is a placeholder.
CI_LOG_ITEM = json.dumps(
    {
        "type": "item.completed",
        "item": {
            "id": "item_7",
            "type": "command_execution",
            "command": (
                "curl -H 'Authorization: Bearer $PRELOOP_GIT_TOKEN_1' "
                "https://api.github.com/repos/example/app/actions/runs"
            ),
            "aggregated_output": (
                "Traceback (most recent call last):\n  File 'x.py'\n"
                "ERROR: test failed\nERROR: lint failed\nERROR: build failed\n"
                "fatal error: job crashed"
            ),
            "exit_code": 0,
            "status": "completed",
        },
    }
)
AGENT_DONE = json.dumps(
    {"type": "item.completed", "item": {"type": "agent_message", "text": "Done."}}
)
CODEX_LOGS = "\n".join(
    [
        ContainerAgentExecutor.AGENT_EXEC_START_MARKER,
        json.dumps({"type": "turn.started"}),
        CI_LOG_ITEM,
        AGENT_DONE,
        json.dumps({"type": "turn.completed", "usage": {}}),
        "Done.",
        "No commits on preloop/ci-review, skipping push",
    ]
)


@pytest.fixture
def executor() -> ContainerAgentExecutor:
    return ContainerAgentExecutor(
        agent_type="codex",
        config={"test": True},
        image="test-image:latest",
        use_kubernetes=False,
    )


# --- 1. a successful no-change run is not failed by its own tool output ---


def test_codex_tool_output_is_not_runtime_log_text() -> None:
    text = runtime_log_text(CODEX_LOGS)
    assert "command_execution" not in text
    assert "Traceback" not in text
    assert "Done." in text


def test_codex_tool_output_does_not_trip_the_log_heuristic(
    executor: ContainerAgentExecutor,
) -> None:
    assert executor._critical_log_reason(CODEX_LOGS) is None
    assert executor._detect_error_in_logs(CODEX_LOGS) is False


def test_codex_error_event_still_trips_the_log_heuristic(
    executor: ContainerAgentExecutor,
) -> None:
    logs = (
        CODEX_LOGS
        + "\n"
        + json.dumps(
            {"type": "error", "message": "Traceback (most recent call last): boom"}
        )
    )
    reason = executor._critical_log_reason(logs)
    assert reason is not None and "traceback" in reason


def test_failure_message_is_never_a_tool_output_line() -> None:
    message = analyze_agent_failure(CODEX_LOGS + "\nexit 1").message
    assert "command_execution" not in message
    assert "PRELOOP_GIT_TOKEN" not in message
    assert "api.github.com" not in message


def test_log_override_names_the_rule_not_a_log_line() -> None:
    picked = AgentFailureAnalysis(message='{"item": "some line"}', fallback=True)
    reason = "The agent exited cleanly, but its own output contained 'x'."
    assert _log_override_analysis(picked, reason).message == reason
    classified = AgentFailureAnalysis(message="Upstream 401", upstream_status=401)
    assert _log_override_analysis(classified, reason) is classified
    assert _log_override_analysis(picked, None) is picked


def _plain_flow(db: Session, owner: Account) -> Flow:
    return crud_flow.create(
        db=db,
        flow_in=FlowCreate(
            name=f"Daily CI review {uuid4().hex[:6]}",
            description="Reviews CI daily",
            trigger_event_source="schedule",
            trigger_event_types=["schedule"],
            prompt_template="Review CI",
            agent_type="codex",
            agent_config={"native_result": False},
            account_id=owner.id,
        ),
        account_id=owner.id,
    )


@pytest.mark.asyncio
async def test_result_json_success_supersedes_the_log_heuristic(
    db_session: Session,
    account: Account,
    user: User,
) -> None:
    flow = _plain_flow(db_session, account)
    execution = start(db_session, flow)
    report = {"status": "success", "change": None, "summary": "CI is green"}
    fake = fake_container(report)
    fake.get_result.return_value = AgentExecutionResult(
        status=AgentStatus.FAILED,
        session_reference=SESSION,
        output_summary="Done.",
        error_message="The agent exited cleanly, but its own output contained x.",
        exit_code=0,
        log_failure_override=True,
        failure_analysis=AgentFailureAnalysis(message="x", fallback=True),
    )

    stored = await finish_on_peer(db_session, flow, execution, fake)

    assert stored.status == "SUCCEEDED", stored.error_message
    assert stored.error_message is None
    assert stored.failure_category is None


@pytest.mark.asyncio
async def test_result_json_failure_still_fails_a_flagged_run(
    db_session: Session,
    account: Account,
    user: User,
) -> None:
    flow = _plain_flow(db_session, account)
    execution = start(db_session, flow)
    fake = fake_container({"status": "failure", "reason": "CI unreachable"})
    fake.get_result.return_value = AgentExecutionResult(
        status=AgentStatus.FAILED,
        session_reference=SESSION,
        error_message="flagged",
        exit_code=0,
        log_failure_override=True,
    )

    stored = await finish_on_peer(db_session, flow, execution, fake)

    assert stored.status == "FAILED"


# --- 2. a refused push is a first-class publication failure ---

WORKFLOW_REFUSAL = (
    " ! [remote rejected] preloop/fix -> preloop/fix (refusing to allow a "
    "GitHub App to create or update workflow `.github/workflows/ci.yml` "
    "without `workflows` permission)"
)


def test_workflow_refusal_message_names_permission_and_recovery() -> None:
    logs = "\n".join(
        [
            "Found 1 commits on preloop/fix, pushing...",
            WORKFLOW_REFUSAL,
            f"{PUBLICATION_FAILED_MARKER} reason={PUSH_REASON_APP_WORKFLOWS}",
        ]
    )
    analysis = analyze_agent_failure(logs)
    assert analysis.message.startswith("Publication failed:")
    assert ".github/workflows/ci.yml" in analysis.message
    assert "workflows: write" in analysis.message
    assert "Workflows: Read and write" in analysis.message
    assert "branch.bundle" in analysis.message
    assert analysis.transient is False
    category = derive_failure_category(
        status="FAILED",
        error_message=analysis.message,
        failure_analysis=analysis,
    )
    assert category == "publication_failed"


def test_other_rejection_is_still_a_publication_failure() -> None:
    found = scan_publication_failure(
        f"{PUBLICATION_FAILED_MARKER} reason={PUSH_REASON_REJECTED}\n"
    )
    assert found is not None
    assert found[0] == PUSH_REASON_REJECTED
    assert found[1].startswith("Publication failed:")


def _run_push(tmp_path: Path, stderr: str, rc: int, *, set_e: bool) -> Any:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    (tmp_path / "stderr.txt").write_text(stderr + "\n")
    git.write_text(f"#!/bin/sh\ncat '{tmp_path / 'stderr.txt'}' >&2\nexit {rc}\n")
    git.chmod(0o755)
    script = ContainerAgentExecutor._classified_push("git push origin preloop/fix", "")
    body = ("set -e\n" if set_e else "") + script + "\necho AFTER $?\n"
    return subprocess.run(
        ["bash", "-c", body],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=False,
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_classified_push_marks_a_workflow_refusal(tmp_path: Path) -> None:
    run = _run_push(tmp_path, WORKFLOW_REFUSAL, 1, set_e=True)
    assert run.returncode == 1
    assert f"{PUBLICATION_FAILED_MARKER} reason={PUSH_REASON_APP_WORKFLOWS}" in (
        run.stdout
    )
    assert "workflows" in run.stderr
    assert "AFTER" not in run.stdout


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_classified_push_keeps_the_exit_status_without_set_e(tmp_path: Path) -> None:
    run = _run_push(tmp_path, "rejected", 1, set_e=False)
    assert f"reason={PUSH_REASON_REJECTED}" in run.stdout
    assert "AFTER 1" in run.stdout


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_classified_push_success_prints_no_marker(tmp_path: Path) -> None:
    run = _run_push(tmp_path, "ok", 0, set_e=True)
    assert run.returncode == 0
    assert PUBLICATION_FAILED_MARKER not in run.stdout
    assert "AFTER 0" in run.stdout


def _tracker(permissions: Any, *, provider: str = "github") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tracker_type="github",
        oauth_installation=SimpleNamespace(provider=provider, permissions=permissions),
    )


def test_installation_permission_check() -> None:
    assert installation_lacks_workflows_write(_tracker({"contents": "write"}))
    assert installation_lacks_workflows_write(_tracker({"workflows": "read"}))
    assert not installation_lacks_workflows_write(_tracker({"workflows": "write"}))
    # Unknown permissions or no installation: nothing to say.
    assert not installation_lacks_workflows_write(_tracker(None))
    assert not installation_lacks_workflows_write(
        SimpleNamespace(tracker_type="github", oauth_installation=None)
    )


def test_preflight_prompt_names_restricted_repositories() -> None:
    restricted = _tracker({"contents": "write"})
    allowed = _tracker({"contents": "write", "workflows": "write"})
    rows = {str(restricted.id): restricted, str(allowed.id): allowed}
    config = {
        "enabled": True,
        "repositories": [
            {
                "repository_url": "https://github.com/example/app",
                "tracker_id": str(restricted.id),
            },
            {
                "repository_url": "https://github.com/example/lib",
                "tracker_id": str(allowed.id),
            },
        ],
    }
    with patch(
        "preloop.services.publication_preflight.crud_tracker.get",
        side_effect=lambda db, id: rows.get(str(id)),
    ):
        prompt = workflow_restriction_prompt(object(), config)  # type: ignore[arg-type]
        assert "example/app" in prompt
        assert "example/lib" not in prompt
        assert "Do not change files under .github/workflows/" in prompt
        assert (
            workflow_restriction_prompt(  # type: ignore[arg-type]
                object(), {**config, "repositories": config["repositories"][1:]}
            )
            == ""
        )
        assert workflow_restriction_prompt(object(), None) == ""  # type: ignore[arg-type]


# --- 3. the failure-streak alert does not count successful no-change runs ---


def test_successful_no_change_run_resets_the_failure_streak() -> None:
    def row(status: str, result: Any = None) -> SimpleNamespace:
        return SimpleNamespace(
            id=uuid4(),
            status=status,
            model_output_summary=None,
            result=result,
            error_message="x" if status == "FAILED" else None,
        )

    no_change = row("SUCCEEDED", {"status": "success", "change": None})
    assert alerts.classify_execution(no_change) == alerts.CLASSIFY_SUCCESS
    streak = alerts.compute_failure_streak(
        [row("FAILED"), no_change, row("FAILED"), row("FAILED")]
    )
    assert streak.count == 1

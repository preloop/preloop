"""A platform-created park resume is an authorized checkpoint resume.

With direct artifact upload on, ``checkpoint_context`` refuses any ``_resume``
the orchestrator did not mark as authorized. Approval-park and child-wait
resumes are created by the platform from a recorded decision and are linked
by ``resume_execution_id`` on the parked row, so the orchestrator verifies
that link and authorizes them. A ``_resume`` payload without that link (for
example one supplied in a webhook body) still raises.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from preloop.config import settings
from preloop.services.approval_park import build_resume_details
from preloop.services.checkpoint_runtime import checkpoint_context
from preloop.services.flow_child_wait import ChildOutcome, build_child_resume_details
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

pytestmark = pytest.mark.asyncio

FLOW_ID = str(uuid4())
ACCOUNT_ID = str(uuid4())


def _orchestrator(agent_type: str, trigger: dict) -> FlowExecutionOrchestrator:
    orch = FlowExecutionOrchestrator(
        db=MagicMock(),
        flow_id=FLOW_ID,
        trigger_event_data=trigger,
        nats_client=AsyncMock(),
    )
    orch.flow = MagicMock()
    orch.flow.id = FLOW_ID
    orch.flow.account_id = ACCOUNT_ID
    orch.flow.git_clone_config = None
    orch.flow.trigger_project_ids = None
    orch.flow.agent_type = agent_type
    orch.execution_log = MagicMock(ci_principal_id=None, retry_of_execution_id=None)
    orch.execution_log.id = str(uuid4())
    orch.ai_model = MagicMock()
    return orch


async def _prepare(
    orch: FlowExecutionOrchestrator, parked_row: object, *more_rows: object
) -> dict:
    resume = (orch.trigger_event_data or {}).get("_resume") or {}
    rows = {str(resume.get("execution_id")): parked_row}
    rows.update({str(row.id): row for row in more_rows})
    runtime = MagicMock()
    runtime.model_gateway_enabled = False
    runtime.to_execution_context.return_value = {}
    with (
        patch.object(orch, "_resolve_prompt", AsyncMock(return_value="do it")),
        patch.object(
            orch, "_create_temporary_api_token", return_value=("tok", uuid4())
        ),
        patch.object(orch, "_resolve_execution_model_runtime", return_value=runtime),
        patch.object(orch, "_resolve_cli_session_restore_archive", return_value=None),
        patch("preloop.services.model_routing.validate_native_resume_identity"),
        patch(
            "preloop.models.crud.crud_flow_execution.get",
            side_effect=lambda db, id, **kw: rows.get(str(id)),
        ),
    ):
        context = await orch._prepare_execution_context()
    return context


def _parked(**overrides: object) -> SimpleNamespace:
    values = {
        "id": uuid4(),
        "flow_id": FLOW_ID,
        "trigger_event_details": {"payload": {}},
        "cli_session": {"agent_type": "codex", "session_id": str(uuid4())},
        "park_request_id": uuid4(),
        "parked_compute_seconds": 10,
        "resume_execution_id": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _approval_details(parked: SimpleNamespace) -> dict:
    answer = {
        "request_id": str(parked.park_request_id),
        "status": "approved",
        "answered_at": "2026-11-01T00:00:00Z",
    }
    return build_resume_details(parked, answer)


def _child_details(parked: SimpleNamespace) -> dict:
    outcome = ChildOutcome(record={"id": str(uuid4()), "status": "completed"})
    return build_child_resume_details(parked, [outcome])


def _saved_checkpoint(*_: object, **__: object) -> MagicMock:
    """A checkpoint that can still be downloaded."""
    return MagicMock(
        ciphertext=b"sealed", expires_at=datetime.now(UTC) + timedelta(hours=1)
    )


def _checkpoint_env(context: dict, monkeypatch: pytest.MonkeyPatch) -> dict:
    from preloop.models.crud import flow_artifact

    monkeypatch.setattr(settings, "flow_artifact_direct_upload", True)
    monkeypatch.setattr(flow_artifact, "latest", _saved_checkpoint)
    with (
        patch(
            "preloop.api.endpoints.flow_artifacts.mint_artifact_capability",
            return_value="cap",
        ),
        patch(
            "preloop.services.checkpoint_runtime.artifact_reference",
            return_value=MagicMock(),
        ),
    ):
        return checkpoint_context(MagicMock(), context)


@pytest.mark.parametrize("agent_type", ["codex", "claude-code"])
@pytest.mark.parametrize("builder", [_approval_details, _child_details])
async def test_platform_park_resume_is_authorized(
    agent_type: str, builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    parked = _parked()
    orch = _orchestrator(agent_type, builder(parked))
    parked.resume_execution_id = orch.execution_log.id

    context = await _prepare(orch, parked)

    assert context["checkpoint_resume_authorized"] is True
    env = _checkpoint_env(context, monkeypatch)
    assert env["PRELOOP_CHECKPOINT_GET_TOKEN"] == "cap"


@pytest.mark.parametrize(
    "parked_row",
    [
        None,
        "other_resume",
        "other_flow",
    ],
)
async def test_unlinked_resume_payload_stays_refused(
    parked_row: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    parked = _parked()
    orch = _orchestrator("codex", _approval_details(parked))
    if parked_row == "other_resume":
        parked.resume_execution_id = uuid4()
        row: object = parked
    elif parked_row == "other_flow":
        parked.resume_execution_id = orch.execution_log.id
        parked.flow_id = str(uuid4())
        row = parked
    else:
        row = None

    context = await _prepare(orch, row)

    assert context.get("checkpoint_resume_authorized") is not True
    with pytest.raises(ValueError, match="checkpoint_resume_not_authorized"):
        _checkpoint_env(context, monkeypatch)


async def test_retry_of_a_failed_park_resume_is_authorized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parked = _parked()
    failed_resume = SimpleNamespace(
        id=uuid4(), flow_id=FLOW_ID, retry_of_execution_id=None
    )
    parked.resume_execution_id = failed_resume.id
    orch = _orchestrator("codex", _approval_details(parked))
    orch.execution_log.retry_of_execution_id = failed_resume.id

    context = await _prepare(orch, parked, failed_resume)

    assert context["checkpoint_resume_authorized"] is True


async def test_second_park_in_a_chain_reads_the_first_resume_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resumed run that parks again keeps the chain's artifact thread."""
    from preloop.models.crud import flow_artifact

    first = _parked()
    second = _parked(trigger_event_details=_approval_details(first))
    orch = _orchestrator("codex", _approval_details(second))
    second.resume_execution_id = orch.execution_log.id

    context = await _prepare(orch, second)

    calls: list[dict] = []
    monkeypatch.setattr(settings, "flow_artifact_direct_upload", True)
    monkeypatch.setattr(
        flow_artifact, "latest", lambda *a, **k: calls.append(k) or _saved_checkpoint()
    )
    with (
        patch(
            "preloop.api.endpoints.flow_artifacts.mint_artifact_capability",
            return_value="cap",
        ),
        patch(
            "preloop.services.checkpoint_runtime.artifact_reference",
            return_value=MagicMock(),
        ),
    ):
        checkpoint_context(MagicMock(), context)

    assert calls[0]["thread_id"] == str(first.id)
    assert str(calls[0]["execution_id"]) == str(second.id)


@pytest.mark.parametrize("retry", [False, True])
async def test_parked_feedback_keeps_the_reserved_branch(
    monkeypatch: pytest.MonkeyPatch, retry: bool
) -> None:
    """A park restores the repair checkpoint and publishes on the reserved MR."""
    from preloop.agents.container import ContainerAgentExecutor
    from preloop.models.crud import crud_flow_feedback

    thread_id, prior_id = uuid4(), uuid4()
    branch = "preloop/issue-12-12345678"
    url = "https://gitlab.example.com/group/project/-/merge_requests/12"
    parked = _parked(
        trigger_event_details={
            "_thread_id": str(thread_id),
            "_session_thread_id": str(thread_id),
            "_resume": {
                "thread_id": str(thread_id),
                "execution_id": str(prior_id),
                "source_branch": branch,
                "pr_url": url,
            },
        }
    )
    thread = SimpleNamespace(
        id=thread_id,
        active_execution_id=parked.id,
        latest_execution_id=prior_id,
        branch=branch,
        pr_url=url,
    )
    monkeypatch.setattr(
        crud_flow_feedback, "owned_thread", MagicMock(return_value=thread)
    )
    orch = _orchestrator("opencode", _approval_details(parked))
    orch.flow.name = "Repair feedback"
    # The incoming resume is never the authority for either field.
    orch.trigger_event_data["_resume"].update(source_branch="main", pr_url="other")
    failed = SimpleNamespace(id=uuid4(), flow_id=FLOW_ID, retry_of_execution_id=None)
    parked.resume_execution_id = failed.id if retry else orch.execution_log.id
    if retry:
        orch.execution_log.retry_of_execution_id = failed.id
    context = await _prepare(orch, parked, failed)
    resume = context["trigger_event_data"]["_resume"]
    assert resume["execution_id"] == str(parked.id)
    assert resume["source_branch"] == branch
    assert resume["pr_url"] == url
    assert "thread_id" not in resume
    assert not context.get("published_branch_handoff_authorized")
    context["checkpoint_env"] = _checkpoint_env(context, monkeypatch)
    context["git_clone_config"] = {
        "enabled": True,
        "create_pull_request": True,
        "repositories": [
            {
                "repository_url": "https://gitlab.example.com/group/project.git",
                "branch": "main",
                "clone_path": "/workspace",
            }
        ],
    }
    executor = ContainerAgentExecutor("opencode", {}, image="test:latest")
    clone = executor._prepare_git_clone_command(context)
    script = executor._wrap_clone_with_workspace_restore(clone, context)
    assert f'git symbolic-ref --quiet --short HEAD)" != {branch}' in script
    assert context["_git_source_branch"] == context["_git_target_branch"] == branch
    with patch.object(
        executor, "_resolve_repository_token", return_value=("fixture", "gitlab", None)
    ):
        post = executor._prepare_git_post_execution_commands(context)
    assert f"git rev-list --count origin/{branch}..HEAD" in post
    assert f"git push origin {branch}" in post
    assert "git format-patch --stdout origin/main..HEAD" in post
    assert "Creating Merge Request" not in post
    assert f"source_branch={branch}" in post
    second = _parked(trigger_event_details=_approval_details(parked))
    again = _orchestrator("opencode", _approval_details(second))
    second.resume_execution_id = again.execution_log.id
    with patch(
        "preloop.models.crud.crud_flow_execution.park_ancestor_ids",
        return_value=[parked.id],
    ):
        nested = await _prepare(again, second, parked)
    nested_resume = nested["trigger_event_data"]["_resume"]
    assert nested_resume["execution_id"] == str(second.id)
    assert nested_resume["source_branch"] == branch

    thread.active_execution_id = uuid4()
    with pytest.raises(ValueError, match="binding mismatch"):
        await _prepare(orch, parked, failed)

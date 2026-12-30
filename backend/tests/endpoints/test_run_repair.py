"""Fix and run again: preview, conditional save and one idempotent retry (#3260).

These run against the real database so the unique request key, the flow
revision lock and the lineage columns are exercised. Starting a run is
replaced by a stub that records one child execution, so no runner, model or
provider is called.
"""

import uuid
from typing import Any
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution, run_repair
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.issue_triage_controller import TriageControllerError
from preloop.services.read_only_review import ReadOnlyHumanTriggerError
from preloop.services.runner_service import RunnerCapabilityError
from tests.bound_session import bound_session_factory

pytestmark = pytest.mark.usefixtures("telemetry_off")


@pytest.fixture
def telemetry_off(monkeypatch):
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")


@pytest.fixture(autouse=True)
def _module_sessions(db_session, monkeypatch):
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory",
        lambda: bound_session_factory(db_session),
    )


@pytest.fixture
def flow(db_session, test_user):
    return crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=f"Reviewer {uuid.uuid4().hex[:6]}",
            prompt_template="review the pull request",
            agent_type="codex",
            agent_config={},
        ),
        account_id=test_user.account_id,
    )


def _execution(db_session, flow, status="FAILED", details=None):
    execution = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id,
            status=status,
            trigger_event_details=details
            or {"source": "github", "payload": {"number": 7}},
        ),
    )
    db_session.flush()
    return execution


class _Starter:
    """Stand-in for FlowTriggerService that records each start."""

    def __init__(self, db_session, error=None):
        self.db = db_session
        self.calls = []
        self.error = error

    def __call__(
        self, _db: Session, *, dispatch_from_worker: bool = False
    ) -> MagicMock:
        service = MagicMock()

        async def trigger_flow(**kwargs: Any) -> dict[str, str]:
            assert dispatch_from_worker == ("expected_revision" in kwargs)
            self.calls.append(kwargs)
            if self.error is not None:
                raise self.error
            child = crud_flow_execution.create(
                self.db,
                obj_in=FlowExecutionCreate(
                    flow_id=kwargs["flow_id"],
                    status="PENDING",
                    trigger_event_details=kwargs["trigger_event_data"],
                ),
            )
            child.retry_of_execution_id = kwargs["retry_of_execution_id"]
            self.db.flush()
            return {"id": str(child.id), "status": "PENDING"}

        service.trigger_flow = trigger_flow
        return service


@pytest.fixture
def starter(db_session):
    stub = _Starter(db_session)
    with patch("preloop.services.flow_trigger_service.FlowTriggerService", new=stub):
        yield stub


def _preview(client, execution, changes=None):
    response = client.post(
        f"/api/v1/flows/executions/{execution.id}/repair-preview",
        json={"changes": changes or {}},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _apply(client, execution, plan, changes=None, request_id=None):
    return client.post(
        f"/api/v1/flows/executions/{execution.id}/repair",
        json={
            "request_id": str(request_id or uuid.uuid4()),
            "plan_digest": plan["plan_digest"],
            "revision": plan["revision"],
            "changes": changes or {},
        },
    )


def test_preview_is_read_only_and_names_the_diff(client, db_session, flow):
    execution = _execution(db_session, flow)
    revision = flow.config_revision
    plan = _preview(client, execution, {"prompt_template": "review carefully"})

    assert plan["can_retry"] is True
    assert plan["changes"] == [
        {
            "field": "prompt_template",
            "label": "Prompt",
            "before": "review the pull request",
            "after": "review carefully",
        }
    ]
    assert "can post another comment" in plan["effects"][0]
    assert plan["estimated_cost"] is None
    assert plan["cost_basis"].startswith("Estimate unavailable")
    db_session.refresh(flow)
    assert flow.config_revision == revision
    assert db_session.query(models.RunRepair).count() == 0


def test_save_and_retry_links_both_attempts_and_audits(
    client, db_session, flow, starter, test_user
):
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)

    response = _apply(client, execution, plan, changes)

    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["state"] == "started"
    assert receipt["revision_after"] > receipt["revision_before"]
    assert receipt["save_audit_id"] and receipt["retry_audit_id"]
    child = crud_flow_execution.get(
        db_session, id=uuid.UUID(receipt["child_execution_id"])
    )
    assert child.retry_of_execution_id == execution.id
    condition = starter.calls[0]["expected_revision"]
    assert condition.matches(receipt["revision_after"])
    assert not condition.matches(receipt["revision_before"])
    assert starter.calls[0]["triggered_by"]
    assert starter.calls[0]["trigger_event_data"]["payload"] == {"number": 7}
    db_session.refresh(flow)
    assert flow.prompt_template == "review carefully"
    audits = {
        row.id: row.details
        for row in db_session.query(models.AuditLog).filter(
            models.AuditLog.id.in_(
                [
                    uuid.UUID(receipt["save_audit_id"]),
                    uuid.UUID(receipt["retry_audit_id"]),
                ]
            )
        )
    }
    assert {details["action"] for details in audits.values()} == {
        "updated",
        "retried",
    }
    db_session.refresh(execution)
    assert execution.status == "FAILED"


def test_a_resubmitted_request_returns_the_receipt_without_a_second_run(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    plan = _preview(client, execution)
    request_id = uuid.uuid4()

    first = _apply(client, execution, plan, request_id=request_id).json()
    # Lost response: the client cannot tell, so it reads and resubmits.
    read = client.get(f"/api/v1/flows/executions/{execution.id}/repairs/{request_id}")
    again = _apply(client, execution, plan, request_id=request_id).json()

    assert read.json()["child_execution_id"] == first["child_execution_id"]
    assert again == first
    assert len(starter.calls) == 1


def test_a_second_claim_of_one_request_id_reads_the_first(
    db_session, flow, starter, test_user
):
    """The unique key gives the plan to the first claim; the next one reads it."""
    execution = _execution(db_session, flow)
    kwargs = dict(
        account_id=test_user.account_id,
        user_id=test_user.id,
        request_id=uuid.uuid4(),
        execution_id=execution.id,
        flow_id=flow.id,
        plan_digest="0" * 64,
        revision_before=flow.config_revision,
        changes={},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        claims = list(
            pool.map(lambda _: run_repair.claim(db_session, **kwargs), [0, 1])
        )

    assert [created for _, created in claims] == [True, False]
    assert claims[0][0].id == claims[1][0].id


def test_a_request_id_cannot_be_reused_for_another_plan(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    request_id = uuid.uuid4()
    plan = _preview(client, execution)
    assert _apply(client, execution, plan, request_id=request_id).status_code == 200

    other = _preview(client, execution, {"prompt_template": "different"})
    response = _apply(
        client, execution, other, {"prompt_template": "different"}, request_id
    )

    assert response.status_code == 409
    assert len(starter.calls) == 1


def test_a_stale_revision_saves_nothing_and_starts_nothing(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)
    flow.description = "edited by someone else"
    db_session.add(flow)
    db_session.flush()

    response = _apply(client, execution, plan, changes)

    assert response.status_code == 412
    assert response.json()["detail"] == (
        "This changed since you opened it. Compare again."
    )
    assert starter.calls == []
    db_session.refresh(flow)
    assert flow.prompt_template == "review the pull request"


def test_a_changed_draft_does_not_match_the_confirmed_plan(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    plan = _preview(client, execution, {"prompt_template": "one"})

    response = _apply(client, execution, plan, {"prompt_template": "two"})

    assert response.status_code == 409
    assert starter.calls == []


def test_access_revoked_after_preview_refuses_the_save(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)

    with patch("preloop.api.auth.permissions.has_permission", return_value=False):
        response = _apply(client, execution, plan, changes)

    assert response.status_code == 403
    assert starter.calls == []
    assert db_session.query(models.RunRepair).count() == 0
    db_session.refresh(flow)
    assert flow.prompt_template == "review the pull request"


def test_preview_without_edit_access_keeps_run_again_only(client, db_session, flow):
    execution = _execution(db_session, flow)
    with patch("preloop.api.auth.permissions.has_permission", return_value=False):
        bare = _preview(client, execution)
        edit = _preview(client, execution, {"prompt_template": "x"})

    assert bare["can_save"] is False and bare["can_retry"] is True
    assert edit["can_retry"] is False
    assert "flow edit access" in edit["blockers"][0]


@pytest.mark.parametrize(
    ("check", "refusal", "message"),
    [
        (
            "preloop.services.runner_service.validate_runner_capabilities",
            RunnerCapabilityError,
            "The selected runner pool cannot run this flow. Check its capabilities.",
        ),
        (
            "preloop.services.read_only_review.reject_human_read_only_trigger",
            ReadOnlyHumanTriggerError,
            "Start this read-only review through its configured CI or pull request event.",
        ),
    ],
)
@pytest.mark.parametrize("stage", ["preview", "start"])
def test_repair_keeps_refusal_details_private(
    client: TestClient,
    db_session: Session,
    flow: models.Flow,
    starter: _Starter,
    caplog: pytest.LogCaptureFixture,
    check: str,
    refusal: type[ValueError],
    message: str,
    stage: str,
) -> None:
    """Keep admission errors out of plans, responses, logs and replayed receipts."""
    marker = "private-exception-detail"
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "updated"}
    request_id = uuid.uuid4()
    if stage == "preview":
        with patch(check, side_effect=refusal(marker)):
            plan = _preview(client, execution, changes)
            response = _apply(client, execution, plan, changes, request_id)
        assert not plan["can_retry"]
        assert plan["blockers"] == [message]
        assert response.status_code == 409
        assert response.json()["detail"] == message
        assert marker not in str(plan) + response.text
        assert not starter.calls
        assert not run_repair.for_execution(
            db_session, uuid.UUID(str(flow.account_id)), execution.id
        )
        db_session.refresh(flow)
        assert flow.prompt_template != "updated"
    else:
        plan = _preview(client, execution, changes)
        assert plan["can_retry"]
        starter.error = refusal(marker)
        response = _apply(client, execution, plan, changes, request_id)
        assert response.status_code == 200
        receipt = response.json()
        assert receipt["state"] == "retry_failed"
        assert receipt["error"] == f"Change saved. Run did not start. {message}"
        assert receipt["save_audit_id"] and not receipt["child_execution_id"]
        read = client.get(
            f"/api/v1/flows/executions/{execution.id}/repairs/{request_id}"
        )
        assert read.status_code == 200
        assert read.json() == receipt
        assert _apply(client, execution, plan, changes, request_id).json() == receipt
        assert _preview(client, execution)["previous"] == [receipt]
        assert marker not in response.text
        assert len(starter.calls) == 1
        db_session.refresh(flow)
        assert flow.prompt_template == "updated"
    assert marker not in caplog.text


def test_a_blocked_start_after_a_save_reports_retry_only(
    client, db_session, flow, starter
):
    starter.error = TriageControllerError("Concurrency limit reached")
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)

    receipt = _apply(client, execution, plan, changes).json()

    assert receipt["state"] == "retry_failed"
    assert receipt["error"].startswith("Change saved. Run did not start.")
    assert receipt["revision_after"] is not None
    assert receipt["child_execution_id"] is None


@pytest.mark.parametrize(
    "details",
    [
        {"_resume": {"thread_id": "t", "resume_root": str(uuid.uuid4())}},
        {"_answers": {"resumed_from_execution_id": str(uuid.uuid4())}},
    ],
)
def test_parked_continuations_are_routed_to_their_owner(
    client, db_session, flow, starter, details
):
    execution = _execution(db_session, flow, details=details)
    plan = _preview(client, execution)

    assert plan["can_retry"] is False
    response = _apply(client, execution, plan)
    assert response.status_code == 409
    assert starter.calls == []


def test_a_running_original_cannot_be_repaired(client, db_session, flow, starter):
    execution = _execution(db_session, flow, status="RUNNING")
    plan = _preview(client, execution)

    assert plan["can_retry"] is False
    assert _apply(client, execution, plan).status_code == 400


def test_retirement_after_preview_blocks_both_retry_paths(
    client: Any, db_session: Any, flow: models.Flow, starter: Any
) -> None:
    """Retirement wins over a previously confirmed repair and a plain retry."""
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "Revised"}
    plan = _preview(client, execution, changes)
    crud_flow.set_lifecycle(db_session, flow=flow, retired=True)
    assert not _preview(client, execution, changes)["can_retry"]
    assert _apply(client, execution, plan, changes).status_code == 409
    retry = client.post(f"/api/v1/flows/executions/{execution.id}/retry")
    assert retry.status_code == 409
    assert flow.prompt_template != changes["prompt_template"]
    assert not starter.calls


def test_a_changed_target_needs_a_fresh_event(client, db_session, flow, starter):
    project = str(uuid.uuid4())
    execution = _execution(
        db_session, flow, details={"source": "github", "project_id": project}
    )
    flow.trigger_project_ids = [str(uuid.uuid4())]
    db_session.add(flow)
    db_session.flush()

    changes = {"prompt_template": "updated"}
    plan = _preview(client, execution, changes)

    assert plan["can_retry"] is False
    assert "fresh event" in plan["blockers"][0]
    assert _apply(client, execution, plan, changes).status_code == 409


def test_the_simple_retry_keeps_its_guards(client, db_session, flow, starter):
    execution = _execution(
        db_session,
        flow,
        details={"_children": {"resumed_from_execution_id": str(uuid.uuid4())}},
    )
    response = client.post(f"/api/v1/flows/executions/{execution.id}/retry")
    assert response.status_code == 409
    assert starter.calls == []


@pytest.mark.asyncio
async def test_repair_dispatch_returns_to_application_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep synchronous repair work off the loop that owns the message bus."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from starlette.concurrency import run_in_threadpool

    from preloop.services import flow_execution_dispatcher as dispatcher
    from preloop.services.flow_trigger_service import FlowTriggerService
    from preloop.tools.utils import run_async

    loop = asyncio.get_running_loop()
    execution = SimpleNamespace(id=uuid.uuid4())
    flow = MagicMock(spec=models.Flow)
    sent: list[uuid.UUID] = []

    async def publish(execution_id: uuid.UUID) -> None:
        assert asyncio.get_running_loop() is loop
        sent.append(execution_id)

    def start() -> None:
        service = FlowTriggerService(MagicMock(spec=Session), dispatch_from_worker=True)
        run_async(
            service._start_flow_execution(
                flow, {}, None, precreated_execution=execution
            )
        )

    def check_halt(self: FlowTriggerService, account_id: uuid.UUID) -> bool:
        assert asyncio.get_running_loop() is not loop
        return False

    monkeypatch.setattr(FlowTriggerService, "_authorize_flow_run", AsyncMock())
    monkeypatch.setattr(FlowTriggerService, "_flows_halted", check_halt)
    monkeypatch.setattr(dispatcher, "flow_execution_worker_enabled", lambda: True)
    monkeypatch.setattr(dispatcher, "dispatch_execute", publish)
    await run_in_threadpool(start)
    assert sent == [execution.id]


@pytest.mark.parametrize(
    "drift",
    [
        "head",
        "repository",
        "branch",
        "closed",
        "offline",
        "after_save",
        "rule",
        "signin",
    ],
)
def test_repair_rechecks_remote_target_before_saving(
    client: Any,
    db_session: Any,
    flow: Any,
    starter: Any,
    test_user: Any,
    drift: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A different provider target invalidates even a confirmed prompt edit."""
    from unittest.mock import AsyncMock
    from tests.endpoints.test_review_setup import _tracker, _project

    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow.trigger_event_source = str(tracker.id)
    flow.trigger_project_ids = [str(project.id)]
    flow.trigger_event_types = ["pull_request_opened"]
    flow.allowed_mcp_tools = ["get_pull_request", "update_pull_request"]
    url = f"https://example.com/{project.slug}/pull/7"
    details = {
        "tracker_id": str(tracker.id),
        "project_id": str(project.id),
        "source": "github",
        "type": "pull_request_opened",
        "payload": {
            "repository": {"full_name": project.slug},
            "pull_request": {
                "number": 7,
                "html_url": url,
                "head": {"sha": "a" * 40},
                "base": {"ref": "main"},
            },
        },
    }
    run = _execution(db_session, flow, details=details)
    live = {
        "url": url,
        "number": 7,
        "head_sha": "a" * 40,
        "state": "open",
        "target_branch": "main",
    }
    adapter = AsyncMock()
    adapter.get_pull_request.return_value = live
    monkeypatch.setattr(
        "preloop.api.common.get_tracker_client", AsyncMock(return_value=adapter)
    )
    changes = {"prompt_template": "updated"}
    plan = _preview(client, run, changes)
    assert plan["can_retry"], plan["blockers"]
    assert plan["target"]["head"] == "a" * 40
    assert [sample["reason"] for sample in plan["samples"]] == [
        "read",
        "write",
        "outside",
    ]
    assert plan["samples"][-1]["preview"]["outcome"] == "blocked"
    if drift == "after_save":
        adapter.get_pull_request.side_effect = [live, {**live, "head_sha": "b" * 40}]
        receipt = _apply(client, run, plan, changes).json()
        assert receipt["state"] == "retry_failed"
        assert receipt["save_audit_id"] and "head changed" in receipt["error"]
        assert not receipt["child_execution_id"] and not starter.calls
        return
    if drift == "signin":
        path = f"/api/v1/flows/executions/{run.id}/repair-preview"
        checked = client.post(path, json={"check": "signin"}).json()
        assert checked["can_retry"]
        adapter.get_pull_request.assert_awaited_with("7", metadata_only=True)
        assert _apply(client, run, checked).status_code == 409
        assert not starter.calls
        return
    if drift == "rule":
        from preloop.models import schemas
        from preloop.models.crud import crud_tool_configuration, crud_tool_access_rule

        config = crud_tool_configuration.create(
            db_session,
            config_in=schemas.ToolConfigurationCreate.model_validate(
                {
                    "account_id": str(test_user.account_id),
                    "tool_name": "update_pull_request",
                    "tool_source": "builtin",
                }
            ),
        )
        crud_tool_access_rule.create(
            db_session,
            obj_in={
                "tool_configuration_id": config.id,
                "account_id": test_user.account_id,
                "action": "deny",
                "condition_type": "cel",
                "condition_expression": f'args.pull_request == "{url}"',
                "description": "Review restricted",
            },
        )
        path = f"/api/v1/flows/executions/{run.id}/repair-preview"
        checked = client.post(path, json={"check": "rule"}).json()
        assert checked["samples"][1]["preview"]["outcome"] == "blocked"
        assert checked["can_retry"]
        assert any("rule" in note.lower() for note in checked["effects"])
        assert _apply(client, run, plan, changes).status_code == 409
        assert not starter.calls
        return
    if drift == "offline":
        adapter.get_pull_request.side_effect = TimeoutError()
    else:
        live.update(
            {
                "head": {"head_sha": "b" * 40},
                "repository": {"url": "https://example.com/other/api/pull/7"},
                "branch": {"target_branch": "other"},
                "closed": {"state": "closed"},
            }[drift]
        )
    assert _apply(client, run, plan, changes).status_code == 409
    blocked = _preview(client, run, changes)
    assert not blocked["can_retry"]
    assert not starter.calls and flow.prompt_template != "updated"
    assert adapter.get_pull_request.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["github", "gitlab", "bitbucket", "bitbucket_dc", "azure_devops"]
)
async def test_provider_revision_shapes(kind: str) -> None:
    """Exercise provider-specific fields through read-only adapters."""
    from unittest.mock import AsyncMock
    from preloop.services.review_checks import _metadata

    client = AsyncMock()
    sha = "a" * 40
    repo = "example/api"
    if kind in {"github", "gitlab"}:
        suffix = "pull" if kind == "github" else "-/merge_requests"
        client.get_merge_request.return_value = client.get_pull_request.return_value = {
            "url": f"https://example.com/{repo}/{suffix}/7",
            "head_sha": sha,
            "target_branch": "main",
            "state": "open",
        }
    elif kind == "azure_devops":
        client.organization = "org"
        repo = "org/example/api"
        client.get_pull_request.return_value = {
            "pullRequestId": 7,
            "repository": {"project": {"name": "example"}, "name": "api"},
            "lastMergeSourceCommit": {"commitId": sha},
            "targetRefName": "refs/heads/main",
            "status": "active",
        }
    elif kind == "bitbucket_dc":
        client.get_pull_request.return_value = {
            "id": 7,
            "fromRef": {"latestCommit": sha},
            "toRef": {
                "displayId": "main",
                "repository": {"project": {"key": "EXAMPLE"}, "slug": "api"},
            },
            "state": "OPEN",
        }
    else:
        client.get_pull_request.return_value = {
            "id": 7,
            "source": {"commit": {"hash": sha}},
            "destination": {
                "branch": {"name": "main"},
                "repository": {"full_name": repo},
            },
            "state": "OPEN",
        }
    row = await _metadata(client, kind, repo, "7")
    assert (row["repository"], row["number"], row["head"], row["branch"]) == (
        repo,
        "7",
        sha,
        "main",
    )
    client.update_pull_request.assert_not_called()


@pytest.mark.asyncio
async def test_metadata_only_adapters_read_no_comments_or_diff() -> None:
    """Exercise the real tracker methods with synthetic HTTP and SDK calls."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from preloop.sync.trackers.github import GitHubTracker
    from preloop.sync.trackers.gitlab import GitLabTracker

    sha = "a" * 40
    github = MagicMock(
        spec=GitHubTracker,
        connection_details={"owner": "example", "repo": "api"},
        _request=AsyncMock(
            return_value={
                "html_url": "https://example.com/example/api/pull/7",
                "state": "open",
                "head": {"sha": sha},
                "base": {"ref": "main"},
            }
        ),
    )
    row = await GitHubTracker.get_pull_request(github, "7", metadata_only=True)
    assert row["head_sha"] == sha and row["target_branch"] == "main"
    github._request.assert_awaited_once_with("GET", "/repos/example/api/pulls/7")

    gitlab = MagicMock()
    gitlab.connection_details = {"project_id": "42"}
    project = MagicMock()
    gitlab._make_request = AsyncMock(
        side_effect=[
            project,
            SimpleNamespace(
                web_url="https://example.com/example/api/-/merge_requests/7",
                state="opened",
                sha=sha,
                target_branch="main",
            ),
        ]
    )
    row = await GitLabTracker.get_merge_request(gitlab, "7", metadata_only=True)
    assert row["head_sha"] == sha and row["target_branch"] == "main"
    assert gitlab._make_request.await_count == 2
    gitlab._make_request.assert_awaited_with(project.mergerequests.get, "7")


def test_halt_or_denied_edit_after_claim_never_starts(
    client: Any, db_session: Any, flow: Any, starter: Any
) -> None:
    """Neither a later stop nor lost edit rights may admit a confirmed repair."""
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "updated"}
    plan = _preview(client, execution, changes)
    with patch("preloop.services.kill_switch.flows_halted", return_value=True):
        assert _apply(client, execution, plan, changes).status_code == 409
    with patch(
        "preloop.api.auth.permissions.has_permission",
        side_effect=lambda user, key, db: (
            key != "edit_flows"
            or not run_repair.for_execution(db, user.account_id, execution.id)
        ),
    ):
        assert _apply(client, execution, plan, changes).status_code == 403
    assert not starter.calls and flow.prompt_template != "updated"


@pytest.mark.parametrize("kind", ["github", "gitlab"])
@pytest.mark.parametrize(
    "case",
    [
        "id",
        "path",
        "partial",
        "unselected",
        "ambiguous",
        "inactive",
        "foreign",
        "reused",
    ],
)
def test_ci_repair(
    client: TestClient,
    db_session: Session,
    flow: models.Flow,
    test_user: models.User,
    test_viewer_user: models.User,
    starter: _Starter,
    kind: str,
    case: str,
) -> None:
    """Bind edits to one local repository, leaving unchanged retries independent."""
    from unittest.mock import AsyncMock
    from tests.endpoints.test_review_setup import _project, _tracker

    tracker = _tracker(db_session, test_user, kind)
    project = _project(db_session, tracker)
    project.identifier = "42"
    for owner in (test_user, test_viewer_user):
        other = _project(db_session, _tracker(db_session, owner, kind))
        other.slug = project.slug
        other.identifier = "42"
    github = kind == "github"
    event = "pull_request_opened" if github else "merge_request_opened"
    flow.trigger_event_source = str(tracker.id)
    # A flow that only CI starts selects no tracker events.
    flow.trigger_event_types = [] if case == "unselected" else [event]
    flow.allowed_mcp_tools = ["get_pull_request", "update_pull_request"]
    url = f"https://example.com/{project.slug}/{'pull' if github else '-/merge_requests'}/7"
    repo: dict[str, Any] = {
        "full_name" if github else "path_with_namespace": project.slug
    }
    if case not in {"path", "ambiguous"}:
        repo["id"] = 42
    if case in {"ambiguous", "id"}:
        _project(db_session, tracker).slug = project.slug
    if case == "inactive":
        tracker.is_active = False
    if case in {"foreign", "reused"}:
        project.identifier = "43"
    if case == "foreign":
        project.slug = "other/path"
    payload = (
        {
            "repository": repo,
            "pull_request": {"number": 7, "html_url": url, "head": {"sha": "a" * 40}},
        }
        if github
        else {
            "project": repo,
            "object_attributes": {
                "iid": 7,
                "url": url,
                "last_commit": {"id": "a" * 40},
            },
        }
    )
    details: dict[str, Any] = {
        "source": kind,
        "type": event,
        "ci": {"provider": kind},
        "account_id": str(test_viewer_user.account_id),
        "payload": {
            **payload,
            "tracker_id": str(other.organization.tracker_id),
            "project_id": str(other.id),
        },
    }
    if case == "partial":
        details["project_id"] = str(project.id)
    run = _execution(db_session, flow, details=details)
    adapter = AsyncMock()
    method = adapter.get_pull_request if github else adapter.get_merge_request
    method.return_value = {"url": url, "head_sha": "a" * 40, "state": "open"}
    with patch(
        "preloop.api.common.get_tracker_client", AsyncMock(return_value=adapter)
    ) as connect:
        changes = {"prompt_template": "updated"}
        plan = _preview(client, run, changes)
        if case in {"id", "path", "partial", "unselected"}:
            assert plan["can_retry"], plan["blockers"]
            assert connect.await_args.args[1] == project.id
            assert _apply(client, run, plan, changes).json()["child_execution_id"]
        else:
            assert not plan["can_retry"]
            assert {"inactive": "inactive", "ambiguous": "more than one"}.get(
                case, "repository"
            ) in plan["blockers"][0].lower()
            connect.assert_not_awaited()
        unchanged = _preview(client, run)
        assert unchanged["can_retry"], unchanged["blockers"]
        assert _apply(client, run, unchanged).json()["child_execution_id"]
        assert (
            client.post(f"/api/v1/flows/executions/{run.id}/retry").status_code == 200
        )
        assert (
            starter.calls[-1]["trigger_event_data"]
            == starter.calls[-2]["trigger_event_data"]
            == details
        )
        if case == "unselected":
            # An event the tracker delivered still needs its trigger.
            details["tracker_id"] = str(tracker.id)
            delivered = _execution(db_session, flow, details=details)
            plan = _preview(client, delivered, changes)
            assert not plan["can_retry"]
            assert "no longer selected" in plan["blockers"][0]


@pytest.mark.parametrize(
    "details",
    [
        {"source": "manual"},
        {"source": "schedule"},
        {"type": "push", "tracker_id": str(uuid.uuid4())},
        {"source": "github", "type": "pull_request_updated", "payload": {}},
        {
            "source": "gitlab",
            "type": "merge_request_opened",
            "project_id": str(uuid.uuid4()),
        },
        {"type": "implementation_feedback", "_resume": {"thread_id": "thread"}},
    ],
)
def test_unchanged_retry_parity(
    client: TestClient,
    db_session: Session,
    flow: models.Flow,
    starter: _Starter,
    details: dict[str, Any],
) -> None:
    """The same run can go through either route, even after a flow edit."""
    run = _execution(db_session, flow, details=details)
    response = client.post(f"/api/v1/flows/executions/{run.id}/retry")
    assert response.status_code == 200
    plan = _preview(client, run)
    assert plan["can_retry"], plan["blockers"]
    if details.get("tracker_id"):
        assert any("different tracker" in note for note in plan["effects"])
    flow.description = "edited elsewhere"
    db_session.flush()
    assert _apply(client, run, plan).json()["child_execution_id"]
    direct, guided = starter.calls
    for key in (
        "trigger_event_data",
        "manual_repair",
        "retry_of_execution_id",
        "flow_id",
    ):
        assert direct[key] == guided[key]


def test_retry_routes_require_execute(
    client: TestClient, db_session: Session, flow: models.Flow, starter: _Starter
) -> None:
    """Losing execution rights blocks every route including a confirmed plan."""
    from fastapi import HTTPException

    run = _execution(db_session, flow)
    plan = _preview(client, run)
    path = f"/api/v1/flows/executions/{run.id}"
    with patch(
        "preloop.api.endpoints.flows.ensure_permission_in_oss",
        side_effect=HTTPException(403),
    ) as check:
        assert client.post(f"{path}/retry").status_code == 403
        assert client.post(f"{path}/repair-preview", json={}).status_code == 403
        assert _apply(client, run, plan).status_code == 403
    assert all(call.args[2] == "execute_flows" for call in check.call_args_list)
    assert not starter.calls


@pytest.mark.parametrize("kind", ["github", "gitlab"])
@pytest.mark.parametrize("source", ["tracker", "webhook", None])
def test_restricted_ci_repair(
    client: TestClient,
    db_session: Session,
    flow: models.Flow,
    test_user: models.User,
    starter: _Starter,
    kind: str,
    source: str | None,
) -> None:
    """A synthetic update is independent of the webhook's opened-only filter."""
    from unittest.mock import AsyncMock

    from preloop.schemas.ci_execution import CiReviewBinding, ci_review_event
    from tests.endpoints.test_review_setup import _project, _tracker

    tracker = _tracker(db_session, test_user, kind)
    project = _project(db_session, tracker)
    binding = CiReviewBinding.model_validate(
        {
            "version": 1,
            "flow_id": flow.id,
            "account_id": test_user.account_id,
            "principal_id": uuid.uuid4(),
            "key_id": uuid.uuid4(),
            "tracker_id": tracker.id,
            "tracker_type": kind,
            "tracker_url": tracker.url,
            "project_id": project.id,
            "repository_identifier": project.identifier,
            "repository_slug": project.slug,
            "provider_pr_id": "71",
            "pr_number": 7,
            "head_sha": "a" * 40,
            "base_branch": "main",
        }
    )
    flow.trigger_event_source = str(tracker.id) if source == "tracker" else source
    flow.trigger_project_ids = [str(project.id)]
    github = kind == "github"
    flow.trigger_event_types = [
        "pull_request_opened" if github else "merge_request_opened"
    ]
    flow.allowed_mcp_tools = ["get_pull_request", "update_pull_request"]
    repo = {"project_id": str(project.id), "tracker_id": str(tracker.id)}
    flow.git_clone_config = {"enabled": True, "repositories": [repo]}
    run = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id,
            status="FAILED",
            trigger_event_details=ci_review_event(binding),
            ci_review_binding=binding.model_dump(mode="json"),
        ),
    )
    db_session.flush()
    adapter = AsyncMock()
    method = adapter.get_pull_request if github else adapter.get_merge_request
    suffix = "pull" if github else "-/merge_requests"
    method.return_value = {
        "url": f"https://example.com/{project.slug}/{suffix}/7",
        "head_sha": binding.head_sha,
        "state": "open",
        "target_branch": "main",
    }
    changes = {"prompt_template": "updated"}
    with patch(
        "preloop.api.common.get_tracker_client", AsyncMock(return_value=adapter)
    ):
        plan = _preview(client, run, changes)
        assert plan["can_retry"], plan["blockers"]
        assert _apply(client, run, plan, changes).json()["child_execution_id"]
        flow.git_clone_config = {
            "enabled": True,
            "repositories": [{**repo, "tracker_id": str(uuid.uuid4())}],
        }
        db_session.flush()
        assert not _preview(client, run, {"prompt_template": "another"})["can_retry"]
        assert _preview(client, run)["can_retry"]

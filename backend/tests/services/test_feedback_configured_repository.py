"""Review feedback for pull requests of runs that no tracker event started."""

from __future__ import annotations

import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.agents.codex import CodexAgent
from preloop.models import models
from preloop.models.crud import crud_flow_feedback
from preloop.services.feedback_repository import FEEDBACK_REPOSITORY_UNAVAILABLE
from preloop.services.flow_config_warnings import flow_config_warnings
from preloop.services.flow_continuation_adoption import _load_source
from preloop.services.flow_feedback import (
    _reconcile,
    _repair_event,
    ingest_feedback,
    resolve_native_checkpoint,
)
from preloop.services.flow_feedback_provider import FeedbackState
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_pr_binding import record_opened_pr
from tests.credential_fixtures import ai_model_with_secret

PR_URL = "https://github.com/example/shop/pull/7"
BRANCH = "preloop/repair-1"


def _account(db: Session) -> models.Account:
    account = models.Account(organization_name=f"Example {uuid.uuid4().hex[:8]}")
    db.add(account)
    db.flush()
    return account


def _project(
    db: Session,
    account: models.Account,
    *,
    slug: str = "example/shop",
    identifier: str = "4242",
    tracker_type: str = "github",
) -> tuple[models.Tracker, models.Project]:
    tracker = models.Tracker(
        name=f"{tracker_type}-{uuid.uuid4().hex[:6]}",
        account_id=account.id,
        tracker_type=tracker_type,
        url=f"https://{tracker_type}.com",
        api_key="example-key",
        auth_type="api_token",
    )
    db.add(tracker)
    db.flush()
    organization = models.Organization(
        name="example", identifier=uuid.uuid4().hex, tracker_id=tracker.id
    )
    db.add(organization)
    db.flush()
    project = models.Project(
        name=slug,
        slug=slug,
        identifier=identifier,
        organization_id=organization.id,
        is_active=True,
    )
    db.add(project)
    db.flush()
    return tracker, project


def _entry(tracker: models.Tracker, project: models.Project, **extra: Any) -> dict:
    return {
        "tracker_id": str(tracker.id),
        "project_id": str(project.id),
        "clone_path": "/workspace",
        **extra,
    }


def _flow(
    db: Session,
    account: models.Account,
    repositories: list[dict[str, Any]],
    *,
    source: str = "webhook",
    create_pull_request: bool = True,
) -> models.Flow:
    model = ai_model_with_secret(
        account_id=account.id,
        name=f"Example model {uuid.uuid4().hex[:6]}",
        provider_name="openai",
        model_identifier="example-model",
        api_key="synthetic-key",
    )
    db.add(model)
    db.flush()
    flow = models.Flow(
        account_id=account.id,
        name=f"Repair {uuid.uuid4().hex[:6]}",
        ai_model_id=model.id,
        agent_type="codex",
        agent_config={
            "feedback": {
                "enabled": True,
                "debounce_seconds": 0,
                "trusted_reviewer_ids": ["preloop"],
            }
        },
        prompt_template="Repair this defect: {{trigger_event.payload.defect}}",
        trigger_event_source=source,
        trigger_event_types=["webhook"],
        git_clone_config={
            "enabled": True,
            "create_pull_request": create_pull_request,
            "repositories": repositories,
        },
        is_enabled=True,
    )
    db.add(flow)
    db.flush()
    return flow


def _execution(
    db: Session, flow: models.Flow, payload: Any = None, **details: Any
) -> models.FlowExecution:
    execution = models.FlowExecution(
        flow_id=flow.id,
        status="RUNNING",
        trigger_event_details={
            "source": "webhook",
            "type": "webhook",
            "account_id": str(flow.account_id),
            "payload": {"defect": "checkout-timeout"} if payload is None else payload,
            "_session_thread_id": str(uuid.uuid4()),
            "_model_routing": {
                "schema_version": 1,
                "agent_type": "codex",
                "ai_model_id": str(flow.ai_model_id),
            },
            **details,
        },
    )
    db.add(execution)
    db.commit()
    return execution


def _threads(db: Session, flow: models.Flow) -> list[models.FlowThread]:
    return db.query(models.FlowThread).filter_by(flow_id=flow.id).all()


@pytest.fixture
def configured(db_session: Session) -> SimpleNamespace:
    """A webhook flow that opens pull requests in its one repository."""
    account = _account(db_session)
    tracker, project = _project(db_session, account)
    flow = _flow(db_session, account, [_entry(tracker, project, branch="main")])
    return SimpleNamespace(account=account, tracker=tracker, project=project, flow=flow)


@pytest.mark.parametrize("source", ["webhook", "schedule", "manual"])
def test_pull_request_is_bound_to_the_configured_repository(
    db_session: Session, configured: SimpleNamespace, source: str
) -> None:
    execution = _execution(db_session, configured.flow, source=source)

    record_opened_pr(db_session, execution.id, PR_URL, BRANCH)

    (thread,) = _threads(db_session, configured.flow)
    assert thread.account_id == configured.account.id
    assert thread.tracker_id == configured.tracker.id
    assert (thread.provider, thread.repository_id) == ("github", "4242")
    assert (thread.pr_number, thread.branch) == ("7", BRANCH)
    assert str(thread.id) == execution.trigger_event_details["_session_thread_id"]
    # Not the word "webhook", which a continuation would look up as an id.
    assert "tracker_id" not in thread.context["trigger"]

    # The code host's own delivery now finds the thread.
    assert ingest_feedback(
        db_session,
        {
            "type": "pull_request_review",
            "source": "github",
            "account_id": str(configured.account.id),
            "tracker_id": str(configured.tracker.id),
            "payload": {
                "repository": {"id": 4242, "full_name": "example/shop"},
                "pull_request": {"number": 7},
            },
        },
    )


def test_gitlab_and_a_repository_url_without_a_project(db_session: Session) -> None:
    account = _account(db_session)
    tracker, _ = _project(
        db_session, account, slug="group/sub/shop", tracker_type="gitlab"
    )
    flow = _flow(
        db_session,
        account,
        [
            {
                "tracker_id": str(tracker.id),
                "repository_url": "https://gitlab.com/group/sub/shop.git",
            }
        ],
    )
    execution = _execution(db_session, flow)

    record_opened_pr(
        db_session,
        execution.id,
        "https://gitlab.com/group/sub/shop/-/merge_requests/3",
        BRANCH,
    )

    (thread,) = _threads(db_session, flow)
    assert (thread.provider, thread.repository_id) == ("gitlab", "4242")
    assert thread.pr_number == "3"


@pytest.mark.parametrize("shape", ["object", "list", "text issue"])
def test_payload_cannot_choose_the_repository_or_tracker(
    db_session: Session, configured: SimpleNamespace, shape: str
) -> None:
    """The sender's body names another synced repository; it is ignored."""
    other_tracker, other = _project(
        db_session, configured.account, slug="example/other", identifier="9999"
    )
    forged = {
        "source": "github",
        "tracker_id": str(other_tracker.id),
        "project_id": str(other.id),
        "account_id": str(uuid.uuid4()),
        "repository": {"id": 9999, "full_name": "example/other"},
        "project": {"id": 9999, "path_with_namespace": "example/other"},
        "issue": {"number": 1},
        "object_attributes": {"last_commit": {"id": "f" * 40}},
    }
    payload: Any = {"object": forged, "list": [forged]}.get(
        shape, {**forged, "issue": "a plain text"}
    )
    execution = _execution(db_session, configured.flow, payload)

    record_opened_pr(db_session, execution.id, PR_URL, BRANCH)

    (thread,) = _threads(db_session, configured.flow)
    assert thread.tracker_id == configured.tracker.id
    assert thread.repository_id == "4242"
    assert thread.context["repository"] == {}
    assert thread.context["original_issue"] == {}


@pytest.mark.parametrize(
    "pr_url",
    [
        "https://github.com/example/other/pull/7",
        # The same path and number on another host.
        "https://gitlab.com/example/shop/-/merge_requests/7",
        "https://github.example.com/example/shop/pull/7",
    ],
)
def test_a_pull_request_opened_elsewhere_is_not_bound(
    db_session: Session, configured: SimpleNamespace, pr_url: str
) -> None:
    """Its number would name another change in the configured repository."""
    execution = _execution(db_session, configured.flow)

    record_opened_pr(db_session, execution.id, pr_url, BRANCH)

    assert _threads(db_session, configured.flow) == []


@pytest.mark.parametrize(
    ("tracker_type", "tracker_url", "project_url", "pr_url"),
    [
        ("github", "https://api.github.com", None, PR_URL),
        ("github", None, None, PR_URL),
        (
            "github",
            "https://github.example.com/api/v3",
            None,
            "https://github.example.com/example/shop/pull/7",
        ),
        # Reached on an internal name, published under the public one.
        (
            "gitlab",
            "http://gitlab.internal:8080",
            "https://gitlab.example.com/example/shop",
            "https://gitlab.example.com/example/shop/-/merge_requests/7",
        ),
    ],
)
def test_the_web_address_of_the_tracker_or_project_is_accepted(
    db_session: Session,
    tracker_type: str,
    tracker_url: str | None,
    project_url: str | None,
    pr_url: str,
) -> None:
    account = _account(db_session)
    tracker, project = _project(db_session, account, tracker_type=tracker_type)
    tracker.url = tracker_url
    project.meta_data = {"url": project_url}
    flow = _flow(db_session, account, [_entry(tracker, project)])
    execution = _execution(db_session, flow)

    record_opened_pr(db_session, execution.id, pr_url, BRANCH)

    (thread,) = _threads(db_session, flow)
    assert thread.tracker_id == tracker.id


def test_repository_of_another_account_is_not_bound(db_session: Session) -> None:
    foreign_tracker, foreign = _project(db_session, _account(db_session))
    account = _account(db_session)
    own_tracker, _ = _project(db_session, account, slug="example/own", identifier="1")
    for entry in (
        _entry(foreign_tracker, foreign),
        _entry(own_tracker, foreign),
        {
            "tracker_id": str(foreign_tracker.id),
            "repository_url": "https://github.com/example/shop",
        },
    ):
        flow = _flow(db_session, account, [entry])
        execution = _execution(db_session, flow)

        record_opened_pr(db_session, execution.id, PR_URL, BRANCH)

        assert _threads(db_session, flow) == []


def _feedback_warnings(db: Session, flow: models.Flow) -> list[str]:
    return [
        warning["message"]
        for warning in flow_config_warnings(db, flow, account_id=flow.account_id)
        if warning["code"] == FEEDBACK_REPOSITORY_UNAVAILABLE
    ]


def test_warnings_say_when_feedback_cannot_work(db_session: Session) -> None:
    account = _account(db_session)
    tracker, project = _project(db_session, account)
    azure, board = _project(db_session, account, tracker_type="azure_devops")
    one = [_entry(tracker, project)]

    def warned(repositories: list[dict[str, Any]], **options: Any) -> str:
        flow = _flow(db_session, account, repositories, **options)
        return " ".join(_feedback_warnings(db_session, flow))

    assert "2 configured repositories" in warned(one * 2)
    assert "0 configured repositories" in warned([])
    assert "not synced" in warned([{"clone_path": "workspace"}])
    assert "does not open a pull request" in warned(one, create_pull_request=False)
    assert "supports GitHub" in warned([_entry(azure, board)])

    assert warned(one) == ""
    assert warned(one, source="schedule") == ""
    # The event names the repository of these.
    assert warned(one * 2, source=str(tracker.id)) == ""
    assert warned([], source="manual") == ""


def test_an_issue_tracker_flow_needs_a_repository_or_a_binding(
    db_session: Session,
) -> None:
    account = _account(db_session)
    tracker, project = _project(db_session, account)
    jira, board = _project(db_session, account, slug="SHOP", tracker_type="jira")
    binding = {"tracker_id": str(tracker.id), "repository": "example/shop"}

    def warned(**config: Any) -> str:
        flow = _flow(
            db_session, account, config.pop("repositories", []), source=str(jira.id)
        )
        flow.trigger_project_ids = config.pop("projects", None)
        flow.git_clone_config = {**flow.git_clone_config, **config}
        db_session.flush()
        return " ".join(_feedback_warnings(db_session, flow))

    unbound = "neither the flow nor a project it listens to"
    assert unbound in warned()
    assert unbound in warned(projects=[str(board.id)])
    # A binding to a repository that is not synced cannot carry feedback.
    assert unbound in warned(
        repository_bindings=[{**binding, "repository": "example/gone"}]
    )
    assert warned(repository_bindings=[binding]) == ""
    assert warned(repositories=[_entry(tracker, project)]) == ""

    board.settings = {"repository_bindings": [binding]}
    db_session.flush()
    assert warned() == ""
    assert warned(projects=[str(board.id)]) == ""
    assert unbound in warned(projects=[str(project.id)])


def test_no_warning_without_feedback(db_session: Session) -> None:
    flow = _flow(db_session, _account(db_session), [])
    flow.agent_config = {}
    db_session.flush()
    assert _feedback_warnings(db_session, flow) == []


def test_an_earlier_pull_request_can_be_adopted(
    db_session: Session, configured: SimpleNamespace
) -> None:
    execution = _execution(db_session, configured.flow)
    details = dict(execution.trigger_event_details)
    details.pop("_session_thread_id")
    execution.trigger_event_details = details
    execution.status = "SUCCEEDED"
    execution.result = {"pr_url": PR_URL, "pr_source_branch": BRANCH}
    db_session.commit()

    class Shared:
        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_: Any) -> None:
            return None

    with patch(
        "preloop.services.flow_continuation_adoption.get_session_factory",
        return_value=Shared,
    ):
        source = _load_source(
            configured.account.id, execution.id, pr_url=None, branch=None
        )

    assert source["tracker_id"] == configured.tracker.id
    assert source["repository_id"] == "4242"


def _git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Example",
            "-c",
            "user.email=dev@example.com",
            *arguments,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.asyncio
async def test_a_review_continues_the_published_branch(
    db_session: Session, configured: SimpleNamespace, tmp_path: Path
) -> None:
    """From the webhook run to the checkout and prompt of its continuation."""
    flow = configured.flow
    execution = _execution(
        db_session,
        flow,
        {
            "defect": "checkout-timeout",
            "repository": {"id": 9999, "full_name": "example/other"},
            "sha": "f" * 40,
        },
    )
    record_opened_pr(db_session, execution.id, PR_URL, BRANCH)
    session_id = str(uuid.uuid4())
    execution.status = "SUCCEEDED"
    execution.cli_session = {"agent_type": "codex", "session_id": session_id}
    db_session.commit()
    (thread,) = _threads(db_session, flow)

    # A review arrives and the scheduler reserves the continuation.
    provider = SimpleNamespace(
        read=AsyncMock(
            return_value=FeedbackState(
                "head",
                feedback=[
                    {
                        "event_key": "review:1",
                        "kind": "review",
                        "head_sha": "head",
                        "payload": {"body": "Handle the empty cart"},
                    }
                ],
            )
        )
    )
    now = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1)
    dispatched = AsyncMock()
    with (
        patch(
            "preloop.services.flow_feedback.FeedbackProvider.for_thread",
            AsyncMock(return_value=provider),
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
            return_value=True,
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.dispatch_execute", dispatched
        ),
    ):
        claims = dict(crud_flow_feedback.claim_due(db_session, now=now))
        await _reconcile(db_session, thread.id, claims[thread.id], now=now)
    db_session.refresh(thread)
    repair = db_session.get(models.FlowExecution, thread.active_execution_id)
    dispatched.assert_awaited_once_with(repair.id)
    details = repair.trigger_event_details

    # It resumes the agent's own conversation on the published branch.
    assert details["_resume"]["source_branch"] == BRANCH
    assert details["_resume"]["cli_session"]["session_id"] == session_id
    assert resolve_native_checkpoint(
        db_session,
        account_id=flow.account_id,
        flow_id=flow.id,
        execution_id=repair.id,
        resume=details["_resume"],
    ) == {"cold_handoff_authorized": True}

    # The checkout is the configured repository, whatever the sender named.
    orchestrator = FlowExecutionOrchestrator(
        db=db_session,
        flow_id=flow.id,
        trigger_event_data=details,
        nats_client=AsyncMock(),
    )
    orchestrator._get_flow_details()
    orchestrator.execution_log = repair
    clone = orchestrator._git_clone_config_for_trigger()
    (repository,) = clone["repositories"]
    assert repository["project_id"] == str(configured.project.id)
    assert repository["tracker_id"] == str(configured.tracker.id)

    # The template still gets the first payload, and the review follows it.
    prompt = await orchestrator._resolve_prompt()
    assert "checkout-timeout" in prompt
    assert "{{" not in prompt
    assert "Handle the empty cart" in prompt

    # The generated checkout starts from the published commit. The entry's
    # branch ("main") is only the base of the pull request.
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "base")
    _git(origin, "checkout", "-q", "-b", BRANCH)
    _git(origin, "commit", "-q", "--allow-empty", "-m", "published repair")
    published = _git(origin, "rev-parse", "HEAD")
    _git(origin, "checkout", "-q", "main")
    workspace = tmp_path / "workspace"
    agent = CodexAgent({})
    with patch.object(agent, "_resolve_repository_clone_url", return_value=str(origin)):
        block = agent._build_repository_clone_command_block(
            repo_config=repository,
            repo_index=0,
            execution_context={
                "trigger_event_data": details,
                "git_clone_config": clone,
                "_git_explicit_source_branch": BRANCH,
            },
            source_branch=BRANCH,
            target_branch=BRANCH,
            commit_sha=agent._extract_commit_sha_from_trigger(details),
            trigger_data=details,
            only_repository=True,
        )
    subprocess.run(
        ["bash", "-ec", "\n".join(block).replace("/workspace", str(workspace))],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    assert _git(workspace, "rev-parse", "HEAD") == published
    assert _git(workspace, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH


def _merge_request(**attributes: Any) -> dict[str, Any]:
    return {
        "object_kind": "merge_request",
        "project": {"id": 4242, "path_with_namespace": "example/shop"},
        "object_attributes": {"iid": 3, "title": "Cart", **attributes},
    }


@pytest.mark.parametrize("head", [{"last_commit": {"id": "f" * 40}}, {"sha": "f" * 40}])
def test_a_repair_of_a_merge_request_ignores_the_first_head(
    db_session: Session, head: dict[str, Any]
) -> None:
    """The stored event still names the commit the first run started from."""
    account = _account(db_session)
    tracker, project = _project(db_session, account, tracker_type="gitlab")
    entry = _entry(tracker, project, branch="main")
    flow = _flow(db_session, account, [entry], source=str(tracker.id))
    payload = _merge_request(**head)
    execution = _execution(
        db_session, flow, payload, source="gitlab", tracker_id=str(tracker.id)
    )
    record_opened_pr(
        db_session,
        execution.id,
        "https://gitlab.com/example/shop/-/merge_requests/7",
        BRANCH,
    )
    (thread,) = _threads(db_session, flow)
    agent = CodexAgent({})
    # The event itself does check out its commit.
    first = execution.trigger_event_details
    assert agent._extract_commit_sha_from_trigger(first) == "f" * 40

    repair = _repair_event(thread, execution, FeedbackState("head"), [])

    assert repair["payload"]["object_attributes"] == payload["object_attributes"]
    assert agent._extract_commit_sha_from_trigger(repair) is None
    source = agent._repository_source_branch(
        entry, 0, None, repair, only_repository=True
    )
    assert source == BRANCH

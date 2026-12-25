"""New flow, from a read-only draft to the first non-skipped event."""

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_flow,
    crud_flow_execution,
    flow_creation,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services import check_suggestion
from preloop.services import flow_creation as creation
from tests.endpoints.test_review_setup import _project, _tracker

ROOT = "/api/v1/flows/creation"
PRESETS_DIR = Path(__file__).resolve().parents[2] / "presets"


@pytest.fixture
def draft(db_session: Session, test_user: models.User) -> dict[str, Any]:
    """Start blank with no hosted model."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    account.primary_user_id = test_user.id
    db_session.flush()
    return dict(
        name="Check changes",
        trigger_event_source="manual",
        trigger_event_types=[],
        agent_config={},
        agent_type="opencode",
        prompt_template="Check the changes",
        is_enabled=False,
    )


def test_blank_idempotency(
    client: TestClient,
    draft: dict[str, Any],
    test_user: models.User,
    db_session: Session,
) -> None:
    """A lost response, retry and reload find one paused flow."""
    preview = client.post(ROOT + "/preview", json=draft)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["requirements"] and not plan["blockers"]
    assert not crud_flow.get_by_name_and_account(
        db_session, draft["name"], test_user.account_id
    )
    request = str(uuid4())
    body = dict(request_id=request, plan_digest=plan["plan_digest"], flow=draft)
    first = client.post(ROOT, json=body)
    assert first.status_code == 200, first.text
    assert client.post(ROOT, json=body).json() == first.json()
    assert client.get(ROOT + "/" + request).json() == first.json()
    assert not first.json()["enabled"]
    assert first.json()["first_execution_id"] is None
    draft["name"] = "Another draft"
    assert client.post(ROOT, json=body).status_code == 409


def test_tracker_scope(
    client: TestClient,
    draft: dict[str, Any],
    test_user: models.User,
    db_session: Session,
) -> None:
    """Only explicit visible projects and events from this tracker qualify."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    draft.update(
        trigger_event_source=str(tracker.id),
        trigger_event_types=["issue_opened"],
        trigger_organization_id=str(project.organization_id),
    )
    assert client.post(ROOT + "/preview", json=draft).status_code == 422
    draft["trigger_project_ids"] = [str(project.id)]
    result = client.post(ROOT + "/preview", json=draft)
    assert result.status_code == 200, result.text
    assert result.json()["repositories"] == [project.slug]
    draft["trigger_event_types"] = ["merge_request_opened"]
    assert client.post(ROOT + "/preview", json=draft).status_code == 422
    draft["trigger_event_types"] = ["issue_opened"]
    draft["trigger_project_ids"] = [str(uuid4())]
    assert client.post(ROOT + "/preview", json=draft).status_code == 422


@pytest.fixture
def model(db_session: Session, test_user: models.User) -> models.AIModel:
    """An account model with explicit prices. No provider connection."""
    return crud_ai_model.create(
        db_session,
        obj_in=dict(
            name="Example model",
            provider_name="openai",
            model_identifier="synthetic",
            meta_data={
                "pricing": {"input_price_per_1k": 0.001, "output_price_per_1k": 0.002}
            },
            account_id=test_user.account_id,
        ),
    )


def test_schedule_and_receipt(
    client: TestClient,
    draft: dict[str, Any],
    model: models.AIModel,
    db_session: Session,
    test_viewer_user: models.User,
) -> None:
    """Revalidate the schedule and bind the receipt to its author and first run."""
    draft.update(
        trigger_event_source="schedule",
        is_enabled=True,
        ai_model_id=str(model.id),
        schedule_config=dict(
            type="cron", expr="0 9 * * 1", timezone="Invalid/Zone", payload={"days": 7}
        ),
    )
    assert client.post(ROOT + "/preview", json=draft).status_code == 422
    draft["schedule_config"]["timezone"] = "Europe/Paris"
    plan = client.post(ROOT + "/preview", json=draft).json()
    assert plan["trigger"].count("Europe/Paris") == 1
    assert not plan["blockers"]
    assert plan["price"]["input_per_1m"] == 1
    request = uuid4()
    body = dict(request_id=str(request), plan_digest=plan["plan_digest"], flow=draft)
    saved = client.post(ROOT, json=body)
    assert saved.status_code == 200, saved.text
    flow_id = UUID(saved.json()["flow_id"])
    assert not flow_creation.receipt(db_session, test_viewer_user, request)
    url = ROOT + "/" + str(request)
    for status in ("SKIPPED", "RUNNING"):
        run = crud_flow_execution.create(
            db_session,
            obj_in=FlowExecutionCreate.model_validate(
                dict(
                    flow_id=flow_id,
                    status=status,
                    trigger_event_details={"source": "schedule"},
                )
            ),
        )
        db_session.flush()
        assert client.get(url).json()["first_execution_id"] == (
            None if status == "SKIPPED" else str(run.id)
        )
    assert client.post(ROOT, json=body).json()["first_execution_id"] == str(run.id)


def test_preview_rechecks_live_permissions(
    client: TestClient,
    draft: dict[str, Any],
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not leak amounts or save after an access change even with a valid plan."""
    draft["ai_model_id"] = str(model.id)
    request = str(uuid4())
    plan = client.post(ROOT + "/preview", json=draft).json()
    body = dict(request_id=request, flow=draft, plan_digest=plan["plan_digest"])
    denied = {"view_cost", "view_policies"}
    monkeypatch.setattr(
        creation, "holds_permission", lambda db, user, right: right not in denied
    )
    changed = client.post(ROOT + "/preview", json=draft).json()
    assert changed["price"] is None and not changed["samples"] and changed["unknowns"]
    assert client.post(ROOT, json=body).status_code == 409
    assert client.get(ROOT + "/" + request).status_code == 404
    denied.add("view_ai_models")
    assert client.post(ROOT, json=body).status_code == 403
    denied.clear()
    denied.add("create_flows")
    assert client.post(ROOT, json=body).status_code == 403
    denied.clear()
    assert client.post(ROOT, json=body).status_code == 200
    denied.add("view_flows")
    assert client.get(ROOT + "/" + request).status_code == 403


def test_enabled_requires_runtime_and_chat(
    client: TestClient, draft: dict[str, Any]
) -> None:
    """No implicit launch on missing models, disconnected chat or absent pools."""
    draft.pop("is_enabled")
    assert client.post(ROOT + "/preview", json=draft).status_code == 422
    draft.update(is_enabled=True)
    scenarios: list[tuple[dict[str, Any], str]] = [
        ({}, "model"),
        (dict(runner_pool="missing"), "private runner"),
        (
            dict(
                trigger_event_source="chat",
                trigger_event_types=["chat_question"],
                chat_alias="helpdesk",
            ),
            "chat",
        ),
    ]
    for fields, missing in scenarios:
        flow = {**draft, **fields}
        plan = client.post(ROOT + "/preview", json=flow).json()
        assert any(missing in message for message in plan["blockers"])
        body = dict(request_id=str(uuid4()), flow=flow, plan_digest=plan["plan_digest"])
        assert client.post(ROOT, json=body).status_code == 422
        assert client.get(ROOT + "/" + body["request_id"]).status_code == 404


def test_real_draft_access(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Read, write and boundary samples use the proposed runtime and tracker."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    draft.update(
        trigger_event_source=str(tracker.id),
        trigger_event_types=["pull_request_opened"],
        trigger_project_ids=[str(project.id)],
        trigger_organization_id=str(project.organization_id),
        allowed_mcp_servers=["preloop-mcp"],
        allowed_mcp_tools=[
            dict(server_name="preloop-mcp", tool_name=name)
            for name in ("get_pull_request", "update_pull_request")
        ],
    )
    plan = client.post(ROOT + "/preview", json=draft).json()
    rows = plan["samples"]
    assert [row["reason"] for row in rows] == ["read", "write", "outside"], plan[
        "unknowns"
    ]
    for row in rows:
        result = row["preview"]
        assert result["scope"] == "proposed"
        assert result["credential"]["upstream"]["auth_type"] == "tracker"
        assert not result.get("assignments")
    assert rows[-1]["preview"]["outcome"] == "blocked"
    assert not crud_flow.get_by_name_and_account(
        db_session, draft["name"], test_user.account_id
    )


def test_paged_presets(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Page and count independently without exposing prompt or connection data."""
    # The shipped global presets are visible to every account, and one of them
    # mentions "sampled", so search for a token no shipped preset contains.
    for i in range(53):
        crud_flow.create(
            db=db_session,
            flow_in=FlowCreate(
                name=f"Pagefixture {i:02}",
                trigger_event_source=None,
                trigger_event_types=["issue_opened"],
                prompt_template="Review",
                agent_config={},
                is_preset=True,
            ),
            account_id=test_user.account_id,
            commit=False,
        )
    db_session.flush()
    url = "/api/v1/flows/new/choices?kind=preset&search=pagefixture"
    assert client.get(url + "&count_only=true").json() == {"matched": 53}
    first = client.get(url).json()["items"]
    last = client.get(url + "&offset=50").json()["items"]
    assert len(first) == 50 and len(last) == 3
    assert len({row["id"] for row in first + last}) == 53
    assert all("prompt_template" not in row for row in first + last)
    assert first[0]["prerequisite"] == "Connect a compatible tracker"
    _project(db_session, _tracker(db_session, test_user, "github"))
    assert (
        client.get(url)
        .json()["items"][0]["prerequisite"]
        .startswith("Tracker connected")
    )
    assert client.get(url + "%2052&count_only=true").json() == {"matched": 1}


def test_no_hosted_minutes(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
) -> None:
    """A missing hosted allowance requires a compatible runtime or pausing."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    monkeypatch.setattr(account, "hosted_minutes_remaining", 0, raising=False)
    db_session.flush()
    draft.update(runner_pool="server", ai_model_id=str(model.id), is_enabled=True)
    plan = client.post(ROOT + "/preview", json=draft).json()
    assert any("private pool" in item for item in plan["blockers"])
    draft.update(is_enabled=False)
    paused = client.post(ROOT + "/preview", json=draft).json()
    assert paused["requirements"] == plan["requirements"] and not paused["blockers"]


@pytest.mark.parametrize(
    ("hosted", "runner"),
    [(True, "Hosted fallback"), (False, "This installation")],
)
def test_server_fallback_shows_the_model_it_runs(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    draft: dict[str, Any],
    model: models.AIModel,
    hosted: bool,
    runner: str,
) -> None:
    """The preview names the fallback's model and price on every edition."""
    monkeypatch.setattr(creation, "is_hosted_instance", lambda: hosted)
    monkeypatch.setattr(
        creation.runner_service,
        "resolve_fallback_server_model",
        lambda _db, *, account_id, wanted: model if wanted == "synthetic" else None,
    )
    draft["agent_type"] = "claude_code"
    draft["agent_config"] = {
        "harness": "claude_code",
        "harness_fallback": "fallback_server",
        "fallback_model_identifier": "synthetic",
    }
    result = client.post(ROOT + "/preview", json=draft)
    assert result.status_code == 200, result.text
    plan = result.json()
    assert (plan["runner"], plan["model"]) == (runner, "Example model")
    assert plan["price"]


def test_preset_copy_and_hidden_settings(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """An account copy replaces its source and cannot inherit a hidden webhook."""
    original = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate.model_validate(
            dict(**draft, is_preset=True, webhook_config={"dedupe_path": "$.item"})
        ),
        account_id=None,
        commit=False,
    )
    copy = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate.model_validate(
            {
                **draft,
                "is_preset": True,
                "name": "Saved version",
                "source_preset_id": original.id,
            }
        ),
        account_id=test_user.account_id,
        commit=False,
    )
    rows = client.get("/api/v1/flows/new/choices?kind=preset").json()["items"]
    assert all(row["id"] != str(original.id) for row in rows)
    assert (
        next(row for row in rows if row["id"] == str(copy.id))["origin"]
        == original.name
    )
    draft.update(name="New version", source_preset_id=str(original.id))
    plan = client.post(ROOT + "/preview", json=draft).json()
    request = dict(request_id=str(uuid4()), flow=draft, plan_digest=plan["plan_digest"])
    result = client.post(ROOT, json=request)
    assert result.status_code == 200, result.text
    flow = crud_flow.get(db=db_session, id=result.json()["flow_id"])
    assert flow and not flow.webhook_config
    assert str(flow.source_preset_id) == draft["source_preset_id"]
    assert flow.trigger_event_source == "manual"


@pytest.fixture
def implementation(draft: dict[str, Any]) -> dict[str, Any]:
    """A paused draft with the shipped implementation preset's gate."""
    preset = yaml.safe_load(
        (PRESETS_DIR / "011-automated-issue-implementation.yaml").read_text()
    )
    clone = preset["git_clone_config"]
    return {
        **draft,
        "git_clone_config": {"enabled": True, "verification": clone["verification"]},
    }


def test_unchecked_repository_needs_a_command_or_an_explicit_choice(
    client: TestClient, implementation: dict[str, Any], db_session: Session
) -> None:
    """The preset's placeholder check cannot be saved unread, even paused."""
    plan = client.post(ROOT + "/preview", json=implementation).json()
    assert plan["checks_required"] is True
    assert plan["blockers"] == [creation.CHECKS_REQUIRED]
    body = dict(
        request_id=str(uuid4()), plan_digest=plan["plan_digest"], flow=implementation
    )
    refused = client.post(ROOT, json=body)
    assert refused.status_code == 422
    assert refused.json()["detail"] == creation.CHECKS_REQUIRED

    policy = implementation["git_clone_config"]["verification"]
    docs = {**policy, "docs_only": True}
    command = {
        "id": "repository-tests",
        "command": "npm ci && npm test",
        "reason": "Repository tests",
    }
    checked = {**policy, "profile": {**policy["profile"], "unknown_default": [command]}}
    for index, choice in enumerate((docs, checked)):
        flow = {
            **implementation,
            "name": f"Implement tickets {index}",
            "git_clone_config": {"enabled": True, "verification": choice},
        }
        plan = client.post(ROOT + "/preview", json=flow).json()
        assert plan["checks_required"] is False and not plan["blockers"]
        saved = client.post(
            ROOT,
            json=dict(
                request_id=str(uuid4()), plan_digest=plan["plan_digest"], flow=flow
            ),
        )
        assert saved.status_code == 200, saved.text
        row = crud_flow.get(db=db_session, id=UUID(saved.json()["flow_id"]))
        assert row
        stored = row.git_clone_config["verification"]
        assert stored["docs_only"] is (choice is docs)


def test_check_suggestion_reads_the_bound_repository(
    client: TestClient,
    implementation: dict[str, Any],
    test_user: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    """A Jira flow gets a suggestion from the repository bound to its project."""
    jira = _project(db_session, _tracker(db_session, test_user, "jira"), "APP")
    repository = _project(
        db_session, _tracker(db_session, test_user, "bitbucket"), "app"
    )
    repository.meta_data = {"default_branch": "main"}
    db_session.flush()
    reads: list[str] = []

    class Forge:
        async def conditional_get(self, path: str, etag: str | None) -> Any:
            reads.append(path)
            rows = [{"path": "README.md"}, {"path": "package-lock.json"}]
            return SimpleNamespace(body={"values": rows})

    async def connect(tracker_type: str, *args: Any, **kwargs: Any) -> Forge:
        assert tracker_type == "bitbucket"
        return Forge()

    loop_threads: set[int] = set()
    query_threads: set[int] = set()
    suggest = check_suggestion.suggest

    async def on_loop(*args: Any) -> dict[str, str | None]:
        loop_threads.add(threading.get_ident())
        return await suggest(*args)

    def on_query(*args: Any) -> None:
        query_threads.add(threading.get_ident())

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", on_query)
    request.addfinalizer(
        lambda: event.remove(engine, "before_cursor_execute", on_query)
    )
    monkeypatch.setattr(check_suggestion, "suggest", on_loop)
    monkeypatch.setattr(check_suggestion, "create_tracker_client", connect)
    flow = {
        **implementation,
        "trigger_event_source": str(jira.organization.tracker_id),
        "trigger_event_types": ["issue_labeled"],
        "trigger_organization_id": str(jira.organization_id),
        "trigger_project_ids": [str(jira.id)],
    }
    unbound = client.post(ROOT + "/check-suggestion", json=flow)
    assert unbound.status_code == 200, unbound.text
    assert unbound.json()["repository"] is None and not reads

    jira.settings = {
        "repository_bindings": [
            {
                "tracker_id": str(repository.organization.tracker_id),
                "repository": repository.slug,
            }
        ]
    }
    db_session.flush()
    found = client.post(ROOT + "/check-suggestion", json=flow)
    assert found.json() == {
        "repository": repository.slug,
        "command": "npm ci && npm test",
        "detected_from": "package-lock.json",
    }
    assert reads == [f"/repositories/{repository.slug}/src/main/?pagelen=100"]
    # A query on the event loop would stall every other request.
    assert loop_threads and query_threads
    assert loop_threads.isdisjoint(query_threads)


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["package.json", "pnpm-lock.yaml"], "pnpm-lock.yaml"),
        (["Makefile", "go.mod"], "go.mod"),
        (["App.sln", "README.md"], "App.sln"),
        (["README.md"], None),
    ],
)
def test_check_command_is_derived_from_root_files(
    names: list[str], expected: str | None
) -> None:
    """The most specific file decides; an unknown repository gets nothing."""
    found = check_suggestion.command_for(names)
    assert (found[1] if found else None) == expected

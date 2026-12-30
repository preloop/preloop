"""Edit flow review step: changed fields, repositories and draft access (#3260).

The review is read only: it validates the draft like a save, compares it
with the stored flow, and decides sample calls for the draft's tools with the
same evaluator the access preview uses. Real database, synthetic fixtures.
"""

import uuid
from typing import Any, cast
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_audit_log,
    crud_flow,
    crud_organization,
    crud_project,
    crud_tracker,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.tracker import TrackerCreate
from preloop.services.flow_edit_preview import (
    HIDDEN,
    changed_fields,
    choose_flow_samples,
    tool_names,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")


def _project(db_session: Session, account_id: Any, name: str) -> Any:
    suffix = uuid.uuid4().hex[:6]
    tracker = crud_tracker.create(
        db_session,
        obj_in=TrackerCreate(
            name=f"tracker {suffix}",
            tracker_type="github",  # type: ignore[arg-type]
            url="https://example.com",
            api_key="synthetic",
            account_id=account_id,
            is_active=True,
        ).model_dump(),
    )
    org = crud_organization.create(
        db_session,
        obj_in={
            "name": "example",
            "identifier": f"example-{suffix}",
            "tracker_id": tracker.id,
            "is_active": True,
        },
    )
    project = crud_project.create(
        db_session,
        obj_in={
            "name": name,
            "identifier": f"{name}-{suffix}",
            "slug": f"example/{name}",
            "organization_id": org.id,
            "is_active": True,
        },
    )
    db_session.flush()
    return project


@pytest.fixture
def flow(db_session: Session, test_user: models.User) -> models.Flow:
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    account.primary_user_id = test_user.id
    row = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=f"Reviewer {uuid.uuid4().hex[:6]}",
            prompt_template="review the pull request",
            agent_type="codex",
            agent_config={"max_turns": 20, "execution_path": "ephemeral"},
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[{"name": "get_pull_request"}, {"name": "add_comment"}],
            trigger_event_source="webhook",
            trigger_event_types=["webhook"],
        ),
        account_id=test_user.account_id,
    )
    db_session.flush()
    return row


def _preview(
    client: TestClient,
    flow: models.Flow,
    changes: dict[str, Any],
    revision: int | None = None,
) -> Any:
    headers = {}
    if revision is not None:
        headers["If-Match"] = f'"{revision}"'
    return client.post(
        f"/api/v1/flows/{flow.id}/edit-preview",
        json={"changes": changes},
        headers=headers,
    )


def test_prompt_and_model_change_lists_the_fields_and_writes_nothing(
    client: TestClient, db_session: Session, flow: models.Flow
) -> None:
    revision = cast(int, flow.config_revision)
    audits = db_session.query(models.AuditLog).count()

    response = _preview(
        client, flow, {"prompt_template": "review carefully"}, revision=revision
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revision"] == revision
    assert body["changes"] == [
        {
            "field": "prompt_template",
            "before": "review the pull request",
            "after": "review carefully",
            "kind": "changed",
        }
    ]
    assert body["access_changed"] is False
    assert body["samples"] == []
    db_session.refresh(flow)
    assert flow.prompt_template == "review the pull request"
    assert flow.config_revision == revision
    assert db_session.query(models.AuditLog).count() == audits
    assert crud_audit_log is not None


def test_stale_revision_is_refused_so_the_person_compares_again(
    client: TestClient, db_session: Session, flow: models.Flow
) -> None:
    response = _preview(
        client,
        flow,
        {"ai_model_id": None, "prompt_template": "x"},
        revision=cast(int, flow.config_revision or 0) + 5,
    )

    assert response.status_code == 412


def test_a_nested_key_the_draft_drops_is_shown_as_removed(
    client: TestClient, flow: models.Flow
) -> None:
    response = _preview(client, flow, {"agent_config": {"max_turns": 30}})

    assert response.status_code == 200, response.text
    changes = {c["field"]: c for c in response.json()["changes"]}
    assert changes["agent_config.max_turns"]["after"] == 30
    assert changes["agent_config.execution_path"]["kind"] == "removed"


def test_secret_values_never_leave_the_server() -> None:
    class Stored:
        webhook_config = {"webhook_secret": "s3cret-old", "mode": "a"}
        custom_commands = {"enabled": True, "commands": ["make"]}

    changes = changed_fields(
        Stored(),
        {
            "webhook_config": {"webhook_secret": "s3cret-new", "mode": "b"},
            "custom_commands": {"enabled": True, "commands": ["make test"]},
        },
    )

    text = repr(changes)
    assert "s3cret" not in text
    assert "make test" not in text
    by_field = {c.field: c for c in changes}
    assert by_field["webhook_config.webhook_secret"].after == HIDDEN
    assert by_field["custom_commands"].after == HIDDEN


@pytest.mark.parametrize(
    "replacement", [None, "synthetic-new-signing-secret-0123456789"]
)
def test_signing_secret_change_is_reported_without_its_value(
    client: TestClient,
    db_session: Session,
    flow: models.Flow,
    replacement: str | None,
) -> None:
    """Rotating or clearing the delivery signing key never reveals it (#1415)."""
    stored = "synthetic-old-signing-secret-0123456789"
    flow.webhook_config = {**(flow.webhook_config or {}), "signing_secret": stored}
    db_session.flush()

    response = _preview(
        client, flow, {"webhook_config": {"signing_secret": replacement}}
    )

    assert response.status_code == 200, response.text
    assert "signing-secret-0123456789" not in response.text
    changes = {c["field"]: c for c in response.json()["changes"]}
    assert changes["webhook_config.signing_secret"]["before"] == HIDDEN
    assert changes["webhook_config.signing_secret"]["after"] == (
        HIDDEN if replacement else None
    )


def test_an_omitted_secret_is_kept_by_the_server_and_not_reported() -> None:
    class Stored:
        webhook_config = {"webhook_secret": "kept", "mode": "a"}

    changes = changed_fields(Stored(), {"webhook_config": {"mode": "a"}})

    assert changes == []


def test_affected_repositories_name_added_and_removed_projects(
    client: TestClient, db_session: Session, test_user: models.User, flow: models.Flow
) -> None:
    kept = _project(db_session, test_user.account_id, "api")
    gone = _project(db_session, test_user.account_id, "web")
    added = _project(db_session, test_user.account_id, "docs")
    flow.trigger_project_ids = [str(kept.id), str(gone.id)]  # type: ignore[assignment]
    db_session.flush()

    response = _preview(
        client, flow, {"trigger_project_ids": [str(kept.id), str(added.id)]}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["repository_total"] == 3
    assert [(r["name"], r["change"]) for r in body["repositories"]] == [
        ("example/docs", "added"),
        ("example/web", "removed"),
        ("example/api", "kept"),
    ]


def test_another_accounts_project_is_never_named(
    client: TestClient, db_session: Session, flow: models.Flow
) -> None:
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    foreign = _project(db_session, other.id, "private")

    response = _preview(client, flow, {"trigger_project_ids": [str(foreign.id)]})

    names = [r["name"] for r in response.json().get("repositories", [])]
    assert "example/private" not in names


def test_tool_change_decides_samples_for_the_draft_with_the_evaluator(
    client: TestClient, flow: models.Flow
) -> None:
    response = _preview(
        client,
        flow,
        {
            "allowed_mcp_tools": [
                {"name": "get_pull_request"},
                {"name": "propose_flow_change"},
            ]
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["access_changed"] is True
    samples = {s["tool_name"]: s for s in body["samples"]}
    assert 0 < len(body["samples"]) <= 5
    # A tool the draft removes is shown at the edge, refused by the run's list.
    removed = samples["add_comment"]
    assert removed["reason"] == "outside"
    assert removed["preview"]["outcome"] == "blocked"
    assert removed["preview"]["controlling"]["key"] == "flow_tools"
    # A default-off built-in the draft lists is not refused as disabled: a
    # flow run's allow-list opts into it, as at the gateway.
    proposed = samples["propose_flow_change"]["preview"]["stages"]
    assert {s["key"]: s["outcome"] for s in proposed}["enabled"] == "pass"
    kept = samples["get_pull_request"]
    stages = {s["key"]: s["outcome"] for s in kept["preview"]["stages"]}
    assert stages["flow_tools"] == "pass"
    assert kept["preview"]["scope"] == "proposed"


def test_preview_needs_edit_rights(client: TestClient, flow: models.Flow) -> None:
    from fastapi import HTTPException

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise HTTPException(403, "Insufficient permissions. Required: edit_flows")

    with patch("preloop.api.endpoints.flows.ensure_permission_in_oss", refuse):
        response = _preview(client, flow, {"prompt_template": "x"})

    assert response.status_code == 403


def test_preview_runs_the_same_validation_as_a_save(
    client: TestClient, flow: models.Flow
) -> None:
    response = _preview(
        client, flow, {"schedule_config": {"type": "cron", "expr": "* * * * *"}}
    )

    assert response.status_code in (400, 422)


def test_unknown_flow_is_not_found(client: TestClient) -> None:
    response = client.post(
        f"/api/v1/flows/{uuid.uuid4()}/edit-preview",
        json={"changes": {"prompt_template": "x"}},
    )

    assert response.status_code == 404


def test_sample_order_follows_recent_rule_read_write_then_outside() -> None:
    picks = choose_flow_samples(
        recent=["search_issues"],
        rule_names=["add_comment"],
        before=["search_issues", "add_comment", "update_issue"],
        after=["search_issues", "add_comment", "get_issue", "create_issue"],
        reviewing=False,
        known={
            "search_issues",
            "add_comment",
            "update_issue",
            "get_issue",
            "create_issue",
        },
    )

    assert picks == [
        ("search_issues", "recent"),
        ("add_comment", "rule"),
        ("get_issue", "read"),
        ("create_issue", "write"),
        ("update_issue", "outside"),
    ]


def test_reviewer_samples_read_the_diff_post_and_propose() -> None:
    picks = choose_flow_samples(
        recent=[],
        rule_names=[],
        before=["get_pull_request", "add_comment"],
        after=["get_pull_request", "add_comment", "propose_flow_change"],
        reviewing=True,
        known={"get_pull_request", "add_comment", "propose_flow_change", "x"},
    )

    assert [name for name, _ in picks[:3]] == [
        "get_pull_request",
        "add_comment",
        "propose_flow_change",
    ]
    assert len(picks) <= 5


def test_tool_names_read_strings_and_both_dict_spellings() -> None:
    assert tool_names(["a", {"name": "b"}, {"tool_name": "c"}, {"x": 1}, "a"]) == [
        "a",
        "b",
        "c",
    ]


def test_review_intersects_execution_owner_limits(
    client: TestClient, db_session: Session, flow: models.Flow, test_user: models.User
) -> None:
    """Explicit run tools cannot widen the owner's effective tool set."""
    from preloop.models.crud import tool_sets

    limited = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Restricted",
        slug="restricted",
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )
    tool_sets.bind_principal(
        db_session, test_user.account_id, "users", test_user.id, limited.id
    )
    response = _preview(
        client,
        flow,
        {"allowed_mcp_tools": [{"name": "get_pull_request"}]},
        revision=cast(int, flow.config_revision),
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    examples = {s["tool_name"]: s["preview"] for s in response.json()["samples"]}
    result = examples["get_pull_request"]
    assert result["scope"] == "proposed" and result["outcome"] == "blocked"
    stages = {s["key"]: s["outcome"] for s in result["stages"]}
    assert stages["flow_tools"] == "pass" and stages["tool_set"] == "block"


def test_preview_does_not_authorize_later_save(
    client: TestClient, flow: models.Flow, db_session: Session
) -> None:
    """Recheck visibility under the write lock even after a successful review."""
    from preloop.api.endpoints import flows

    change = {"prompt_template": "Proposed"}
    revision = cast(int, flow.config_revision)
    assert _preview(client, flow, change, revision=revision).is_success
    with patch.object(flows, "filter_viewable", return_value=[]):
        response = client.put(
            f"/api/v1/flows/{flow.id}",
            json=change,
            headers={"If-Match": f'"{revision}"'},
        )
    assert response.status_code == 404
    db_session.refresh(flow)
    assert flow.prompt_template != "Proposed" and flow.config_revision == revision


def test_flow_case_summary_and_visibility(
    client: TestClient, flow: models.Flow, db_session: Session, test_user: models.User
) -> None:
    """Count runs independently of the page, excluding skips and hiding cost."""
    from datetime import UTC, datetime, timedelta

    from preloop.services import work_selection
    from tests.endpoints.test_flow_execution_totals import _gateway_row
    from tests.endpoints.test_review_setup import _attempt

    start = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    for i, status in enumerate(["SKIPPED", "FAILED", "SUCCEEDED"]):
        run = _attempt(db_session, str(flow.id), status)
        run.start_time = start + timedelta(minutes=i)
        if status == "FAILED":
            first = run.id
    _gateway_row(db_session, test_user, run.id, 0.04, flow_id=flow.id)
    _gateway_row(db_session, test_user, run.id, None, flow_id=flow.id)
    db_session.flush()
    url = f"/api/v1/flows/{flow.id}"
    stats = client.get(url).json()["execution_stats"]
    assert stats["first_execution_id"] == str(first)
    assert stats["runs"] == 2 and stats["failed"] == 1
    assert stats["unpriced_requests"] == 1
    cases = f"/api/v1/flows/executions?flow_id={flow.id}&limit=1"
    result = client.get(cases)
    assert result.headers["X-Total-Count"] == "3"
    assert result.json()[0]["id"] == str(run.id)
    assert result.json()[0]["cost_is_partial"]
    with patch.object(work_selection, "holds_permission", return_value=False):
        assert client.get(url).json()["execution_stats"]["estimated_cost"] is None
        assert client.get(cases).json()[0]["estimated_cost"] is None
        assert client.get(url + "/review-cost").status_code == 403


def test_case_estimate_is_not_a_metered_flow_total(
    client: TestClient, flow: models.Flow, db_session: Session, test_user: models.User
) -> None:
    """A missing gateway total is distinct from a genuinely free call."""
    from tests.endpoints.test_flow_execution_totals import _gateway_row
    from tests.endpoints.test_review_setup import _attempt

    run = _attempt(db_session, str(flow.id), "SUCCEEDED")
    run.estimated_cost = 0.25
    db_session.flush()
    url = f"/api/v1/flows/{flow.id}"
    assert client.get(url).json()["execution_stats"]["estimated_cost"] is None
    _gateway_row(db_session, test_user, run.id, None, flow_id=flow.id)
    db_session.flush()
    assert client.get(url).json()["execution_stats"]["estimated_cost"] is None
    _gateway_row(db_session, test_user, run.id, 0.0, flow_id=flow.id)
    db_session.flush()
    stats = client.get(url).json()["execution_stats"]
    assert stats["estimated_cost"] == 0 and stats["unpriced_requests"] == 1


def test_checkout_defaults_and_explicit_changes(
    client: TestClient, flow: models.Flow, db_session: Session
) -> None:
    """A default filled on read is not an edit, while disabling a setting is."""
    flow.git_clone_config = {"enabled": False, "source_branch": None}
    db_session.flush()
    detail = client.get(f"/api/v1/flows/{flow.id}").json()
    checkout = detail["git_clone_config"]
    assert checkout["ci_project_selection"] is False
    response = _preview(client, flow, {"git_clone_config": checkout})
    assert response.status_code == 200
    assert response.json()["changes"] == []
    flow.git_clone_config = {"enabled": False, "ci_project_selection": True}
    changes = changed_fields(
        flow, {"git_clone_config": {"enabled": False, "ci_project_selection": False}}
    )
    assert [(c.field, c.before, c.after) for c in changes] == [
        ("git_clone_config.ci_project_selection", True, False)
    ]
    assert changed_fields(flow, {"git_clone_config": {"enabled": False}})


def test_activity_count_only_and_ledger_presence(
    client: TestClient, flow: models.Flow, db_session: Session
) -> None:
    """The count uses the row filters and CI presence needs no document read."""
    from preloop.models.crud import crud_flow_execution
    from tests.endpoints.test_review_setup import _attempt

    url = f"/api/v1/flows/{flow.id}"
    from preloop.models.crud import flow_state
    from preloop.services.ci_health.ledger import LEDGER_KEY

    assert client.get(url).json()["execution_stats"]["has_ci_health"] is False
    flow_state.put_state(
        db_session,
        account_id=flow.account_id,
        flow_id=flow.id,
        key=LEDGER_KEY,
        value={},
        commit=False,
    )
    assert client.get(url).json()["execution_stats"]["has_ci_health"] is True
    _attempt(db_session, str(flow.id), "FAILED")
    _attempt(db_session, str(flow.id))
    cases = f"/api/v1/flows/executions?flow_id={flow.id}&status=FAILED"
    with patch.object(crud_flow_execution, "get_multi", side_effect=AssertionError):
        count = client.get(cases + "&part=count")
    assert count.json() == []
    assert count.headers["X-Total-Count"] == "1"
    with patch.object(crud_flow_execution, "count", side_effect=AssertionError):
        page = client.get(cases + "&part=page")
    assert len(page.json()) == 1 and page.json()[0]["status"] == "FAILED"
    assert "X-Total-Count" not in page.headers


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_budget", 0.70),
        ("max_iterations", 12),
        ("max_total_tokens", 5000),
        ("timeout_seconds", 600),
        ("approval_window_seconds", 900),
    ],
)
def test_numeric_edit_preview_and_conditional_save(
    client: TestClient, flow: models.Flow, field: str, value: float
) -> None:
    """Preview and save just one field without replacing unrelated settings."""
    path = f"/api/v1/flows/{flow.id}"
    initial = {
        "max_budget": 50,
        "max_iterations": 20,
        "max_total_tokens": 10000,
        "timeout_seconds": 300,
        "approval_window_seconds": 1200,
    }
    hidden = "max_consecutive_identical_upstream_failures"
    config = {**flow.agent_config, "limits": {hidden: 7}}
    setup = client.put(path, json={**initial, "agent_config": config})
    assert setup.status_code == 200, setup.text
    revision = setup.json()["revision"]
    draft = {field: value}
    preview = _preview(client, flow, draft, revision)
    assert preview.status_code == 200, preview.text
    assert preview.json()["changes"] == [
        {"field": field, "before": initial[field], "after": value, "kind": "changed"}
    ]
    assert client.get(path).json()[field] == initial[field]
    saved = client.put(path, json=draft, headers={"If-Match": f'"{revision}"'})
    assert saved.status_code == 200, saved.text
    current = client.get(path).json()
    assert {key: current[key] for key in initial} == {**initial, **draft}
    assert current["agent_config"]["execution_path"] == "ephemeral"
    assert current["agent_config"]["max_turns"] == 20
    assert _preview(client, flow, draft).json()["changes"] == []
    mixed = {field: None, "prompt_template": "Check the diff"}
    changes = _preview(client, flow, mixed).json()["changes"]
    assert {c["field"]: c["after"] for c in changes} == mixed
    assert client.put(path, json=mixed).status_code == 200
    cleared = client.get(path).json()
    assert cleared["agent_config"]["limits"][hidden] == 7
    assert cleared[field] is None
    assert cleared["prompt_template"] == mixed["prompt_template"]


def test_explicit_config_and_limit_are_each_reviewed_once(
    client: TestClient, flow: models.Flow
) -> None:
    """An explicit limit wins without masking sibling config changes."""
    config = {**flow.agent_config, "max_turns": 30, "limits": {"max_usd": 50}}
    draft = {"agent_config": config, "max_budget": 0.7}
    response = _preview(client, flow, draft)
    assert response.status_code == 200, response.text
    assert response.json()["changes"] == [
        {
            "field": "agent_config.max_turns",
            "before": 20,
            "after": 30,
            "kind": "changed",
        },
        {"field": "max_budget", "before": None, "after": 0.7, "kind": "added"},
    ]

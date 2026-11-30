"""``/api/v1/outcomes/definitions``: validation, permissions, the draft."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account
from preloop.models.crud import outcome as outcome_crud
from preloop.services import outcome_matching
from tests import outcomes_support as support
from tests.endpoints.test_delivery_report_policy import _project

BASE = "/api/v1/outcomes/definitions"


@pytest.fixture(autouse=True)
def owner(db_session: Session, test_user: Any) -> Any:
    """The caller is the account's primary user, whom the OSS check admits."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.flush()
    outcome_matching.invalidate_definitions()
    return account


@pytest.fixture
def backfills() -> Any:
    """Backfill jobs the endpoints scheduled (run in their own session)."""
    with patch.object(outcome_matching, "run_backfill") as job:
        yield job


def _tool_call(**extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": f"Emails {uuid.uuid4().hex[:6]}",
        "unit_label": "emails sent",
        "matcher": {
            "type": "tool_call",
            "server_name": "mail",
            "tool_name": "send_email",
            "argument_filters": {"template": "invoice"},
        },
        "dedupe_key": "call",
        "value": {"amount": "12.50", "currency": "USD"},
    }
    body.update(extra)
    return body


def _reported(reported_type: str = "ticket_resolved", **extra: Any) -> dict[str, Any]:
    return {
        "name": f"Tickets {uuid.uuid4().hex[:6]}",
        "unit_label": "tickets resolved",
        "matcher": {"type": "reported", "reported_type": reported_type},
        "dedupe_key": "reference",
        **extra,
    }


def test_create_returns_pending_and_schedules_the_backfill(
    client: TestClient, backfills: Any
) -> None:
    """AC 2: 201 with ``backfill.status == "pending"`` and a job queued
    (rejects a create that reports history it has not counted)."""
    response = client.post(BASE, json=_tool_call())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["backfill"] == {
        "status": "pending",
        "count": None,
        "completed_at": None,
        "window_days": 30,
    }
    assert body["matcher"]["argument_filters"] == {"template": "invoice"}
    assert body["value"] == {"amount": "12.50", "currency": "USD"}
    backfills.assert_called_once_with(uuid.UUID(body["id"]))
    listed = client.get(BASE).json()
    assert [k["kind"] for k in listed["builtin"]] == [
        "pull_request",
        "merge_request",
        "issue",
        "artifact",
    ]
    assert [i["id"] for i in listed["items"]] == [body["id"]]


def test_the_fifty_first_definition_is_refused(
    client: TestClient, db_session: Session, test_user: Any, backfills: Any
) -> None:
    """AC 2: the 51st create is 422 ``outcome_definition_limit`` (rejects an
    unbounded list that would slow every tool call)."""
    for index in range(outcome_crud.MAX_DEFINITIONS_PER_ACCOUNT):
        support.definition(db_session, test_user.account_id, name=f"Outcome {index}")
    response = client.post(BASE, json=_tool_call())
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "outcome_definition_limit"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (
            _tool_call(
                matcher={"type": "tool_call", "tool_name": "create_pull_request"}
            ),
            "already_builtin",
        ),
        (
            _tool_call(
                matcher={
                    "type": "tool_call",
                    "tool_name": "issue_write",
                    "server_name": "github",
                }
            ),
            "already_builtin",
        ),
        (
            _tool_call(
                matcher={
                    "type": "tool_call",
                    "tool_name": "update_pull_request",
                    "server_name": "github",
                }
            ),
            "already_builtin",
        ),
        (_tool_call(dedupe_key="execution"), "invalid_dedupe_key"),
        (_tool_call(dedupe_key="arg:"), "invalid_dedupe_key"),
        (_reported(dedupe_key="call"), "invalid_dedupe_key"),
        (
            {
                **_tool_call(),
                "matcher": {
                    "type": "flow_result",
                    "flow_id": str(uuid.uuid4()),
                },
                "dedupe_key": "execution",
            },
            "invalid_flow",
        ),
    ],
)
def test_validation_codes(
    client: TestClient, backfills: Any, body: dict[str, Any], code: str
) -> None:
    """AC 3 and the 422 rules: each refusal names its code (rejects storing
    a definition the matcher could never apply or would double count)."""
    response = client.post(BASE, json=body)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == code


def test_filters_are_bounded(client: TestClient, backfills: Any) -> None:
    """Protects the filter limits: at most 5 keys and 200-char strings
    (rejects an unbounded comparison on every call)."""
    many = {f"k{i}": "v" for i in range(6)}
    long = {"k": "x" * 201}
    for filters in (many, long):
        body = _tool_call()
        body["matcher"]["argument_filters"] = filters
        assert client.post(BASE, json=body).status_code == 422


def test_duplicate_name_and_reported_type(client: TestClient, backfills: Any) -> None:
    """Protects the unique rules with readable codes (rejects a raw 500 from
    the database constraint)."""
    first = client.post(BASE, json=_reported(name="Tickets"))
    assert first.status_code == 201
    same_name = client.post(BASE, json=_reported("other_type", name="Tickets"))
    assert same_name.json()["detail"]["code"] == "duplicate_name"
    same_type = client.post(BASE, json=_reported(name="Other"))
    assert same_type.json()["detail"]["code"] == "duplicate_reported_type"


def test_flow_and_project_of_another_account_are_refused(
    client: TestClient,
    db_session: Session,
    test_user: Any,
    backfills: Any,
) -> None:
    """Protects account isolation of referenced ids (rejects counting
    another account's flow runs or project)."""
    stranger = support.account(db_session)
    foreign_flow = support.flow(db_session, stranger.id)
    body = {
        **_tool_call(),
        "matcher": {"type": "flow_result", "flow_id": str(foreign_flow.id)},
        "dedupe_key": "execution",
    }
    assert client.post(BASE, json=body).json()["detail"]["code"] == "invalid_flow"
    foreign_project = _project(db_session, stranger.id, slug="example-org/other")
    response = client.post(BASE, json=_tool_call(project_id=str(foreign_project.id)))
    assert response.json()["detail"]["code"] == "invalid_project"
    own_project = _project(db_session, test_user.account_id)
    response = client.post(BASE, json=_tool_call(project_id=str(own_project.id)))
    assert response.status_code == 201, response.text


def test_the_first_reported_definition_turns_report_outcome_on(
    client: TestClient, db_session: Session, test_user: Any, backfills: Any
) -> None:
    """AC 13: no config row -> an enabled builtin row (rejects a reported
    outcome agents cannot call)."""
    assert client.post(BASE, json=_reported()).status_code == 201
    [config] = (
        db_session.query(models.ToolConfiguration)
        .filter_by(account_id=test_user.account_id, tool_name="report_outcome")
        .all()
    )
    assert config.is_enabled is True
    assert config.tool_source == "builtin"


def test_an_explicit_disable_survives_the_first_reported_definition(
    client: TestClient, db_session: Session, test_user: Any, backfills: Any
) -> None:
    """AC 13: a disabled row stays disabled (rejects overriding a choice an
    admin made on the Tools page)."""
    db_session.add(
        models.ToolConfiguration(
            account_id=test_user.account_id,
            tool_name="report_outcome",
            tool_source="builtin",
            is_enabled=False,
        )
    )
    db_session.flush()
    assert client.post(BASE, json=_reported()).status_code == 201
    [config] = (
        db_session.query(models.ToolConfiguration)
        .filter_by(account_id=test_user.account_id, tool_name="report_outcome")
        .all()
    )
    assert config.is_enabled is False


def test_a_matcher_change_drops_events_and_counts_again(
    client: TestClient, db_session: Session, test_user: Any, backfills: Any
) -> None:
    """Protects the re-backfill rule: a changed matcher deletes the old
    events and queues a job, a renamed label does not (rejects old counts
    under a new rule, and needless recounts)."""
    created = client.post(BASE, json=_tool_call()).json()
    definition_id = uuid.UUID(created["id"])
    rt = support.session(db_session, test_user.account_id)
    call = support.activity(db_session, rt)
    row = db_session.get(models.OutcomeDefinition, definition_id)
    from preloop.models.crud import crud_outcome_event

    crud_outcome_event.record(
        db_session,
        definition=row,
        source_ref=f"activity:{call.id}",
        object_key=f"call:{call.id}",
        occurred_at=support.NOW,
        subject="send_email",
    )
    backfills.reset_mock()
    renamed = client.patch(f"{BASE}/{definition_id}", json={"unit_label": "sent"})
    assert renamed.status_code == 200
    assert renamed.json()["unit_label"] == "sent"
    assert len(support.events(db_session, definition_id)) == 1
    backfills.assert_not_called()
    changed = client.patch(
        f"{BASE}/{definition_id}",
        json={
            "matcher": {"type": "tool_call", "tool_name": "send_email"},
        },
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["backfill"]["status"] == "pending"
    db_session.expire_all()
    assert support.events(db_session, definition_id) == []
    backfills.assert_called_once_with(definition_id)
    assert client.delete(f"{BASE}/{definition_id}").status_code == 204
    assert client.get(BASE).json()["items"] == []


def test_writes_need_manage_budgets(
    db_session: Session, test_viewer_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 25: with role checks on, a viewer gets 403 for POST, PATCH and
    DELETE (rejects a read-only member editing what counts as work)."""
    from preloop.api.app import create_app
    from preloop.api.auth import get_current_active_user
    from preloop.models.db.session import get_db_session
    from preloop.utils import permissions

    monkeypatch.setattr(
        permissions, "_plugin_require_permission", lambda name: lambda f: f
    )
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    some_id = uuid.uuid4()
    with TestClient(app) as viewer:
        assert viewer.post(BASE, json=_tool_call()).status_code == 403
        assert viewer.patch(f"{BASE}/{some_id}", json={}).status_code == 403
        assert viewer.delete(f"{BASE}/{some_id}").status_code == 403
        assert viewer.get(BASE).status_code == 200


def _audit_call(
    db: Session, account_id: Any, *, details: dict[str, Any], action: str = "tool_call"
) -> models.AuditLog:
    row = models.AuditLog(
        account_id=account_id,
        action=action,
        resource_type="tool",
        resource_id="send_email",
        status="success",
        details=details,
    )
    db.add(row)
    db.flush()
    return row


def test_the_draft_names_the_server_and_scalar_arguments(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Protects the "Count this as work" prefill: tool from the audit row,
    server from the call's activity row, scalars only, blanked values left
    out (rejects copying a redacted marker or a nested value as a filter)."""
    rt = support.session(db_session, test_user.account_id)
    support.activity(db_session, rt, metadata={"correlation_id": "corr-draft"})
    event = _audit_call(
        db_session,
        test_user.account_id,
        details={
            "runtime_session_id": str(rt.id),
            "correlation_id": "corr-draft",
            "tool_args": {
                "template": "invoice",
                "urgent": True,
                "count": 3,
                "api_key": "[REDACTED]",
                "body": {"nested": "x"},
            },
        },
    )
    response = client.get(f"{BASE}/draft", params={"audit_event_id": str(event.id)})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "name": "Send email",
        "unit_label": "send_email calls",
        "matcher": {
            "type": "tool_call",
            "server_name": "mail",
            "tool_name": "send_email",
            "argument_filters": {},
        },
        "dedupe_key": "call",
        "candidate_arguments": {"template": "invoice", "urgent": True, "count": 3},
    }


def test_the_draft_without_an_activity_row_has_no_server(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Protects the null fallback (rejects guessing a server name)."""
    event = _audit_call(
        db_session,
        test_user.account_id,
        details={"runtime_session_id": str(uuid.uuid4()), "correlation_id": "none"},
    )
    response = client.get(f"{BASE}/draft", params={"audit_event_id": str(event.id)})
    assert response.json()["matcher"]["server_name"] is None


def test_the_draft_is_404_for_other_actions_and_accounts(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Protects the draft's scope (rejects reading another account's call
    or a sign-in as a tool call)."""
    sign_in = _audit_call(db_session, test_user.account_id, details={}, action="login")
    stranger = support.account(db_session)
    foreign = _audit_call(db_session, stranger.id, details={})
    for row in (sign_in, foreign):
        response = client.get(f"{BASE}/draft", params={"audit_event_id": str(row.id)})
        assert response.status_code == 404


@pytest.mark.parametrize(
    "matcher",
    [
        {"type": "tool_call", "tool_name": "update_pull_request"},
        {"type": "tool_call", "tool_name": "create_issue", "server_name": "helpdesk"},
        {"type": "tool_call", "tool_name": "deposit_artifact"},
    ],
)
def test_tools_whose_calls_can_be_outcomes_are_accepted(
    client: TestClient, backfills: Any, matcher: dict[str, Any]
) -> None:
    """Protects the refusal scope: a review through update_pull_request, a
    third-party server's create_issue and non-published deposits are not
    built-in outputs (rejects a false already_builtin)."""
    response = client.post(BASE, json=_tool_call(matcher=matcher))
    assert response.status_code == 201, response.text

"""Every call shape a webhook receiver or the CLI uses to return a decision.

Regression for issue 1128: ``POST /approve`` with ``{"comment": ...}`` was a
422 because ``approved`` was required even where the path names the decision,
the CLI's ``{"reason": ...}`` hit the same 422, and the webhook payload had no
URL a system could call to decide.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from preloop.api.auth.jwt import create_access_token
from preloop.api.endpoints import approval_requests, public_approval
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.models.crud import crud_api_key, crud_approval_workflow, crud_user, mfa
from preloop.models.models.approval_request import ApprovalRequest
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.approval_request import ApprovalDecision
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate

TOKEN = "call-shape-token"


def _pending(db_session, test_user) -> ApprovalRequest:
    workflow = crud_approval_workflow.create(
        db_session,
        obj_in=ApprovalWorkflowCreate(name="Shapes WF", approval_type="manual"),
        account_id=str(test_user.account_id),
    )
    db_session.flush()
    tool_config = ToolConfiguration(
        tool_name="deploy",
        tool_source="builtin",
        account_id=test_user.account_id,
        approval_workflow_id=workflow.id,
    )
    db_session.add(tool_config)
    db_session.flush()
    row = ApprovalRequest(
        account_id=test_user.account_id,
        tool_configuration_id=tool_config.id,
        approval_workflow_id=workflow.id,
        execution_id="exec-shapes",
        tool_name="deploy",
        tool_args={},
        status="pending",
        requested_at=datetime.now(UTC),
        approval_token=TOKEN,
    )
    db_session.add(row)
    db_session.flush()
    return row


def _row_as(row: ApprovalRequest, status: str) -> ApprovalRequest:
    """The authenticated route serializes the real row, so return the row."""
    row.status = status
    row.resolved_at = datetime.now(UTC)
    return row


def _resolved(row: ApprovalRequest, status: str) -> MagicMock:
    updated = MagicMock()
    updated.id = row.id
    updated.tool_name = row.tool_name
    updated.tool_args = {}
    updated.agent_reasoning = None
    updated.status = status
    updated.requested_at = row.requested_at
    updated.expires_at = None
    updated.resolved_at = datetime.now(UTC)
    return updated


class TestSchema:
    def test_body_without_approved_is_valid(self):
        assert ApprovalDecision().approved is None
        assert ApprovalDecision(comment="ok").comment == "ok"

    def test_reason_is_folded_into_comment(self):
        assert ApprovalDecision(reason="legacy").comment == "legacy"
        assert ApprovalDecision(reason="r", comment="c").comment == "c"


# Authenticated API: /api/v1/approval-requests/{id}/approve|decline|decide


@pytest.fixture
def service(db_session):
    """Patch ApprovalService so the route runs end to end over HTTP."""
    base = "preloop.api.endpoints.approval_requests"
    with (
        patch(f"{base}.get_async_db_session") as get_session,
        patch(f"{base}.ApprovalService") as service_cls,
        patch(f"{base}.attributed_async", new=AsyncMock(side_effect=lambda _db, r: r)),
        patch(f"{base}._advance_security_maintenance", new=AsyncMock()),
    ):
        get_session.return_value.__aenter__.return_value = AsyncMock()
        svc = AsyncMock()
        service_cls.return_value = svc
        yield svc


@pytest.mark.parametrize(
    "body",
    [None, {}, {"comment": "looks right"}, {"approved": True, "comment": "x"}],
    ids=["no-body", "empty", "comment-only", "legacy-approved-true"],
)
def test_authenticated_approve_shapes(
    client: TestClient, db_session, test_user, service, body
):
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    kwargs = {} if body is None else {"json": body}
    response = client.post(f"/api/v1/approval-requests/{row.id}/approve", **kwargs)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"
    sent_comment = service.approve_request.await_args.args[1]
    assert sent_comment == (body or {}).get("comment")


@pytest.mark.parametrize(
    "body",
    [None, {"comment": "no"}, {"approved": False, "comment": "no"}],
    ids=["no-body", "comment-only", "legacy-approved-false"],
)
def test_authenticated_decline_shapes(
    client: TestClient, db_session, test_user, service, body
):
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    service.decline_request.side_effect = lambda *a, **k: _row_as(row, "declined")
    kwargs = {} if body is None else {"json": body}
    response = client.post(f"/api/v1/approval-requests/{row.id}/decline", **kwargs)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "declined"
    assert service.decline_request.await_args.args[1] == (body or {}).get("comment")


# Human items: the bodies the console's "Needs you" rows send. They mirror
# buildApprovalDecisionBody in the frontend, which always sends ``approved``
# and ``comment`` and adds ``selected_option`` / ``answer_text`` when set.


def _item(db_session, test_user, kind: str) -> ApprovalRequest:
    row = _pending(db_session, test_user)
    row.tool_name = "ask_user"
    row.tool_args = {"is_question": True, "question": "Rotate the key?"}
    row.item_kind = kind
    db_session.flush()
    return row


def test_act_item_done_is_an_approve_with_the_done_option(
    client: TestClient, db_session, test_user, service
):
    row = _item(db_session, test_user, "act")
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/approve",
        json={"approved": True, "comment": None, "selected_option": "Done"},
    )
    assert response.status_code == 200, response.text
    assert service.approve_request.await_args.args[1] == "Done"
    assert response.json()["item_kind"] == "act"


def test_act_item_skip_is_a_decline_with_the_skipped_comment(
    client: TestClient, db_session, test_user, service
):
    row = _item(db_session, test_user, "act")
    service.get_approval_request.return_value = row
    service.decline_request.side_effect = lambda *a, **k: _row_as(row, "declined")
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/decline",
        json={"approved": False, "comment": "Skipped"},
    )
    assert response.status_code == 200, response.text
    assert service.decline_request.await_args.args[1] == "Skipped"


def test_provide_item_takes_a_free_text_answer(
    client: TestClient, db_session, test_user, service
):
    row = _item(db_session, test_user, "provide")
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/approve",
        json={"approved": True, "comment": None, "answer_text": "sk-test-value"},
    )
    assert response.status_code == 200, response.text
    assert service.approve_request.await_args.args[1] == "sk-test-value"


@pytest.mark.parametrize("route", ["approve", "decide"])
@pytest.mark.parametrize(
    "body",
    [{"approved": True, "comment": None}, {"approved": True, "answer_text": "  "}],
    ids=["bare-approve", "blank-answer"],
)
def test_provide_item_without_a_value_is_refused(
    client: TestClient, db_session, test_user, service, route, body
):
    row = _item(db_session, test_user, "provide")
    service.get_approval_request.return_value = row
    response = client.post(f"/api/v1/approval-requests/{row.id}/{route}", json=body)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "item_value_required"
    service.approve_request.assert_not_called()


def test_provide_item_can_still_be_skipped(
    client: TestClient, db_session, test_user, service
):
    row = _item(db_session, test_user, "provide")
    service.get_approval_request.return_value = row
    service.decline_request.side_effect = lambda *a, **k: _row_as(row, "declined")
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/decline",
        json={"approved": False, "comment": "Skipped"},
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("kind", ["act", "decide"])
def test_bare_approve_stays_valid_for_act_and_decide_items(
    client: TestClient, db_session, test_user, service, kind
):
    row = _item(db_session, test_user, kind)
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    response = client.post(f"/api/v1/approval-requests/{row.id}/approve")
    assert response.status_code == 200, response.text


def test_batch_approve_leaves_a_provide_item_for_its_own_answer(
    client: TestClient, db_session, test_user, service
):
    row = _item(db_session, test_user, "provide")
    service.get_approval_request.return_value = row
    response = client.post(
        "/api/v1/approval-requests/decide-batch",
        json={"ids": [str(row.id)], "approved": True},
    )
    assert response.status_code == 200, response.text
    (result,) = response.json()["results"]
    assert result["ok"] is False
    assert result["error"] == "This item asks for a value; open it to answer"
    service.approve_request.assert_not_called()


def test_cli_reason_body_is_accepted_and_stored(client, db_session, test_user, service):
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/approve", json={"reason": "from cli"}
    )
    assert response.status_code == 200, response.text
    assert service.approve_request.await_args.args[1] == "from cli"


@pytest.mark.parametrize("route,approved", [("approve", False), ("decline", True)])
def test_contradictory_approved_is_refused(
    client, db_session, test_user, service, route, approved
):
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/{route}", json={"approved": approved}
    )
    assert response.status_code == 400
    service.approve_request.assert_not_called()
    service.decline_request.assert_not_called()


def test_decide_still_requires_approved(client, db_session, test_user, service):
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/decide", json={"comment": "?"}
    )
    assert response.status_code == 422
    assert "/approve" in response.json()["detail"]
    service.approve_request.assert_not_called()


@pytest.mark.parametrize("approved,status", [(True, "approved"), (False, "declined")])
def test_decide_with_approved(client, db_session, test_user, service, approved, status):
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    service.decline_request.side_effect = lambda *a, **k: _row_as(row, "declined")
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/decide",
        json={"approved": approved, "comment": "c"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == status


# Token API: the URLs carried in the webhook payload's "decision" block


@pytest.fixture
def token_service():
    base = "preloop.api.endpoints.public_approval"
    with (
        patch(f"{base}.get_async_db_session") as get_session,
        patch(f"{base}.ApprovalService") as service_cls,
    ):
        get_session.return_value.__aenter__.return_value = AsyncMock()
        svc = AsyncMock()
        service_cls.return_value = svc
        yield svc


@pytest.mark.parametrize(
    "body", [None, {"comment": "consent recorded"}], ids=["no-body", "comment"]
)
@pytest.mark.parametrize(
    "route,status", [("approve", "approved"), ("decline", "declined")]
)
def test_token_routes(
    client, db_session, test_user, token_service, body, route, status
):
    row = _pending(db_session, test_user)
    token_service.approve_request.return_value = _resolved(row, "approved")
    token_service.decline_request.return_value = _resolved(row, "declined")
    kwargs = {} if body is None else {"json": body}
    response = client.post(
        f"/approval/{row.id}/{route}", params={"token": TOKEN}, **kwargs
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == status
    called = getattr(token_service, f"{route}_request")
    assert called.await_args.args[1] == (body or {}).get("comment")


def test_token_route_rejects_a_wrong_token(
    client, db_session, test_user, token_service
):
    row = _pending(db_session, test_user)
    response = client.post(f"/approval/{row.id}/approve", params={"token": "wrong"})
    assert response.status_code == 404
    token_service.approve_request.assert_not_called()


def test_token_decide_keeps_working(client, db_session, test_user, token_service):
    row = _pending(db_session, test_user)
    token_service.decline_request.return_value = _resolved(row, "declined")
    response = client.post(
        f"/approval/{row.id}/decide",
        params={"token": TOKEN},
        json={"action": "decline", "comment": "no"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "declined"


def test_token_decide_without_action_is_422(
    client, db_session, test_user, token_service
):
    row = _pending(db_session, test_user)
    response = client.post(
        f"/approval/{row.id}/decide", params={"token": TOKEN}, json={"comment": "?"}
    )
    assert response.status_code == 422
    assert "/approve" in response.json()["detail"]
    token_service.approve_request.assert_not_called()
    token_service.decline_request.assert_not_called()


def test_token_unknown_path_is_404(client, db_session, test_user, token_service):
    row = _pending(db_session, test_user)
    response = client.post(f"/approval/{row.id}/accept", params={"token": TOKEN})
    assert response.status_code == 404
    token_service.approve_request.assert_not_called()


def test_token_path_wins_over_a_body_action(
    client, db_session, test_user, token_service
):
    """On /decline the path is the decision; a stray body action is ignored."""
    row = _pending(db_session, test_user)
    token_service.decline_request.return_value = _resolved(row, "declined")
    response = client.post(
        f"/approval/{row.id}/decline",
        params={"token": TOKEN},
        json={"action": "approve"},
    )
    assert response.status_code == 200
    token_service.approve_request.assert_not_called()
    token_service.decline_request.assert_awaited_once()


@pytest.mark.parametrize(
    "route",
    [
        "approve",
        "decline",
        "decide",
        "decide-batch",
        "link-approve",
        "link-decline",
        "link-decide",
    ],
)
@pytest.mark.parametrize(
    "credential,expected",
    [
        ("requester", 403),
        ("unscoped", 403),
        ("mcp", 403),
        ("decision", 200),
        ("session", 200),
        ("requesting_session", 403),
        ("legacy_session", 403),
        ("legacy_new_login", 200),
        ("legacy_key", 403),
        ("legacy_new_key", 200),
        ("system_session", 200),
        ("old_writer_session", 200),
        ("old_writer_requesting_key", 403),
    ],
)
def test_decision_credential(
    db_session: Session,
    test_user: models.User,
    service: AsyncMock,
    token_service: AsyncMock,
    route: str,
    credential: str,
    expected: int,
) -> None:
    """Check the authenticated credential before forwarding a vote."""
    app = FastAPI()
    app.include_router(approval_requests.router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.include_router(public_approval.router)
    row = _pending(db_session, test_user)
    key, token = crud_api_key.create_runtime_key(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="Decision test",
        scopes={
            "requester": ["decide_approvals"],
            "decision": ["decide_approvals"],
            "legacy_key": ["decide_approvals"],
            "old_writer_requesting_key": ["decide_approvals"],
            "legacy_new_key": ["decide_approvals"],
            "mcp": ["mcp:read", "mcp:write"],
        }.get(credential, []),
    )
    if credential == "requester":
        row.api_key_id = key.id
    if credential in {"session", "requesting_session"}:
        token = create_access_token({"sub": str(test_user.id)})
        if credential == "requesting_session":
            row.requester_session_digest = hashlib.sha256(token.encode()).hexdigest()
        else:
            row.api_key_id = key.id
    if credential == "system_session":
        assert row.requester_session_digest is None
        token = create_access_token({"sub": str(test_user.id)})
    if credential.startswith("old_writer_"):
        row.requester_session_digest = models.ApprovalRequest.UNKNOWN_LEGACY_REQUESTER
        row.api_key_id = key.id
        if credential == "old_writer_session":
            token = create_access_token({"sub": str(test_user.id)})
    if credential.startswith("legacy_"):
        row.requester_session_digest = "unknown-before-upgrade"
        yesterday = datetime.now(UTC) - timedelta(days=1)
        if credential in {"legacy_new_login", "legacy_new_key"}:
            row.requested_at = yesterday - timedelta(days=1)
        if credential in {"legacy_session", "legacy_new_login"}:
            token = create_access_token(
                {"sub": str(test_user.id)},
                auth_context={"auth_time": int(yesterday.timestamp())},
            )
        else:
            key.created_at = yesterday.replace(tzinfo=None)
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    service.decline_request.side_effect = lambda *a, **k: _row_as(row, "declined")
    path = route if route == "decide-batch" else f"{row.id}/{route}"
    body: dict[str, object] = {"approved": route != "decline"}
    if route == "decide-batch":
        body["ids"] = [str(row.id)]
    url = f"/api/v1/approval-requests/{path}"
    if route.startswith("link-"):
        action = route.removeprefix("link-")
        token_service.approve_request.return_value = _resolved(row, "approved")
        token_service.decline_request.return_value = _resolved(row, "declined")
        url = f"/approval/{row.id}/{action}?token={TOKEN}"
        body = {"action": "approve"} if action == "decide" else {}
    with TestClient(app) as api:
        response = api.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )
    assert response.status_code == expected, response.text
    if credential in {"requester", "requesting_session"}:
        assert response.json()["detail"] == {
            "code": "requester_credential",
            "message": "Use a different credential to decide this approval request.",
        }
    if expected == 403:
        service.approve_request.assert_not_awaited()
        service.decline_request.assert_not_awaited()
        token_service.approve_request.assert_not_awaited()
        token_service.decline_request.assert_not_awaited()
        audit = (
            db_session.query(models.AuditLog)
            .filter_by(
                account_id=test_user.account_id,
                action="approval_decision",
                status="denied",
            )
            .one()
        )
        assert audit.user_id == test_user.id


@pytest.mark.parametrize("channel", ["email", "mobile"])
def test_notification_decision_uses_its_own_credential(
    db_session: Session,
    test_user: models.User,
    service: AsyncMock,
    token_service: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    """Request links and paired device keys can authorize a vote without a login."""
    from preloop.services import authentication_policy

    row = _pending(db_session, test_user)
    gate = MagicMock()
    gate.authorize.side_effect = HTTPException(403, "SSO required")
    monkeypatch.setattr(
        authentication_policy,
        "get_plugin_manager",
        lambda: MagicMock(get_service=MagicMock(return_value=gate)),
    )
    factor = mfa.enroll(db_session, test_user.id, "synthetic-factor")
    mfa.confirm(db_session, factor, now=datetime.now(UTC))
    crud_user.set_passkey_only(
        db_session, user=test_user, enabled=True, end_sessions=True
    )
    app = FastAPI()
    app.dependency_overrides[get_db_session] = lambda: db_session
    headers = {}
    if channel == "email":
        app.include_router(public_approval.router)
        url = f"/approval/{row.id}/approve?token={TOKEN}"
        token_service.approve_request.return_value = _resolved(row, "approved")
    else:
        app.include_router(approval_requests.router, prefix="/api/v1")
        _, key = crud_api_key.issue(
            db_session,
            obj_in={
                "name": "Paired device",
                "account_id": test_user.account_id,
                "user_id": test_user.id,
                "scopes": ["decide_approvals", {"device_token": "sample"}],
            },
        )
        url = f"/api/v1/approval-requests/{row.id}/approve"
        headers["Authorization"] = f"Bearer {key}"
        service.get_approval_request.return_value = row
        service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    with TestClient(app) as api:
        response = api.post(url, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"
    gate.authorize.assert_not_called()


@pytest.mark.parametrize("bound", [True, False])
def test_legacy_request_from_paired_chat(
    db_session: Session,
    test_user: models.User,
    service: AsyncMock,
    bound: bool,
) -> None:
    """Only a signed chat action for this route qualifies on a legacy request."""
    row = _pending(db_session, test_user)
    row.requester_session_digest = models.ApprovalRequest.UNKNOWN_LEGACY_REQUESTER
    path = f"/api/v1/approval-requests/{row.id}/decide"
    token = create_access_token(
        {
            "sub": str(test_user.id),
            "purpose": "channel_action",
            "channel_method": "POST",
            "channel_path": path if bound else path.replace("/decide", "/approve"),
        },
        auth_context={"amr": ["chat"], "auth_account_id": str(test_user.account_id)},
    )
    app = FastAPI()
    app.include_router(approval_requests.router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: _row_as(row, "approved")
    with TestClient(app) as api:
        response = api.post(
            path, headers={"Authorization": f"Bearer {token}"}, json={"approved": True}
        )
    assert response.status_code == (200 if bound else 401), response.text
    assert service.approve_request.await_count == int(bound)

"""Reviewed console writes use distinct routes and the original enforcement."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Select, create_engine, event, literal, select
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql.selectable import CTE

from preloop.api.endpoints import cost, invitations
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.services import usage_repricing
from preloop.services.audit import get_audit_service

INVITE = "/invitations/reviewed/create"
REPRICE = "/cost/reprice/reviewed"
EMAIL = "invite@example.com"
WINDOW = {
    "start_date": "2026-01-01T00:00:00Z",
    "end_date": "2026-01-02T00:00:00Z",
    "only_unpriced": False,
}
PREVIEW = {**WINDOW, "reviewed": True, "dry_run": True}


@pytest.fixture
def writes(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[SimpleNamespace]:
    """Route synthetic requests through real checks with inert persistence."""
    user = models.User(
        id=uuid4(), account_id=uuid4(), username="operator", is_active=True
    )
    vars(user)["_auth_session_digest"] = "browser"
    # An app that shut down in an earlier test turns the shared service off.
    monkeypatch.setattr(get_audit_service(), "enabled", True)
    db = MagicMock()
    frame = SimpleNamespace(new_console=True)
    choice = MagicMock(return_value=SimpleNamespace(frame=frame))
    monkeypatch.setattr(crud.console_preference, "get", choice)
    app = FastAPI()
    app.include_router(invitations.router)
    app.include_router(cost.router)
    app.dependency_overrides[cost.get_current_active_user] = lambda: user
    app.dependency_overrides[cost.get_db_session] = lambda: db

    account = SimpleNamespace(
        id=user.account_id, primary_user_id=None, organization_name="Example"
    )
    monkeypatch.setattr(crud.crud_account, "get", MagicMock(return_value=account))
    monkeypatch.setattr(cost, "get_account_or_404", MagicMock(return_value=account))
    monkeypatch.setattr(invitations, "email_exists", MagicMock(return_value=False))
    seats = MagicMock(return_value=None)
    monkeypatch.setattr(invitations, "enforce_seat_available", seats)
    delivery = MagicMock(
        return_value=invitations.InvitationEmailDelivery(email_sent=False)
    )
    monkeypatch.setattr(invitations, "_deliver", delivery)
    store = MagicMock()
    store.get_by_email.return_value = None
    store.scope_digest.return_value = "scope"

    def stage(
        *, db: Any, obj_in: dict[str, Any], commit: bool
    ) -> models.UserInvitation:
        """Return the staged scope without inserting or sending anything."""
        assert not commit
        now = datetime.now(UTC)
        return models.UserInvitation(
            **obj_in,
            id=uuid4(),
            status="pending",
            created_at=now,
            expires_at=now + timedelta(days=1),
        )

    store.create.side_effect = stage
    monkeypatch.setattr(invitations, "crud_user_invitation", store)
    tools = MagicMock()
    tools.protected_empty.return_value = SimpleNamespace(id=uuid4(), name="No tools")
    tools.get_set.return_value = SimpleNamespace(id=uuid4(), name="Example set")
    monkeypatch.setattr(invitations, "tool_sets", tools)
    workflow = MagicMock(return_value=SimpleNamespace(name="Review"))
    monkeypatch.setattr(crud.crud_approval_workflow, "get", workflow)

    audit = MagicMock()
    monkeypatch.setattr(crud.crud_audit_log, "log_action", audit)
    monkeypatch.setattr(
        crud.crud_model_price_override, "list_for_account", MagicMock(return_value=[])
    )
    revision = MagicMock(return_value="revision")
    monkeypatch.setattr(cost.work_cost, "reprice_preview_token", revision)
    scan = MagicMock(return_value=[])
    monkeypatch.setattr(crud.crud_api_usage, "iter_gateway_rows_for_repricing", scan)
    monkeypatch.setattr(
        crud.crud_api_usage,
        "list_execution_ids_with_gateway_usage",
        MagicMock(return_value=[]),
    )
    monkeypatch.setattr(usage_repricing, "sync_execution_rollups", MagicMock())
    monkeypatch.setattr(
        usage_repricing, "hydrate_alibaba_prices_for_repricing", MagicMock()
    )
    invalidate = MagicMock()
    monkeypatch.setattr(cost, "invalidate_cost_reads", invalidate)
    allowed = {"invite_users", "manage_budgets"}

    # Keep persistence inert, but run the actual role query for the cost check.
    # The same operator fixture can change identity between preview and apply.
    reads = Session(
        create_engine("sqlite://", connect_args={"check_same_thread": False})
    )
    request.addfinalizer(reads.close)
    db.scalar = reads.scalar
    role, permission = uuid4(), uuid4()

    def row(model: type[models.Base], **fields: object) -> CTE:
        """Supply one input row or an empty relation for the role query."""
        columns = model.__table__.columns
        data = select(*(literal(fields.get(c.name)).label(c.name) for c in columns))
        return (data if fields else data.where(False)).cte(model.__tablename__)

    @event.listens_for(reads, "do_orm_execute")
    def project(state: ORMExecuteState) -> None:
        """Limit the operator to the reviewed account and budget permission."""
        if not isinstance(state.statement, Select):
            raise AssertionError("Only read-only fixture queries are supported")
        state.statement = state.statement.add_cte(
            row(
                models.Role,
                id=role,
                account_id=account.id,
                name="operator",
                is_system_role=False,
            ),
            row(models.UserRole, user_id=user.id, role_id=role),
            row(
                models.Permission, id=permission, name="manage_budgets", is_active=True
            ),
            row(
                models.RolePermission,
                id=permission,
                permission_id=permission,
                role_id=role,
            ),
            row(models.Team),
            row(models.TeamRole),
            row(models.TeamMembership),
            row(models.AgentAccess),
        )

    def authorize(
        ctx: Any, action: str, resource: Any = None
    ) -> account_hooks.Decision:
        """Check each handler's declared permission."""
        return account_hooks.Decision("allow" if action in allowed else "deny")

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorize)
    try:
        with TestClient(app) as client:
            yield SimpleNamespace(
                post=client.post,
                user=user,
                db=db,
                allowed=allowed,
                choice=choice,
                store=store,
                tools=tools,
                seats=seats,
                delivery=delivery,
                audit=audit,
                scan=scan,
                revision=revision,
                invalidate=invalidate,
            )
    finally:
        account_hooks.register_authorizer(previous)


@pytest.mark.parametrize(
    "selection",
    [
        {},
        {"no_tools": False},
        {"workflow_id": str(uuid4())},
        {"no_tools": True, "tool_set_id": str(uuid4())},
        {"no_tools": True, "unknown": True},
    ],
)
def test_invitation_requires_exact_scope(
    writes: SimpleNamespace, selection: dict[str, Any]
) -> None:
    """No unplanned or conflicting request can reserve a seat."""
    assert writes.post(INVITE, json={"email": EMAIL, **selection}).status_code == 422
    writes.seats.assert_not_called()
    writes.store.create.assert_not_called()


@pytest.mark.parametrize("empty", [False, True])
def test_planned_receipt(writes: SimpleNamespace, empty: bool) -> None:
    """An undelivered invitation still records exactly the reviewed assignment."""
    selection = writes.tools.protected_empty if empty else writes.tools.get_set
    set_id = selection.return_value.id
    workflow = str(uuid4())
    body = {"no_tools": True} if empty else {"tool_set_id": str(set_id)}
    reply = writes.post(INVITE, json={"email": EMAIL, "workflow_id": workflow, **body})
    assert reply.status_code == 201
    receipt = reply.json()
    assert receipt["no_tools"] is empty and receipt["tool_set_id"] == str(set_id)
    assert receipt["workflow_id"] == workflow and receipt["scope_digest"] == "scope"
    assert receipt["email_sent"] is False and "token" not in receipt
    writes.seats.assert_called_once()
    writes.db.commit.assert_called_once()
    writes.delivery.assert_called_once()
    planned, created = [call.kwargs for call in writes.audit.call_args_list]
    assert planned["action"] == "invitation_scope_planned"
    assert planned["commit"] is False
    assert created["action"] == "configuration_change"
    assert created["details"]["config_type"] == "invitation"


def test_invitation_billing_review(writes: SimpleNamespace) -> None:
    """Persist only server-approved terms, never the request confirmation."""
    writes.seats.return_value = {"amount_cents": 3700}
    reply = writes.post(
        INVITE,
        json={
            "email": EMAIL,
            "no_tools": True,
            "seat_confirmation": "reviewed",
        },
    )
    assert reply.status_code == 201
    assert writes.seats.call_args.kwargs["inviter"] is writes.user
    assert writes.seats.call_args.kwargs["seat_confirmation"] == "reviewed"
    assert "seat_confirmation" not in writes.store.create.call_args.kwargs["obj_in"]
    recorded = next(
        call.args[0]
        for call in writes.db.add.call_args_list
        if isinstance(call.args[0], models.BillingOperation)
    )
    assert recorded.operation_key == f"invitation:{reply.json()['id']}"
    assert recorded.payload == {"amount_cents": 3700}


def test_seat_and_scope_denials(writes: SimpleNamespace) -> None:
    """Retain the plan, assignment authority and account checks."""
    body = {"email": EMAIL, "tool_set_id": str(uuid4())}
    writes.seats.side_effect = HTTPException(
        402, {"code": "seat_limit_reached", "plan_id": "free"}
    )
    refused = writes.post(INVITE, json=body)
    assert (
        refused.status_code == 402
        and refused.json()["detail"]["required_plan"] == "team"
    )
    writes.seats.side_effect = None
    writes.tools.can_manage.return_value = False
    assert writes.post(INVITE, json=body).status_code == 403
    writes.tools.can_manage.return_value = True
    writes.tools.get_set.return_value = None
    assert writes.post(INVITE, json=body).status_code == 404
    assert writes.tools.get_set.call_args.args[1] == writes.user.account_id
    writes.store.create.assert_not_called()
    writes.delivery.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        WINDOW,
        {**WINDOW, "dry_run": True},
        {**PREVIEW, "reviewed": False},
        {**PREVIEW, "dry_run": False},
        {**PREVIEW, "start_date": "2026-01-01"},
        {**PREVIEW, "end_date": "2026-06-01T00:00:00Z"},
        {**PREVIEW, "extra": True},
    ],
)
def test_reprice_requires_review(writes: SimpleNamespace, body: dict[str, Any]) -> None:
    """No default apply, unreviewed mode, missing token or invalid window."""
    assert writes.post(REPRICE, json=body).status_code == 422
    writes.scan.assert_not_called()


def test_bound_apply(writes: SimpleNamespace) -> None:
    """A different actor or revision invalidates even an empty preview."""
    preview = writes.post(REPRICE, json=PREVIEW).json()
    assert preview["dry_run"] and preview["preview_token"]
    actor = writes.user.id
    body = {**PREVIEW, "dry_run": False, "preview_token": preview["preview_token"]}
    writes.user.id = uuid4()
    assert writes.post(REPRICE, json=body).status_code == 409
    writes.user.id = actor
    writes.revision.side_effect = ["revision", "changed"]
    assert writes.post(REPRICE, json=body).status_code == 409
    writes.audit.assert_not_called()
    writes.invalidate.assert_not_called()
    assert writes.db.rollback.call_count == 2
    writes.revision.side_effect = None
    reply = writes.post(REPRICE, json=body)
    assert reply.status_code == 200 and reply.json()["dry_run"] is False
    assert writes.scan.call_args.kwargs["lock"] is True
    writes.audit.assert_called_once()
    assert writes.audit.call_args.kwargs["action"] == "price.reprice"
    writes.invalidate.assert_called_once_with(writes.db, str(writes.user.account_id))


@pytest.mark.parametrize("frame", [None, SimpleNamespace(new_console=False)])
def test_classic(writes: SimpleNamespace, frame: SimpleNamespace | None) -> None:
    """Ordinary clients keep both original contracts with no saved opt-in."""
    writes.choice.return_value.frame = frame
    assert (
        writes.post(INVITE, json={"email": EMAIL, "no_tools": True}).status_code == 404
    )
    assert writes.post(REPRICE, json=PREVIEW).status_code == 404
    writes.store.create.assert_not_called()
    writes.scan.assert_not_called()
    receipt = writes.post("/invitations", json={"email": EMAIL}).json()
    assert receipt["scope_digest"] is None and "no_tools" not in receipt
    assert writes.post("/cost/reprice", json=WINDOW).status_code == 200
    assert writes.scan.call_args.kwargs["lock"] is False
    # No receipt of a review. The invitation leaves its creation record, by id.
    (record,) = [call.kwargs for call in writes.audit.call_args_list]
    assert record["action"] == "configuration_change"
    assert record["details"]["config_type"] == "invitation"
    assert set(record["details"]["new_value"]) == {"id"}
    assert EMAIL not in str(record["details"])


def test_existing_tab_on_new_server(writes: SimpleNamespace) -> None:
    """Keep the original endpoints compatible with earlier scoped clients."""
    invitation = writes.post("/invitations", json={"email": EMAIL, "no_tools": True})
    assert invitation.status_code == 201
    assert invitation.json()["scope_digest"] == "scope"
    assert "no_tools" not in invitation.json()
    preview = writes.post("/cost/reprice", json=PREVIEW).json()
    body = {**PREVIEW, "dry_run": False, "preview_token": preview["preview_token"]}
    assert writes.post("/cost/reprice", json=body).status_code == 200
    assert writes.scan.call_args.kwargs["lock"] is True
    writes.invalidate.assert_called_once()


@pytest.mark.parametrize(
    "flag", [None, "_auth_cli_session", "_auth_api_key", "_auth_bound_channel_action"]
)
def test_restricted(writes: SimpleNamespace, flag: str | None) -> None:
    """Even a valid payload cannot bypass account or human session checks."""
    if flag:
        vars(writes.user)[flag] = True
    else:
        writes.allowed.clear()
    assert (
        writes.post(INVITE, json={"email": EMAIL, "no_tools": True}).status_code == 403
    )
    assert writes.post(REPRICE, json=PREVIEW).status_code == 403
    writes.store.create.assert_not_called()
    writes.scan.assert_not_called()
    writes.audit.assert_not_called()

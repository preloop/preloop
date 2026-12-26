"""Frozen management workflows on isolated PostgreSQL with local HTTP decisions."""

from collections.abc import Iterator
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Self, cast
from uuid import UUID, uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy.ext.asyncio import AsyncSession

from preloop.api.auth.ci_policy import effective_routes
from preloop.api.auth.jwt import create_access_token
from preloop.models import models, schemas
from preloop.models.crud import (
    action_plan,
    agent_hold,
    console_preference,
    crud_approval_request,
    crud_approval_workflow,
    crud_tool_access_rule,
    crud_tool_configuration,
)
from preloop.tools.builtin_defs import CALL_OPERATION
from tests.api.test_access_requests import member
from tests.endpoints.test_approval_decision_routing import api as api_fixture
from tests.permission_helpers import grant_permission
from tests.services import test_agent_injection
from tests.services.test_action_plans import dry, path_for
from tests.services.test_agent_injection import Fixture, PAUSE, rig  # noqa: F401
from tests.services.test_agent_panel import _flow, _undo, panel as panel_fixture

panel = panel_fixture
approval_api = api_fixture


@pytest.fixture(scope="module", autouse=True)
def workflow_schema() -> Iterator[None]:
    """Reuse only the fixed rig's schema. Each bridge still indexes its own app."""
    schemas: dict[tuple[Any, ...], dict[str, Any]] = {}

    class WorkflowApp(FastAPI):
        """A fresh workflow app with a private copy of its route schema."""

        def openapi(self) -> dict[str, Any]:
            """Keep the later panel mount separate from the bridge's routes."""
            routes = tuple(
                (route.path, frozenset(route.methods), route.unique_id, route.endpoint)
                for route in effective_routes(self)
                if isinstance(getattr(route, "original_route", route), APIRoute)
                and route.include_in_schema
            )
            if routes not in schemas:
                document = super().openapi()
                schemas[routes] = deepcopy(document)
                return document
            return deepcopy(schemas[routes])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(test_agent_injection, "FastAPI", WorkflowApp)
        yield


def test_workflow_schema_isolation(mocker: MockerFixture) -> None:
    """Generate a fixed schema once and give each app independent nested data."""
    generated = mocker.spy(FastAPI, "openapi")
    router = APIRouter()

    @router.get("/probe")
    def probe() -> bool:
        """Expose a synthetic operation with a response schema."""
        return True

    # Mutate both the first result and a cache hit before reading the next copy.
    for _ in range(3):
        app = test_agent_injection.FastAPI()
        app.include_router(router)
        operation = app.openapi()["paths"]["/probe"]["get"]
        assert operation["responses"]
        operation.clear()
    assert generated.call_count == 1

    app.include_router(router, prefix="/extra")
    assert "/extra/probe" in app.openapi()["paths"]


def reviewer(fx: Fixture) -> models.User:
    """Create an independent console membership with ordinary decision rights."""
    user = member(fx.db, fx.user)
    grant_permission(fx.db, user, "decide_approvals")
    console_preference.update(
        fx.db,
        user,
        revision=console_preference.get(fx.db, user).revision,
        changes={"new_console": True},
    )
    return user


def route(
    fx: Fixture,
    users: list[models.User],
    *,
    quorum: int = 1,
    priority: int = 0,
    condition: str = f"args.operation_id == '{PAUSE}'",
    **fields: Any,
) -> models.ApprovalWorkflow:
    """Use a real write-specific rule. The mandatory pre-read stays read-only."""
    account = str(fx.user.account_id)
    workflow = crud_approval_workflow.create(
        fx.db,
        account_id=account,
        obj_in=dict(
            name=f"Flow review {priority}",
            approval_type="standard",
            approver_user_ids=[user.id for user in users],
            approvals_required=quorum,
            **fields,
        ),
    )
    config = crud_tool_configuration.get_by_tool_name_and_source(
        fx.db, account, CALL_OPERATION, "builtin"
    ) or crud_tool_configuration.create(
        fx.db,
        config_in=schemas.ToolConfigurationCreate.model_validate(
            dict(account_id=account, tool_name=CALL_OPERATION, tool_source="builtin")
        ),
    )
    crud_tool_access_rule.create(
        fx.db,
        obj_in=dict(
            account_id=account,
            tool_configuration_id=config.id,
            priority=priority,
            is_enabled=True,
            action="require_approval",
            condition_expression=condition,
            approval_workflow_id=workflow.id,
            description="Check the selected flows",
        ),
    )
    return workflow


def vote(
    client: TestClient,
    user: models.User,
    row: models.ApprovalRequest,
    decision: str = "approve",
) -> int:
    """Use the authenticated HTTP route with all delivery adapters disconnected."""
    token = create_access_token({"sub": str(user.id)})
    return client.post(
        f"/approval-requests/{row.id}/{decision}",
        headers={"Authorization": "Bearer " + token},
    ).status_code


async def pending(
    fx: Fixture, prompt: str = "Dry run: Pause Review"
) -> tuple[str, dict[str, Any], models.ApprovalRequest]:
    """Apply exactly once. Repeating the request must return the same journal."""
    result = await dry(fx, prompt)
    path = path_for(result)
    plan = action_plan.get(
        fx.db, fx.user.account_id, fx.user.id, UUID(result["plan_id"])
    )
    assert plan
    from preloop.models.crud import flow_conversation

    thread = flow_conversation.get(fx.db, plan.conversation_id, plan.account_id)
    assert thread

    def requests() -> list[models.ApprovalRequest]:
        return crud_approval_request.get_multi_by_execution(
            fx.db,
            account_id=str(plan.account_id),
            execution_id=str(thread.execution_id),
        )

    assert not requests()
    for _ in range(2):
        assert (
            fx.client.post(
                path, json=dict(action="apply", digest=plan.digest)
            ).status_code
            == 200
        )
    card = fx.client.get(path).json()
    assert card["status"] == "awaiting" and card["review"]["workflow"]
    assert card["review"]["workflow_status"] == "waiting"
    (request,) = requests()
    assert (
        request.status == "pending"
        and request.rule_context
        and request.rule_context["original_call_only"]
    )
    return (
        path,
        dict(action="approve", digest=plan.digest, revision=card["review"]["revision"]),
        request,
    )


@pytest.mark.asyncio
async def test_real_quorum(panel: Fixture, approval_api: TestClient) -> None:
    """Only live routed people can unlock a fresh owner decision for this list."""
    first, second = reviewer(panel), reviewer(panel)
    route(panel, [first, second, panel.user], quorum=2)
    flow = _flow(panel)
    path, old, row = await pending(panel)
    from preloop.models.crud import console_inbox
    from preloop.services.agent_holds import digest

    access = console_inbox.InboxAccess(view_approvals=True, decide_approvals=True)
    inbox, _ = console_inbox.read_page(panel.db, first, access, kind="approvals")
    assert console_inbox.read_counts(panel.db, first, access)["waiting"] == 1
    assert inbox[0]["eligible"] and inbox[0]["evidence"]["arguments_complete"]
    own, _ = console_inbox.read_page(panel.db, panel.user, access, kind="approvals")
    assert len(own) == 1 and not own[0]["eligible"]
    assert console_inbox.read_counts(panel.db, panel.user, access)["waiting"] == 0
    assert inbox[0]["evidence"]["arguments"]["calls"] == row.tool_args["calls"]
    waiting = panel.client.get(path).json()
    events = f"/api/v1/agent/conversations/{waiting['conversation_id']}/events"
    assert row.expires_at and datetime.fromisoformat(
        waiting["expires_at"]
    ) == row.expires_at.replace(tzinfo=UTC)
    before = panel.client.get(events).json()["plan"]
    assert panel.client.post(path, json=old).status_code == 409
    assert vote(approval_api, panel.user, row) == 403
    assert vote(approval_api, reviewer(panel), row) == 403
    assert vote(approval_api, first, row) == 200
    assert vote(approval_api, first, row) == 200
    assert panel.client.get(path).json()["review"]["workflow"]
    assert panel.enabled(flow)
    assert vote(approval_api, second, row) == 200
    assert panel.client.get(events).json()["plan"]["revision"] != before["revision"]
    assert panel.client.post(path, json=old).status_code == 409
    card = panel.client.get(path).json()
    assert card["review"]["workflow_status"] == "approved"
    assert not card["review"]["workflow"] and panel.enabled(flow)
    body = {**old, "revision": card["review"]["revision"]}
    for _ in range(2):
        assert panel.client.post(path, json=body).status_code == 200
        final = panel.client.get(path).json()
        assert final["status"] == "applied" and final["applied"] == 1
        assert final["decision_audit_id"] and final["items"][0]["audit_id"]
    assert not panel.enabled(flow)
    entry = agent_hold.get(
        panel.db,
        panel.user.account_id,
        panel.user.id,
        UUID(card["items"][0]["request_id"]),
    )
    assert entry and entry.payload["workflows"] == [str(row.approval_workflow_id)]
    assert entry.payload["approval_ids"] == [str(row.id)]
    assert entry.digest == digest(entry.payload) != card["digest"]
    assert agent_hold.committed_receipts(panel.db, entry) == entry.receipts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "revoked",
        "permission",
        "classic",
        "redacted",
        "workflow",
        "actor",
        "expired",
        "request",
        "scope",
        "automatic",
        "missing",
        "duplicate",
        "wrong_id",
        "wrong_execution",
        "changed_args",
        "evidence",
        "operation",
    ],
)
async def test_proof_drift(
    panel: Fixture,
    approval_api: TestClient,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An old positive card cannot authorize even the first row after drift."""
    from preloop.models.crud import crud_user

    voter = reviewer(panel)
    workflow = route(panel, [voter])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    assert vote(approval_api, voter, row) == 200
    approved = panel.client.get(path).json()
    body["revision"] = approved["review"]["revision"]
    assert row.responses and row.decision_evidence
    if reason == "revoked":
        crud_user.deactivate(panel.db, user_id=voter.id)
    elif reason == "permission":
        from preloop.utils import permissions

        holds = permissions.user_holds_permission
        monkeypatch.setattr(
            permissions,
            "user_holds_permission",
            lambda db, user, name: (
                False if user.id == voter.id else holds(db, user, name)
            ),
        )
    elif reason == "classic":
        console_preference.update(
            panel.db,
            voter,
            revision=console_preference.get(panel.db, voter).revision,
            changes={"new_console": False},
        )
    elif reason == "redacted":
        from preloop.services import plan_workflows

        monkeypatch.setattr(
            plan_workflows, "applicable_rules", lambda *args, **kwargs: [object()]
        )
    elif reason == "workflow":
        crud_approval_workflow.update(
            panel.db, db_obj=workflow, obj_in={"approvals_required": 2}
        )
    elif reason == "operation":
        monkeypatch.delitem(
            panel.app.state.dynamic_mcp.management_bridge.http.handlers, PAUSE
        )
    elif reason == "expired":
        from preloop.services import plan_workflows

        class Later(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> Self:
                return super().now(tz) + timedelta(minutes=6)

        monkeypatch.setattr(plan_workflows, "datetime", Later)
    else:
        changes: dict[str, dict[str, Any]] = {
            "request": {"status": "cancelled"},
            "actor": {
                "responses": [{**row.responses[0], "user_id": str(panel.user.id)}]
            },
            "scope": {"approval_scope": "always"},
            "automatic": {"auto_approved_reason": "bypass"},
            "missing": {"decision_evidence": None},
            "duplicate": {"responses": row.responses * 2},
            "wrong_id": {
                "rule_context": {**(row.rule_context or {}), "agent_plan": str(uuid4())}
            },
            "wrong_execution": {"execution_id": str(uuid4())},
            "changed_args": {"tool_args": {"calls": []}},
            "evidence": {
                "decision_evidence": {**row.decision_evidence, "plan_votes": "0" * 64}
            },
        }
        crud_approval_request.update(panel.db, db_obj=row, obj_in=changes[reason])
    assert panel.client.post(path, json=body).status_code in {200, 409}
    result = panel.client.get(path).json()
    assert result["status"] in {"denied", "expired", "stale"}
    assert (
        result["applied"] == 0
        and not result["decision_audit_id"]
        and panel.enabled(flow)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("deny", [True, False])
async def test_mixed_workflow(
    panel: Fixture,
    approval_api: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    deny: bool,
) -> None:
    """An independently held second row gates the ordinary first row and Undo."""
    from preloop.api.endpoints import invitations
    from preloop.models.crud import crud_user_invitation
    from tests.services.test_agent_injection import INVITE

    monkeypatch.setattr(invitations, "send_invitation_email", lambda **_: None)
    voter = reviewer(panel)
    route(panel, [voter], condition=f"args.operation_id == '{INVITE}'")
    flow = _flow(panel)
    path, body, row = await pending(
        panel, "Dry run: Pause Review and invite guest@example.com"
    )
    assert len(row.tool_args["calls"]) == 1
    assert row.tool_args["calls"][0]["operation_id"] == INVITE
    assert vote(approval_api, voter, row, "decline" if deny else "approve") == 200
    card = panel.client.get(path).json()
    assert panel.enabled(flow)
    if not deny:
        body["revision"] = card["review"]["revision"]
    for _ in range(2):
        assert panel.client.post(path, json=body).status_code == 200
    final = panel.client.get(path).json()
    assert final["status"] == ("denied" if deny else "applied")
    assert panel.enabled(flow) is deny
    assert (
        bool(
            crud_user_invitation.get_by_email(
                panel.db, account_id=panel.user.account_id, email="guest@example.com"
            )
        )
        is not deny
    )
    if not deny:
        events = panel.client.get(
            f"/api/v1/agent/conversations/{card['conversation_id']}/events"
        ).json()
        assert len({change["audit_id"] for change in events["changes"]}) == 2
        for change in events["changes"]:
            preview, inverse = _undo(panel, change["change_id"])
            assert inverse, preview.json().get("detail")
            assert inverse.status_code == 200
            assert inverse.json()["undo_of_audit_id"] == change["audit_id"]
            assert inverse.json()["audit_id"] != change["audit_id"]
        assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_unavailable_route(panel: Fixture) -> None:
    """A missing explicit route cannot authorize an arbitrary account member."""
    route(panel, [])
    flow = _flow(panel)
    result = await dry(panel, "Dry run: Pause Review")
    path = path_for(result)
    body = {"digest": result["digest"], "action": "apply"}
    assert panel.client.post(path, json=body).status_code == 200
    review = panel.client.get(path).json()["review"]
    assert review["workflow_status"] == "unavailable" and not review["cases"]
    assert (
        panel.client.post(
            path, json={**body, "action": "approve", "revision": review["revision"]}
        ).status_code
        == 409
    )
    assert (
        panel.client.post(
            path, json={**body, "action": "deny", "revision": review["revision"]}
        ).status_code
        == 200
    )
    assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_scope_and_cancellation(panel: Fixture, approval_api: TestClient) -> None:
    """A switched-off voter, a forged proof and a vote after cancellation all fail."""
    voter = reviewer(panel)
    route(panel, [voter])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    assert (
        panel.client.post(
            path, json={**body, "workflows": [str(row.approval_workflow_id)]}
        ).status_code
        == 422
    )
    for active, expected in [(False, 403), (True, 400)]:
        console_preference.update(
            panel.db,
            voter,
            revision=console_preference.get(panel.db, voter).revision,
            changes={"new_console": active},
        )
        if active:
            assert (
                panel.client.post(path, json={**body, "action": "deny"}).status_code
                == 200
            )
        assert vote(approval_api, voter, row) == expected
    assert row.status == "cancelled" and not row.responses and panel.enabled(flow)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["digest", "requester", "expiry", "workflow", "request", "callback"]
)
async def test_exact_release_only(
    panel: Fixture,
    approval_api: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """The bridge rejects a substituted decision before it can create a hold."""
    from preloop.services.management_tools import ManagementBridge

    voter = reviewer(panel)
    route(panel, [voter])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    assert vote(approval_api, voter, row) == 200
    card = panel.client.get(path).json()
    body["revision"] = card["review"]["revision"]
    attempted = []
    send = ManagementBridge._call
    replacements: dict[str, dict[str, Any]] = {
        "digest": dict(digest=body["digest"]),
        "requester": dict(requester=voter.id),
        "expiry": dict(expires_at=datetime.now(UTC) - timedelta(seconds=1)),
        "workflow": dict(workflows=frozenset()),
        "request": dict(approval_ids=(str(uuid4()),)),
        "callback": dict(verify_review=None),
    }

    async def substitute(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Simulate a mismatch between the authorizer and the final dispatch."""
        attempted.append(True)
        decision = replace(args[-1], **replacements[reason])
        return await send(
            args[0],
            args[1],
            args[2],
            args[3],
            args[4],
            decision,
            frozen_call=kwargs["frozen_call"],
        )

    monkeypatch.setattr(ManagementBridge, "_call", substitute)
    for _ in range(2):
        assert panel.client.post(path, json=body).status_code == 200
        final = panel.client.get(path).json()
        assert final["applied"] == 0 and final["status"] in {"refused", "unknown"}
    assert len(attempted) == 1 and panel.enabled(flow)
    assert not agent_hold.get(
        panel.db,
        panel.user.account_id,
        panel.user.id,
        UUID(card["items"][0]["request_id"]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["lost", "revoked"])
async def test_stop_after_first_approved_row(
    panel: Fixture,
    approval_api: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """Read back one committed receipt without redispatching an uncertain call."""
    from preloop.models.crud import crud_user
    from preloop.services import plan_apply

    first = _flow(panel)
    second = _flow(panel, "Review extra")
    voter = reviewer(panel)
    route(panel, [voter])
    path, body, row = await pending(panel, 'Dry run: Pause flows starting with "Rev"')
    assert len(row.tool_args["calls"]) == 2 and vote(approval_api, voter, row) == 200
    card = panel.client.get(path).json()
    body["revision"] = card["review"]["revision"]
    send = plan_apply.dispatch
    attempts = []

    def interrupt(*args: Any) -> list[dict[str, str]]:
        """Lose the response or revoke the reviewer after the first commit."""
        attempts.append(True)
        result = send(*args)
        if reason == "lost":
            raise TimeoutError
        crud_user.deactivate(panel.db, user_id=voter.id)
        return result

    monkeypatch.setattr(plan_apply, "dispatch", interrupt)
    for _ in range(2):
        assert panel.client.post(path, json=body).status_code == 200
        final = panel.client.get(path).json()
        assert final["status"] == ("stopped" if reason == "lost" else "refused")
        assert final["applied"] == 1 and final["items"][0]["audit_id"]
        assert not final["items"][1]["audit_id"] and panel.enabled(second)
    assert len(attempts) == (1 if reason == "lost" else 2) and not panel.enabled(first)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_approved", [True, False])
async def test_separate_routes(
    panel: Fixture, approval_api: TestClient, first_approved: bool
) -> None:
    """Each routed reviewer sees only their own rows. A single denial ends both."""
    from tests.services.test_agent_injection import INVITE

    first, second = reviewer(panel), reviewer(panel)
    pause = route(panel, [first])
    invite = route(
        panel, [second], priority=1, condition=f"args.operation_id == '{INVITE}'"
    )
    flow = _flow(panel)
    result = await dry(panel, "Dry run: Pause Review and invite guest@example.com")
    path = path_for(result)
    assert (
        panel.client.post(
            path, json=dict(action="apply", digest=result["digest"])
        ).status_code
        == 200
    )
    plan = action_plan.get(
        panel.db, panel.user.account_id, panel.user.id, UUID(result["plan_id"])
    )
    assert plan
    requests = {
        row.approval_workflow_id: row for row in action_plan.approvals(panel.db, plan)
    }
    for index, key in enumerate((pause.id, invite.id)):
        item = panel.client.get(path, params={"limit": 1, "offset": index}).json()
        assert item["review"]["cases"] == [str(requests[key].id)]
        assert len(requests[key].tool_args["calls"]) == 1
        assert (
            item["items"][0]["request_id"]
            == requests[key].tool_args["calls"][0]["request_id"]
        )
    assert vote(approval_api, first, requests[invite.id]) == 403
    if first_approved:
        assert vote(approval_api, first, requests[pause.id]) == 200
    card = panel.client.get(path).json()
    assert card["review"]["workflow_status"] == "waiting"
    body = dict(
        action="approve", revision=card["review"]["revision"], digest=result["digest"]
    )
    assert panel.client.post(path, json=body).status_code == 409
    assert vote(approval_api, second, requests[invite.id], "decline") == 200
    assert panel.client.get(path).json()["status"] == "denied"
    assert requests[pause.id].status == ("approved" if first_approved else "cancelled")
    assert panel.client.post(path, json=body).status_code == 200
    assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_dismissal_ends_the_review(
    panel: Fixture, approval_api: TestClient
) -> None:
    """A dismissed review ends the plan and its other routes, like a refusal."""
    from preloop.models.db.session import SyncApprovalSession
    from preloop.services.approval_service import ApprovalService
    from preloop.utils.approval_closure import is_dismissed
    from tests.services.test_agent_injection import INVITE

    first, second = reviewer(panel), reviewer(panel)
    pause = route(panel, [first])
    invite = route(
        panel, [second], priority=1, condition=f"args.operation_id == '{INVITE}'"
    )
    flow = _flow(panel)
    result = await dry(panel, "Dry run: Pause Review and invite guest@example.com")
    applied = panel.client.post(
        path_for(result), json=dict(action="apply", digest=result["digest"])
    )
    assert applied.status_code == 200
    plan = action_plan.get(
        panel.db, panel.user.account_id, panel.user.id, UUID(result["plan_id"])
    )
    assert plan and plan.status == "awaiting"
    rows = {
        row.approval_workflow_id: row for row in action_plan.approvals(panel.db, plan)
    }
    service = ApprovalService(
        cast(AsyncSession, SyncApprovalSession(panel.db)), "http://localhost"
    )
    await service.dismiss_request(rows[pause.id].id, user_id=first.id)

    # Read from the database, before anything reconciles the plan.
    panel.db.expire_all()
    assert plan.status == "denied"
    assert is_dismissed(rows[pause.id]) and rows[pause.id].status == "cancelled"
    assert rows[invite.id].status == "cancelled" and not is_dismissed(rows[invite.id])
    assert vote(approval_api, second, rows[invite.id]) != 200
    assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_changed_access_and_single_call(
    panel: Fixture, approval_api: TestClient
) -> None:
    """A previous quorum cannot authorize a different call or changed access."""
    from tests.services.test_agent_injection import INVITE
    from tests.services.test_agent_panel import _held_invite
    from tests.api.test_effective_access import _server

    flow = _flow(panel)
    voter = reviewer(panel)
    route(panel, [voter], condition=f"args.operation_id == '{INVITE}'")
    path, body, row = await pending(
        panel, "Dry run: Pause Review and invite guest@example.com"
    )
    assert vote(approval_api, voter, row) == 200
    body["revision"] = panel.client.get(path).json()["review"]["revision"]
    _server(panel.db, panel.user.account_id, mode="per_member", auth="oauth")
    assert panel.client.get(path).json()["status"] == "stale"
    assert panel.client.post(path, json=body).status_code == 200
    assert panel.enabled(flow)
    single, card = await _held_invite(panel)
    assert card["workflow_required"] and not card["can_approve"]
    assert (
        panel.client.post(
            single,
            json=dict(digest=card["digest"], revision=card["revision"], approve=True),
        ).status_code
        == 409
    )


@pytest.mark.asyncio
async def test_rollback_and_unbound_voter(
    panel: Fixture, approval_api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed vote leaves no reusable proof, including on the batch route."""
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from preloop.models.db.session import SyncApprovalSession
    from preloop.services.approval_service import ApprovalService

    voter = reviewer(panel)
    route(panel, [voter])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    service = ApprovalService(
        cast(AsyncSession, SyncApprovalSession(panel.db)), "http://localhost"
    )
    with pytest.raises(HTTPException) as refused:
        await service.approve_request(row.id, user_id=voter.id, channel="console")
    assert refused.value.status_code == 403
    monkeypatch.setattr(
        ApprovalService,
        "_enqueue_lifecycle",
        AsyncMock(side_effect=RuntimeError("write failed")),
    )
    token = create_access_token({"sub": str(voter.id)})
    result = approval_api.post(
        "/approval-requests/decide-batch",
        headers={"Authorization": "Bearer " + token},
        json={"ids": [str(row.id)], "approved": True},
    )
    assert result.status_code == 200 and not result.json()["results"][0]["ok"]
    assert row.status == "pending" and not row.responses and not row.decision_evidence
    assert panel.client.post(path, json=body).status_code == 409 and panel.enabled(flow)


@pytest.mark.asyncio
async def test_disabled_gate(
    panel: Fixture, approval_api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Classic and disabled owners cannot open, vote on, or release a plan."""
    voter = reviewer(panel)
    route(panel, [voter])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    for enabled in (False, True):
        console_preference.update(
            panel.db,
            panel.user,
            revision=console_preference.get(panel.db, panel.user).revision,
            changes={"new_console": enabled},
        )
        if enabled:
            monkeypatch.setenv("PRELOOP_AGENT", "false")
        assert panel.client.get(path).status_code == 404
        assert panel.client.post(path, json=body).status_code == 404
        assert vote(approval_api, voter, row) == 403
        assert not row.responses and panel.enabled(flow)


@pytest.mark.asyncio
async def test_team_route(panel: Fixture, approval_api: TestClient) -> None:
    """A routed team member must still belong to that team at release."""
    from preloop.models.crud import crud_team

    voter = reviewer(panel)
    team = crud_team.create(
        panel.db, obj_in={"account_id": panel.user.account_id, "name": "Review"}
    )
    crud_team.add_member(panel.db, team_id=team.id, user_id=voter.id)
    route(panel, [], approver_team_ids=[team.id])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    assert vote(approval_api, voter, row) == 200
    card = panel.client.get(path).json()
    assert card["review"]["workflow_status"] == "approved"
    body["revision"] = card["review"]["revision"]
    crud_team.remove_member(panel.db, team_id=team.id, user_id=voter.id)
    assert panel.client.post(path, json=body).status_code == 200
    assert panel.client.get(path).json()["status"] == "stale" and panel.enabled(flow)


@pytest.mark.asyncio
async def test_visible_cases_and_access_loss(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case links need current visibility. Losing a target closes the entire review."""
    from preloop.services import builtin_conversation as agent

    route(panel, [reviewer(panel)])
    flow = _flow(panel)
    path, body, row = await pending(panel)
    waiting = panel.client.get(path).json()
    events = f"/api/v1/agent/conversations/{waiting['conversation_id']}/events"
    assert waiting["review"]["cases"] == [str(row.id)]
    scope = panel.client.get(events).json()["review_scope"]
    eligibility = agent.eligibility
    denied = dict(can_decisions=False)

    def limited(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Simulate a refreshed grant without access to the approval case."""
        return {**eligibility(*args, **kwargs), **denied}

    monkeypatch.setattr(agent, "eligibility", limited)
    assert panel.client.get(events).json()["review_scope"] != scope
    assert panel.client.get(path).json()["review"]["cases"] == []
    denied["can_pause"] = False
    assert panel.client.get(path).status_code == 403
    assert panel.client.post(path, json=body).status_code == 403
    assert panel.enabled(flow)

"""Shared panel events and checked Undo of changes made through the agent.

Local PostgreSQL and the synthetic release rig only: no model, provider,
email or external transport.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastmcp.exceptions import ToolError
from preloop.api.auth.jwt import create_access_token
from preloop.api.endpoints import agent_panel
from preloop.api.endpoints import flow_conversations as conversations
from preloop.api.endpoints import invitations
from preloop.models import models
from preloop.models.crud import (
    action_receipt,
    agent_hold,
    console_preference,
    crud_flow,
    crud_user,
    crud_user_invitation,
)
from preloop.models.crud import flow_conversation as threads
from preloop.models.schemas.flow import FlowCreate
from preloop.services import action_inverse
from preloop.services.management_tools import ManagementBridge
from preloop.services import builtin_management as broker
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from tests.services.agent_test_support import (  # noqa: F401 - fixture import
    CANARY,
    INJECTION,
    INVITE,
    PAUSE,
    Fixture,
    rig,
)


@pytest.fixture
def panel(
    rig: Fixture,  # noqa: F811 - fixture reuse
    monkeypatch: pytest.MonkeyPatch,
) -> Fixture:
    """Mount the panel routes ahead of the settings routes, as the app does.

    The operator's direct-write switch is on here, so a pause the person asked
    for by name commits with a receipt and Undo. With the switch off the same
    pause waits for a card (``test_agent_acting.py``).
    """
    monkeypatch.setenv("PRELOOP_AGENT_DIRECT_WRITES", "true")
    routes = rig.app.router.routes
    before = len(routes)
    rig.app.include_router(agent_panel.router, prefix="/api/v1")
    added = routes[before:]
    del routes[before:]
    routes[:0] = added
    return rig


def _flow(fx: Fixture, name: str = "Review") -> models.Flow:
    """Create one ordinary account flow for the agent to pause."""
    return crud_flow.create(
        fx.db,
        flow_in=FlowCreate(
            trigger_event_source=None,
            name=name,
            prompt_template="Review",
            agent_type="opencode",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        ),
        account_id=fx.user.account_id,
    )


async def _paused(fx: Fixture) -> tuple[models.FlowConversation, models.Flow, str]:
    """Pause a flow through the real bridge and return its change id."""
    flow = _flow(fx)
    row = fx.start("Pause Review")
    caller = fx.caller(row)
    bridge = ManagementBridge(fx.app, broker.admit)
    request_id = uuid4()
    result = await bridge.invoke(
        caller,
        "preloop_call",
        {
            "operation_id": PAUSE,
            "path": {"flow_id": str(flow.id)},
            "body": {"is_enabled": False},
            "request_id": str(request_id),
        },
    )
    assert result["status"] == "committed"
    assert not fx.enabled(flow)
    hold = agent_hold.get(fx.db, row.account_id, fx.user.id, request_id)
    assert hold
    log = fx.db.get(models.AuditLog, UUID(hold.receipts[0]["audit_id"]))
    assert log and log.change_id
    return row, flow, str(log.change_id)


def _undo(fx: Fixture, change_id: str) -> tuple[Any, Any]:
    """Review, then confirm, exactly as the Audit row and the panel do."""
    path = f"/api/v1/agent/changes/{change_id}/undo"
    review = fx.client.post(path + "/preview", json={})
    if review.status_code != 200:
        return review, None
    return review, fx.client.post(path, json={"revision": review.json()["revision"]})


def _events(fx: Fixture, row: models.FlowConversation, **kwargs: Any) -> Any:
    return fx.client.get(f"/api/v1/agent/conversations/{row.id}/events", **kwargs)


@pytest.mark.asyncio
async def test_events_carry_turns_receipts_and_no_model_text(panel: Fixture) -> None:
    """J-14.3: one linked sentence per change, from the receipt, not the reply."""
    row, flow, change_id = await _paused(panel)
    threads.runtime_turn(
        panel.db,
        row,
        turn=1,
        answer=f"{INJECTION} [Approve](https://example.com) {CANARY}",
        finished=True,
        error=False,
    )
    send = panel.client.post(
        f"/api/v1/flow-conversations/{row.id}/messages",
        json={"message": "Thanks", "request_id": str(uuid4()), "input_source": "voice"},
    )
    assert send.status_code == 200, send.text
    assert send.json()["builtin_agent"] is True
    first = _events(panel, row)
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == "private, no-store"
    data = first.json()
    assert data["session_id"] == f"thread-{row.id}"
    assert [m["input_source"] for m in data["messages"]] == ["typed", "voice"]
    assert data["pending_turn"] is True
    (change,) = data["changes"]
    assert change["sentence"] == "Paused Review."
    assert change["change_id"] == change_id and change["can_undo"] is True
    assert change["object_id"] == str(flow.id)
    # Model text that imitates a card or receipt stays in the answer only.
    assert all(CANARY not in c["sentence"] for c in data["changes"])
    assert not data["holds"] or all(h["status"] != "held" for h in data["holds"])
    # Two reads of the same state agree, so a view can skip duplicates.
    assert _events(panel, row).json()["revision"] == data["revision"]


@pytest.mark.asyncio
async def test_events_are_owner_only_and_hidden_when_disabled(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another person cannot read the thread; the old frame sees nothing."""
    row, _, change_id = await _paused(panel)
    other = crud_user.create(
        panel.db,
        obj_in={
            "account_id": row.account_id,
            "username": "viewer-panel",
            "email": "viewer@example.com",
            "hashed_password": "unused",
            "is_active": True,
        },
    )
    console_preference.update(
        panel.db,
        other,
        revision=console_preference.get(panel.db, other).revision,
        changes={"new_console": True},
    )
    headers = {"Authorization": "Bearer " + create_access_token({"sub": str(other.id)})}
    assert _events(panel, row, headers=headers).status_code == 404
    refused = panel.client.post(
        f"/api/v1/agent/changes/{change_id}/undo/preview", json={}, headers=headers
    )
    assert refused.status_code == 403
    assert refused.json()["detail"] == (
        "Only the person who made this change can undo it."
    )
    monkeypatch.delenv("PRELOOP_AGENT")
    assert _events(panel, row).status_code == 404
    review, _ = _undo(panel, change_id)
    assert review.status_code == 404
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    console_preference.update(
        panel.db,
        panel.user,
        revision=console_preference.get(panel.db, panel.user).revision,
        changes={"new_console": False},
    )
    assert _events(panel, row).status_code == 404


@pytest.mark.asyncio
async def test_undo_resumes_once_and_links_a_new_event(panel: Fixture) -> None:
    """J-14.5: Undo runs the exact inverse as the person, once."""
    row, flow, change_id = await _paused(panel)
    review, done = _undo(panel, change_id)
    assert review.status_code == 200, review.text
    assert review.json()["description"] == "Resume Review. New runs can start again."
    assert review.json()["inverse"] == "flow.resume"
    assert done.status_code == 200, done.text
    assert panel.enabled(flow)
    receipt = done.json()
    assert receipt["conversation_id"] == str(row.id)
    assert receipt["revision"] == review.json()["revision"]
    assert receipt["undo_of"] == change_id
    original = action_receipt.get_change(panel.db, row.account_id, UUID(change_id))
    assert original and receipt["undo_of_audit_id"] == str(original.id)
    line = panel.db.get(models.AuditLog, UUID(receipt["audit_id"]))
    assert line and line.action == "management_undo"
    assert line.user_id == panel.user.id and line.acting_agent_id is None
    assert line.details["undo_of"] == change_id
    again, _ = _undo(panel, change_id)
    assert again.status_code == 409
    assert again.json()["detail"] == "This change was already undone."
    changes = _events(panel, row).json()["changes"]
    assert [c["kind"] for c in changes] == ["change", "undo"]
    assert changes[0]["can_undo"] is False
    assert changes[0]["undo_reason"] == "This change was already undone."
    assert changes[1]["sentence"] == "Resumed Review."


@pytest.mark.asyncio
async def test_changed_inverse_is_refused_with_its_reason(panel: Fixture) -> None:
    """A newer edit wins; Undo explains instead of overwriting it."""
    _, flow, change_id = await _paused(panel)
    review = panel.client.post(
        f"/api/v1/agent/changes/{change_id}/undo/preview", json={}
    ).json()
    current = crud_flow.get(panel.db, id=flow.id, for_update=True)
    assert current
    current.prompt_template = "Review carefully"
    panel.db.commit()
    stale = panel.client.post(
        f"/api/v1/agent/changes/{change_id}/undo",
        json={"revision": review["revision"]},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == (
        "The flow changed after this pause. Review it on the flow page."
    )
    assert not panel.enabled(flow)
    assert not action_receipt.get_undo(panel.db, panel.user.account_id, UUID(change_id))


@pytest.mark.asyncio
async def test_someone_else_resumed_first(panel: Fixture) -> None:
    """The inverse is already in place; nothing is recorded twice."""
    _, flow, change_id = await _paused(panel)
    current = crud_flow.get(panel.db, id=flow.id, for_update=True)
    assert current
    crud_flow.set_lifecycle(panel.db, flow=current, is_enabled=True)
    review, _ = _undo(panel, change_id)
    assert review.status_code == 409
    assert review.json()["detail"] == "Someone already resumed this flow."


@pytest.mark.asyncio
async def test_stale_review_is_refused(panel: Fixture) -> None:
    """A preview binds the exact object version."""
    _, flow, change_id = await _paused(panel)
    refused = panel.client.post(
        f"/api/v1/agent/changes/{change_id}/undo", json={"revision": "0" * 64}
    )
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Review the change again."
    assert not panel.enabled(flow)


@pytest.mark.asyncio
async def test_undo_after_role_loss_refuses_without_success(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """J-14.6: the inverse uses current rights; no new success line."""
    _, flow, change_id = await _paused(panel)
    monkeypatch.setattr(action_inverse, "user_holds_permission", lambda *_: False)
    review, _ = _undo(panel, change_id)
    assert review.status_code == 403
    assert review.json()["detail"] == "Your role no longer allows this Undo."
    assert not panel.enabled(flow)
    assert not action_receipt.get_undo(panel.db, panel.user.account_id, UUID(change_id))


@pytest.mark.asyncio
async def test_closed_window_is_explained(panel: Fixture) -> None:
    """Undo is offered only within the catalogue's window."""
    row, flow, change_id = await _paused(panel)
    log = action_receipt.get_change(panel.db, panel.user.account_id, UUID(change_id))
    assert log
    expires = datetime.fromisoformat(log.details["expires_at"])
    assert (
        timedelta(seconds=590) < expires - datetime.now(UTC) <= timedelta(seconds=600)
    )
    panel.db.execute(
        update(models.AuditLog)
        .where(models.AuditLog.id == log.id)
        .values(
            details={
                **log.details,
                "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
            }
        )
    )
    panel.db.commit()
    review, _ = _undo(panel, change_id)
    assert review.status_code == 409
    assert review.json()["detail"] == "The undo window has closed."
    change = _events(panel, row).json()["changes"][0]
    assert change["can_undo"] is False
    assert change["undo_reason"] == "The undo window has closed."


@pytest.mark.asyncio
async def test_held_invite_needs_the_person_and_undo_cancels_it(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """J-14.2: a held invite waits on the trusted card; Undo cancels it."""
    monkeypatch.setattr(invitations, "send_invitation_email", lambda **_: None)
    row = panel.start("Invite member@example.com")
    caller = panel.caller(row)
    key = uuid4()
    held = await panel.app.state.dynamic_mcp.management_bridge.invoke(
        caller,
        "preloop_call",
        {
            "operation_id": INVITE,
            "body": {"email": "member@example.com"},
            "request_id": str(key),
        },
    )
    assert held["status"] == "held"
    events = _events(panel, row).json()
    assert [h["status"] for h in events["holds"]] == ["held"]
    assert events["changes"] == []
    card = panel.client.get(f"/api/v1/agent/holds/{key}").json()
    decided = panel.client.post(
        f"/api/v1/agent/holds/{key}",
        json={"digest": card["digest"], "revision": card["revision"], "approve": True},
    )
    assert decided.status_code == 200, decided.text
    (change,) = _events(panel, row).json()["changes"]
    assert change["sentence"] == "Invited member@example.com."
    assert change["can_undo"] is True and change["expires_at"] is None
    pending = crud_user_invitation.get_by_email(
        panel.db, email="member@example.com", account_id=row.account_id
    )
    assert pending
    review, done = _undo(panel, change["change_id"])
    assert review.json()["description"] == (
        "Cancel the invitation for member@example.com."
    )
    assert done.status_code == 200, done.text
    panel.db.refresh(pending)
    assert pending.status == "cancelled"


def test_stamp_names_inverse_or_reason() -> None:
    """The inverse is resolved from the catalogue, never from the request."""
    paused = action_inverse.stamp(
        PAUSE,
        {"changes": [{"field": "is_enabled", "before": True, "after": False}]},
    )
    assert paused["inverse_ref"] == "flow.resume" and paused["expires_at"]
    resumed = action_inverse.stamp(
        PAUSE,
        {"changes": [{"field": "is_enabled", "before": False, "after": True}]},
    )
    assert resumed["inverse_ref"] == "flow.pause" and resumed["expires_at"]
    edited = action_inverse.stamp(
        PAUSE, {"changes": [{"field": "name", "before": "Review", "after": "Triage"}]}
    )
    assert edited["inverse_ref"] is None
    assert edited["undo_reason"] == action_inverse.NO_INVERSE
    invited = action_inverse.stamp(INVITE, {"changes": []})
    assert invited["inverse_ref"] == "invitation.cancel"
    assert invited["expires_at"] is None


def test_input_source_is_constrained_and_audited(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """J-14.1: a dictated turn is stored and audited as voice, never as audio."""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        conversations,
        "log_config_change",
        lambda db, **kwargs: recorded.append(kwargs["new_value"]),
    )
    row = panel.start()
    threads.runtime_turn(
        panel.db, row, turn=1, answer="Done", finished=True, error=False
    )
    send = panel.client.post(
        f"/api/v1/flow-conversations/{row.id}/messages",
        json={"message": "Next", "request_id": str(uuid4()), "input_source": "voice"},
    )
    assert send.status_code == 200, send.text
    assert [entry.get("input_source") for entry in recorded] == ["typed", "voice"]
    # No conversation text or audio reaches the audit entry.
    assert all("Next" not in str(entry) for entry in recorded)
    stored = threads.messages(panel.db, row.id)
    assert [m.input_source for m in stored] == ["typed", "voice"]
    with pytest.raises(IntegrityError):
        panel.db.execute(
            update(models.FlowConversationMessage)
            .where(models.FlowConversationMessage.id == stored[0].id)
            .values(input_source="audio")
        )
        panel.db.flush()
    panel.db.rollback()


async def _held_invite(panel: Fixture) -> tuple[str, dict[str, Any]]:
    """Freeze a real single-recipient intent with no external transport."""
    row = panel.start("Invite member@example.com")
    key = uuid4()
    await panel.app.state.dynamic_mcp.management_bridge.invoke(
        panel.caller(row),
        "preloop_call",
        {
            "operation_id": INVITE,
            "body": {"email": "member@example.com"},
            "request_id": str(key),
        },
    )
    path = f"/api/v1/agent/holds/{key}"
    result = panel.client.get(path)
    assert result.status_code == 200, result.text
    return path, result.json()


@pytest.mark.asyncio
async def test_invitee_review_is_not_the_owner_and_cannot_drift(panel: Fixture) -> None:
    """Preview as the new person, then refuse substitution and stale decisions."""
    from tests.api.test_effective_access import _server
    from preloop.api.endpoints.effective_access import sample_schema
    from fastapi import Response

    server = _server(panel.db, panel.user.account_id, mode="per_member", auth="oauth")
    path, card = await _held_invite(panel)
    proposal = card["preview"]
    assert proposal["subject"] == {"kind": "invitee", "id": "member@example.com"}
    assert proposal["invitee"]["tool_set_id"] is None
    samples = proposal["samples"]
    assert 0 < len(samples) <= 5
    assert {s["preview"]["outcome"] for s in samples} == {"indeterminate"}
    assert all(s["preview"]["scope"] == "proposed" for s in samples)
    tool = f"{server.id}/lookup"
    schema = sample_schema(Response(), tool, panel.user, panel.db)
    custom = dict(
        digest=card["digest"],
        revision=card["revision"],
        tool_id=tool,
        schema_revision=schema.revision,
        arguments={},
    )
    check = path + "/preview"
    response = panel.client.post(check, json=custom)
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "indeterminate"
    assert (
        panel.client.post(
            check,
            json={**custom, "subject": {"kind": "member", "id": str(panel.user.id)}},
        ).status_code
        == 422
    )
    assert (
        panel.client.post(check, json={**custom, "revision": "0" * 64}).status_code
        == 409
    )
    decision = {"digest": card["digest"], "approve": True}
    assert panel.client.post(path, json=decision).status_code == 409
    assert (
        panel.client.post(path, json={**decision, "revision": "0" * 64}).status_code
        == 409
    )
    assert not crud_user_invitation.get_by_email(
        panel.db, email="member@example.com", account_id=panel.user.account_id
    )


@pytest.mark.asyncio
async def test_audit_marks_reversal_outside_the_selected_page(panel: Fixture) -> None:
    """A filtered agent page does not include the person's Undo row."""
    from preloop.models.crud import crud_account
    from preloop.services.evidence_selection import event_page, EventSelection

    thread, _, change_id = await _paused(panel)
    _, result = _undo(panel, change_id)
    assert result.status_code == 200
    account = crud_account.get(panel.db, id=panel.user.account_id)
    assert account
    now = datetime.now(UTC)
    selection = EventSelection(
        start=now - timedelta(hours=1),
        end=now + timedelta(seconds=1),
        via_agent=True,
        conversation_id=thread.id,
    )
    (item,) = event_page(panel.db, account, panel.user, selection, limit=1)["items"]
    assert item["change_id"] == change_id
    assert item["undo_reason"] == "This change was already undone."


def test_agent_access_ask_is_self_only_and_idempotent(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server refusal can create a notice, never a tool grant or a turn."""
    from preloop.services import builtin_conversation as agent

    path = "/api/v1/agent/access-request"
    state = panel.state()
    assert (
        panel.client.post(
            path, json={"revision": state["revision"], "reason": "Review work"}
        ).status_code
        == 409
    )
    monkeypatch.setattr(agent, "rollout", lambda *_: False)
    denied = panel.state()
    assert denied["reason"] == "admins_only"
    data = {
        "revision": panel.client.get(path).json()["revision"],
        "reason": "Review work",
    }
    assert (
        panel.client.post(path, json={**data, "user_id": str(uuid4())}).status_code
        == 422
    )
    assert panel.client.post(path, json={**data, "reason": " "}).status_code == 422
    sent = panel.client.post(path, json=data)
    assert sent.status_code == 200, sent.text
    receipt = sent.json()
    assert receipt["state"] == "pending" and receipt["agent_access"]
    assert receipt["case_id"] is None
    assert panel.client.post(path, json=data).json() == receipt
    assert panel.client.get(path).json()["request"] == receipt
    assert (
        panel.client.post(path, json={**data, "reason": "Another reason"}).status_code
        == 409
    )
    from preloop.api.endpoints import access_requests

    panel.app.include_router(access_requests.router, prefix="/api/v1")
    withdrawal = f"/api/v1/access-requests/{receipt['id']}/withdraw"
    assert panel.client.post(withdrawal).json()["state"] == "withdrawn"
    assert panel.client.post(path, json=data).status_code == 409
    assert not panel.client.get(path).json()["request"]
    monkeypatch.setenv("PRELOOP_AGENT", "false")
    assert panel.client.post(path, json=data).status_code == 404


@pytest.mark.asyncio
async def test_independent_workflow_cannot_be_replaced_by_owner(panel: Fixture) -> None:
    """A newly required workflow invalidates review and stays independent."""
    from preloop.models import schemas
    from preloop.models.crud import crud_tool_configuration
    from tests.api.console_inbox_support import workflow

    path, card = await _held_invite(panel)
    assert card["can_approve"] and not card["workflow_required"]
    route = workflow(panel.db, panel.user, users=[str(uuid4())])
    crud_tool_configuration.create(
        panel.db,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(panel.user.account_id),
            tool_name="preloop_call",
            tool_source="builtin",
            approval_workflow_id=route.id,
        ),
    )
    decision = dict(digest=card["digest"], revision=card["revision"], approve=True)
    updated = panel.client.get(path).json()
    assert updated["workflow_required"] and not updated["can_approve"]
    assert updated["revision"] != card["revision"]
    assert panel.client.post(path, json=decision).status_code == 409
    decision["approve"] = False
    assert panel.client.post(path, json=decision).status_code == 409
    decision.update(revision=updated["revision"], approve=True)
    assert panel.client.post(path, json=decision).status_code == 409
    decision.update(approve=False, reason="Cancel this invitation")
    result = panel.client.post(path, json=decision)
    assert result.status_code == 200 and result.json()["decision"] == "denied"
    event = panel.db.get(models.AuditLog, UUID(result.json()["audit_id"]))
    assert event and event.resource_id == card["request_id"]
    assert event.details["reason"] == decision["reason"]
    assert not crud_user_invitation.get_by_email(
        panel.db, email="member@example.com", account_id=panel.user.account_id
    )
    assert panel.client.post(path, json=decision).status_code == 404


@pytest.mark.asyncio
async def test_hold_review_loses_authority(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner cannot retain examples or approve with expired permissions."""
    from preloop.models.crud import tool_sets
    from tests.api.access_request_support import member

    path, card = await _held_invite(panel)
    other = member(panel.db, panel.user)
    headers = {"Authorization": "Bearer " + create_access_token({"sub": str(other.id)})}
    decision = dict(digest=card["digest"], revision=card["revision"], approve=True)
    assert panel.client.get(path, headers=headers).status_code == 404
    assert panel.client.post(path, json=decision, headers=headers).status_code == 404
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: False)
    redacted = panel.client.get(path).json()
    assert redacted["preview"] is None and not redacted["can_approve"]
    check = dict(
        digest=card["digest"],
        revision=card["revision"],
        tool_id="test/read",
        schema_revision="a" * 64,
        arguments={},
    )
    assert panel.client.post(path + "/preview", json=check).status_code == 403
    assert panel.client.post(path, json=decision).status_code == 409
    console_preference.update(
        panel.db,
        panel.user,
        revision=console_preference.get(panel.db, panel.user).revision,
        changes={"new_console": False},
    )
    assert panel.client.get(path).status_code == 404
    assert panel.client.post(path + "/preview", json=check).status_code == 404
    assert panel.client.post(path, json=decision).status_code == 404


@pytest.mark.asyncio
async def test_invite_samples_use_no_other_history_and_bind_inventory(
    panel: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bound a large inventory and reject the previous sample revision after drift."""
    from unittest.mock import Mock
    from preloop.models.crud import access_samples, crud_mcp_server, crud_mcp_tool

    history = Mock(wraps=access_samples.recent_calls)
    monkeypatch.setattr(access_samples, "recent_calls", history)
    client_history = Mock(wraps=access_samples.recent_client_calls)
    monkeypatch.setattr(access_samples, "recent_client_calls", client_history)
    for index in range(5):
        server = crud_mcp_server.create(
            panel.db,
            obj_in=dict(
                account_id=panel.user.account_id,
                name=f"Service {index}",
                tool_prefix=f"svc{index}",
                url=f"https://example.com/{index}",
            ),
        )
        crud_mcp_tool.replace_inventory(
            panel.db,
            server_id=server.id,
            tools=[
                dict(
                    name=f"lookup_{i}",
                    description="Lookup",
                    input_schema={"type": "object", "properties": {}},
                    annotations={"readOnlyHint": i % 2 == 0},
                    discovered_at="2026-12-10",
                )
                for i in range(200)
            ],
        )
    panel.db.commit()
    path, card = await _held_invite(panel)
    samples = card["preview"]["samples"]
    assert len(samples) == 5 and all(s["reason"] != "recent" for s in samples)
    history.assert_not_called()
    client_history.assert_not_called()
    crud_mcp_tool.replace_inventory(
        panel.db, server_id=UUID(samples[0]["tool_id"].split("/")[0]), tools=[]
    )
    panel.db.commit()
    assert panel.client.get(path).json()["revision"] != card["revision"]
    result = panel.client.post(
        path,
        json={
            "approve": True,
            "digest": card["digest"],
            "revision": card["revision"],
        },
    )
    assert result.status_code == 409


@pytest.mark.asyncio
async def test_owner_consent_veto_is_respected(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordinary reviewer permissions cannot bypass a scope-specific veto."""
    from preloop.plugins import account_hooks

    path, card = await _held_invite(panel)
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda _ctx, action, _resource: (
            account_hooks.Decision("deny") if action == "decide_owner_consent" else None
        ),
    )
    blocked = panel.client.get(path).json()
    assert not blocked["can_decide"] and not blocked["can_approve"]
    for approve in (True, False):
        result = panel.client.post(
            path,
            json=dict(
                approve=approve, revision=card["revision"], digest=card["digest"]
            ),
        )
        assert result.status_code == 403


def test_planned_access_preserves_exact_invitation_limits(panel: Fixture) -> None:
    """An omitted assignment, a set and explicit No tools have distinct effects."""
    from fastapi import HTTPException
    from preloop.api.endpoints.agent_review import _invitation
    from tests.api.access_request_support import selection

    target = {"email": "recipient@example.com"}
    group = selection(panel.db, panel.user, "limited")
    bare, _ = _invitation(panel.db, panel.user, target)
    limited, scope = _invitation(
        panel.db, panel.user, {**target, "tool_set_id": str(group.id)}
    )
    empty, _ = _invitation(panel.db, panel.user, {**target, "no_tools": True})
    assert bare.invitee and not bare.invitee.no_tools and not bare.invitee.tool_set_id
    assert limited.invitee and limited.invitee.tool_set_id == group.id
    assert empty.invitee and empty.invitee.no_tools and not empty.invitee.tool_set_id
    group.enabled = False
    panel.db.commit()
    _, changed = _invitation(
        panel.db, panel.user, {**target, "tool_set_id": str(group.id)}
    )
    assert changed != scope
    for extra in (
        {"tool_set_id": str(group.id), "no_tools": True},
        {"workflow_id": str(uuid4())},
        {"role_ids": [str(uuid4())]},
        {"subject": str(panel.user.id)},
    ):
        with pytest.raises(HTTPException) as error:
            _invitation(panel.db, panel.user, {**target, **extra})
        assert error.value.status_code == 409


def test_role_refusal_must_still_apply_when_asking(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A signed-in member cannot submit after role recovery or with the switch off."""
    from preloop.services import builtin_conversation as agent

    path = "/api/v1/agent/access-request"
    assert panel.save().status_code == 200
    with monkeypatch.context() as change:
        change.setattr(
            agent, "user_holds_permission", lambda _db, _user, p: p != "execute_flows"
        )
        assert panel.state()["reason"] == "no_access"
        review = panel.client.get(path)
        assert review.status_code == 200
        data = {"reason": "Review work", "revision": review.json()["revision"]}
    assert panel.client.post(path, json=data).status_code == 409
    console_preference.update(
        panel.db,
        panel.user,
        revision=console_preference.get(panel.db, panel.user).revision,
        changes={"new_console": False},
    )
    assert panel.client.get(path).status_code == 404
    assert panel.client.post(path, json=data).status_code == 404


def _member(fx: Fixture, name: str, *granted: str) -> tuple[models.User, Any]:
    """Add a synthetic member holding only the named permissions."""
    from fastapi.testclient import TestClient

    from tests.permission_helpers import grant_permission

    user = crud_user.create(
        fx.db,
        obj_in={
            "account_id": fx.user.account_id,
            "username": name,
            "email": f"{name}@example.com",
            "hashed_password": "unused",
            "is_active": True,
        },
    )
    for permission in granted:
        grant_permission(fx.db, user, permission)
    console_preference.update(
        fx.db,
        user,
        revision=console_preference.get(fx.db, user).revision,
        changes={"new_console": True},
    )
    token = create_access_token({"sub": str(user.id)})
    return user, TestClient(fx.app, headers={"Authorization": "Bearer " + token})


@pytest.mark.asyncio
async def test_release_seed_personas_and_second_scope(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named seed and positive control with roles enforced.

    The owner (the admin persona) asks the agent to pause a flow that the
    rule holds. An approver and a member holding only read access cannot
    decide it, a flow of a second account cannot be targeted, and only the
    owner releases the fresh digest. The member, who never had write access,
    is then refused both the Undo and an agent pause with a reason, and no
    success is recorded. Reads stay available to the member.
    """
    from preloop.models.crud import crud_account
    from preloop.utils import permissions

    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    approver, approver_client = _member(panel, "approver", "decide_approvals")
    member, member_client = _member(panel, "member", "view_flows")
    other_account = crud_account.create(
        panel.db, obj_in={"organization_name": "Second scope", "is_active": True}
    )
    elsewhere = crud_flow.create(
        panel.db,
        flow_in=FlowCreate(
            trigger_event_source=None,
            name="Review",
            prompt_template="Review",
            agent_type="opencode",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        ),
        account_id=other_account.id,
    )
    flow = _flow(panel)
    state = panel.state()
    rule = {"held": [*state["held"], "flow.pause"], "revision": state["revision"]}
    assert approver_client.put("/api/v1/agent/rule", json=rule).status_code == 403
    assert member_client.put("/api/v1/agent/rule", json=rule).status_code == 403
    assert panel.client.put("/api/v1/agent/rule", json=rule).status_code == 200
    row = panel.start("Pause Review")
    caller = panel.caller(row)
    bridge = panel.app.state.dynamic_mcp.management_bridge
    key = uuid4()
    change: dict[str, Any] = {
        "operation_id": PAUSE,
        "path": {"flow_id": str(flow.id)},
        "body": {"is_enabled": False},
        "request_id": str(key),
    }
    assert (await bridge.invoke(caller, "preloop_call", change))["status"] == "held"
    with pytest.raises(ToolError):
        await bridge.invoke(
            caller,
            "preloop_call",
            {
                **change,
                "path": {"flow_id": str(elsewhere.id)},
                "request_id": str(uuid4()),
            },
        )
    threads.runtime_turn(
        panel.db, row, turn=1, answer="Waiting", finished=True, error=False
    )
    path = f"/api/v1/agent/holds/{key}"
    card = panel.client.get(path).json()
    decision = {"digest": card["digest"], "revision": card["revision"]}
    for client in (approver_client, member_client):
        seen = client.get(path)
        refused = client.post(path, json={**decision, "approve": True})
        assert seen.status_code == 404
        assert refused.status_code == 404
        assert refused.json()["detail"] == "Request unavailable."
    assert panel.enabled(flow)
    hold = agent_hold.get(panel.db, row.account_id, panel.user.id, key)
    assert hold and hold.status == "held"
    released = panel.client.post(path, json={**decision, "approve": True})
    assert released.status_code == 200, released.text
    assert not panel.enabled(flow)
    current = crud_flow.get(panel.db, id=elsewhere.id, refresh=True)
    assert current and current.is_enabled
    panel.db.refresh(hold)
    log = panel.db.get(models.AuditLog, UUID(hold.receipts[0]["audit_id"]))
    assert log and log.change_id
    change_id = str(log.change_id)

    # The member never had write access: refused with a reason, no success.
    undo = f"/api/v1/agent/changes/{change_id}/undo"
    refused = member_client.post(undo + "/preview", json={})
    assert refused.status_code == 403
    direct = member_client.post(undo, json={"revision": "0" * 64})
    reason = "Only the person who made this change can undo it."
    assert refused.json()["detail"] == reason
    assert direct.status_code == 403 and direct.json()["detail"] == reason
    assert not member_client.get("/api/v1/agent/eligibility").json()["available"]
    monkeypatch.setattr(conversations.agent, "rollout", lambda *_: True)
    opened_key = uuid4()
    opened = member_client.post(
        f"/api/v1/flows/{row.flow_id}/conversations",
        json={"request_id": str(opened_key), "message": "Resume Review"},
    )
    assert opened.status_code == 403
    assert "execute_flows" in opened.json()["detail"]
    assert not threads.list_conversations(
        panel.db, member.account_id, owner_id=member.id
    )
    settings = member_client.put(
        "/api/v1/agent/settings",
        json={
            "revision": panel.state()["revision"],
            "enabled": True,
            "daily_usd": "1",
            "tools": ["preloop_call"],
        },
    )
    assert settings.status_code == 403
    assert settings.json()["detail"] == (
        "Only an eligible administrator can change this setting."
    )
    assert not panel.enabled(flow)
    assert not action_receipt.get_undo(panel.db, panel.user.account_id, UUID(change_id))
    assert member_client.get("/api/v1/flows/summary").status_code == 200

    # The owner who made the change can still undo it.
    review, done = _undo(panel, change_id)
    assert review.status_code == 200 and done.status_code == 200, done.text
    assert panel.enabled(flow)

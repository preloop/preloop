"""Management changes through the application's own short-lived sessions.

The other agent tests share one session between the bridge and the test. That
hid rows being read after ``run_db_async`` had closed their session. Here
every request and every lookup opens, rolls back and closes its own.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_review, invitations
from preloop.models import models
from preloop.models.crud import (
    action_plan,
    agent_hold,
    agent_settings,
    crud_account,
    crud_flow,
    crud_role,
    crud_user,
    crud_user_role,
    flow_conversation,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.services.dynamic_mcp_server import UserContext

from tests.services.test_agent_injection import INVITE, PAUSE, Fixture, build_rig

GUEST = "member@example.com"


@pytest.fixture
def live(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fixture]:
    """Commit one synthetic account, then let the application open its sessions."""
    suffix = uuid4().hex
    with Session(db_engine, expire_on_commit=False) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": f"Holds {suffix}", "is_active": True}
        )
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "email": f"holds-{suffix}@example.com",
                "username": f"holds-{suffix}",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "synthetic-unused-password",
                "user_source": "local",
            },
        )
        owner = crud_role.get_by_name(db, name="owner")
        assert owner
        crud_user_role.create(db, obj_in={"user_id": user.id, "role_id": owner.id})
        db.commit()
        account_id = account.id
        try:
            fx = build_rig(db, user, monkeypatch, own_sessions=True)
            monkeypatch.setattr(
                invitations, "send_invitation_email", lambda **_kwargs: True
            )
            db.commit()
            yield fx
        finally:
            db.rollback()
            for model in (models.AgentSettings, models.Flow, models.AIModel):
                db.execute(delete(model).where(model.account_id == account_id))
            db.execute(delete(models.Account).where(models.Account.id == account_id))
            db.commit()


@pytest.fixture
def direct(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn the operator's direct-write switch on. It is off by default."""
    monkeypatch.setenv("PRELOOP_AGENT_DIRECT_WRITES", "true")


def _flow(fx: Fixture, name: str) -> models.Flow:
    """Commit one enabled flow."""
    flow = crud_flow.create(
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
    fx.db.commit()
    return flow


def _caller(fx: Fixture, message: str) -> UserContext:
    """Start a turn and release the setup session's transaction."""
    caller = fx.caller(fx.start(message))
    fx.db.commit()
    return caller


async def _call(fx: Fixture, caller: UserContext, **args: Any) -> dict[str, Any]:
    """Call the bridge as the agent does."""
    bridge = fx.app.state.dynamic_mcp.management_bridge
    result: dict[str, Any] = await bridge.invoke(caller, "preloop_call", args)
    return result


def _count(fx: Fixture, model: Any, *conditions: Any) -> int:
    """Count committed rows of this account."""
    fx.db.rollback()
    return int(
        fx.db.scalar(
            select(func.count())
            .select_from(model)
            .where(model.account_id == fx.user.account_id, *conditions)
        )
        or 0
    )


def _invitations(fx: Fixture) -> int:
    return _count(fx, models.UserInvitation, models.UserInvitation.email == GUEST)


def _changes(fx: Fixture) -> int:
    return _count(fx, models.AuditLog, models.AuditLog.action == "management_change")


async def _held(fx: Fixture) -> tuple[UserContext, dict[str, Any], str, dict[str, Any]]:
    """Hold an invitation and read the card the person decides on."""
    caller = _caller(fx, f"Invite {GUEST}")
    args = {
        "operation_id": INVITE,
        "body": {"email": GUEST},
        "request_id": str(uuid4()),
    }
    held = await _call(fx, caller, **args)
    assert held["status"] == "held"
    path = f"/api/v1/agent/holds/{args['request_id']}"
    card = fx.client.get(path)
    assert card.status_code == 200, card.text
    decision = {key: card.json()[key] for key in ("digest", "revision")}
    return caller, args, path, decision


@pytest.mark.asyncio
async def test_an_approved_change_is_applied_once(live: Fixture) -> None:
    """Approval applies it, and every repeat returns the same receipt."""
    caller, args, path, decision = await _held(live)
    assert _invitations(live) == 0
    approved = live.client.post(path, json={**decision, "approve": True})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "committed"
    assert _invitations(live) == _changes(live) == 1

    again = live.client.post(path, json={**decision, "approve": True})
    assert again.status_code == 200, again.text
    assert again.json() == approved.json()
    replay = await _call(live, caller, **args)
    assert replay["status"] == "committed"
    assert replay["receipts"] == approved.json()["receipts"]
    assert _invitations(live) == _changes(live) == 1

    other = {**decision, "digest": "0" * 64, "approve": True}
    assert live.client.post(path, json=other).status_code == 409
    assert live.client.post(path, json={**decision, "approve": False}).status_code == (
        404
    ), "an applied change can no longer be denied"


@pytest.mark.asyncio
async def test_a_denied_change_is_never_applied(live: Fixture) -> None:
    """Neither a later approval nor the agent can bring it back."""
    caller, args, path, decision = await _held(live)
    denied = live.client.post(path, json={**decision, "approve": False})
    assert denied.status_code == 200, denied.text
    assert denied.json()["decision"] == "denied"
    late = live.client.post(path, json={**decision, "approve": True})
    assert late.status_code == 404
    refused = {"status": "denied", "request_id": args["request_id"]}
    assert await _call(live, caller, **args) == refused
    other = {**args, "body": {"email": "other@example.com"}}
    with pytest.raises(ToolError):
        await _call(live, caller, **other)
    assert _invitations(live) == _changes(live) == 0

    # When the person asks again, the old request stays denied. Only a new one
    # can be held for a new decision.
    thread = live.db.scalars(
        select(models.FlowConversation).filter_by(owner_user_id=live.user.id)
    ).one()
    flow_conversation.runtime_turn(
        live.db, thread, turn=1, answer="Denied", finished=True, error=False
    )
    said = live.client.post(
        f"/api/v1/flow-conversations/{thread.id}/messages",
        json={"request_id": str(uuid4()), "message": f"Invite {GUEST}"},
    )
    assert said.status_code == 200, said.text
    assert await _call(live, caller, **args) == refused
    asked_again = await _call(live, caller, **{**args, "request_id": str(uuid4())})
    assert asked_again["status"] == "held"
    assert _invitations(live) == _changes(live) == 0


@pytest.mark.asyncio
async def test_a_request_closed_without_a_decision_is_not_held(live: Fixture) -> None:
    """A finished turn closes the card, and nobody refused it."""
    caller, args, _, _ = await _held(live)
    live.db.execute(
        update(models.AgentHold)
        .where(models.AgentHold.account_id == live.user.account_id)
        .values(status="cancelled")
    )
    live.db.commit()
    with pytest.raises(ToolError, match="closed"):
        await _call(live, caller, **args)
    assert _invitations(live) == _changes(live) == 0


@pytest.mark.asyncio
async def test_a_change_without_approval_reports_success(
    live: Fixture, direct: None
) -> None:
    """The agent hears that the flow was paused, and a retry changes nothing."""
    flow = _flow(live, "Nightly review")
    caller = _caller(live, "Pause Nightly review")
    args = {
        "operation_id": PAUSE,
        "path": {"flow_id": str(flow.id)},
        "body": {"is_enabled": False},
        "request_id": str(uuid4()),
    }
    done = await _call(live, caller, **args)
    assert done["status"] == "committed" and len(done["receipts"]) == 1
    live.db.rollback()
    assert not live.enabled(flow)
    revision = flow.config_revision

    again = await _call(live, caller, **args)
    assert again["status"] == "committed" and again["receipts"] == done["receipts"]
    live.db.rollback()
    assert not live.enabled(flow) and flow.config_revision == revision
    assert _changes(live) == 1


@pytest.mark.asyncio
async def test_a_retry_after_a_lost_answer_returns_the_receipt(
    live: Fixture, monkeypatch: pytest.MonkeyPatch, direct: None
) -> None:
    """The change is applied, the answer fails, and the retry finds it."""
    flow = _flow(live, "Nightly review")
    caller = _caller(live, "Pause Nightly review")
    key = uuid4()
    args = {
        "operation_id": PAUSE,
        "path": {"flow_id": str(flow.id)},
        "body": {"is_enabled": False},
        "request_id": str(key),
    }
    bridge = live.app.state.dynamic_mcp.management_bridge
    dispatch = bridge.http.dispatch

    async def lost(*call: Any, mutation: Any = None) -> Any:
        """Commit, then lose the answer as a dropped connection does."""
        result = await dispatch(*call, mutation=mutation)
        if mutation is not None:
            raise ConnectionError("The answer was lost.")
        return result

    with monkeypatch.context() as broken:
        broken.setattr(bridge.http, "dispatch", lost)
        with pytest.raises(ConnectionError):
            await _call(live, caller, **args)
    live.db.rollback()
    assert not live.enabled(flow)
    stored = agent_hold.get(live.db, live.user.account_id, live.user.id, key)
    assert stored
    retried = await _call(live, caller, **args)
    assert retried == {"status": "committed", "receipts": stored.receipts}
    assert _changes(live) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("point", ["review", "commit"])
async def test_a_parallel_approval_returns_the_same_receipt(
    live: Fixture, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """The slower of two equal approvals reports the change, not an error."""
    _, _, path, decision = await _held(live)
    body = {**decision, "approve": True}
    faster: list[Any] = []
    bridge = live.app.state.dynamic_mcp.management_bridge
    dispatch, review = bridge.http.dispatch, agent_review.review

    async def dispatch_after(*call: Any, mutation: Any = None) -> Any:
        """Let the other approval commit just before this one does."""
        if mutation is not None and not faster:
            faster.append(None)
            await dispatch(*call, mutation=mutation)
        return await dispatch(*call, mutation=mutation)

    def review_after(*call: Any) -> Any:
        """Let the other approval finish before this one is checked."""
        if not faster:
            faster.append(None)
            faster[0] = live.client.post(path, json=body)
        return review(*call)

    if point == "commit":
        monkeypatch.setattr(bridge.http, "dispatch", dispatch_after)
    else:
        monkeypatch.setattr(agent_review, "review", review_after)
    slower = live.client.post(path, json=body)
    assert faster and slower.status_code == 200, slower.text
    assert slower.json()["status"] == "committed" and slower.json()["receipts"]
    if faster[0] is not None:
        assert slower.json() == faster[0].json()
    assert _invitations(live) == _changes(live) == 1


@pytest.mark.asyncio
async def test_a_retired_flow_does_not_make_a_name_ambiguous(live: Fixture) -> None:
    """Only flows that can still be chosen count as a match."""
    flow, retired = _flow(live, "Nightly Review"), _flow(live, "nightly review")
    retired.retired_at = datetime.now(UTC)
    live.db.commit()
    account = live.user.account_id
    names = "NIGHTLY review"
    assert agent_settings.flow_targets(live.db, account, names) == [flow]
    selector = {"action": "flow.pause", "name": names}
    assert [row for row, _ in action_plan.candidates(live.db, account, selector)] == [
        flow
    ]
    retired.retired_at = None
    live.db.commit()
    assert len(agent_settings.flow_targets(live.db, account, names)) == 2
    assert len(action_plan.candidates(live.db, account, selector)) == 2


@pytest.mark.asyncio
async def test_a_flow_is_found_in_any_case_but_never_guessed(
    live: Fixture, direct: None
) -> None:
    """Upper and lower case do not matter, unless two flows then match."""
    flow = _flow(live, "Nightly Review")
    caller = _caller(live, "pause the flow nightly review")
    done = await _call(
        live,
        caller,
        operation_id=PAUSE,
        path={"flow_id": str(flow.id)},
        body={"is_enabled": False},
        request_id=str(uuid4()),
    )
    assert done["status"] == "committed"


@pytest.mark.asyncio
async def test_two_flows_that_differ_only_in_case_are_never_guessed(
    live: Fixture, direct: None
) -> None:
    """Neither runs directly. Each waits for the person on a card."""
    first, second = _flow(live, "Nightly Review"), _flow(live, "nightly review")
    caller = _caller(live, "Pause Nightly Review")
    for flow in (first, second):
        held = await _call(
            live,
            caller,
            operation_id=PAUSE,
            path={"flow_id": str(flow.id)},
            body={"is_enabled": False},
            request_id=str(uuid4()),
        )
        assert held["status"] == "held" and held["proposer"] == "agent"
        live.db.rollback()
        assert live.enabled(flow)

"""Private panel admission, including first use with restrictive account roles."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from preloop.api.endpoints import flow_conversations
from preloop.api.auth.jwt import create_access_token
from preloop.models import models
from preloop.models.crud import (
    agent_reservation,
    agent_settings,
    console_preference,
    crud_account,
    crud_account_halt,
    crud_api_key,
    crud_person,
    crud_role,
    crud_user_role,
    crud_user,
    flow_conversation,
)
from preloop.plugins import account_hooks as hooks
from preloop.services import builtin_conversation as agent
from preloop.services import builtin_management
from preloop.utils import permissions
from preloop.services import (
    flow_execution_dispatcher as dispatcher,
    flow_trigger_service,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests.permission_helpers import grant_permission
from tests.services.agent_test_support import PAUSE, Fixture, build_rig, rig  # noqa: F401
from tests.services.test_agent_panel import _flow, _member, panel  # noqa: F401

CHAT = "/api/v1/agent/conversations"
ACCESS = "/api/v1/agent/eligibility"


def enable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt in to both operator settings with a positive daily limit."""
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "all")
    monkeypatch.setenv("PRELOOP_AGENT_DEFAULT_ON", "true")
    monkeypatch.setenv("PRELOOP_AGENT_DAILY_USD", "2.50")


def ask(fx: Fixture) -> dict[str, str]:
    """Create one independent request using the reviewed model."""
    return dict(
        request_id=str(uuid4()), message="Help me set up.", model_id=str(fx.model.id)
    )


@pytest.mark.parametrize(
    ("role", "available"),
    [
        ("owner", True),
        ("admin", True),
        ("developer", True),
        ("editor", True),
        ("executor", True),
        ("analyst", True),
        ("viewer", True),
        ("tracker_manager", False),
    ],
)
def test_system_roles(
    panel: Fixture,  # noqa: F811 - fixture reuse
    role: str,
    available: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Model visibility still applies when flow permissions are unnecessary."""

    enable(monkeypatch)
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    user, client = _member(panel, "example")
    assigned = crud_role.get_by_name(panel.db, name=role)
    assert assigned
    crud_user_role.create(panel.db, obj_in=dict(user_id=user.id, role_id=assigned.id))
    state = client.get(ACCESS).json()
    assert state["rollout"]
    assert state["available"] is available
    assert (client.post(CHAT, json=ask(panel)).status_code == 200) is available
    assert state["can_choose_model"] is (role in {"owner", "admin", "editor"})


def restrictive(
    ctx: hooks.AuthorizationContext, action: str, resource: Any
) -> hooks.Decision | None:
    """Deny flow endpoints, resource visibility and run authorization."""
    if action in {
        "execute_flows",
        "view_flows",
        "view_runtime_sessions",
        hooks.ACTION_FLOW_RUN,
    } or (
        action == hooks.ACTION_RESOURCE_VIEW
        and ctx.attributes.get("resource_type") == hooks.VISIBLE_FLOW
    ):
        return hooks.Decision("deny")
    return None


@pytest.mark.parametrize("role", ["developer", "viewer"])
def test_selected_membership(
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    """Only listed memberships can chat, and removal revokes access."""
    enable(monkeypatch)
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "selected")
    user, client = _member(panel, "example")
    assigned = crud_role.get_by_name(panel.db, name=role)
    assert assigned
    crud_user_role.create(panel.db, obj_in=dict(user_id=user.id, role_id=assigned.id))
    monkeypatch.delenv("PRELOOP_AGENT_USER_IDS", raising=False)
    assert panel.state()["can_manage"]
    assert not client.get(ACCESS).json()["rollout"]
    invalid = (
        f",*,{user.email},{user.account_id},{user.person_id},{user.id.hex},{user.id}x"
    )
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", invalid)
    assert not client.get(ACCESS).json()["rollout"]
    assert client.post(CHAT, json=ask(panel)).status_code == 403
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", f"{invalid}, {user.id} ,")
    state = client.get(ACCESS).json()
    assert state["available"]
    assert not state["can_manage"] and not state["can_rules"]
    with monkeypatch.context() as patch:
        hosted = models.AIModel(id=uuid4(), name="Hosted example")
        patch.setattr(agent, "choose_model", lambda *_: (hosted, "ready", None))
        patch.setattr(agent, "_opening_cost", lambda *_: Decimal("0.01"))
        full = (Decimal("2.50"), Decimal(0))
        patch.setattr(agent_reservation, "day_totals", lambda *_: full)
        assert client.get(ACCESS).json()["reason"] == "daily_cap"
        assert client.post(CHAT, json=ask(panel)).status_code == 403
    result = client.post(CHAT, json=ask(panel))
    assert result.status_code == 200
    thread = flow_conversation.get(panel.db, UUID(result.json()["id"]), user.account_id)
    assert thread and thread.owner_user_id == user.id
    assert agent.live_owner(panel.db, thread) == user
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", "")
    with pytest.raises(HTTPException, match="access changed") as error:
        agent.live_owner(panel.db, thread)
    assert error.value.status_code == 403
    assert client.post(CHAT, json=ask(panel)).status_code == 403


@pytest.mark.parametrize("mode", ["all", "selected"])
def test_member_chat_is_private(
    mode: str,
    panel: Fixture,  # noqa: F811 - fixture reuse
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the human owner's panel can use this host without flow access."""
    enable(monkeypatch)
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    user, client = _member(panel, "member", "view_ai_models")

    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", mode)
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", str(user.id))
    monkeypatch.setattr(hooks, "_authorizer", restrictive)
    state = client.get(ACCESS).json()
    assert state["available"] and state["flow_id"] is None
    assert not any(
        state[k] for k in ("can_pause", "can_invite", "can_manage", "can_sessions")
    )
    assert not agent_settings.get(panel.db, user.account_id)
    body = ask(panel)
    assert client.post(CHAT, json={**body, "model_id": str(uuid4())}).status_code == 409
    assert not agent_settings.get(panel.db, user.account_id)
    result = client.post(CHAT, json=body)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["owner_user_id"] == str(user.id)
    assert client.post(CHAT, json=body).json()["turns"] == 1
    thread = flow_conversation.get(panel.db, UUID(data["id"]), user.account_id)
    assert thread and agent.live_owner(panel.db, thread) == user
    path = f"{CHAT}/{thread.id}"
    assert client.get(path + "/events").status_code == 200
    assert agent.history_flow_id(panel.db, user) is None
    assert client.get(f"/api/v1/flow-conversations/{thread.id}").status_code in {
        403,
        404,
    }
    assert panel.client.get(path + "/events").status_code == 404
    assert panel.client.post(path + "/messages", json=ask(panel)).status_code == 404
    assert panel.client.post(path + "/end").status_code == 404
    flow_conversation.runtime_turn(
        panel.db, thread, turn=1, answer="Ready", finished=True, error=False
    )
    reply = client.post(path + "/messages", json=ask(panel))
    assert reply.status_code == 200, reply.text
    assert reply.json()["turns"] == 2
    assert client.post(path + "/end").status_code == 200
    assert panel.save(enabled=False).status_code == 200
    assert client.get(ACCESS).json()["reason"] == "account_off"
    assert client.post(CHAT, json=ask(panel)).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["all", "selected"])
async def test_chat_does_not_grant_tool_permissions(
    mode: str,
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The member's real management bridge still refuses an ordinary flow edit."""
    enable(monkeypatch)
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    user, client = _member(panel, "member", "view_ai_models")
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", mode)
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", str(user.id))
    monkeypatch.setattr(hooks, "_authorizer", restrictive)
    target = _flow(panel)
    member = Fixture(panel.db, user, client, panel.model, panel.app)
    body = {**ask(member), "message": "Pause Review"}
    assert client.post(CHAT, json=body).status_code == 200
    thread = flow_conversation.get(panel.db, UUID(body["request_id"]), user.account_id)
    assert thread
    caller = member.caller(thread)
    grant = builtin_management.admission(panel.db, caller)
    assert grant and grant.user_id == user.id
    bridge = panel.app.state.dynamic_mcp.management_bridge
    with pytest.raises(ToolError):
        await bridge.invoke(
            caller,
            "preloop_call",
            {
                "operation_id": PAUSE,
                "path": {"flow_id": str(target.id)},
                "body": {"is_enabled": False},
                "request_id": str(uuid4()),
            },
        )
    assert panel.enabled(target)


@pytest.mark.parametrize("mode", ["all", "selected"])
def test_chat_does_not_grant_account_controls(
    mode: str,
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Model access lets a member chat without letting them override an opt-out."""
    enable(monkeypatch)
    user, client = _member(panel, "member", "view_ai_models")
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", mode)
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", str(user.id))
    member = Fixture(panel.db, user, client, panel.model, panel.app)
    state = member.state()
    assert state["available"], state
    assert not state["can_manage"] and not state["can_rules"]
    assert panel.save(enabled=False).status_code == 200
    assert member.save().status_code == 403
    assert member.state()["reason"] == "account_off"


def test_dispatch_requires_the_current_private_execution(
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker admission requires the exact persisted execution and its owner."""
    enable(monkeypatch)
    body = ask(panel)
    assert panel.client.post(CHAT, json=body).status_code == 200
    thread = flow_conversation.get(
        panel.db, UUID(body["request_id"]), panel.user.account_id
    )
    assert thread
    current = flow_conversation.current_execution(panel.db, thread)
    assert current
    flow = current.flow
    event = {
        "_conversation_id": str(thread.id),
        "_session_thread_id": str(thread.id),
        "_conversation_owner_user_id": str(panel.user.id),
    }

    def execution(**changes: str) -> models.FlowExecution:
        """Build a handoff without changing the saved run."""
        return models.FlowExecution(
            id=current.id, flow_id=flow.id, trigger_event_details={**event, **changes}
        )

    agent.authorize_dispatch(panel.db, flow, execution())
    for key in event:
        with pytest.raises(PermissionError, match="Private conversation"):
            agent.authorize_dispatch(panel.db, flow, execution(**{key: str(uuid4())}))


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["dispatch_execute", "dispatch_resume"])
async def test_oss_redispatch_requires_private_binding(
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """Without a plugin, recovery must still reject an incomplete owner binding."""
    enable(monkeypatch)
    monkeypatch.setattr(hooks, "_authorizer", None)
    body = ask(panel)
    assert panel.client.post(CHAT, json=body).status_code == 200
    thread = flow_conversation.get(
        panel.db, UUID(body["request_id"]), panel.user.account_id
    )
    assert thread and thread.execution_id
    # The fixture launch records the conversation ID alone, without the
    # worker event's owner and session alias. Share its isolated transaction.
    monkeypatch.setattr("preloop.models.db.session.get_engine", panel.db.get_bind)
    publish = AsyncMock()
    monkeypatch.setattr(dispatcher, "_dispatch", publish)
    with pytest.raises(PermissionError, match="Private conversation"):
        await getattr(dispatcher, operation)(thread.execution_id)
    publish.assert_not_awaited()


def test_rule_before_first_send_preserves_enabled_policy(
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rule can persist the enabled policy before the first host exists."""
    enable(monkeypatch)
    state = panel.state()
    saved = panel.client.put(
        "/api/v1/agent/rule",
        json={"held": state["held"], "revision": state["revision"]},
    )
    assert saved.status_code == 200
    assert saved.json()["enabled"] and saved.json()["flow_id"] is None
    monkeypatch.delenv("PRELOOP_AGENT_DEFAULT_ON")
    assert panel.state()["available"]
    result = panel.client.post(CHAT, json=ask(panel))
    assert result.status_code == 200, result.text
    policy = agent_settings.get(panel.db, panel.user.account_id)
    assert policy and policy.flow_id == UUID(result.json()["flow_id"])
    assert policy.daily_usd == Decimal("2.50")


def test_selected_is_account_specific(
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second membership for the same person does not inherit the pilot."""
    user, _ = _member(panel, "example")
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "selected")
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", str(user.id))
    other = crud_account.create(panel.db, obj_in={"organization_name": "Second"})
    new_user = crud_user.create(
        panel.db,
        obj_in=dict(
            account_id=other.id,
            person_id=user.person_id,
            username="second",
            email=user.email,
            is_active=True,
        ),
    )
    assert new_user.person_id == user.person_id
    assert agent.rollout(panel.db, user)
    assert not agent.rollout(panel.db, new_user)


@pytest.mark.parametrize("mode", ["all", "selected"])
def test_rollout_requires_active_membership(
    mode: str,
    panel: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither an inactive account nor a suspended person qualifies."""
    enable(monkeypatch)
    user, _ = _member(panel, "member")
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", mode)
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", str(user.id))
    assert agent.rollout(panel.db, user)
    user.is_active = False
    assert not agent.rollout(panel.db, user)
    user.is_active = True
    account = crud_account.get(panel.db, id=user.account_id)
    assert account
    account.is_active = False
    assert not agent.rollout(panel.db, user)


def test_default_and_refusals(
    panel: Fixture,  # noqa: F811 - fixture reuse
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Old installations, invalid modes and disabled accounts stay closed."""
    user, client = _member(panel, "member")
    monkeypatch.setenv("PRELOOP_AGENT_USER_IDS", str(user.id))
    for setting in ("PRELOOP_AGENT_ROLLOUT", "PRELOOP_AGENT_DEFAULT_ON"):
        monkeypatch.delenv(setting, raising=False)
    assert client.get(ACCESS).json()["reason"] == "rollout"
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "admins")
    assert client.get(ACCESS).json()["reason"] == "admins_only"
    monkeypatch.delenv("PRELOOP_AGENT_ACCOUNTS", raising=False)
    for mode in ("opt-in", "unknown"):
        monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", mode)
        assert client.get(ACCESS).json()["reason"] == "rollout"
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "all")
    assert client.get(ACCESS).json()["reason"] == "account_off"
    enable(monkeypatch)
    assert panel.state()["available"]
    assert not agent_settings.get(panel.db, panel.user.account_id)
    hosted = models.AIModel(id=uuid4(), name="Hosted example")
    monkeypatch.setenv("PRELOOP_AGENT_DAILY_USD", "0")
    assert panel.state()["reason"] == "available"
    with monkeypatch.context() as patch:
        patch.setattr(agent, "choose_model", lambda *_: (hosted, "ready", None))
        assert panel.state()["reason"] == "cap_missing"
    enable(monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(agent, "choose_model", lambda *_: (None, "missing", None))
        assert panel.state()["reason"] == "no_model"
        assert panel.client.post(CHAT, json=ask(panel)).status_code == 403
    key = crud_api_key.create_with_owner(
        panel.db, owner_username=panel.user.username, obj_in={"name": "Example"}
    )
    delegated = create_access_token(
        {"sub": str(panel.user.id), "impersonated_by": str(uuid4())}
    )
    for token in (key.key, delegated):
        headers = {"Authorization": f"Bearer {token}"}
        assert panel.client.get(ACCESS, headers=headers).status_code in {401, 403}
        assert panel.client.post(
            CHAT, json=ask(panel), headers=headers
        ).status_code in {401, 403}
    crud_account_halt.transition_scopes(
        panel.db,
        account_id=panel.user.account_id,
        user_id=panel.user.id,
        scopes=["flows"],
        active=True,
    )
    assert panel.state()["reason"] == "emergency_stop"
    assert panel.client.post(CHAT, json=ask(panel)).status_code == 403
    assert not agent_settings.get(panel.db, panel.user.account_id)
    assert panel.save(enabled=False).status_code == 200
    crud_account_halt.transition_scopes(
        panel.db,
        account_id=panel.user.account_id,
        user_id=panel.user.id,
        scopes=["flows"],
        active=False,
    )
    assert panel.state()["reason"] == "account_off"
    assert panel.client.post(CHAT, json=ask(panel)).status_code == 403
    assert panel.save().status_code == 200
    with monkeypatch.context() as patch:
        full = (Decimal(1), Decimal(0))
        patch.setattr(agent_reservation, "day_totals", lambda *_: full)
        patch.setattr(agent, "_opening_cost", lambda *_: Decimal("0.01"))
        assert panel.state()["reason"] == "available"
        patch.setattr(agent, "choose_model", lambda *_: (hosted, "ready", None))
        assert panel.state()["reason"] == "daily_cap"
        refused = panel.client.post(CHAT, json=ask(panel))
        assert refused.status_code == 403
        assert "resets at midnight UTC" in refused.json()["detail"]
    console_preference.update(
        panel.db,
        panel.user,
        revision=console_preference.get(panel.db, panel.user).revision,
        changes={"new_console": False},
    )
    assert panel.state()["reason"] == "old_console"
    assert panel.client.post(CHAT, json=ask(panel)).status_code == 403


def test_first_sends_share_one_host(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent first requests from separate transactions share one binding."""
    email = f"member-{uuid4().hex}@example.com"
    with Session(db_engine) as db:
        account = crud_account.create(db, obj_in={"organization_name": "Example"})
        account_id = account.id
        try:
            user = crud_user.create(
                db,
                obj_in=dict(
                    account_id=account_id,
                    username=uuid4().hex,
                    email=email,
                    hashed_password="unused",
                    is_active=True,
                ),
            )
            grant_permission(db, user, "view_ai_models")
            dispatch = flow_conversations.dispatch
            fx = build_rig(db, user, monkeypatch, own_sessions=True)
            # Exercise the actual trigger, both authorization checks and the
            # worker publication gate. Only the external queue is replaced.
            monkeypatch.setattr(flow_conversations, "dispatch", dispatch)
            monkeypatch.setattr(flow_trigger_service, "get_nats_client", AsyncMock())
            monkeypatch.setattr(
                dispatcher, "flow_execution_worker_enabled", lambda: True
            )
            publish = AsyncMock(return_value=True)
            monkeypatch.setattr(dispatcher, "_dispatch", publish)
            monkeypatch.setattr(hooks, "_authorizer", restrictive)
            enable(monkeypatch)
            db.commit()
            gate = Barrier(2, timeout=10)

            def send(body: dict[str, str]) -> str:
                """Issue one independent first Send."""
                gate.wait()
                result = fx.client.post(CHAT, json=body)
                assert result.status_code == 200, result.text
                return str(result.json()["flow_id"])

            with ThreadPoolExecutor(max_workers=2) as pool:
                ids = list(pool.map(send, [ask(fx), ask(fx)]))
            policy = agent_settings.get(db, account_id)
            assert publish.await_count == 2
            assert policy and policy.daily_usd == Decimal("2.50")
            assert policy.revision == 1 and ids == [str(policy.flow_id)] * 2
        finally:
            db.rollback()
            crud_account.delete_where_in(db, column="id", values=[account_id])
            crud_person.delete_unattached(db, emails=[email])
            db.commit()

"""Live session events follow the setting that hides other people's sessions."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.websocket_manager import WebSocketManager
from tests.services.test_execution_event_cost import (  # noqa: F401
    _connect,
    event,
    manager,
    viewer,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def agent(db_session: Session, test_user: models.User) -> models.ManagedAgent:
    """The account owner's agent, with one session."""
    row = crud.crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="codex",
        session_source_id="example",
        started_at=datetime(2026, 1, 1),
    )
    return crud.crud_managed_agent.upsert_from_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=row.id,
        display_name="Example",
        session_source_type="codex",
        session_source_id="example",
        owner_user_id=test_user.id,
    )


def hide_others(db: Session, user: models.User) -> None:
    """Turn off "Members can view other people's sessions"."""
    account = crud.crud_account.get(db, id=user.account_id)
    assert account is not None
    crud.crud_account.update(
        db, db_obj=account, obj_in={"members_view_others_work": False}
    )


def notice(user: models.User, topic: str, kind: str, **fields: Any) -> dict[str, Any]:
    """Build an account event."""
    return {
        "account_id": str(user.account_id),
        "topic": topic,
        "type": kind,
        "payload": {"text": "reply"},
        **fields,
    }


@pytest.mark.parametrize(
    ("topic", "kind"),
    [
        ("session_progress", "managed_agent_session_progress"),
        ("runtime_sessions", "runtime_session_updated"),
        ("agent_control", "managed_agent_command_sent"),
        ("audit", "audit_event"),
        ("code_activity", "code_activity"),
    ],
)
async def test_hidden_sessions_send_no_live_events(
    manager: WebSocketManager,  # noqa: F811
    db_session: Session,
    test_user: models.User,
    viewer: models.User,  # noqa: F811
    agent: models.ManagedAgent,
    topic: str,
    kind: str,
) -> None:
    data = notice(
        test_user, topic, kind, runtime_session_id=str(agent.runtime_session_id)
    )
    _, reader = await _connect(manager, viewer)
    _, owner = await _connect(manager, test_user)
    await manager.broadcast_json(data, data["account_id"])
    assert reader.send_text.await_count == owner.send_text.await_count == 1

    hide_others(db_session, test_user)
    await manager.broadcast_json(data, data["account_id"])
    assert reader.send_text.await_count == 1
    assert owner.send_text.await_count == 2

    agent.owner_user_id = viewer.id
    db_session.flush()
    await manager.broadcast_json(data, data["account_id"])
    assert reader.send_text.await_count == 2


async def test_a_hidden_run_sends_no_activity(
    manager: WebSocketManager,  # noqa: F811
    db_session: Session,
    test_user: models.User,
    viewer: models.User,  # noqa: F811
    event: dict[str, Any],  # noqa: F811
) -> None:
    data = notice(test_user, "audit", "audit_event", execution_id=event["execution_id"])
    _, reader = await _connect(manager, viewer)
    _, owner = await _connect(manager, test_user)
    hide_others(db_session, test_user)
    await manager.broadcast_json(data, data["account_id"])
    reader.send_text.assert_not_awaited()
    owner.send_text.assert_awaited_once()


async def test_a_command_without_a_session_follows_its_agent(
    manager: WebSocketManager,  # noqa: F811
    db_session: Session,
    test_user: models.User,
    viewer: models.User,  # noqa: F811
    agent: models.ManagedAgent,
) -> None:
    data = notice(
        test_user,
        "agent_control",
        "managed_agent_command_sent",
        managed_agent_id=str(agent.id),
    )
    _, reader = await _connect(manager, viewer)
    _, owner = await _connect(manager, test_user)
    await manager.broadcast_json(data, data["account_id"])
    hide_others(db_session, test_user)
    await manager.broadcast_json(data, data["account_id"])
    assert reader.send_text.await_count == 1
    assert owner.send_text.await_count == 2


async def test_a_command_with_an_unreadable_agent_id_is_not_sent(
    manager: WebSocketManager,  # noqa: F811
    test_user: models.User,
) -> None:
    data = notice(
        test_user,
        "agent_control",
        "managed_agent_command_sent",
        managed_agent_id="not-an-id",
    )
    _, owner = await _connect(manager, test_user)
    await manager.broadcast_json(data, data["account_id"])
    owner.send_text.assert_not_awaited()


@pytest.mark.parametrize(
    ("topic", "kind"),
    [
        ("managed_agents", "managed_agent_updated"),
        ("agent_control", "managed_agent_online"),
        ("approvals", "approval_created"),
    ],
)
async def test_agent_status_and_approvals_still_arrive(
    manager: WebSocketManager,  # noqa: F811
    db_session: Session,
    test_user: models.User,
    viewer: models.User,  # noqa: F811
    agent: models.ManagedAgent,
    topic: str,
    kind: str,
) -> None:
    hide_others(db_session, test_user)
    key, reader = await _connect(manager, viewer)
    manager.approval_visibility[key] = True
    data = notice(
        test_user, topic, kind, runtime_session_id=str(agent.runtime_session_id)
    )
    await manager.broadcast_json(data, data["account_id"])
    reader.send_text.assert_awaited_once()

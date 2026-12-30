"""The console follows the person while presentation follows the account."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.jwt import create_access_token
from preloop.models import models
from preloop.models.alembic.versions import console_hidden, console_views
from preloop.models.alembic.versions import console_preference as migration
from preloop.models.crud import console_preference as crud
from preloop.models.crud import agent_settings, crud_user
from tests.permission_helpers import grant_permission

ME = "/api/v1/console/me"


def _member(db: Session, account: UUID, person: UUID | None = None) -> models.User:
    """Create a synthetic membership, optionally for an existing person."""
    name = uuid4().hex
    return crud_user.create(
        db,
        obj_in={
            "account_id": account,
            "username": name,
            "email": f"{name}@example.com",
            **({"person_id": person} if person else {}),
        },
    )


def _save(client: TestClient, **intent: Any) -> dict[str, Any]:
    """Apply one sparse update with the current revision."""
    revision = client.get(ME).json()["revision"]
    response = client.patch(ME, json={"revision": revision, **intent})
    assert response.status_code == 200, response.text
    return dict(response.json())


def _agent_work(
    db: Session, user: models.User, *, state: str = "waiting", minutes: int = 5
) -> tuple[models.FlowConversation, models.AgentHold]:
    """Give one member a built-in agent conversation with an unapplied change."""
    policy = agent_settings.get(db, user.account_id)
    if policy is None:
        flow = models.Flow(
            name=f"Agent {uuid4().hex}",
            account_id=user.account_id,
            prompt_template="Example",
            agent_type="opencode",
            agent_config={},
        )
        db.add(flow)
        db.flush()
        policy = models.AgentSettings(
            account_id=user.account_id, flow_id=flow.id, enabled=True, tools=[], held=[]
        )
        db.add(policy)
    thread = models.FlowConversation(
        account_id=user.account_id,
        flow_id=policy.flow_id,
        owner_user_id=user.id,
        state=state,
        max_turns=30,
        idle_timeout_seconds=600,
    )
    db.add(thread)
    db.flush()
    hold = models.AgentHold(
        account_id=user.account_id,
        user_id=user.id,
        request_id=uuid4(),
        digest="d",
        revision="1",
        expires_at=datetime.now(UTC) + timedelta(minutes=minutes),
        status="ready",
        payload={"agent_id": "preloop_agent", "conversation_id": str(thread.id)},
        receipts=[],
    )
    db.add(hold)
    db.commit()
    return thread, hold


def test_agent_work_names_exactly_what_a_switch_ends(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Own open work in every account counts, and nobody else's."""
    _save(client, new_console=True)
    work = f"{ME}/agent-work"
    assert client.get(work).json() == {"conversations": 0, "changes": 0}
    people = [
        crud_user.create(
            db_session,
            obj_in={
                "account_id": account,
                "username": name,
                "email": f"{name}@example.com",
                **extra,
            },
        )
        for name, account, extra in (
            (
                "same-person",
                test_viewer_user.account_id,
                {"person_id": test_user.person_id},
            ),
            ("colleague", test_user.account_id, {}),
        )
    ]
    own = _agent_work(db_session, test_user, state="working")
    elsewhere = _agent_work(db_session, people[0])
    colleague = _agent_work(db_session, people[1])
    # Finished conversations and expired changes lose nothing.
    _agent_work(db_session, test_user, state="ended", minutes=-5)
    assert client.get(work).json() == {"conversations": 2, "changes": 2}

    # An operator acting as this person learns nothing and ends nothing.
    override = app.dependency_overrides.pop(get_current_active_user)
    token = create_access_token(
        data={"sub": str(test_user.id), "impersonated_by": str(test_viewer_user.id)}
    )
    delegated = client.get(work, headers={"Authorization": f"Bearer {token}"})
    assert delegated.json() == {"conversations": 0, "changes": 0}
    assert client.get(work).status_code == 401
    app.dependency_overrides[get_current_active_user] = override

    _save(client, new_console=False)
    db_session.expire_all()
    for thread, hold in (own, elsewhere):
        assert (thread.state, hold.status) == ("ended", "cancelled")
    assert (colleague[0].state, colleague[1].status) == ("waiting", "ready")
    assert client.get(work).json() == {"conversations": 0, "changes": 0}


def test_defaults_and_sparse_writes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """GET and empty updates leave both rows absent."""
    initial = client.get(ME)
    assert initial.status_code == 200
    assert initial.json()["new_console"] is None
    assert initial.json()["revealed"] == []
    assert _save(client) == initial.json()
    state = crud.get(db_session, test_user)
    assert state.frame is None and state.account is None
    _save(client, new_console=False)
    assert crud.get(db_session, test_user).account is None
    _save(
        client, sections={"activity": False}, show_everything=True, home_tab="briefing"
    )
    _save(client, sections={"usage": True}, revealed=["tools", "tools"])
    saved = _save(client, show_everything=False, revealed=[])
    assert saved["new_console"] is False
    assert saved["sections"] == {"activity": False, "usage": True}
    assert saved["revealed"] == ["tools"]
    assert saved["home_tab"] == "briefing"
    assert client.get(ME).json() == saved


def test_fresh_person_can_switch_back_despite_stale_tab(
    client: TestClient, app: FastAPI, db_session: Session, test_user: models.User
) -> None:
    """A first visit needs no PATCH and a late tab cannot undo Classic."""
    member = _member(db_session, test_user.account_id)
    app.dependency_overrides[get_current_active_user] = lambda: member
    initial = client.get(ME).json()
    assert initial["new_console"] is True
    assert crud.get(db_session, member).account is None
    assert _save(client, new_console=False)["new_console"] is False
    stale = {"revision": initial["revision"], "new_console": True}
    assert client.patch(ME, json=stale).status_code == 409
    assert client.get(ME).json()["new_console"] is False
    assert _save(client, new_console=True)["new_console"] is True


def test_two_tabs_pin_and_retry(client: TestClient) -> None:
    """A stale first write rebases the original intent without losing the winner."""
    stale = client.get(ME).json()["revision"]
    _save(client, revealed=["flows"])
    patch = {"revision": stale, "revealed": ["models"]}
    assert client.patch(ME, json=patch).status_code == 409
    assert _save(client, revealed=["models"])["revealed"] == ["flows", "models"]


@pytest.mark.parametrize(
    "intent",
    [
        {"person_id": str(uuid4())},
        {"account_id": str(uuid4())},
        {"revealed": ["invalid"]},
        {"hidden": {"invalid": True}},
        {"hidden": {"home": True}},
        {"hidden": {"reports": "yes"}},
        {"sections": {"invalid": True}},
        {"new_console": "yes"},
        {"show_everything": None},
        {"home_tab": "invalid"},
    ],
)
def test_invalid_patch(client: TestClient, intent: dict[str, Any]) -> None:
    """Only known presentation fields and values are writable."""
    revision = client.get(ME).json()["revision"]
    assert client.patch(ME, json={"revision": revision, **intent}).status_code == 422


def test_identity_boundaries(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Two people in one account and one person across two accounts."""
    peer = _member(db_session, test_user.account_id)
    other = _member(db_session, test_viewer_user.account_id, test_user.person_id)
    grant_permission(db_session, other, "view_flows")
    saved = _save(client, new_console=True, revealed=["agents"], show_everything=True)
    app.dependency_overrides[get_current_active_user] = lambda: peer
    assert client.get(ME).json()["new_console"] is True
    assert client.get(ME).json()["revealed"] == []
    app.dependency_overrides[get_current_active_user] = lambda: other
    initial = client.get(ME).json()
    assert initial["new_console"] is True
    assert initial["revealed"] == []
    assert not initial["show_everything"]
    assert initial["scope"] != saved["scope"]
    assert (
        client.patch(
            ME, json={"revision": saved["revision"], "home_tab": "map"}
        ).status_code
        == 409
    )
    _save(client, new_console=False, revealed=["runs"])
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    restored = client.get(ME).json()
    assert restored["new_console"] is False
    assert restored["revealed"] == ["agents"]


def test_impersonation(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Delegation reads the operator's frame and never writes either person."""
    _save(client, new_console=True, revealed=["flows"])
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    subject = _save(client, new_console=False, revealed=["models"])

    del app.dependency_overrides[get_current_active_user]
    assert client.get(ME).status_code == 401
    token = create_access_token(
        data={"sub": str(test_viewer_user.id), "impersonated_by": str(test_user.id)}
    )
    headers = {"Authorization": f"Bearer {token}"}
    data = client.get(ME, headers=headers).json()
    assert data["impersonating"] and data["new_console"]
    assert data["revealed"] == []
    assert (
        client.patch(
            ME,
            headers=headers,
            json={
                "revision": data["revision"],
                "new_console": False,
                "revealed": ["runs"],
            },
        ).status_code
        == 403
    )
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    assert client.get(ME).json() == subject
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    assert client.get(ME).json()["new_console"]


def test_migration_and_concurrent_first_writes(db_engine: Engine) -> None:
    """Exercise the migration and a first-pin race in an isolated schema."""
    schema = "console_" + uuid4().hex
    user = models.User(id=uuid4(), account_id=uuid4(), person_id=uuid4())
    start = Barrier(2)

    def pin(entry: str) -> None:
        with db_engine.connect() as connection, Session(connection) as session:
            connection.execute(text(f"SET search_path TO {schema}"))
            connection.commit()
            try:
                revision = crud.get(session, user).revision
                start.wait(timeout=10)
                try:
                    crud.update(
                        session, user, revision=revision, changes={"revealed": [entry]}
                    )
                except crud.StalePreferenceError:
                    crud.update(
                        session,
                        user,
                        revision=crud.get(session, user).revision,
                        changes={"revealed": [entry]},
                    )
            finally:
                session.rollback()
                session.execute(text("RESET search_path"))
                session.commit()

    with db_engine.connect() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        conn.execute(text(f"SET search_path TO {schema}"))
        for table, value in (("person", user.person_id), ("account", user.account_id)):
            conn.execute(text(f"CREATE TABLE {table}(id uuid PRIMARY KEY)"))
            conn.execute(text(f"INSERT INTO {table} VALUES (:id)"), {"id": value})
        for table in ("api_usage", "oauth_mcp_access_token"):
            conn.execute(text(f"CREATE TABLE {table} (LIKE public.{table})"))
        conn.commit()
        try:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
                console_views.upgrade()
                # A row saved before the column existed reads as nothing moved.
                conn.execute(
                    text(
                        "INSERT INTO console_account_preference (id, person_id,"
                        " account_id, revealed, created_at, updated_at) VALUES"
                        " (gen_random_uuid(), :person, :account, '[\"agents\"]',"
                        " now(), now())"
                    ),
                    {"person": user.person_id, "account": user.account_id},
                )
                console_hidden.upgrade()
                conn.commit()
                with ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(pin, ["flows", "tools"]))
                with Session(conn) as session:
                    state = crud.get(session, user)
                    assert state.frame is None
                    assert state.account and state.account.revealed == [
                        "agents",
                        "flows",
                        "tools",
                    ]
                    assert state.account.hidden == []
                conn.commit()
                console_hidden.downgrade()
                console_views.downgrade()
                conn.commit()
                migration.downgrade()
                conn.commit()
            assert not inspect(conn).has_table("console_preference", schema=schema)
            assert not inspect(conn).has_table(
                "console_account_preference", schema=schema
            )
        finally:
            conn.rollback()
            conn.execute(text("RESET search_path"))
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            conn.commit()


def test_move_to_more_and_pin_back(client: TestClient) -> None:
    """Moved entries are stored sorted, merged key by key, and Pin clears one."""
    assert client.get(ME).json()["hidden"] == []
    _save(client, revealed=["reports", "spend"])
    saved = _save(client, hidden={"spend": True, "reports": True})
    assert saved["hidden"] == ["reports", "spend"]
    # Moving does not forget what was shown: Show everything still has it.
    assert saved["revealed"] == ["reports", "spend"]
    saved = _save(client, hidden={"flows": True})
    assert saved["hidden"] == ["flows", "reports", "spend"]
    pinned = _save(client, revealed=["reports"], hidden={"reports": False})
    assert pinned["hidden"] == ["flows", "spend"]
    assert "reports" in pinned["revealed"]
    assert client.get(ME).json()["hidden"] == ["flows", "spend"]


def test_hidden_rejects_unavailable_entry(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A person cannot move an entry they may not open; clearing is harmless."""
    member = _member(db_session, test_user.account_id)
    app.dependency_overrides[get_current_active_user] = lambda: member
    from preloop.api.endpoints import console_navigation as nav

    allowed = nav.permitted_children(db_session, member)
    missing = next(
        entry for entry in ("devices", "people", "rules") if entry not in allowed
    )
    revision = client.get(ME).json()["revision"]
    refused = client.patch(ME, json={"revision": revision, "hidden": {missing: True}})
    assert refused.status_code == 403
    assert _save(client, hidden={missing: False})["hidden"] == []


def test_hidden_refused_while_impersonating(
    client: TestClient,
    app: FastAPI,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Moving an entry while acting as someone else gets today's answer."""
    _save(client, new_console=True)
    del app.dependency_overrides[get_current_active_user]
    token = create_access_token(
        data={"sub": str(test_viewer_user.id), "impersonated_by": str(test_user.id)}
    )
    headers = {"Authorization": f"Bearer {token}"}
    data = client.get(ME, headers=headers).json()
    expected = client.patch(
        ME,
        headers=headers,
        json={"revision": data["revision"], "revealed": ["agents"]},
    )
    refused = client.patch(
        ME,
        headers=headers,
        json={"revision": data["revision"], "hidden": {"agents": True}},
    )
    assert refused.status_code == expected.status_code == 403
    assert refused.json() == expected.json()
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    assert client.get(ME).json()["hidden"] == []

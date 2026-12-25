"""Scope, grouping and stable identity checks for the console directory."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.console_inventory import insert_batch


def inventory(db: Session, user: models.User, size: int = 38) -> None:
    """Seed tied names with linked, ambiguous and unassigned observations."""
    now = datetime.now(UTC).replace(tzinfo=None)
    ids = [uuid4() for _ in range(size)]
    insert_batch(
        db,
        CRUDBase(models.ManagedAgent),
        [
            dict(
                id=identity,
                account_id=user.account_id,
                owner_user_id=user.id,
                agent_kind=("custom" if i % 2 else "codex"),
                display_name=f"Review worker {i // 2:02d}",
                session_source_type="custom",
                session_source_id=str(identity),
                enrolled_via="cli",
                tags={"team": "build"},
                last_seen_at=now - timedelta(minutes=i),
                lifecycle_updated_at=now,
                enrollment_hostname=f"Machine {i + 1}",
            )
            for i, identity in enumerate(ids)
        ],
    )
    insert_batch(
        db,
        CRUDBase(models.DiscoveredAgentCandidate),
        [
            dict(
                account_id=user.account_id,
                workstation_fingerprint=f"{i:064x}",
                agent_kind="custom",
                config_path_hash="a" * 64,
                hostname=f"Machine {i + 1}",
                display_name="Review worker 00",
                first_seen_at=now,
                last_seen_at=now,
                managed_agent_id=ids[1] if i < 2 else None,
            )
            for i in range(4)
        ],
    )
    insert_batch(
        db,
        CRUDBase(models.ApiKey),
        [
            dict(
                account_id=user.account_id,
                user_id=user.id,
                name=f"Build access {i:02d}",
                context_data={"managed_agent_id": str(identity)} if i else None,
                expires_at=now - timedelta(days=1) if i == 2 else None,
                last_used_at=now - timedelta(hours=i) if i % 3 else None,
            )
            for i, identity in enumerate(ids)
        ],
    )
    db.commit()


def test_grouped_and_flat_union(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Grouping retains all distinct agents, even across a tied cursor."""
    inventory(db_session, test_user)
    path = "/api/v1/agents/directory"
    totals = client.get(path + "?count=true").json()
    assert totals["total"] == 40
    # Home counts the managed ones; discovered agents are only on this page.
    assert totals["managed"] == (
        db_session.query(models.ManagedAgent)
        .filter(models.ManagedAgent.account_id == test_user.account_id)
        .count()
    )
    assert (
        client.get(path + "?count=true&source=cli&query=tags:team=build").json()[
            "matched"
        ]
        == 38
    )
    assert client.get(path + "?count=true&coverage=missing").json()["matched"] == 40
    counts = client.get(path + "?count=true&group=true").json()
    assert sum(counts["groups"].values()) == 40
    rows = client.get(path + "?sort=name").json()["items"]
    grouped = []
    cursor = None
    while True:
        params = {"sort": "name", "group": "true", "limit": "13"}
        if cursor:
            params["cursor"] = cursor
        page = client.get(path, params=params).json()
        grouped.extend(page["items"])
        cursor = page["nextCursor"]
        if not cursor:
            break
    assert len(grouped) == len(rows) == len({r["id"] for r in grouped}) == 40
    assert {r["id"] for r in grouped} == {r["id"] for r in rows}
    assert [r["reports"] for r in rows if r["agent_id"] and r["candidate_id"]] == [2]
    assert len([r for r in rows if not r["agent_id"]]) == 2
    assert sum(len(r["connections"]) for r in rows) == 37
    keys = client.get("/api/v1/agents/connections?kind=key&state=expired").json()
    assert len(keys["items"]) == 1
    assert "key_hash" not in str(keys) and "key_prefix" not in str(keys)
    assert client.get("/api/v1/agents/discovery-summary").json()["types"] == ["custom"]


def test_tools_only_setup(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Setup follows the selected member and excludes unbound or expired keys."""
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token

    inventory(db_session, test_user, 4)
    personal, shared = uuid4(), uuid4()
    insert_batch(
        db_session,
        CRUDBase(models.MCPServer),
        [
            dict(
                id=sid,
                name=mode,
                connection_mode=mode,
                auth_type="oauth",
                account_id=test_user.account_id,
                url="https://example.com",
            )
            for sid, mode in ((personal, "per_member"), (shared, "shared"))
        ],
    )
    insert_batch(
        db_session,
        CRUDBase(models.MCPTool),
        [
            dict(
                mcp_server_id=sid,
                name=f"read_{i}",
                input_schema={},
                discovered_at="2026-01-01",
            )
            for i, sid in enumerate((personal, shared))
        ],
    )
    db_session.commit()
    crud_oauth_mcp_access_token.create(
        db_session,
        token=str(uuid4()),
        client_id="example",
        user_id=test_user.id,
        account_id=test_user.account_id,
        scopes=[],
    )
    path = "/api/v1/agents/connections"

    def setup(connection: str) -> int:
        return client.get(
            path + "/setup", params={"connection": connection}
        ).status_code

    app = f"app:{test_user.id}:example"
    result = client.get(path + "/setup", params={"connection": app})
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["member"] == str(test_user.id)
    servers = {s["mode"]: s for s in result.json()["servers"]}
    assert servers["per_member"]["state"] == "disconnected"
    assert "state" not in servers["shared"]
    assert not any(
        field in result.text for field in ("token", "model", "auth_config", "secret")
    )
    assert setup(f"app:{uuid4()}:example") == 404
    assert (
        client.get(path + "/setup", params={"selection": str(uuid4())}).status_code
        == 404
    )
    keys = client.get(path + "?kind=key").json()["items"]
    for row in keys:
        available = row["agent_id"] and row["state"] == "active"
        assert setup(row["id"]) == (200 if available else 404)
    assert (
        client.delete(
            f"/api/v1/connected-mcp-clients/{test_user.id}/example"
        ).status_code
        == 204
    )
    assert setup(app) == 404


@pytest.mark.parametrize("admin", [True, False])
def test_setup_separates_service_and_member_sign_in(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    admin: bool,
) -> None:
    """A machine owner gets a service diagnostic only with management access."""
    from uuid import UUID

    from preloop.models.crud import tool_sets

    inventory(db_session, test_user, 4)
    path = "/api/v1/agents/connections"
    key = client.get(path + "?kind=key&state=active&own=true").json()["items"][0]
    agent = UUID(key["agent_id"])
    server = CRUDBase(models.MCPServer).create(
        db_session,
        obj_in=dict(
            name="Calendar",
            account_id=test_user.account_id,
            connection_mode="per_member",
            auth_type="oauth",
            url="https://example.com",
        ),
    )
    CRUDBase(models.MCPTool).create(
        db_session,
        obj_in=dict(
            mcp_server_id=server.id,
            name="read",
            input_schema={},
            discovered_at="2026-01-01",
        ),
    )
    grants = CRUDBase(models.UpstreamConnection)
    grants.create(
        db_session,
        obj_in=dict(
            user_id=test_user.id,
            server_id=server.id,
            state="reconnect_required",
            sign_in_error="invalid_scope",
            provider_identity="previous account",
        ),
    )
    service = grants.create(
        db_session,
        obj_in=dict(
            agent_id=agent,
            server_id=server.id,
            state="connecting",
            version=3,
        ),
    )
    CRUDBase(models.UpstreamAssignment).create(
        db_session,
        obj_in=dict(
            agent_id=agent,
            server_id=server.id,
            connection_id=service.id,
            mode="service",
        ),
    )
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: admin)
    personal = client.get(path + "/setup").json()["servers"][0]
    assert personal["sign_in_error"] == "invalid_scope"
    assert personal["provider_identity"] is None
    machine = client.get(path + "/setup", params={"connection": key["id"]}).json()[
        "servers"
    ][0]
    assert machine["state"] == "reconnect_required"
    assert machine["assignment"] == "service"
    assert machine.get("sign_in_error") == ("expired" if admin else None)
    assert "provider_identity" not in machine

    assert machine["credential_kind"] == "oauth"
    assert "binding_revision" in machine
    assert "binding_revision" not in personal

    def current() -> dict[str, object]:
        return client.get(path + "/setup", params={"connection": key["id"]}).json()[
            "servers"
        ][0]

    grants.update(db_session, db_obj=service, obj_in={"state": "confirmation_required"})
    pending = current()
    assert pending["state"] == "confirmation_required"
    grants.update(
        db_session,
        db_obj=service,
        obj_in={
            "state": "connected",
            "is_service_key": True,
            "provider_identity": "ignored",
        },
    )
    saved = current()
    assert saved["credential_kind"] == "key"
    assert saved["binding_revision"] != pending["binding_revision"]
    assert "provider_identity" not in saved and not saved.get("sign_in_error")
    from preloop.models.crud import crud_mcp_server

    crud_mcp_server.update(
        db_session, db_obj=server, obj_in={"agent_key_header": "X-Service"}
    )
    changed = current()
    assert changed["revision"] == saved["revision"]
    assert changed["binding_revision"] != saved["binding_revision"]
    assert "agent_key_header" not in changed
    grants.update(db_session, db_obj=service, obj_in={"state": "reconnect_required"})
    assert current()["credential_kind"] == "key"
    assert not current().get("sign_in_error")


def test_key_ceiling_and_owner_recheck(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Losing an agent removes its keys from personal setup immediately."""
    from uuid import UUID

    from preloop.models import crud

    inventory(db_session, test_user, 4)
    access = CRUDBase(models.ToolSet).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id, slug="review", name="Review tools"
        ),
    )
    team = CRUDBase(models.Team).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id, name="Reviews", tool_set_id=access.id
        ),
    )
    CRUDBase(models.TeamMembership).create(
        db_session, obj_in=dict(team_id=team.id, user_id=test_user.id)
    )
    path = "/api/v1/agents/connections"
    rows = client.get(path + "?kind=key&state=active&own=true").json()["items"]
    assert len(rows) == 2
    key = rows[0]
    assert key["inherited"] == [
        dict(source="team", label="Reviews", name="Review tools")
    ]
    selected = client.get(
        path + "/setup", params={"connection": key["id"], "selection": str(access.id)}
    )
    assert selected.json()["slug"] == "review"
    principal = CRUDBase(models.ManagedAgent)
    agent = principal.get(db_session, id=UUID(key["agent_id"]))
    assert agent is not None
    other = crud.crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            email="review@example.com",
            username="second-member",
            full_name="Second member",
            is_active=True,
            email_verified=True,
            hashed_password="fixture",
        ),
    )
    principal.update(db_session, db_obj=agent, obj_in={"owner_user_id": other.id})
    assert (
        client.get(path + "/setup", params={"connection": key["id"]}).status_code == 404
    )
    assert (
        client.get(path + "?kind=key&state=active&own=true&count=true").json()[
            "matched"
        ]
        == 1
    )
    keys = CRUDBase(models.ApiKey)
    remaining = keys.get(db_session, id=UUID(rows[1]["id"][4:]))
    assert remaining is not None
    keys.update(db_session, db_obj=remaining, obj_in={"is_active": False})
    assert (
        client.get(path + "/setup", params={"connection": rows[1]["id"]}).status_code
        == 404
    )
    assert (
        client.get(path + "?kind=key&state=revoked&count=true").json()["matched"] == 1
    )


def test_personal_signin_without_directory_permissions(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signed-in member can choose only assigned sets and personal apps."""
    from preloop.api.endpoints import connected_mcp_clients
    from preloop.models.crud import agent_directory, tool_sets

    inventory(db_session, test_user, 4)
    monkeypatch.setattr(
        connected_mcp_clients, "viewer_is_account_admin", lambda *_: False
    )
    monkeypatch.setattr(agent_directory, "user_holds_permission", lambda *_: False)
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: False)
    assigned, hidden = [
        CRUDBase(models.ToolSet).create(
            db_session,
            obj_in=dict(account_id=test_user.account_id, slug=slug, name=slug),
        )
        for slug in ("assigned", "unassigned")
    ]
    team = CRUDBase(models.Team).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id, name="Support", tool_set_id=assigned.id
        ),
    )
    CRUDBase(models.TeamMembership).create(
        db_session, obj_in=dict(team_id=team.id, user_id=test_user.id)
    )
    path = "/api/v1/agents/connections"
    assert client.get(path + "?own=true&kind=key").json()["items"] == []
    setup = path + "/setup"
    response = client.get(setup)
    assert response.status_code == 200
    assert response.json()["member"] == str(test_user.id)
    assert [row["id"] for row in response.json()["sets"]] == [str(assigned.id)]
    assert client.get(setup, params={"selection": str(hidden.id)}).status_code == 404
    assert client.get(setup, params={"selection": str(assigned.id)}).status_code == 200
    monkeypatch.setattr(test_user, "_auth_api_key", object(), raising=False)
    assert client.get(setup).status_code == 403
    assert client.get(path + "?own=true").status_code == 403


def test_connection_history_pages_and_agent_summary(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Page current keys before tied history and bound agent previews in SQL."""
    inventory(db_session, test_user, 4)
    path = "/api/v1/agents/connections"
    agent_path = "/api/v1/agents/directory"
    agent = client.get(path + "?state=expired").json()["items"][0]["agent_id"]
    now = datetime.now(UTC).replace(tzinfo=None)
    insert_batch(
        db_session,
        CRUDBase(models.ApiKey),
        [
            dict(
                account_id=test_user.account_id,
                user_id=test_user.id,
                name=f"Repeated access {i}",
                context_data={"managed_agent_id": agent},
                is_active=i >= 152,
                last_used_at=now if i < 152 else None,
            )
            for i in range(161)
        ],
    )
    db_session.commit()
    scoped = {"agent": agent, "kind": "key"}
    counts = client.get(
        path, params={**scoped, "state": "active", "count": True}
    ).json()
    assert counts["matched"] == 9
    assert counts["states"] == {"active": 9, "expired": 1, "revoked": 152}
    filtered = client.get(
        path,
        params={**scoped, "count": True, "query": "Repeated", "seen": "never"},
    ).json()
    assert filtered["states"] == {"active": 9}
    for sort in ("-seen", "name"):
        params = {**scoped, "state": "all", "sort": sort}
        rows = []
        while True:
            page = client.get(path, params=params).json()
            assert 0 < len(page["items"]) <= 50
            rows.extend(page["items"])
            if not page["nextCursor"]:
                break
            params["cursor"] = page["nextCursor"]
        assert len(rows) == len({row["id"] for row in rows}) == 162
        assert [row["state"] for row in rows[:9]] == ["active"] * 9
        assert rows[9]["state"] == "expired"
    summary = client.get(agent_path, params={"identify": agent}).json()["items"][0]
    assert summary["connection_counts"] == counts["states"]
    assert [key["state"] for key in summary["connections"]] == ["active"] * 2
    assert "key_hash" not in str(summary)
    assert client.get(path + "?limit=51").status_code == 422


def test_seat_activity_requires_route_permission_and_account_connection(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plugin declaration alone cannot enable the optional inventory read."""
    from preloop.api.endpoints import account
    from preloop.models import crud

    path = "/api/v1/agents/directory?count=true"

    def available() -> bool:
        return client.get(path).json()["copilot_seat_activity"] is True

    app = FastAPI()
    router = APIRouter()

    @router.get("/seat-activity")
    def seat_activity() -> None:
        """Stand in for an installed extension."""

    app.include_router(router, prefix="/api/v1/cost/copilot")
    request = Request({"type": "http", "app": app})
    assert account._seat_route_installed(request)
    missing = Request({"type": "http", "app": FastAPI()})
    assert not account._seat_route_installed(missing)
    monkeypatch.setattr(account, "_seat_route_installed", lambda _: True)
    assert not available()
    monkeypatch.setattr(
        crud.crud_copilot_import_connection,
        "get_for_account",
        lambda db, *, account_id: (
            object() if account_id == test_user.account_id else None
        ),
    )
    assert available()
    monkeypatch.setattr(
        "preloop.utils.permissions.user_holds_permission",
        lambda db, user, permission: permission != "view_cost",
    )
    assert not available()


def test_inactive_app_binding_keeps_its_ceiling_and_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An inactive membership is history even when an assignment remains."""
    member = CRUDBase(models.User).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="inactive-member",
            email="inactive@example.com",
            is_active=False,
        ),
    )
    limited = CRUDBase(models.ToolSet).create(
        db_session,
        obj_in=dict(account_id=test_user.account_id, slug="limited", name="Limited"),
    )
    CRUDBase(models.OAuthMCPUsage).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            user_id=member.id,
            client_id="editor",
            tool_set_id=limited.id,
        ),
    )
    path = "/api/v1/agents/connections?kind=app"
    counts = client.get(path + "&count=true&state=active").json()
    assert counts["states"] == {"inactive": 1}
    assert counts["matched"] == 0
    assert client.get(path + "&count=true&own=true").json()["states"] == {}
    row = client.get(path + "&state=inactive").json()["items"][0]
    assert row["direct"] == "Limited"
    assert not row["own"]


def test_directory_reuses_only_the_current_requests_agent_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Key previews share the page's authorization, counts check it afresh."""
    from unittest.mock import patch

    from preloop.models.crud import agent_directory

    inventory(db_session, test_user, size=6)
    path = "/api/v1/agents/directory"
    with patch.object(
        agent_directory, "_agent_scope", wraps=agent_directory._agent_scope
    ) as scope:
        page = client.get(path, params={"kind": "codex"}).json()
        assert len(page["items"]) == 3
        assert sum(len(row["connections"]) for row in page["items"]) == 2
        assert scope.call_count == 1
        counts = client.get(
            path, params={"kind": "codex", "count": True, "group": True}
        ).json()
        assert scope.call_count == 2
        assert counts["groups"] == {"codex": 3}
        assert counts["matched"] == 3 and counts["total"] == 8
        assert counts["kinds"] == ["codex", "custom"]
        assert counts["sources"] == ["cli", "discovery"]


def test_device_gap_links_are_scoped(
    db_session: Session, test_user: models.User
) -> None:
    """Expose separate machine identities only when fleet visibility is granted."""
    from preloop.models.crud import agent_directory, extension_policy_delivery

    account = test_user.account_id
    CRUDBase(models.ExpectedDevice).create(
        db_session,
        obj_in=dict(
            account_id=account,
            device_ref_hash="a" * 64,
            platform="darwin",
            attributes={},
        ),
    )
    extension_policy_delivery.record(
        db_session,
        account_id=account,
        agent_kind="claude_code",
        workstation_fingerprint="b" * 64,
        platform="darwin",
        state="not_delivered",
        policy_revision_hash=None,
        reason="locked",
        target_path=None,
    )
    hidden = agent_directory.discovery_summary(
        db_session, test_user, include_fleet=False, admin=False
    )
    assert not {"missing_device", "failed_device", "missing", "failed"} & hidden.keys()
    summary = agent_directory.discovery_summary(
        db_session, test_user, include_fleet=True, admin=True
    )
    assert summary["failed"] == summary["missing"] == 1
    assert summary["missing_device"] == "a" * 64
    assert summary["failed_device"] == "b" * 64

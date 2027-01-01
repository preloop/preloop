"""Private server isolation across transports, accounts and principals."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.models.crud.test_runner_share import _user
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    rule_panels,
    tool_inventory,
    tool_registry,
)
from preloop.services.runner_mcp import can_use


@pytest.mark.parametrize("transport", ["runner", "http-streaming", "rest-api"])
def test_owner_is_not_a_credential(transport: str) -> None:
    """A creator id never turns a machine, flow or other tenant into a member."""
    account, owner = uuid4(), uuid4()
    server = SimpleNamespace(
        transport=transport,
        account_id=account,
        owner_user_id=owner,
        runner_shared=False,
        only_me=True,
    )
    caller = SimpleNamespace(user_id=str(owner), account_id=str(account))
    assert can_use(server, caller)
    for changes in (
        {"account_id": str(uuid4())},
        {"user_id": str(uuid4())},
        {"api_key_id": str(uuid4())},
        {"managed_agent_id": str(uuid4())},
        {"flow_execution_id": str(uuid4())},
        {"builtin_agent": True},
    ):
        assert not can_use(server, SimpleNamespace(**(vars(caller) | changes)))
    server.only_me = False
    server.runner_shared = True
    assert can_use(server, SimpleNamespace(account_id=account, user_id=uuid4()))


def test_private_inventory(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Filter before search, count, details and duplicate checks."""
    db = db_session
    owner = test_user
    other = _user(db, owner.account_id, "Jane Doe")
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="Reports",
            url="https://example.com/mcp",
            account_id=owner.account_id,
            owner_user_id=owner.id,
            only_me=True,
        ),
    )
    assert can_use(server, owner)
    assert not can_use(server, other)
    assert (
        tool_inventory.inventory(db, owner, query="Reports", count=True)["matched"] == 1
    )
    for viewer in (other, test_viewer_user):
        assert (
            tool_inventory.inventory(db, viewer, query="Reports", count=True)["matched"]
            == 0
        )
        assert not tool_inventory.inventory(db, viewer, server_id=server.id)["items"]
        with pytest.raises(LookupError):
            tool_inventory.server_impact(db, viewer, server.name, None, server.id)
    tool_inventory.server_impact(db, other, server.name, None, None)


def test_visibility_change_preserves_rules(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Changing audience keeps the same configuration, deny rule and tool set."""
    from preloop.models import crud
    from preloop.models.crud import server_access, tool_sets
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
    from tests.permission_helpers import grant_permission

    db, owner = db_session, test_user
    for permission in (
        "view_mcp_servers",
        "edit_mcp_servers",
        "view_tools",
        "manage_tools",
    ):
        grant_permission(db, owner, permission)
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="Reports",
            url="https://example.com/mcp",
            account_id=owner.account_id,
            owner_user_id=owner.id,
        ),
    )
    assert not server.only_me
    crud.crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            dict(
                name="read_report",
                input_schema={"type": "object"},
                discovered_at="2026-01-01",
            )
        ],
    )
    config = crud.crud_tool_configuration.create(
        db,
        config_in=ToolConfigurationCreate.model_validate(
            dict(
                account_id=str(owner.account_id),
                tool_name="read_report",
                tool_source="mcp",
                mcp_server_id=str(server.id),
            )
        ),
    )
    rule = crud.crud_tool_access_rule.create(
        db,
        obj_in=dict(
            account_id=owner.account_id, tool_configuration_id=config.id, action="deny"
        ),
    )
    selection = tool_sets.save(
        db,
        owner.account_id,
        owner.id,
        None,
        name="Reports",
        slug="reports",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, None)},
        rules={(server.id, "read_report"): "deny"},
    )
    from preloop.services.policy_version_service import PolicyVersionService

    service = PolicyVersionService(db, str(owner.account_id))
    snapshot = service.create_snapshot(user_id=owner.id)
    assert snapshot.mcp_servers_count == 1
    path = f"/api/v1/mcp-servers/{server.id}"
    assert client.put(path + "/hidden?hidden=true").is_success
    assert client.get(path).json()["hidden"]
    assert (
        client.get("/api/v1/mcp-servers/inventory?audience=team&count=true").json()[
            "total"
        ]
        == 0
    )
    assert (
        client.get("/api/v1/mcp-servers/inventory?audience=hidden&count=true").json()[
            "total"
        ]
        == 1
    )
    assert client.put(path + "/hidden?hidden=false").is_success
    other = _user(db, owner.account_id, "Jane")
    for private in (True, False):
        review = client.get(path + "/audience").json()
        assert "read_report (deny)" in review["rules"]
        body = {"only_me": private, "revision": review["revision"]}
        assert client.put(path + "/audience", json=body).is_success
        assert client.put(path + "/audience", json=body).status_code == 409
        assert client.get(path).json()["only_me"] == private
        assert (service.get_snapshot(snapshot.id) is None) == private
        if private:
            from preloop.models.crud.tool_configuration import prune_policy_tools

            assert not prune_policy_tools(
                db, str(owner.account_id), set(), dry_run=False
            )
            assert service.compute_rollback_diff(snapshot.id) == (
                None,
                "Snapshot not found",
            )
        assert (selection.id in server_access.hidden_sets(db, other)) == private
        assert (
            tool_sets.snapshot(db, selection).decision(server.id, "read_report")[0]
            == "deny"
        )
        db.refresh(rule)
        assert rule.action == "deny"


def test_admin_metadata_and_revocation(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """No credentials, URL paths, route names or descriptions in operator views."""
    from preloop.models import crud
    from preloop.models.crud import console_search, membership_lifecycle
    from preloop.services.policy.loader import export_current_policy
    from tests.permission_helpers import grant_permission

    db, admin = db_session, test_user
    for permission in (
        "view_mcp_servers",
        "edit_mcp_servers",
        "view_tools",
        "manage_account",
        "manage_tools",
    ):
        grant_permission(db, admin, permission)
    owner = _user(db, admin.account_id, "Member")
    other = _user(db, admin.account_id, "Another")
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="Reports",
            url="https://example.com/private-path",
            account_id=owner.account_id,
            owner_user_id=owner.id,
            only_me=True,
            auth_type="bearer",
            auth_config={"token": "synthetic"},
        ),
    )
    sid = server.id
    crud.crud_mcp_tool.replace_inventory(
        db,
        server_id=sid,
        tools=[
            dict(
                name="read_report",
                input_schema={"type": "object"},
                description="Restricted description",
                discovered_at="2026-01-01",
            )
        ],
    )
    db.commit()
    tool = server.tools[0]
    for viewer in (admin, other):
        assert not console_search.find_names(db, viewer, {"server"}, "Reports")
        assert not tool_inventory.tool_detail(db, viewer, tool.id)
        assert not tool_inventory.recent_calls(db, viewer, sid)
        assert not tool_inventory.inventory(db, viewer, tools=True, query="report")[
            "items"
        ]
        assert (
            "Reports"
            not in export_current_policy(
                db, owner.account_id, viewer=viewer
            ).model_dump_json()
        )
    path = f"/api/v1/mcp-servers/{sid}"
    for suffix in ("", "/tools", "/rest-api", "/audience"):
        assert client.get(path + suffix).status_code == 404
    assert client.get("/api/v1/mcp-servers").headers["X-Total-Count"] == "0"
    assert client.get("/api/v1/mcp-server-view").json()["servers"] == []
    result = client.get("/api/v1/private-mcp-servers")
    assert result.status_code == 200
    row = result.json()["servers"][0]
    assert set(row) == {"id", "name", "owner", "host", "last_use"}
    assert row["host"] == "example.com"
    assert "private-path" not in result.text and "synthetic" not in result.text
    from preloop.models.crud import server_access, access_samples
    from preloop.services.dynamic_mcp_server import UserContext

    from preloop.services.member_connections import check_dispatch

    context = UserContext(str(owner.id), str(owner.account_id), "Member")
    pending = SimpleNamespace(
        client_config={"server_id": str(sid)},
        account_id=str(owner.account_id),
        grant_revision=str(server.grant_revision),
        identity={"mode": "shared"},
    )
    assert check_dispatch(db, pending, context)
    assert server_access.dispatch_allowed(db, server, context)
    assert client.put("/api/v1/private-mcp-servers?enabled=false").is_success
    assert not server_access.dispatch_allowed(db, server, context)
    assert not check_dispatch(db, pending, context)
    assert not server_access.check_creation(db, owner)
    assert client.put("/api/v1/private-mcp-servers?enabled=true").is_success
    assert server_access.dispatch_allowed(db, server, context)
    assert not access_samples.tool_choices(db, owner.account_id)
    assert not access_samples.tool_schema(db, owner.account_id, sid, tool.name)
    assert not server_access.account_assets(db, owner.account_id, tools=False)
    assert not crud_mcp_server.get_by_name(db, str(owner.account_id), server.name)
    hidden = SimpleNamespace(
        allowed_mcp_servers=["Reports", "Team"],
        allowed_mcp_tools=[
            {"server_name": "Reports", "tool_name": tool.name},
            tool.name,
            "unrelated",
        ],
    )
    for viewer in (admin, other):
        filtered = server_access.flow_views(db, viewer, [hidden])[0]
        assert filtered.allowed_mcp_servers == ["Team"]
        assert filtered.allowed_mcp_tools == ["unrelated"]
    assert server_access.flow_views(db, owner, [hidden])[0].allowed_mcp_servers == [
        "Reports",
        "Team",
    ]
    selection = dict(
        name="Selection", slug="selection", members=[dict(mcp_server_id=str(sid))]
    )
    assert client.post("/api/v1/tool-sets", json=selection).status_code == 404
    other_sid = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="Temporary",
            url="https://example.com/temporary",
            account_id=owner.account_id,
            owner_user_id=owner.id,
            only_me=True,
        ),
    ).id
    assert client.delete(f"/api/v1/private-mcp-servers/{other_sid}").is_success
    assert not crud_mcp_server.get(db, id=other_sid)
    membership_lifecycle.offboard_record(
        db, account_id=owner.account_id, user_id=owner.id, reason="removed"
    )
    db.flush()
    assert not crud_mcp_server.get(db, id=sid)


def test_same_private_route_per_owner(
    db_session: Session, test_user: models.User
) -> None:
    """A warm account catalogue retains each member's route but prioritizes team tools."""
    from preloop.models import crud
    from preloop.services.dynamic_fastmcp import _resolve_proxied_tool_server
    from preloop.services.mcp_catalogue import CatalogueStore
    from preloop.services.dynamic_mcp_server import UserContext

    db, a = db_session, test_user
    b = _user(db, a.account_id, "Another")
    account = str(a.account_id)
    cache = CatalogueStore()
    for person in (a, b, None):
        server = crud_mcp_server.create(
            db,
            obj_in=dict(
                name="Reports" if person else "Team",
                url="https://example.com/mcp",
                account_id=a.account_id,
                owner_user_id=person.id if person else a.id,
                only_me=bool(person),
            ),
        )
        crud.crud_mcp_tool.replace_inventory(
            db,
            server_id=server.id,
            tools=[
                dict(
                    name="lookup",
                    input_schema={"type": "object"},
                    discovered_at="2026-01-01",
                )
            ],
        )
        db.commit()
        routes = cache.get(db, account).enabled
        for viewer in (a, b):
            seen = [s for s, _ in routes if can_use(s, viewer)]
            caller = UserContext(str(viewer.id), account, "Member")
            resolved = _resolve_proxied_tool_server(db, account, "lookup", caller)
            if person == a and viewer == b:
                assert not seen and not resolved
            else:
                assert len(seen) == 1 and seen[0].id == resolved.id
                assert (
                    resolved.owner_user_id == viewer.id
                    if person
                    else resolved.id == server.id
                )


def test_private_url_create(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A pending OAuth connection is private from the first HTTP response."""
    from tests.permission_helpers import grant_permission

    for permission in ("view_mcp_servers", "create_mcp_servers", "manage_mcp_servers"):
        grant_permission(db_session, test_user, permission)
    body = dict(
        name="Reports",
        url="https://example.com/reports",
        connection_mode="shared",
        auth_type="oauth",
        only_me=True,
    )
    response = client.post("/api/v1/mcp-servers/reviewed/create", json=body)
    assert response.is_success
    assert response.json()["only_me"]
    view = client.get("/api/v1/mcp-server-view").json()
    assert view["servers"] == [
        dict(
            id=response.json()["id"],
            name="Reports",
            owned=True,
            only_me=True,
            hidden=False,
        )
    ]


def test_team_policy_collision(db_session: Session, test_user: models.User) -> None:
    """A portable tool set resolves to the same team route as dispatch."""
    from preloop.models.crud import server_access, tool_sets
    from preloop.services.policy.schema import PolicyToolSet

    db, owner = db_session, test_user
    team, personal = [
        crud_mcp_server.create(
            db,
            obj_in=dict(
                name="Reports",
                url="https://example.com/mcp",
                owner_user_id=owner.id,
                account_id=owner.account_id,
                only_me=mine,
            ),
        )
        for mine in (False, True)
    ]
    selection = PolicyToolSet.model_validate(
        dict(
            name="Reports",
            slug="reports",
            members=[dict(server="Reports")],
            rules=[dict(server="Reports", tool_name="read", decision="deny")],
        )
    )
    tool_sets.apply_policy_sets(
        db, owner.account_id, owner.id, [selection], private_owner=owner.id
    )
    db.flush()
    saved = next(
        s for s in tool_sets.list_sets(db, owner.account_id) if s.slug == "reports"
    )
    assert {row.mcp_server_id for row in saved.members} == {team.id}
    assert {row.mcp_server_id for row in saved.rules} == {team.id}
    for server in (team, personal):
        data = dict(
            mcp_servers=[dict(name="Reports", server_id=str(server.id))],
            tools=[dict(source="Reports", server_id=str(server.id))],
        )
        assert server_access.snapshot_available(db, str(owner.account_id), data) == (
            server.id == team.id
        )


def test_preview_only_for_owner(db_session: Session, test_user: models.User) -> None:
    """A personal tool is sampled only for its owner looking at their own access."""
    from preloop.models import crud
    from preloop.services.effective_access import preview_samples

    db, owner = db_session, test_user
    other = _user(db, owner.account_id, "Other")
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="Personal",
            url="https://example.com/mcp",
            owner_user_id=owner.id,
            account_id=owner.account_id,
            only_me=True,
        ),
    )
    crud.crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            dict(
                name="read", input_schema={"type": "object"}, discovered_at="2026-01-01"
            )
        ],
    )
    for viewer, subject in ((owner, owner), (other, owner), (owner, other)):
        rows = preview_samples(
            db,
            account_id=owner.account_id,
            viewer=viewer,
            subject_kind="member",
            subject_id=str(subject.id),
        )
        assert [row.server_name for row in rows] == (
            ["Personal"] if viewer == subject else []
        )


def test_registry_counts_hide_private_routes(
    db_session: Session, test_user: models.User
) -> None:
    """Totals must not reveal what the same person cannot list."""
    db = db_session
    other = _user(db, test_user.account_id, "Jane Doe")
    private = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="Reports",
            url="https://example.com/mcp",
            account_id=test_user.account_id,
            owner_user_id=test_user.id,
            only_me=True,
        ),
    )
    for server_id, label in ((private.id, None), (None, "billing")):
        tool_registry.get_or_create_seen(
            db,
            account_id=test_user.account_id,
            source="mcp",
            server_label=label,
            server_id=server_id,
            agent_id=None,
            tool_name="lookup",
        )
    account = crud_account.get(db, id=test_user.account_id)
    assert account
    for viewer, seen in ((test_user, 2), (other, 1), (None, 1)):
        counts = rule_panels.directory(
            db, account, "registry", viewer=viewer, count=True
        )
        assert counts == {"matched": seen, "total": seen, "pending": seen}

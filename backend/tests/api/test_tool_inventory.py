"""Console inventory, coverage and selection contract."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_access_rule,
    crud_tool_configuration,
)
from preloop.models.crud.base import CRUDBase
from preloop.services.upstream_mcp_oauth import OAuthError

ROOT = "/api/v1/mcp-servers"
INVENTORY = ROOT + "/inventory"


def test_inventory_logo_uses_only_the_exact_catalog_host(
    db_session: Session, test_user: models.User
) -> None:
    """Expose the matching catalog ID without disclosing the server address."""
    from preloop.models.crud import tool_inventory

    for name, url in [
        ("Inbox", "https://MCP.EU.INTERCOM.COM/other?private=withheld"),
        ("Intercom", "https://mcp.intercom.com.example.com/mcp"),
        ("Stripe", "https://example.com/mcp.stripe.com"),
    ]:
        crud_mcp_server.create(
            db_session,
            obj_in=dict(account_id=test_user.account_id, name=name, url=url),
        )
    rows = tool_inventory.inventory(db_session, test_user)["items"]
    assert {row["name"]: row["catalog_id"] for row in rows} == {
        "Inbox": "intercom",
        "Intercom": None,
        "Stripe": None,
    }
    assert "withheld" not in str(rows)
    assert all("url" not in row and "_url" not in row for row in rows)


def test_shared_sign_in_owner_capability(
    db_session: Session, test_user: models.User
) -> None:
    """Only a currently authorized local owner gets the bounded retry hint."""
    from preloop.models.crud import tool_inventory

    other = crud_account.create(db_session, obj_in={})
    connections = CRUDBase(models.UpstreamMCPOAuthConnection)
    for name, account, owner, mode in [
        ("A", test_user.account_id, test_user.id, "shared"),
        ("B", test_user.account_id, None, "shared"),
        ("C", test_user.account_id, test_user.id, "per_member"),
        ("D", other.id, test_user.id, "shared"),
    ]:
        server = crud_mcp_server.create(
            db_session,
            obj_in=dict(
                account_id=account,
                owner_user_id=owner,
                name=name,
                url="https://example.com/mcp",
                status="error",
                last_error=(
                    "Sign-in not completed. Dynamic registration (DCR) "
                    "rejected the callback URL."
                ),
                auth_type="oauth",
                connection_mode=mode,
            ),
        )
        connections.create(
            db_session,
            obj_in=dict(
                server_id=server.id,
                account_id=account,
                state="disconnected",
                config_digest="synthetic",
            ),
        )

    with (
        patch.object(tool_inventory, "extra_visible_ids", return_value=[server.id]),
        patch(
            "preloop.utils.permissions.user_holds_permission", return_value=True
        ) as grant,
    ):
        page = tool_inventory.inventory(db_session, test_user, limit=2)
        rest = tool_inventory.inventory(
            db_session, test_user, cursor=page["nextCursor"]
        )
        rows = page["items"] + rest["items"]
        assert rows[0]["sign_in_issue"] == "callback"
        assert [row["can_retry_own_sign_in"] for row in rows] == [
            True,
            False,
            False,
            False,
        ]
        assert all("owner_user_id" not in row and "_owned" not in row for row in rows)
        grant.assert_called_once_with(db_session, test_user, "manage_own_mcp_servers")
        peer = models.User(id=uuid4(), account_id=test_user.account_id)
        detail = tool_inventory.inventory(db_session, peer, server_id=rows[0]["id"])
        assert detail["items"][0]["can_retry_own_sign_in"] is False
        grant.return_value = False
        detail = tool_inventory.inventory(
            db_session, test_user, server_id=rows[0]["id"]
        )
        assert detail["items"][0]["can_retry_own_sign_in"] is False
        assert "can_retry_own_sign_in" not in tool_inventory.inventory(
            db_session, test_user, count=True
        )


def test_discovery_sign_in_summary(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only recognized account discovery failures survive the projection."""
    cimd = "Sign-in not completed. Client metadata document (CIMD)."
    other = crud_account.create(db_session, obj_in={})
    connections = CRUDBase(models.UpstreamMCPOAuthConnection)
    cases = [
        ("connecting", "error", cimd, "cimd"),
        (
            "reconnect_required",
            "error",
            "Sign-in not completed. Dynamic registration (DCR).",
            "dcr",
        ),
        (
            "disconnected",
            "error",
            "Sign-in not completed. Client registration failed.",
            "registration",
        ),
        ("connecting", "active", None, "unavailable"),
        ("connected", "error", cimd, None),
        ("connecting", "disabled", cimd, None),
        ("reconnect_required", "error", "Scan failed", None),
        ("connecting", "error", cimd + " Untrusted text", None),
        ("connected", "active", None, None),
        ("connecting", "error", None, "unavailable"),
        ("reconnect_required", "error", "Sign-in not completed.", "incomplete"),
        ("connecting", "error", cimd, None),  # Visible through another account.
    ]
    for index, (state, status, error, _) in enumerate(cases):
        foreign = index == len(cases) - 1
        server = crud_mcp_server.create(
            db_session,
            obj_in=dict(
                account_id=other.id if foreign else test_user.account_id,
                name=f"Source {index:02}",
                url="https://example.com/mcp",
                status=status,
                last_error=error,
                auth_type="oauth",
                connection_mode="per_member" if index == 1 or foreign else "shared",
                last_scan_at="2026-01-01T00:00:00Z",
            ),
        )
        connections.create(
            db_session,
            obj_in=dict(
                server_id=server.id,
                account_id=server.account_id,
                state=state,
                config_digest="synthetic",
            ),
        )
    assert (
        client.get(INVENTORY, params={"server_id": str(server.id)}).json()["items"]
        == []
    )
    with patch(
        "preloop.models.crud.tool_inventory.extra_visible_ids", return_value=[server.id]
    ):
        page = client.get(INVENTORY, params={"limit": 2}).json()
        rest = client.get(INVENTORY, params={"cursor": page["nextCursor"]}).json()
        rows = page["items"] + rest["items"]
        counts = client.get(INVENTORY, params={"count": True, "state": "error"}).json()
    assert [row["sign_in_issue"] for row in rows] == [case[3] for case in cases]
    assert rows[1]["personal_state"] == "disconnected"
    assert rows[3]["status"] == "error" and rows[3]["no_rule"] is None
    assert rows[5]["status"] == "disabled"
    assert rows[-1]["shared"] is True
    assert rows[-1]["personal_state"] is None
    assert counts["matched"] == 10
    assert "sign_in_issue" not in counts
    assert all(
        key not in str(rows)
        for key in (
            "last_error",
            "auth_config",
            "secret_id",
            "config_digest",
            "Untrusted",
        )
    )
    detail = client.get(INVENTORY, params={"server_id": rows[0]["id"]}).json()
    assert detail["items"] == [rows[0]]


def seed(db: Session, user: models.User, index: int, size: int) -> models.MCPServer:
    """Create distinct sources with overlapping upstream names."""
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            name=f"Server {index}",
            account_id=user.account_id,
            tool_prefix=f"s{index}",
            url="https://example.com/mcp",
            last_scan_at="2026-01-01T00:00:00Z",
            status="error" if index == 6 else "active",
        ),
    )
    crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            dict(
                name=f"lookup_{i:03}",
                input_schema={"type": "object"},
                annotations={"readOnlyHint": True} if i == 0 else None,
                discovered_at="2026-01-01",
            )
            for i in range(size)
        ],
    )
    db.commit()
    return server


def test_directory_and_cursor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A closed directory never returns schemas or conflates duplicate names."""
    servers = [
        seed(db_session, test_user, i, size)
        for i, size in enumerate([296, 20, 20, 20, 20, 20, 4])
    ]
    for i in range(3):
        config = crud_tool_configuration.create(
            db_session,
            config_in=schemas.ToolConfigurationCreate.model_validate(
                dict(
                    tool_name=f"s{i}_lookup_000",
                    tool_source="mcp",
                    account_id=str(test_user.account_id),
                    mcp_server_id=str(servers[i].id),
                    is_enabled=i != 2,
                )
            ),
        )
        crud_tool_access_rule.create(
            db_session,
            obj_in=dict(
                tool_configuration_id=config.id,
                account_id=test_user.account_id,
                action="allow",
                priority=1,
                is_enabled=i == 0,
                condition_expression="true",
            ),
        )
    summary = client.get(INVENTORY).json()
    assert len(summary["items"]) == 7
    assert "input_schema" not in str(summary)
    assert [row["no_rule"] for row in summary["items"]] == [
        295,
        20,
        19,
        20,
        20,
        20,
        None,
    ]
    counts = client.get(INVENTORY, params={"count": True}).json()
    assert (counts["total"], counts["tools"], counts["no_rule"]) == (7, 400, 394)
    uncovered = client.get(
        INVENTORY,
        params={
            "count": True,
            "tools": True,
            "coverage": "no_rules",
            "query": "lookup_000",
        },
    ).json()
    assert uncovered["matched"] == 4
    params = {"server_id": str(servers[0].id), "tools": "true"}
    ids: set[str] = set()
    sizes = []
    while True:
        result = client.get(INVENTORY, params=params).json()
        sizes.append(len(result["items"]))
        ids.update(row["id"] for row in result["items"])
        if not result["nextCursor"]:
            break
        params["cursor"] = result["nextCursor"]
    assert sizes == [50, 50, 50, 50, 50, 46]
    assert len(ids) == 296
    assert client.get(INVENTORY + "/" + next(iter(ids))).json()["input_schema"] == {
        "type": "object"
    }
    assert client.get(INVENTORY, params={"cursor": "broken"}).status_code == 422
    from preloop.models.crud import crud_audit_log

    for source in servers[:2]:
        crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            action="tool_call",
            resource_id="lookup_000",
            status="success",
            details={"grant": {"server_id": str(source.id)}},
        )
    cases = client.get(f"{ROOT}/{servers[0].id}/cases").json()
    assert len(cases) == 1 and cases[0]["actor"] == test_user.full_name


def test_probe(client: TestClient, db_session: Session, test_user: models.User) -> None:
    """Reject duplicate prefixes before contact and retain an unreachable draft."""
    seed(db_session, test_user, 0, 0)
    draft = {"url": "https://example.com/mcp", "name": "Server", "tool_prefix": "s0"}
    with patch(
        "preloop.api.endpoints.mcp_servers.OAuthHTTP.get",
        new=AsyncMock(side_effect=OAuthError("Unavailable")),
    ) as get:
        assert client.post(ROOT + "/check", json=draft).status_code == 409
        get.assert_not_called()
        assert (
            client.post(
                ROOT + "/check", json={**draft, "tool_prefix": "s1"}
            ).status_code
            == 422
        )
    assert client.get(INVENTORY).json()["items"][0]["tools"] == 0


def test_review_and_binding(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Confirm a snapshot, retain inherited limits and reject widening and drift."""
    from uuid import UUID

    import pytest
    from preloop.models.crud import crud_account, crud_team, tool_sets

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    server = seed(db_session, test_user, 0, 3)
    path = "/api/v1/tool-sets"
    draft = {
        "name": "Read",
        "slug": "read",
        "members": [{"mcp_server_id": str(server.id)}],
        "include_builtins": False,
        "read_only": True,
    }
    check = client.post(path + "/review", json=draft).json()
    assert check["future"] and check["selected"] == 1
    created = client.post(path, params={"review": check["review"]}, json=draft).json()
    key = created["id"]
    saved = client.get(path + "/selection/" + key).json()
    assert client.get(path + "/directory", params={"count": True}).json() == {
        "matched": 1,
        "total": 1,
    }
    assert client.get(path + "/directory").json()["items"][0]["whole"] == 1
    group = crud_team.create(
        db_session, obj_in={"name": "Readers", "account_id": test_user.account_id}
    )
    crud_team.add_member(db_session, team_id=group.id, user_id=test_user.id)
    assignment = {"tool_set_id": key, "revision": saved["revision"], "previous": None}
    assert (
        client.put(f"{path}/principals/teams/{group.id}", json=assignment).status_code
        == 204
    )
    assert (
        client.put(f"{path}/principals/teams/{group.id}", json=assignment).status_code
        == 409
    )
    people = client.get(
        path + "/directory", params={"callers": True, "state": "users"}
    ).json()["items"]
    assert (
        next(row for row in people if row["subject_id"] == str(test_user.id))["limits"][
            0
        ]["name"]
        == "Read"
    )
    surface = tool_sets.resolve(
        db_session, test_user.account_id, None, None, user_id=test_user.id
    )
    assert surface and surface.allows(server.id, "lookup_000")
    assert not surface.allows(server.id, "lookup_001")
    assert not surface.allows(None, "builtin")
    wider = client.post(
        path, json={**draft, "name": "Wide", "slug": "wide", "read_only": False}
    ).json()
    with pytest.raises(LookupError):
        tool_sets.resolve(db_session, test_user.account_id, UUID(key), wider["slug"])
    from preloop.models.crud import crud_api_key

    credential, _ = crud_api_key.issue(
        db_session,
        obj_in=dict(
            name="Bound credential",
            account_id=test_user.account_id,
            user_id=test_user.id,
        ),
    )
    binding = {
        "kind": "keys",
        "subject_id": str(credential.id),
        "previous": None,
        "target": wider["id"],
    }
    projection = client.post(path + "/projection", json=binding).json()
    assert projection["selected"] == 1
    assert projection["blocked"]["limit"] == "Read"
    assert projection["blocked"]["reason"] == "Read-only"
    assert (
        client.post(
            path + "/projection", json={**binding, "endpoint": "read"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            path + "/projection", json={**binding, "proposed": {**draft, "members": []}}
        ).json()["selected"]
        == 0
    )
    assert client.delete(path + "/" + wider["id"]).status_code == 204
    assert client.delete(path + "/" + key).status_code == 409
    preview = client.post(
        path + "/review",
        params={"set_id": key, "revision": saved["revision"]},
        json=draft,
    ).json()
    crud_mcp_tool.replace_inventory(db_session, server_id=server.id, tools=[])
    db_session.commit()
    assert (
        client.put(
            path + "/" + key, params={"review": preview["review"]}, json=draft
        ).status_code
        == 409
    )


def test_review_changes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Hold only named writes, preserve exclusions and catch new discoveries."""
    from preloop.models.crud import crud_account, crud_approval_workflow

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    server = seed(db_session, test_user, 2, 2)
    path = "/api/v1/tool-sets"
    route = {"mcp_server_id": str(server.id)}
    draft = dict(
        name="Review",
        slug="review",
        include_builtins=False,
        members=[{**route, "tool_name": f"lookup_00{i}"} for i in range(2)],
    )
    review = path + "/review?approval_mode=true"
    assert client.post(review, json=draft).status_code == 409
    crud_approval_workflow.create(
        db_session,
        account_id=str(test_user.account_id),
        obj_in=dict(
            name="Review",
            approval_type="standard",
            is_default=True,
            approver_user_ids=[str(test_user.id)],
        ),
    )
    check = client.post(review, json=draft).json()
    assert check["held"] == 1
    assert check["rules"] == [
        {**route, "tool_name": "lookup_001", "decision": "require_approval"}
    ]
    assert (
        client.post(
            path,
            params={"review": check["review"]},
            json={**draft, "rules": check["rules"]},
        ).status_code
        == 201
    )
    conditional = {
        **draft,
        "slug": "conditional",
        "name": "Conditional",
        "approve_changes": True,
        "rules": [{**check["rules"][0], "preset": "code_no_delete"}],
    }
    reviewed = client.post(path + "/review", json=conditional).json()
    assert reviewed["rules"] == conditional["rules"]
    assert reviewed["held"] == 1
    confirmed = client.post(
        path, params={"review": reviewed["review"]}, json=conditional
    )
    assert confirmed.status_code == 201
    read_path = path + "/selection/" + confirmed.json()["id"]
    saved = client.get(read_path).json()
    assert saved["approve_changes"] and saved["rules"] == conditional["rules"]
    changed = {**conditional, "rules": [{**check["rules"][0], "preset": "code_writes"}]}
    assert client.put(path + "/" + saved["id"], json=changed).status_code == 200
    assert client.get(read_path).json()["revision"] != saved["revision"]
    assert (
        client.post(
            path + "/review",
            params={"set_id": saved["id"], "revision": saved["revision"]},
            json=conditional,
        ).status_code
        == 409
    )
    whole = {**draft, "name": "All", "slug": "all", "members": [route]}
    assert client.post(review, json=whole).status_code == 409
    before = client.post(path + "/review", json=whole).json()
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(name=name, input_schema={}, discovered_at="2026-01-02")
            for name in ("lookup_000", "lookup_001", "write_new")
        ],
    )
    db_session.commit()
    assert (
        client.post(path, params={"review": before["review"]}, json=whole).status_code
        == 409
    )
    builtin = client.get(path + "/builtins").json()[0]["name"]
    builtins = {**whole, "members": [], "include_builtins": True}
    check = client.post(path + "/review", json=builtins).json()
    excluded = client.post(
        path + "/review",
        json={
            **builtins,
            "rules": [
                {"mcp_server_id": None, "tool_name": builtin, "decision": "deny"}
            ],
        },
    ).json()
    assert excluded["selected"] == check["selected"] - 1


def test_unavailable_coverage(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Return scans with honest unknowns when the rule read is unavailable."""
    from sqlalchemy.exc import DBAPIError
    from preloop.models.crud import tool_inventory

    seed(db_session, test_user, 1, 3)
    original = tool_inventory.inventory
    fallback = original(db_session, test_user, rules=False)
    with patch.object(
        tool_inventory,
        "inventory",
        side_effect=[DBAPIError("read", {}, Exception()), fallback],
    ):
        result = client.get(INVENTORY).json()
    assert result["rules_available"] is False
    assert result["items"][0]["no_rule"] is None
    assert result["items"][0]["unknown"] == 3
    assert client.get(INVENTORY, params={"limit": 51}).status_code == 422


def test_server_impact_and_scoped_connections(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Recheck affected selections before renaming and isolate personal sign-in."""
    from httpx import Response
    from preloop.models.crud import crud_account

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    server, other = (seed(db_session, test_user, i, 1) for i in [3, 4])
    for row in [server, other]:
        crud_mcp_server.update(
            db_session,
            db_obj=row,
            obj_in={
                "connection_mode": "per_member",
                "auth_type": "bearer",
            },
        )
    personal = client.get(
        "/api/v1/upstream-connections", params={"server_id": str(server.id)}
    ).json()
    assert [row["server_id"] for row in personal] == [str(server.id)]
    assert personal[0]["state"] == "disconnected"
    summary = client.get(INVENTORY, params={"server_id": str(server.id)}).json()[
        "items"
    ][0]
    assert summary["personal_state"] == "disconnected"
    assert "auth_config" not in summary and "url" not in summary
    base = f"{ROOT}/{server.id}"
    data = {"name": server.name, "url": server.url, "tool_prefix": "new"}
    with (
        patch(
            "preloop.api.endpoints.mcp_servers.OAuthHTTP.get",
            new=AsyncMock(return_value=Response(401)),
        ),
        patch(
            "preloop.api.endpoints.mcp_servers.discover",
            new=AsyncMock(side_effect=OAuthError("No sign-in")),
        ),
    ):
        impact = client.post(base + "/impact", json=data).json()
        assert impact["sets"] == [] and impact["required"] and not impact["oauth"]
        created = client.post(
            "/api/v1/tool-sets",
            json={
                "name": "New selection",
                "slug": "selection",
                "include_builtins": False,
                "members": [{"mcp_server_id": str(server.id)}],
            },
        )
        assert created.status_code == 201
        revised = client.post(base + "/impact", json=data).json()
        assert revised["sets"][0]["future"]
        assert revised["sets"][0]["assigned"] == 0
        assert revised["revision"] != impact["revision"]
    assert (
        client.put(
            base,
            params={"impact_revision": impact["revision"]},
            json={"tool_prefix": "new"},
        ).status_code
        == 409
    )
    assert client.get(base).json()["tool_prefix"] == "s3"


def test_assignment_cursor_and_scope_change(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Use a stable caller cursor and refuse a reviewed grant after team changes."""
    from preloop.models.crud import crud_account, crud_team

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    path = "/api/v1/tool-sets"
    for index in range(52):
        team = crud_team.create(
            db_session,
            obj_in={"name": f"Team {index:02}", "account_id": test_user.account_id},
        )
    filters = {"state": "teams", "callers": "true", "query": "Team "}
    page = client.get(path + "/directory", params=filters).json()
    assert len(page["items"]) == 50
    last = client.get(
        path + "/directory", params={**filters, "cursor": page["nextCursor"]}
    ).json()
    assert len(last["items"]) == 2 and last["nextCursor"] is None
    assert len({item["id"] for item in page["items"] + last["items"]}) == 52
    assert (
        client.get(path + "/directory", params={**filters, "count": "true"}).json()[
            "matched"
        ]
        == 52
    )
    empty = client.post(
        path, json={"name": "No tools", "slug": "empty", "include_builtins": False}
    ).json()
    wide = client.post(
        path, json={"name": "Built-ins", "slug": "builtins", "include_builtins": True}
    ).json()
    caller = {
        "kind": "users",
        "subject_id": str(test_user.id),
        "target": wide["id"],
        "previous": None,
    }
    before = client.post(path + "/projection", json=caller).json()
    assert before["selected"] > 0
    crud_team.add_member(db_session, team_id=team.id, user_id=test_user.id)
    assert (
        client.put(
            f"{path}/principals/teams/{team.id}", json={"tool_set_id": empty["id"]}
        ).status_code
        == 204
    )
    after = client.post(path + "/projection", json=caller).json()
    assert after["selected"] == 0 and before["review"] != after["review"]
    revision = client.get(path + "/selection/" + wide["id"]).json()["revision"]
    assign = {"previous": None, "revision": revision, "tool_set_id": wide["id"]}
    member = f"{path}/principals/users/{test_user.id}"
    assert (
        client.put(member, json={**assign, "review": before["review"]}).status_code
        == 409
    )
    assert (
        client.put(member, json={**assign, "review": after["review"]}).status_code
        == 204
    )
    clear = client.post(
        path + "/projection", json={**caller, "previous": wide["id"], "target": None}
    ).json()
    assert clear["selected"] == 0 and clear["limits"] == ["No tools"]


def test_multi_select_bookmarks(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Values of one filter widen the match; different filters narrow it."""
    servers = [seed(db_session, test_user, 20 + i, 3) for i in range(3)]
    for server, enabled in ((servers[0], False), (servers[1], True)):
        crud_tool_configuration.create(
            db_session,
            config_in=schemas.ToolConfigurationCreate.model_validate(
                dict(
                    tool_name=f"{server.tool_prefix}_lookup_000",
                    tool_source="mcp",
                    account_id=str(test_user.account_id),
                    mcp_server_id=str(server.id),
                    is_enabled=enabled,
                )
            ),
        )
    db_session.commit()
    ids = ",".join(str(s.id) for s in servers[:2])
    base = INVENTORY + "?tools=true&servers=" + ids
    assert client.get(base + "&count=true").json()["matched"] == 6
    union = base + "&statuses=disabled,unavailable"
    page = client.get(union).json()["items"]
    assert [r["name"] for r in page] == ["s20_lookup_000"]
    assert client.get(union + "&count=true").json()["matched"] == 1
    either = client.get(INVENTORY + "?servers=" + ids + "&count=true").json()
    assert either["matched"] == 2
    assert client.get(INVENTORY + "?coverages=nope").status_code == 422
    assert client.get(INVENTORY + "?servers=not-an-id").status_code == 422


def test_member_inventory_display_states(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Compare visible summaries and self reads using metadata only."""
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from preloop.models.crud import crud_user, tool_inventory, upstream_connections

    expected: dict[str, str | None] = {}
    for index, (version, lifetime, state) in enumerate(
        [
            (2, 60, "connecting"),
            (2, -60, "reconnect_required"),
            (1, 60, "reconnect_required"),
            (0, 0, "connected"),
            (0, 0, None),
        ]
    ):
        server = crud_mcp_server.create(
            db_session,
            obj_in=dict(
                account_id=test_user.account_id,
                name=f"Service {index}",
                url="https://example.com/mcp",
                auth_type="oauth",
                status="disabled" if state is None else "active",
                connection_mode="per_member",
            ),
        )
        expected[str(server.id)] = state
        crud_mcp_tool.replace_inventory(
            db_session,
            server_id=server.id,
            tools=[dict(name="lookup", input_schema={}, discovered_at="2026-01-01")],
        )
        owner = dict(server_id=server.id, account_id=test_user.account_id)
        CRUDBase(models.UpstreamMCPOAuthConnection).create(
            db_session, obj_in=dict(**owner, state="connected", config_digest="fixture")
        )
        member = CRUDBase(models.UpstreamConnection).create(
            db_session,
            obj_in=dict(
                server_id=server.id,
                user_id=test_user.id,
                state="connecting" if version else "connected",
                version=2,
            ),
        )
        if version:
            CRUDBase(models.UpstreamMCPOAuthTransaction).create(
                db_session,
                obj_in=dict(
                    **owner,
                    connection_id=member.id,
                    user_id=test_user.id,
                    auth_generation=1,
                    version=version,
                    state_hash=uuid4().hex,
                    browser_hash="fixture",
                    issuer="https://example.com",
                    redirect_uri="https://example.com/",
                    context_encrypted="fixture",
                    expires_at=datetime.now(UTC) + timedelta(seconds=lifetime),
                ),
            )
    with patch.object(
        upstream_connections, "member_states", wraps=upstream_connections.member_states
    ) as batch:
        rows = client.get(INVENTORY).json()["items"]
        assert {s["id"]: s["personal_state"] for s in rows} == expected
        reasons = {
            key: "expired" if state == "reconnect_required" else None
            for key, state in expected.items()
        }
        assert {s["id"]: s["personal_sign_in_error"] for s in rows} == reasons
        assert client.get(INVENTORY, params={"count": True}).status_code == 200
        batch.assert_called_once()
        listed = client.get(ROOT).json()
        assert {s["id"]: s["member_connection_state"] for s in listed} == expected
        assert {s["id"]: s["member_sign_in_error"] for s in listed} == reasons
        assert batch.call_count == 2
    own = client.get("/api/v1/upstream-connections").json()
    assert {s["server_id"]: s["state"] for s in own} == {
        key: value for key, value in expected.items() if value is not None
    }
    handle = uuid4().hex
    other = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username=handle,
            email=f"{handle}@example.com",
            is_active=True,
        ),
    )
    second = tool_inventory.inventory(db_session, other)["items"]
    assert {str(row["id"]): row["personal_state"] for row in second} == {
        key: "disconnected" if state else None for key, state in expected.items()
    }

    setup = "/api/v1/agents/connections/setup"
    assert {row["id"]: row["state"] for row in client.get(setup).json()["servers"]} == {
        key: value for key, value in expected.items() if value is not None
    }
    assert {
        row["id"]: row["sign_in_error"] for row in client.get(setup).json()["servers"]
    } == {key: reasons[key] for key, state in expected.items() if state is not None}
    # Disable the only route for one server. Identically named tools on other
    # servers remain in scope.
    first = next(iter(expected))
    crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate.model_validate(
            dict(
                tool_name="lookup",
                tool_source="mcp",
                account_id=str(test_user.account_id),
                mcp_server_id=first,
                is_enabled=False,
            )
        ),
    )
    assert {row["id"] for row in client.get(setup).json()["servers"]} == {
        key for key, value in expected.items() if key != first and value is not None
    }
    # The authentication dependency can resolve an inventory key to its owner.
    with patch.object(test_user, "_auth_api_key", object(), create=True):
        machine = client.get(INVENTORY)
        assert machine.status_code == 200
        assert all(s["personal_state"] is None for s in machine.json()["items"])
        assert client.get(setup).status_code == 403
        assert client.get("/api/v1/upstream-connections").status_code == 403
        assert all(
            s["member_connection_state"] is None for s in client.get(ROOT).json()
        )
        assert client.get(f"{ROOT}/{first}").json()["member_connection_state"] is None


def test_inventory_names_the_route_both_ways(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The list, the detail and both kinds of nested rules carry both names."""
    from preloop.api.endpoints import mcp_servers

    server = seed(db_session, test_user, 0, 1)
    route = models.ApprovalWorkflow(
        account_id=test_user.account_id,
        name="Release review",
        approval_type="standard",
    )
    db_session.add(route)
    db_session.flush()
    config = crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate(
            tool_name="s0_lookup_000",
            tool_source="mcp",
            account_id=str(test_user.account_id),
            mcp_server_id=str(server.id),
            is_enabled=True,
            approval_workflow_id=str(route.id),
        ),
    )
    crud_tool_access_rule.create(
        db_session,
        obj_in=dict(
            tool_configuration_id=config.id,
            account_id=test_user.account_id,
            action="require_approval",
            priority=1,
            condition_expression="true",
            approval_workflow_id=route.id,
        ),
    )
    db_session.commit()

    def both(row: dict[str, object]) -> None:
        """Both names are present and select the same route."""
        assert row["approval_route_id"] == row["approval_workflow_id"] == str(route.id)

    (row,) = client.get(INVENTORY, params={"tools": True}).json()["items"]
    both(row)
    caller = {"id": "r1", "action": "deny", "approval_workflow_id": str(route.id)}
    with patch.object(
        mcp_servers, "_caller_rules", return_value={row["name"]: [caller]}
    ):
        detail = client.get(f"{INVENTORY}/{row['id']}").json()
    both(detail["access_rules"][0])
    both(detail["caller_rules"][0])
    # A page of servers has no routes, and a count has no rows.
    assert "approval_route_id" not in client.get(INVENTORY).json()["items"][0]
    assert "items" not in client.get(INVENTORY, params={"count": True}).json()


def test_executor_inspection_in_inventory_and_rule_editor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Both entry points bind the inspector to the server and original name."""
    from preloop.models.crud import console_preference

    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    server = crud_mcp_server.create(
        db_session,
        obj_in=dict(
            name="Example API",
            account_id=test_user.account_id,
            tool_prefix="edge",
            url="https://mcp.cloudflare.com/mcp?private=withheld",
            status="active",
        ),
    )
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(name=f"aaa_{i}", input_schema={}, discovered_at="2026-01-01")
            for i in range(6)
        ]
        + [
            dict(
                name="execute",
                input_schema={
                    "type": "object",
                    "required": ["code"],
                    "properties": {"code": {"type": "string"}},
                },
                discovered_at="2026-01-01",
            )
        ],
    )
    db_session.commit()
    params = {"tools": True, "server_id": str(server.id), "limit": 5}
    ordinary = client.get(INVENTORY, params=params).json()["items"]
    assert len(ordinary) == 5 and not any(item["code_executor"] for item in ordinary)
    row = client.get(INVENTORY, params={**params, "sort": "executors"}).json()["items"][
        0
    ]
    detail = client.get(f"{INVENTORY}/{row['id']}").json()
    assert detail["inspection_profile"] == "cloudflare"
    assert detail["name"] == "edge_execute"
    editor = client.get(
        "/api/v1/console/rules/detail",
        params={"source": str(server.id), "tool": "edge_execute"},
    ).json()
    assert editor["tool"]["inspection_profile"] == "cloudflare"
    assert editor["tool"]["id"] == f"{server.id}/execute"
    picker = client.get(
        "/api/v1/console/rules/directory", params={"kind": "tools", "q": "edge_execute"}
    ).json()
    assert row["inspection_profile"] == "cloudflare"
    assert picker["items"][0]["inspection_profile"] == "cloudflare"
    assert "private=withheld" not in str([row, detail, editor, picker])

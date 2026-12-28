"""Home > Map: one scoped projection shared by the graph and its table."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_map as map_api
from preloop.api.endpoints import console_navigation as nav_api
from preloop.models import models
from preloop.models.crud import console_map as crud
from preloop.plugins import account_hooks

MAP = "/api/v1/console/map"
ME = "/api/v1/console/me"


@pytest.fixture(autouse=True)
def features(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Enable the optional sources independently of installed plugins."""
    flags = dict.fromkeys(
        ["user_management", "team_management", "fleet_coverage", "policies_console"],
        True,
    )
    manager = SimpleNamespace(get_enabled_features=lambda: {"features": flags})
    monkeypatch.setattr(nav_api, "get_plugin_manager", lambda: manager)
    return flags


def _naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def add(db: Session, user: models.User, model: Any, **values: Any) -> Any:
    """Insert one row in the user's account."""
    row = model(account_id=user.account_id, **values)
    db.add(row)
    db.flush()
    return row


def agent(db: Session, user: models.User, name: str = "", **values: Any) -> Any:
    """A connected agent owned by ``user``."""
    name = name or uuid4().hex
    values.setdefault("owner_user_id", user.id)
    return add(
        db,
        user,
        models.ManagedAgent,
        session_source_type="client",
        session_source_id=uuid4().hex,
        display_name=name,
        agent_kind="example",
        lifecycle_updated_at=_naive(),
        last_seen_at=_naive(),
        **values,
    )


def server(db: Session, user: models.User, mode: str = "shared", tools: int = 0) -> Any:
    """A server with ``tools`` tools."""
    row = add(
        db,
        user,
        models.MCPServer,
        name=f"srv-{uuid4().hex[:8]}",
        url="https://example.com",
        connection_mode=mode,
    )
    for i in range(tools):
        db.add(
            models.MCPTool(
                mcp_server_id=row.id,
                name=f"tool_{i}",
                input_schema={},
                discovered_at=_naive().isoformat(),
            )
        )
    db.flush()
    return row


def rule(db: Session, user: models.User, srv: Any, text: str = "All writes") -> Any:
    """A rule governing one tool of ``srv``."""
    tool = add(
        db,
        user,
        models.ToolConfiguration,
        tool_name=f"t-{uuid4().hex[:6]}",
        mcp_server_id=srv.id,
    )
    return add(
        db,
        user,
        models.ToolAccessRule,
        tool_configuration_id=tool.id,
        action="require_approval",
        description=text,
    )


def connect(db: Session, user: models.User, ag: Any, srv: Any, owner: Any) -> None:
    """Assign a member's connection to an agent."""
    con = models.UpstreamConnection(server_id=srv.id, user_id=owner, state="connected")
    db.add(con)
    db.flush()
    db.add(
        models.UpstreamAssignment(
            server_id=srv.id, agent_id=ag.id, connection_id=con.id, mode="assigned"
        )
    )
    db.flush()


def kinds(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Kind pages by kind."""
    return {k["kind"]: k for lane in body["lanes"] for k in lane["kinds"]}


def ids(body: dict[str, Any]) -> set[str]:
    """Every node id in the response."""
    return {n["id"] for k in kinds(body).values() for n in k["nodes"]}


def test_nodes_link_to_pages_that_exist(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A person opens their page and a server opens in the tools list."""
    srv = server(db_session, test_user)
    found = kinds(client.get(MAP).json())
    members = {n["href"] for n in found["person"]["nodes"]}
    assert f"/console/people/{test_user.id}" in members
    servers = {n["href"] for n in found["server"]["nodes"]}
    assert servers == {f"/console/tools?server={srv.id}"}


def test_lanes_counts_and_shared_ids(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Fixed lane order, exact totals and the same ids for graph and table."""
    srv = server(db_session, test_user, tools=3)
    ag = agent(db_session, test_user, "Example agent")
    r = rule(db_session, test_user, srv)
    response = client.get(MAP)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [lane["lane"] for lane in body["lanes"]] == [
        "people_devices",
        "agents",
        "rules",
        "tools_models",
        "work",
    ]
    by_kind = kinds(body)
    assert by_kind["server"]["total"] == 1 and by_kind["server"]["exact"]
    node = next(n for n in by_kind["server"]["nodes"] if n["id"] == f"server:{srv.id}")
    assert node["state"] == "3 tools" and node["detail"] == "1 rule"
    assert node["sign_in"] == "shared"
    assert f"agent:{ag.id}" in ids(body) and f"rule:{r.id}" in ids(body)
    assert body["home_default_available"] is False
    assert len(body["revision"]) == 32
    # The table twin reads the same projection: a second read is identical.
    assert client.get(MAP).json() == body


def test_agent_name_provenance(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Keep generated, renamed and legacy labels distinct in every map read."""
    name = "Example IDE mcp_config"
    expected = {
        f"agent:{agent(db_session, test_user, name, name_is_default=flag).id}": flag
        for flag in (True, False, None)
    }
    nodes = kinds(client.get(MAP).json())["agent"]["nodes"]
    page = client.get(f"{MAP}/kinds/agent").json()["nodes"]
    owner = client.get(f"{MAP}/nodes/person:{test_user.id}").json()
    for rows in (nodes, page, owner["neighbours"]):
        assert {
            n["id"]: n["name_is_default"] for n in rows if n["name"] == name
        } == expected
    for key, flag in expected.items():
        node = client.get(f"{MAP}/nodes/{key}").json()["node"]
        assert node["name"] == name
        assert node["name_is_default"] is flag


def test_evidence_and_sign_in_words(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Configured links say whose sign-in carries them; observed is separate."""
    own_srv = server(db_session, test_user, mode="per_member")
    shared_srv = server(db_session, test_user, mode="shared")
    ag = agent(db_session, test_user)
    connect(db_session, test_user, ag, own_srv, test_user.id)
    connect(db_session, test_user, ag, shared_srv, test_user.id)
    edges = client.get(MAP).json()["edges"]
    by_target = {e["target"]: e for e in edges if e["source"] == f"agent:{ag.id}"}
    assert by_target[f"server:{own_srv.id}"]["sign_in"] == "own"
    assert by_target[f"server:{shared_srv.id}"]["sign_in"] == "shared"
    assert {e["evidence"] for e in by_target.values()} == {"configured"}
    owner = [e for e in edges if e["target"] == f"agent:{ag.id}"]
    assert owner and owner[0]["relationship"] == "Owns"
    only_observed = client.get(MAP, params={"evidence": "observed"}).json()
    assert only_observed["edges"] == []


def test_gaps_never_claim_full_coverage(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Unknown denominator stays unknown; uncovered and discovered are counted."""
    gaps = client.get(MAP).json()["gaps"]
    assert gaps["expected"] is None
    add(
        db_session,
        test_user,
        models.ExpectedDevice,
        device_ref_hash=uuid4().hex,
        platform="linux",
        attributes={"name": "Example laptop"},
    )
    add(
        db_session,
        test_user,
        models.DiscoveredAgentCandidate,
        workstation_fingerprint=uuid4().hex,
        agent_kind="example",
        config_path_hash=uuid4().hex,
        first_seen_at=_naive(),
        last_seen_at=_naive(),
    )
    body = client.get(MAP).json()
    assert body["gaps"]["expected"] == 1
    assert body["gaps"]["uncovered"] == 1
    assert body["gaps"]["discovered"] == 1
    assert kinds(body)["discovered"]["nodes"][0]["name_is_default"] is True
    expected = kinds(body)["expected"]["nodes"][0]
    assert expected["name"] == "Example laptop" and expected["state"] == "Uncovered"


def test_insert_appends_without_moving(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A node added during inspection lands after every existing slot."""
    start = datetime(2026, 1, 1)
    for i in range(3):
        agent(db_session, test_user, created_at=start + timedelta(minutes=i))
    before = [n["id"] for n in kinds(client.get(MAP).json())["agent"]["nodes"]]
    # A random id that sorts before every other still goes last.
    new = agent(
        db_session,
        test_user,
        id=UUID(int=1),
        created_at=start + timedelta(hours=1),
    )
    after_body = client.get(MAP).json()
    after = [n["id"] for n in kinds(after_body)["agent"]["nodes"]]
    assert after[: len(before)] == before
    assert after[-1] == f"agent:{new.id}"


def test_scale_pages_of_fifty_with_exact_totals(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Hundreds of flows: 50 per page, exact total, cursor drill-down to the end."""
    for i in range(120):
        add(
            db_session,
            test_user,
            models.Flow,
            name=f"Flow {i:03}",
            prompt_template="test",
            agent_config={},
            created_by_user_id=test_user.id,
        )
    big = server(db_session, test_user, tools=424)
    body = client.get(MAP).json()
    flows = kinds(body)["flow"]
    assert flows["total"] == 120 and flows["exact"] and len(flows["nodes"]) == 50
    seen = [n["id"] for n in flows["nodes"]]
    cursor = flows["next_cursor"]
    while cursor:
        page = client.get(f"{MAP}/kinds/flow", params={"cursor": cursor}).json()
        seen += [n["id"] for n in page["nodes"]]
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 120
    servers = {n["id"]: n for n in kinds(body)["server"]["nodes"]}
    assert servers[f"server:{big.id}"]["state"] == "424 tools"
    assert client.get(f"{MAP}/kinds/flow", params={"cursor": "x"}).status_code == 422


def test_restricted_kinds_are_absent(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without view_agents no agent node, count, edge or page is returned."""
    agent(db_session, test_user)
    server(db_session, test_user)
    monkeypatch.setattr(nav_api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        nav_api, "get_user_permissions", lambda *_: ["view_tools", "view_mcp_servers"]
    )
    body = client.get(MAP).json()
    assert set(kinds(body)) == {"server"}
    assert not any(e["source"].startswith("agent:") for e in body["edges"])
    assert client.get(f"{MAP}/kinds/agent").status_code == 404


def test_authorizer_filters_before_counting(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hidden rows are neither counted nor paged."""
    hidden = agent(db_session, test_user, "hidden")
    shown = agent(db_session, test_user, "shown")

    def authorizer(ctx: Any, action: str, resource: Any = None) -> Any:
        if resource is not None and getattr(resource, "id", None) == hidden.id:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorizer)
    agents = kinds(client.get(MAP).json())["agent"]
    assert agents["total"] == 1
    assert [n["id"] for n in agents["nodes"]] == [f"agent:{shown.id}"]


def test_member_scope_and_person_filter(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member who sees only their own work, or a person filter, narrows agents."""
    other = add(
        db_session,
        test_user,
        models.User,
        username=uuid4().hex,
        email=f"{uuid4().hex}@example.com",
    )
    mine = agent(db_session, test_user)
    theirs = agent(db_session, test_user, owner_user_id=other.id)
    filtered = client.get(MAP, params={"person": str(other.id)}).json()
    assert {n["id"] for n in kinds(filtered)["agent"]["nodes"]} == {
        f"agent:{theirs.id}"
    }
    monkeypatch.setattr(map_api, "own_work_user_id", lambda *_: test_user.id)
    own = client.get(MAP).json()
    assert {n["id"] for n in kinds(own)["agent"]["nodes"]} == {f"agent:{mine.id}"}
    assert client.get(MAP, params={"person": str(other.id)}).status_code == 403
    assert client.get(MAP + "/edges", params={"ids": f"agent:{theirs.id}"}).json() == []


def test_stale_scope_is_refused(client: TestClient) -> None:
    """A read bound to another account's scope never answers."""
    assert client.get(MAP, params={"scope": "0" * 64}).status_code == 403


def test_map_tab_in_navigation_and_home_default_withheld(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Map is a Home tab with readable sources; it cannot be Home until eligible."""
    children = client.get("/api/v1/console/navigation").json()["children"]
    assert children["home"] == ["briefing", "map"]
    revision = client.get(ME).json()["revision"]
    refused = client.patch(ME, json={"revision": revision, "home_tab": "map"})
    assert refused.status_code == 409
    monkeypatch.setattr(map_api, "MAP_HOME_ELIGIBLE", True)
    saved = client.patch(ME, json={"revision": revision, "home_tab": "map"})
    assert saved.status_code == 200 and saved.json()["home_tab"] == "map"
    # Explicit inverse.
    revision = saved.json()["revision"]
    back = client.patch(ME, json={"revision": revision, "home_tab": "briefing"})
    assert back.json()["home_tab"] == "briefing"
    client.patch(ME, json={"revision": back.json()["revision"], "home_tab": "map"})
    # Revoked source rights mask a saved Map default on read.
    monkeypatch.setattr(nav_api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(nav_api, "get_user_permissions", lambda *_: [])
    assert client.get(ME).json()["home_tab"] is None
    # Withdrawing eligibility masks it too.
    monkeypatch.setattr(map_api, "MAP_HOME_ELIGIBLE", False)
    assert client.get(ME).json()["home_tab"] is None


def test_node_ids_round_trip() -> None:
    """Ids carry kind and uuid; unknown kinds are refused."""
    ident = uuid4()
    assert crud.parse_node_id(crud.node_id("agent", ident)) == ("agent", ident)
    with pytest.raises(ValueError):
        crud.parse_node_id(f"secret:{ident}")


def test_map_hides_other_requesters_from_own_work_reader(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A visible agent does not confer access to other requesters' names."""
    other = add(
        db_session,
        test_user,
        models.User,
        username="jane",
        full_name="Jane Doe",
        email="jane@example.com",
        is_active=True,
    )
    owned = agent(db_session, test_user)
    workflow = add(
        db_session,
        test_user,
        models.ApprovalWorkflow,
        name="Review",
        approval_type="standard",
    )
    label = "Example client, signed in as Jane Doe (jane@example.com)"
    request = add(
        db_session,
        test_user,
        models.ApprovalRequest,
        approval_workflow_id=workflow.id,
        managed_agent_id=owned.id,
        managed_agent_name=label,
        rule_context={"requester_user_id": str(other.id)},
        tool_name="read",
        tool_args={},
        status="pending",
    )
    path = f"{MAP}/nodes/agent:{owned.id}"
    monkeypatch.setattr(map_api, "own_work_user_id", lambda *_: test_user.id)
    data = client.get(path).json()
    assert data["held"][0]["asked_by"] == "Example client"
    assert data["cases"][0]["title"] == "Example client asks to run read"
    request.summary = f"{label} requests access"
    db_session.flush()
    assert (
        client.get(path).json()["cases"][0]["title"] == "Example client requests access"
    )
    monkeypatch.setattr(map_api, "own_work_user_id", lambda *_: None)
    data = client.get(path).json()
    assert data["held"][0]["asked_by"] == label
    assert data["cases"][0]["title"] == request.summary

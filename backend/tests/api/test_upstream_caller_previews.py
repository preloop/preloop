"""Read-only comparisons using the same grants and selections as dispatch."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    agent_access,
    crud_account,
    crud_api_key,
    crud_managed_agent_credential,
    crud_mcp_tool,
    crud_team,
    oauth_mcp_connection,
    tool_sets,
    upstream_connections as connections,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.plugins import account_hooks
from preloop.services import effective_access as access
from tests.api.test_effective_access import (
    ROOT,
    _agent,
    _preview,
    _refund_rule,
    _server,
)
from tests.api.test_effective_access_samples import _samples, _set


@pytest.fixture
def server(db_session: Session, test_user: models.User) -> models.MCPServer:
    """Use a per-member server with discovery configured and no personal grant."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    vars(test_user)["_auth_session_digest"] = "browser"
    row = _server(db_session, test_user.account_id, mode="per_member", auth="oauth")
    row.auth_config = {"access_token": "discovery-only"}
    db_session.commit()
    return row


def _key(db: Session, user: models.User, name: str, **fields: Any) -> models.ApiKey:
    """Create metadata only, without issuing a credential."""
    return crud_api_key.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            user_id=user.id,
            name=name,
            scopes=["mcp:read", "mcp:write"],
        )
        | fields,
    )


def test_key_comparisons(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    server: models.MCPServer,
) -> None:
    """Personal recovery, machine assignment and agent transport stay separate."""
    db = db_session
    agent = _agent(db, test_user.account_id, test_user.id)
    personal = _key(
        db,
        test_user,
        "Client",
        context_data={"interactive_member_id": str(test_user.id)},
    )
    key = _key(db, test_user, "Worker")
    tool = f"{server.id}/lookup"

    def preview(item: models.ApiKey) -> dict[str, Any]:
        """Check custom and sampled results for the same saved key."""
        subject = {"kind": "key", "id": str(item.id)}
        result = _preview(client, subject=subject, tool_id=tool)
        sample = next(
            s for s in _samples(client, subject=subject) if s["tool_id"] == tool
        )
        assert sample["preview"] == result
        assert str(item.id) not in str(result) and "discovery-only" not in str(result)
        return result

    with patch.object(connections, "credentials", side_effect=AssertionError):
        missing = preview(personal)
        assert missing["signin"] and missing["if_signed_in"] is None
        assert missing["credential"]["upstream"]["missing"] == "own_sign_in"
        row = connections.owned(db, server, {"user_id": test_user.id}, create=True)
        assert row
        row.state = "connected"
        db.commit()
        assert preview(personal)["outcome"] == "allowed"
        blocked = preview(key)
        assert blocked["outcome"] == "blocked" and not blocked["signin"]
        assert blocked["credential"]["upstream"]["missing"] == "assignment_required"
        connections.assign(
            db,
            server,
            agent_id=None,
            key_id=key.id,
            mode="service",
            user_id=None,
            token=None,
        )
        dedicated = connections.owned(db, server, {"api_key_id": key.id})
        assert dedicated
        for state in ("confirmation_required", "reconnect_required", "connected"):
            dedicated.state = state
            db.commit()
            result = preview(key)
            assert result["outcome"] == (
                "allowed" if state == "connected" else "blocked"
            )
            assert not result["signin"] and result["if_signed_in"] is None
            if state != "connected":
                assert result["credential"]["upstream"]["missing"] == (
                    "authorization_incomplete"
                    if state == "confirmation_required"
                    else state
                )
        assert result["credential"]["upstream"]["mode"] == "service"
        assert result["credential"]["upstream"]["credential_kind"] == "oauth"
        connections.assign(
            db,
            server,
            agent_id=None,
            key_id=key.id,
            mode="service",
            user_id=None,
            token="synthetic-service-value",
        )
        db.commit()
        result = preview(key)
        assert result["outcome"] == "allowed" and not result["signin"]
        assert result["credential"]["upstream"]["credential_kind"] == "key"
        assert "synthetic-service-value" not in str(result)
        dedicated = connections.owned(db, server, {"api_key_id": key.id})
        assert dedicated and dedicated.is_service_key
        key.context_data = {
            "managed_agent_id": str(agent.id),
            "credential_kind": "managed_agent_durable",
        }
        db.commit()
        body = {"subject": {"kind": "key", "id": str(key.id)}, "tool_id": tool}
        assert client.post(ROOT + "/preview", json=body).status_code == 403
        crud_managed_agent_credential.create_for_agent(
            db,
            account_id=test_user.account_id,
            agent_id=agent.id,
            api_key_id=key.id,
            created_by_user_id=test_user.id,
            name=key.name,
        )
        assert preview(key)["outcome"] == "blocked"
        key.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        db.commit()
        assert client.post(ROOT + "/preview", json=body).status_code == 403
        assert key.last_used_at is None and dedicated.last_used_at is None


def test_flow_and_agent_consent(
    db_session: Session, test_user: models.User, server: models.MCPServer
) -> None:
    """A flow never borrows a personal grant. A targeted flow needs live consent."""
    db = db_session
    account = test_user.account_id
    agent = _agent(db, account, test_user.id)
    _refund_rule(db, account, server)
    row = connections.owned(db, server, {"user_id": test_user.id}, create=True)
    assert row
    row.state = "connected"
    db.commit()

    def compare(target: UUID | None) -> access.Preview:
        """Check the execution subject before a run or key exists."""
        return access.preview_access(
            db,
            account_id=account,
            subject_kind="flow",
            subject_id="draft",
            flow=access.FlowSubject(test_user, None, "Example", ["pay_refund"], target),
            tool_id=f"{server.id}/refund",
            arguments={"amount_minor": 12500, "currency": "GBP"},
        )

    with patch.object(connections, "credentials", side_effect=AssertionError):
        unassigned = compare(None)
        assert unassigned.outcome == "blocked" and not unassigned.signin
        connections.assign(
            db,
            server,
            agent_id=agent.id,
            key_id=None,
            mode="owner",
            user_id=None,
            token=None,
        )
        db.flush()
        pending = compare(agent.id)
        assert pending.outcome == "blocked" and not pending.signin
        assert pending.controlling and "consent" in pending.controlling.detail.lower()
        (assignment,) = connections.assignments(db, server, agent_id=agent.id)
        assert assignment["mode"] == "member"
        connections.consent(db, server, assignment["id"], test_user.id)
        db.flush()
        held = compare(agent.id)
        assert held.credential["upstream"]["mode"] == "member"
        assert held.outcome == "approval_required" and held.approval_route
        row.state = "reconnect_required"
        db.flush()
        expired = compare(agent.id)
        assert expired.outcome == "blocked" and not expired.signin
        assert expired.if_signed_in is None
        connections.revoke_member(db, server, test_user.id)
        db.flush()
        revoked = compare(agent.id)
        assert revoked.outcome == "blocked" and not revoked.signin
        assert revoked.if_signed_in is None and row.last_used_at is None


def test_machine_eligibility_and_visibility(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    server: models.MCPServer,
) -> None:
    """Unassigned callers remain visible only to an authorized operator."""
    db = db_session
    path = f"/api/v1/upstream-connections/{server.id}"
    agent = _agent(db, test_user.account_id, test_user.id)
    key = _key(db, test_user, "Available")
    legacy = _key(db, test_user, "Legacy", scopes=[])
    linked = _key(db, test_user, "Linked")
    crud_managed_agent_credential.create_for_agent(
        db,
        account_id=test_user.account_id,
        agent_id=agent.id,
        api_key_id=linked.id,
        created_by_user_id=test_user.id,
        name=linked.name,
    )
    target = path + f"/assignments/key/{linked.id}"
    assert client.get(target).status_code == 404
    assert client.put(target, json={"mode": "service"}).status_code == 422
    assert client.post(target + "/authorize-token").status_code == 404
    with pytest.raises(connections.ConnectionUnavailableError):
        connections.principal(db, server, None, linked.id)
    payload = {
        "subject": {"kind": "key", "id": str(linked.id)},
        "tool_id": f"{server.id}/lookup",
    }
    assert client.post(ROOT + "/preview", json=payload).status_code == 403
    assert not connections.machine_roster(db, server, test_viewer_user)
    _key(db, test_viewer_user, "Other account")
    _key(db, test_user, "Retired", is_active=False)
    _key(
        db,
        test_user,
        "Expired",
        expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
    )
    _key(db, test_user, "Discovery", scopes=["mcp:read"])
    _key(db, test_user, "Review", context_data={"read_only_review": True})
    _key(db, test_user, "Transport", context_data={"managed_agent_id": str(agent.id)})
    _key(
        db,
        test_user,
        "Runtime",
        context_data={
            "runtime_principal": {"type": "managed_agent", "id": str(agent.id)}
        },
    )
    for endpoint in ("/machines", "/mode-change"):
        response = client.get(path + endpoint)
        assert response.status_code == 200
        data = response.json()
        rows = data if endpoint == "/machines" else data["callers"]
        assert {r["principal_id"] for r in rows if r["principal_id"]} == {
            str(agent.id),
            str(key.id),
            str(legacy.id),
        }
        assert "discovery-only" not in response.text
        with patch.object(tool_sets, "can_manage", return_value=False):
            assert client.get(path + endpoint).status_code == 403
        with patch.dict(vars(test_user), _auth_api_key=key):
            assert client.get(path + endpoint).status_code == 403
    with patch.object(
        account_hooks,
        "filter_viewable",
        side_effect=lambda db, user, kind, rows: (
            [] if kind == account_hooks.VISIBLE_MANAGED_AGENT else rows
        ),
    ):
        assert str(agent.id) not in client.get(path + "/mode-change").text
        assert str(agent.id) not in client.get(path + "/machines").text
        assert client.get(path + f"/assignments/agent/{agent.id}").status_code == 404
    with patch.object(account_hooks, "filter_viewable", return_value=[]):
        assert client.get(path + "/mode-change").status_code == 404
    with pytest.raises(connections.ConnectionUnavailableError):
        connections.mode_change(db, server.id, test_viewer_user)


@pytest.mark.parametrize("discovered", [True, False])
def test_private_agent_reachability(
    db_session: Session,
    test_user: models.User,
    server: models.MCPServer,
    discovered: bool,
) -> None:
    """Intersect the private selection, direct set and inherited restrictions."""
    db, account = db_session, test_user.account_id
    agent = _agent(db, account, test_user.id)
    if not discovered:
        crud_mcp_tool.replace_inventory(db, server_id=server.id, tools=[])
        db.flush()
    direct = _set(db, account, test_user.id, "Private", {(server.id, None)})
    tool_sets.bind_principal(db, account, "agents", agent.id, direct.id)
    receipt = agent_access.reserve(db, test_user, uuid4())
    receipt.agent_id, receipt.tool_set_id = agent.id, direct.id
    receipt.selection = {"reads": [[str(server.id), "lookup"]], "writes": []}
    db.flush()
    unrelated = _key(db, test_user, "Other", tool_set_id=direct.id)

    def affected() -> bool:
        """Check both the matching agent and an unrelated key."""
        result = connections.mode_change(db, server.id, test_user)
        ids = {c["principal_id"] for c in result["callers"]}
        assert unrelated.id not in ids
        return agent.id in ids

    for mode in ("per_member", "shared"):
        server.connection_mode = mode
        db.flush()
        assert affected()
    if discovered:
        limited = access.preview_access(
            db,
            account_id=account,
            subject_kind="flow",
            subject_id="draft",
            flow=access.FlowSubject(
                test_user, None, "Example", ["pay_refund"], agent.id
            ),
            tool_id=f"{server.id}/refund",
            arguments={},
        )
        assert limited.controlling and limited.controlling.key == "tool_set"
        assert limited.outcome == "blocked"
    for name, allowed in (("refund", False), ("lookup", True)):
        inherited = tool_sets.save(
            db,
            account,
            test_user.id,
            None,
            name=name,
            slug=name,
            description="",
            enabled=True,
            include_builtins=False,
            read_only=True,
            members={(server.id, name)},
            validate_inventory=False,
        )
        tool_sets.bind_principal(db, account, "users", test_user.id, inherited.id)
        assert affected() is allowed
    empty = tool_sets.protected_empty(db, test_user)
    tool_sets.bind_principal(db, account, "users", test_user.id, empty.id)
    assert not affected()


def test_bound_client_revocation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    server: models.MCPServer,
) -> None:
    """A retained client ceiling does not restore a revoked sign-in."""
    db, account = db_session, test_user.account_id
    crud_oauth_mcp_access_token.create(
        db,
        token=str(uuid4()),
        client_id="desk",
        user_id=test_user.id,
        account_id=account,
        scopes=["mcp:write"],
    )
    selected = _set(db, account, test_user.id, "Desktop", {(server.id, None)})
    tool_sets.bind_client(db, account, test_user.id, "desk", selected.id)
    call = dict(
        subject={"kind": "client", "id": f"{test_user.id}:desk"},
        tool_id=f"{server.id}/lookup",
    )
    missing = _preview(client, **call)
    assert missing["outcome"] == "blocked" and missing["if_signed_in"] == "allowed"
    row = connections.owned(db, server, {"user_id": test_user.id}, create=True)
    assert row
    row.state = "connected"
    db.commit()
    assert _preview(client, **call)["outcome"] == "allowed"
    for usable in (True, False):
        if not usable:
            oauth_mcp_connection.revoke_connection(
                db, account_id=account, user_id=test_user.id, client_id="desk"
            )
            assert _preview(client, **call)["outcome"] == "blocked"
        callers = connections.mode_change(db, server.id, test_user)["callers"]
        assert any(c["kind"] == "client" for c in callers) is usable


def test_impact_counts_and_team_limits(
    db_session: Session, test_user: models.User, server: models.MCPServer
) -> None:
    """A held write is reachable. Stored losses also count hidden callers."""
    db, account = db_session, test_user.account_id
    agent = _agent(db, account, test_user.id)
    writes = _set(db, account, test_user.id, "Writes", {(server.id, "refund")})
    tool_sets.bind_principal(db, account, "agents", agent.id, writes.id)
    team = crud_team.create(db, obj_in={"account_id": account, "name": "Review"})
    crud_team.add_member(db, team_id=team.id, user_id=test_user.id)
    connections.assign(
        db,
        server,
        agent_id=agent.id,
        key_id=None,
        mode="service",
        user_id=None,
        token=None,
    )
    row = connections.owned(db, server, {"agent_id": agent.id})
    assert row
    row.state = "connecting"
    CRUDBase(models.UpstreamMCPOAuthConnection).create(
        db,
        obj_in=dict(server_id=server.id, account_id=account, config_digest="fixture"),
    )
    for connection in (row.id, None):
        CRUDBase(models.UpstreamMCPOAuthTransaction).create(
            db,
            obj_in=dict(
                server_id=server.id,
                account_id=account,
                user_id=test_user.id,
                connection_id=connection,
                auth_generation=1,
                version=1,
                state_hash=uuid4().hex,
                browser_hash="fixture",
                issuer="https://example.com",
                redirect_uri="https://example.com/return",
                context_encrypted="unused",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            ),
        )
    for rule in ("require_approval", "deny", "read_only", "disabled"):
        limited = tool_sets.save(
            db,
            account,
            test_user.id,
            None,
            name=rule,
            slug=rule,
            description="",
            enabled=rule != "disabled",
            include_builtins=False,
            read_only=rule == "read_only",
            members={(server.id, None)},
            rules={(server.id, "refund"): rule}
            if rule in {"require_approval", "deny"}
            else {},
        )
        tool_sets.bind_principal(db, account, "teams", team.id, limited.id)
        impact = connections.mode_change(db, server.id, test_user)
        assert impact["grants"] == impact["assignments"] == impact["pending"] == 1
        affected = {r["principal_id"] for r in impact["callers"]}
        assert (agent.id in affected) == (rule == "require_approval")
        assert "unused" not in str(impact)


def test_flow_key_impact(
    db_session: Session, test_user: models.User, server: models.MCPServer
) -> None:
    """Only callable exposed names that also pass the key's set count."""
    db = db_session
    reads = _set(
        db, test_user.account_id, test_user.id, "Read", {(server.id, "lookup")}
    )
    for name, tools in (
        ("None", []),
        ("Outside", ["pay_refund"]),
        ("Inside", [{"tool_name": "pay_lookup"}]),
    ):
        _key(
            db,
            test_user,
            name,
            tool_set_id=reads.id,
            context_data={
                "flow_execution_id": str(uuid4()),
                "allowed_mcp_tools": tools,
            },
        )
    result = connections.mode_change(db, server.id, test_user)
    assert [r["name"] for r in result["callers"] if r["kind"] == "key"] == ["Inside"]
    lookup = crud_mcp_tool.get_by_server_and_name(
        db, server_id=server.id, name="lookup"
    )
    assert lookup
    lookup.shadowed = True
    db.flush()
    result = connections.mode_change(db, server.id, test_user)
    assert not any(c["kind"] == "key" for c in result["callers"])

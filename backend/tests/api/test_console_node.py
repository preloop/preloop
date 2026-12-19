"""Node details: evidence, neighbours and the full held request at its gate."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_navigation as nav_api
from preloop.models import models
from tests.api.test_console_map import (
    _naive,
    add,
    agent,
    connect,
    features,  # noqa: F401  (autouse fixture)
    rule,
    server,
)

NODE = "/api/v1/console/map/nodes"


def held(
    db: Session, user: models.User, ag: Any, gate: Any, **values: Any
) -> models.ApprovalRequest:
    """A pending call held at ``gate`` with complete arguments."""
    workflow = add(db, user, models.ApprovalWorkflow, name=uuid4().hex)
    fields: dict[str, Any] = {
        "tool_name": "stripe_create_refund",
        "tool_args": {"amount": 24000, "currency": "gbp", "customer": "cus_example"},
        "managed_agent_id": ag.id,
        "managed_agent_name": ag.display_name,
        "server_name": "Example payments",
        "requested_at": _naive(),
        "expires_at": _naive() + timedelta(minutes=10),
        "approval_token": uuid4().hex,
        "rule_context": {
            "rule_id": str(gate.id),
            "rule_name": "Refunds over 100 need a decision",
            "matched_conditions": "24000 exceeds 10000",
        },
        **values,
    }
    row: models.ApprovalRequest = add(
        db,
        user,
        models.ApprovalRequest,
        approval_workflow_id=workflow.id,
        execution_id=uuid4().hex,
        **fields,
    )
    return row


def test_gate_shows_all_four_facts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Requester, tool, complete permitted arguments and rule, in place."""
    srv = server(db_session, test_user)
    gate = rule(db_session, test_user, srv, "Refunds over 100")
    ag = agent(db_session, test_user, "Example agent")
    long_value = "x" * 4000
    request = held(
        db_session,
        test_user,
        ag,
        gate,
        tool_args={"amount": 24000, "note": long_value, "api_key": "sk-example"},
    )
    body = client.get(f"{NODE}/rule:{gate.id}").json()
    assert body["node"]["name"] == "Refunds over 100"
    assert body["node"]["state"] == "Held"
    (fact,) = body["held"]
    assert fact["asked_by"] == "Example agent"
    assert fact["tool"] == "stripe_create_refund"
    assert fact["arguments"]["note"] == long_value
    assert fact["arguments"]["api_key"] == "Hidden"
    assert fact["rule"] == "Refunds over 100 need a decision"
    assert fact["compared"] == "24000 exceeds 10000"
    assert fact["href"] == f"/console/approval/{request.id}"
    assert body["cases"][0]["href"] == fact["href"]
    assert f"server:{srv.id}" in {n["id"] for n in body["neighbours"]}


def test_neighbours_are_labelled_and_filterable(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Relationship, sign-in owner and evidence come with each neighbour."""
    own = server(db_session, test_user, mode="per_member")
    shared = server(db_session, test_user)
    ag = agent(db_session, test_user)
    connect(db_session, test_user, ag, own, test_user.id)
    connect(db_session, test_user, ag, shared, test_user.id)
    body = client.get(f"{NODE}/agent:{ag.id}").json()
    assert body["neighbour_count"] == 3
    words = {
        (r["target"], r["relationship"], r["sign_in"], r["evidence"])
        for r in body["relations"]
        if r["source"] == f"agent:{ag.id}"
    }
    assert (f"server:{own.id}", "Connects to", "own", "configured") in words
    assert (f"server:{shared.id}", "Connects to", "shared", "configured") in words
    people = client.get(
        f"{NODE}/agent:{ag.id}", params={"neighbour_kind": "person"}
    ).json()
    assert [n["kind"] for n in people["neighbours"]] == ["person"]
    assert people["neighbour_count"] == 1


def test_removed_node_and_revoked_access(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale selection answers 404 so the drawer can clear and restore."""
    ag = agent(db_session, test_user)
    assert client.get(f"{NODE}/agent:{ag.id}").status_code == 200
    monkeypatch.setattr(nav_api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(nav_api, "get_user_permissions", lambda *_: [])
    assert client.get(f"{NODE}/agent:{ag.id}").status_code == 404
    monkeypatch.undo()
    assert client.get(f"{NODE}/agent:{uuid4()}").status_code == 404
    assert client.get(f"{NODE}/nonsense").status_code == 404


def test_held_facts_need_approval_read(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rule reader without approvals sees the gate but not the arguments."""
    srv = server(db_session, test_user)
    gate = rule(db_session, test_user, srv)
    held(db_session, test_user, agent(db_session, test_user), gate)
    monkeypatch.setattr(nav_api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(nav_api, "get_user_permissions", lambda *_: ["view_policies"])
    body = client.get(f"{NODE}/rule:{gate.id}").json()
    assert body["node"]["state"] == "Held"
    assert body["held"] == [] and body["cases"] == []


def test_private_consent_absent_from_map(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A renamed owner consent cannot supply a gate state, link or argument."""
    from preloop.models import crud
    from tests.api.test_private_approval_reads import _consent
    from tests.endpoints.test_work_cases import _member

    owner = _member(db_session, test_user.account_id)
    ag = agent(db_session, test_user)
    gate = rule(db_session, test_user, server(db_session, test_user))
    private = _consent(db_session, owner, test_user)
    crud.crud_approval_request.update(
        db_session,
        db_obj=private,
        obj_in={
            "tool_name": "other_label",
            "managed_agent_id": ag.id,
            "rule_context": {"rule_id": str(gate.id)},
        },
    )
    for node in (f"agent:{ag.id}", f"rule:{gate.id}"):
        response = client.get(f"{NODE}/{node}")
        assert response.status_code == 200
        body = response.json()
        assert body["held"] == [] and body["cases"] == []
        assert body["node"]["state"] != "Held"
        assert not any(edge["evidence"] == "effective" for edge in body["relations"])

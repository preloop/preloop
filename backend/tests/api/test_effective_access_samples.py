"""Invitee previews, sign-in outcomes and the five example calls."""

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_mcp_server, crud_mcp_tool, tool_sets
from preloop.models.crud.access_samples import InventoryTool, RecentCall
from preloop.services.effective_access import choose_samples

from .test_effective_access import (
    ROOT,
    _agent,
    _counts,
    _preview,
    _refund_rule,
    _server,
)


@pytest.fixture
def admin_client(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """Give the test membership explicit account ownership."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return client


def _set(
    db: Session, account_id: UUID, user_id: UUID, name: str, members: set[Any]
) -> models.ToolSet:
    return tool_sets.save(
        db,
        account_id,
        user_id,
        None,
        name=name,
        slug=name.lower().replace(" ", "-"),
        description="",
        enabled=True,
        include_builtins=False,
        members=members,
    )


def _samples(client: TestClient, **body: Any) -> list[dict[str, Any]]:
    response = client.post(f"{ROOT}/samples", json=body)
    assert response.status_code == 200, response.text
    samples = response.json()["samples"]
    assert isinstance(samples, list)
    return samples


def _invitee(**planned: Any) -> dict[str, Any]:
    return {"subject": {"kind": "invitee", "id": "new"}, "invitee": planned}


# Four outcomes for an unsaved member -------------------------------------


def test_invitee_sees_all_four_outcomes_without_side_effects(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Allowed, held, refused and cannot-tell-yet for a person not yet joined."""
    shared = _server(db_session, test_user.account_id)
    _refund_rule(db_session, test_user.account_id, shared)
    personal = crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Tickets",
            "url": "https://example.com/tickets",
            "connection_mode": "per_member",
            "auth_type": "bearer",
        },
    )
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=personal.id,
        tools=[
            dict(
                name="reply",
                description="reply",
                input_schema={"type": "object", "properties": {}},
                annotations={},
                discovered_at="2026-12-10",
            )
        ],
    )
    support = _set(
        db_session,
        test_user.account_id,
        test_user.id,
        "Support tools",
        {(shared.id, "refund"), (personal.id, None)},
    )
    db_session.commit()
    planned = _invitee(tool_set_id=str(support.id))
    before = _counts(db_session)
    users_before = db_session.query(models.User).count()

    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream:
        small = _preview(
            admin_client,
            **planned,
            tool_id=f"{shared.id}/refund",
            arguments={"amount_minor": 500, "currency": "GBP"},
        )
        large = _preview(
            admin_client,
            **planned,
            tool_id=f"{shared.id}/refund",
            arguments={"amount_minor": 24000, "currency": "GBP"},
        )
        outside = _preview(
            admin_client, **planned, tool_id=f"{shared.id}/lookup", arguments={}
        )
        reply = _preview(
            admin_client, **planned, tool_id=f"{personal.id}/reply", arguments={}
        )
        upstream.assert_not_called()

    assert small["scope"] == "proposed"
    assert all(a["proposed"] for a in small["assignments"])
    assert small["outcome"] == "allowed"
    assert large["outcome"] == "approval_required"
    assert outside["outcome"] == "blocked"
    assert outside["controlling"]["detail"].endswith(
        "Outside selection (direct assignment)"
    )
    assert reply["outcome"] == "indeterminate"
    assert reply["controlling"]["key"] == "credential"
    assert reply["signin"] == [
        {"server_id": str(personal.id), "server_name": "Tickets", "pending": True}
    ]
    assert reply["if_signed_in"] == "allowed"
    # Nothing was written: no member, audit, approval, usage or connection.
    assert _counts(db_session) == before
    assert db_session.query(models.User).count() == users_before


def test_known_refusal_wins_over_pending_sign_in(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A tool outside the set stays Refused even while sign-in is unresolved."""
    server = _server(db_session, test_user.account_id, mode="per_member", auth="bearer")
    narrow = _set(
        db_session,
        test_user.account_id,
        test_user.id,
        "Lookups",
        {(server.id, "lookup")},
    )
    db_session.commit()

    result = _preview(
        admin_client,
        **_invitee(tool_set_id=str(narrow.id)),
        tool_id=f"{server.id}/refund",
        arguments={},
    )

    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "tool_set"
    # Signing in would not change a refusal.
    assert result["if_signed_in"] == "blocked"


def test_member_without_connection_stays_refused_with_conditional(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A saved route without a connection is a definite refusal, never relabelled."""
    server = _server(db_session, test_user.account_id, mode="per_member", auth="bearer")

    result = _preview(
        admin_client,
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id=f"{server.id}/lookup",
        arguments={},
    )

    assert result["outcome"] == "blocked"
    assert result["signin"][0]["pending"] is False
    assert result["if_signed_in"] == "allowed"


def test_no_tools_refuses_everything(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    server = _server(db_session, test_user.account_id)

    result = _preview(
        admin_client,
        **_invitee(no_tools=True),
        tool_id=f"{server.id}/lookup",
        arguments={},
    )

    assert result["outcome"] == "blocked"
    assert "No tools" in result["controlling"]["detail"]


def test_team_ceiling_intersects_with_planned_set(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    server = _server(db_session, test_user.account_id)
    wide = _set(
        db_session, test_user.account_id, test_user.id, "Wide", {(server.id, None)}
    )
    narrow = _set(
        db_session,
        test_user.account_id,
        test_user.id,
        "Narrow",
        {(server.id, "lookup")},
    )
    team = models.Team(
        account_id=test_user.account_id, name="Support", tool_set_id=narrow.id
    )
    db_session.add(team)
    db_session.commit()

    alone = _preview(
        admin_client,
        **_invitee(tool_set_id=str(wide.id)),
        tool_id=f"{server.id}/refund",
        arguments={},
    )
    with_team = _preview(
        admin_client,
        **_invitee(tool_set_id=str(wide.id), team_ids=[str(team.id)]),
        tool_id=f"{server.id}/refund",
        arguments={},
    )

    assert alone["outcome"] == "allowed"
    assert with_team["outcome"] == "blocked"
    assert {a["source"] for a in with_team["assignments"]} == {"member", "team"}


def test_cross_account_invitee_references_are_404(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    server = _server(db_session, test_user.account_id)
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    db_session.flush()
    foreign_team = models.Team(account_id=other.id, name="Elsewhere")
    db_session.add(foreign_team)
    db_session.commit()

    for planned in (
        _invitee(tool_set_id=str(uuid4())),
        _invitee(team_ids=[str(foreign_team.id)]),
    ):
        response = admin_client.post(
            f"{ROOT}/preview",
            json={**planned, "tool_id": f"{server.id}/lookup", "arguments": {}},
        )
        assert response.status_code == 404, response.text


def test_invitee_subject_requires_planned_access(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    server = _server(db_session, test_user.account_id)
    response = admin_client.post(
        f"{ROOT}/preview",
        json={
            "subject": {"kind": "invitee", "id": "new"},
            "tool_id": f"{server.id}/lookup",
        },
    )
    assert response.status_code == 422


# Sample choice -----------------------------------------------------------


def _tool(server: UUID, name: str, read: bool, server_name: str = "S") -> Any:
    return InventoryTool(server, server_name, None, name, read)


def test_choose_samples_order_dedup_and_five_slots() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    inventory = [
        _tool(a, "list", True, "A"),
        _tool(a, "refund", False, "A"),
        _tool(b, "read", True, "B"),
        _tool(b, "write", False, "B"),
        _tool(c, "exec", False, "C"),
    ]
    now = datetime.now(timezone.utc)
    recent = [RecentCall("A", "refund", now), RecentCall("B", "write", now)]
    rules = [(a, "refund"), (b, "read")]

    picks = choose_samples(
        recent, rules, inventory, lambda t: t.server_id != c, limit=5
    )

    assert [(t.tool_name, why) for t, why in picks] == [
        ("refund", "recent"),
        ("write", "recent"),
        ("read", "rule"),
        ("list", "read"),
        ("exec", "outside"),
    ]


def test_choose_samples_keeps_room_for_rule_examples() -> None:
    """Recent allowed calls cannot crowd out a tool a rule holds or refuses."""
    a = uuid4()
    inventory = [_tool(a, f"t{i}", True, "A") for i in range(7)]
    now = datetime.now(timezone.utc)
    recent = [RecentCall("A", f"t{i}", now) for i in range(5)]
    rules = [(a, "t5"), (a, "t6")]

    picks = choose_samples(recent, rules, inventory, lambda t: True, limit=5)

    assert [(t.tool_name, why) for t, why in picks] == [
        ("t0", "recent"),
        ("t1", "recent"),
        ("t2", "recent"),
        ("t5", "rule"),
        ("t6", "rule"),
    ]


def test_choose_samples_fills_repeated_rule_slots_from_recent_calls() -> None:
    """Overlapping rules leave room for recent calls after distinct rule tools."""
    server = uuid4()
    inventory = [_tool(server, f"t{i}", True, "A") for i in range(6)]
    now = datetime.now(timezone.utc)
    recent = [RecentCall("A", f"t{i}", now) for i in range(5)]
    repeated = [(server, "t0"), (server, "t1")]

    picks = choose_samples(recent, repeated, inventory, lambda _: True, limit=5)
    assert [(t.tool_name, reason) for t, reason in picks] == [
        (f"t{i}", "recent") for i in range(5)
    ]

    rules = [*repeated, (server, "t5")]
    picks = choose_samples(recent, rules, inventory, lambda _: True, limit=5)
    assert [(t.tool_name, reason) for t, reason in picks] == [
        ("t0", "recent"),
        ("t1", "recent"),
        ("t2", "recent"),
        ("t5", "rule"),
        ("t3", "recent"),
    ]


def test_choose_samples_matches_rules_named_by_exposed_tool() -> None:
    """A rule saved without a server id still finds its tool by name."""
    a = uuid4()
    inventory = [_tool(a, "get", True, "A"), _tool(a, "delete", False, "A")]

    picks = choose_samples([], [(None, "delete")], inventory, lambda t: True)

    assert picks[0][0].tool_name == "delete"
    assert picks[0][1] == "rule"


def test_choose_samples_fills_reads_and_writes_without_history() -> None:
    a = uuid4()
    inventory = [_tool(a, "get", True), _tool(a, "put", False)]

    picks = choose_samples([], [], inventory, lambda t: True)

    assert [(t.tool_name, why) for t, why in picks] == [
        ("get", "read"),
        ("put", "write"),
    ]


def test_choose_samples_ignores_history_outside_inventory() -> None:
    a = uuid4()
    now = datetime.now(timezone.utc)
    picks = choose_samples(
        [RecentCall("Gone", "x", now)],
        [(None, "builtin")],
        [_tool(a, "get", True)],
        lambda t: True,
    )
    assert [t.tool_name for t, _ in picks] == ["get"]


def test_samples_use_recent_calls_without_their_arguments(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """History picks the tool; argument values never leave the service."""
    server = _server(db_session, test_user.account_id)
    _refund_rule(db_session, test_user.account_id, server)
    now = datetime.now(timezone.utc)
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="custom",
        session_source_id="sample-source",
        runtime_principal_type="user",
        runtime_principal_id=str(test_user.id),
        started_at=now,
    )
    db_session.add(session)
    db_session.flush()
    for when, tool in ((now - timedelta(days=40), "pay_lookup"), (now, "pay_refund")):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=test_user.account_id,
                runtime_session_id=session.id,
                activity_type="tool_call",
                server_name="Payments",
                tool_name=tool,
                summary="refund 24000 GBP to card 4242",
                metadata_={"arguments": {"amount_minor": 24000}},
                timestamp=when,
            )
        )
    db_session.commit()
    before = _counts(db_session)

    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream:
        response = admin_client.post(
            f"{ROOT}/samples",
            json={"subject": {"kind": "member", "id": str(test_user.id)}},
        )
        upstream.assert_not_called()

    assert response.status_code == 200
    body = response.text
    samples = response.json()["samples"]
    assert [(s["tool_name"], s["reason"]) for s in samples] == [
        ("refund", "recent"),
        ("lookup", "read"),
    ]
    assert len(samples) <= 5
    # Random identifiers and clock readings may hold any digits.
    shown = re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", body)
    shown = re.sub(r"\d{4}-\d{2}-\d{2}T[0-9:.]+", "", shown)
    assert "24000" not in shown and "4242" not in shown
    # Blank arguments cannot satisfy the refund rule, so it is not green.
    assert samples[0]["preview"]["outcome"] != "allowed"
    assert _counts(db_session) == before


def test_samples_for_invitee_include_one_outside_the_set(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    server = _server(db_session, test_user.account_id)
    reads = _set(
        db_session,
        test_user.account_id,
        test_user.id,
        "Reads",
        {(server.id, "lookup")},
    )
    db_session.commit()

    samples = _samples(admin_client, **_invitee(tool_set_id=str(reads.id)))

    assert [
        (s["tool_name"], s["reason"], s["preview"]["outcome"]) for s in samples
    ] == [
        ("lookup", "read", "allowed"),
        ("refund", "outside", "blocked"),
    ]


@pytest.mark.parametrize(
    "subject",
    [
        {"kind": "member", "id": str(UUID(int=7))},
        {"kind": "agent", "id": str(UUID(int=7))},
    ],
)
def test_samples_reject_unknown_subjects(
    admin_client: TestClient, subject: dict[str, str]
) -> None:
    response = admin_client.post(f"{ROOT}/samples", json={"subject": subject})
    assert response.status_code == 404


def test_personal_signin_comparison_keeps_the_decision_and_visible_rule(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Future and missing personal connections use the same policy and route."""
    server = _server(db_session, test_user.account_id, mode="per_member", auth="bearer")
    _refund_rule(db_session, test_user.account_id, server)
    call = {
        "tool_id": f"{server.id}/refund",
        "arguments": {"amount_minor": 24000, "currency": "GBP"},
    }
    member = {"subject": {"kind": "member", "id": str(test_user.id)}}
    saved = _preview(admin_client, **member, **call)
    future = _preview(admin_client, **_invitee(), **call)
    assert saved["outcome"] == "blocked"
    assert future["outcome"] == "indeterminate"
    assert saved["if_signed_in"] == future["if_signed_in"] == "approval_required"
    assert saved["approval_route"] == future["approval_route"]
    assert saved["approval_route"] is not None
    assert saved["rule"]["description"] == "Large GBP refunds need approval"
    assert "condition_expression" not in saved["rule"]
    with patch(
        "preloop.api.endpoints.effective_access.has_permission", return_value=False
    ):
        hidden = _preview(admin_client, **member, **call)
    assert hidden["rule"] is None
    assert "matched_rule_id" not in hidden
    assert "Large GBP refunds" not in str(hidden)


def test_confirmed_and_unassigned_connections_have_no_hypothetical(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An existing personal connection is distinct from an unassigned agent."""
    from preloop.models.crud import upstream_connections

    server = _server(db_session, test_user.account_id, mode="per_member", auth="bearer")
    agent = _agent(db_session, test_user.account_id, test_user.id)
    row = upstream_connections.owned(
        db_session, server, {"user_id": test_user.id}, create=True
    )
    assert row is not None
    row.state = "connected"
    db_session.commit()
    with patch.object(upstream_connections, "credentials") as read_secret:
        for kind, subject_id, expected in (
            ("member", test_user.id, "allowed"),
            ("agent", agent.id, "blocked"),
        ):
            result = _preview(
                admin_client,
                subject={"kind": kind, "id": str(subject_id)},
                tool_id=f"{server.id}/lookup",
                arguments={},
            )
            assert result["outcome"] == expected
            assert not result["signin"]
            assert result["if_signed_in"] is None
        row.state = "connecting"
        db_session.commit()
        incomplete = _preview(
            admin_client,
            subject={"kind": "member", "id": str(test_user.id)},
            tool_id=f"{server.id}/lookup",
            arguments={},
        )
        assert incomplete["outcome"] == "blocked"
        assert incomplete["if_signed_in"] == "allowed"
        read_secret.assert_not_called()


def test_key_ceiling_preserves_member_read_only_limit(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A wider key cannot replace the member's direct read-only assignment."""
    account = test_user.account_id
    server = _server(db_session, account)
    limited = tool_sets.save(
        db_session,
        account,
        test_user.id,
        None,
        name="Read",
        slug="read",
        description="",
        enabled=True,
        include_builtins=False,
        read_only=True,
        members={(server.id, None)},
    )
    tool_sets.bind_principal(db_session, account, "users", test_user.id, limited.id)
    wider = _set(db_session, account, test_user.id, "Full", {(server.id, None)})
    body: dict[str, Any] = {
        "subject": {"kind": "member", "id": str(test_user.id)},
        "tool_set_id": str(wider.id),
        "assign": True,
        "key_binding": True,
    }
    before = _counts(db_session)
    result = _preview(admin_client, tool_id=f"{server.id}/refund", **body)
    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "tool_set"
    assert "key and caller limits" in result["controlling"]["detail"]
    assert {row["source"] for row in result["assignments"]} == {"member", "client"}
    samples = {s["tool_name"]: s["preview"] for s in _samples(admin_client, **body)}
    assert samples["lookup"]["outcome"] == "allowed"
    assert samples["refund"]["outcome"] == "blocked"
    assert _counts(db_session) == before
    tool_sets.bind_principal(db_session, account, "users", test_user.id, wider.id)
    restricted = body | {"tool_set_id": str(limited.id)}
    assert (
        _preview(admin_client, tool_id=f"{server.id}/refund", **restricted)["outcome"]
        == "blocked"
    )
    assert (
        _preview(admin_client, tool_id=f"{server.id}/lookup", **restricted)["outcome"]
        == "allowed"
    )
    for extra in (
        {"assign": False},
        {"subject": {"kind": "member", "id": str(uuid4())}},
    ):
        response = admin_client.post(f"{ROOT}/samples", json=body | extra)
        assert response.status_code in {403, 422}


def test_key_ceiling_rechecks_agent_permission(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A stale permission cannot preview a new credential for an agent."""
    account = test_user.account_id
    agent = _agent(db_session, account, test_user.id)
    server = _server(db_session, account)
    selected = _set(db_session, account, test_user.id, "Full", {(server.id, None)})
    body = {
        "subject": {"kind": "agent", "id": str(agent.id)},
        "tool_set_id": str(selected.id),
        "assign": True,
        "key_binding": True,
    }
    with patch("preloop.api.auth.router._resolve_user_permissions", return_value=[]):
        response = admin_client.post(f"{ROOT}/samples", json=body)
        assert response.status_code == 403
        response = admin_client.post(
            f"{ROOT}/preview", json=body | {"tool_id": f"{server.id}/lookup"}
        )
        assert response.status_code == 403


def test_a_private_agent_selection_is_marked_and_refused_for_a_person(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The list marks an agent's own set, and the review names that refusal."""
    server = _server(db_session, test_user.account_id)
    members = {(server.id, None)}
    own = _set(db_session, test_user.account_id, test_user.id, "Agent own", members)
    named = _set(db_session, test_user.account_id, test_user.id, "Support", members)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    db_session.add(
        models.AgentAccess(
            account_id=test_user.account_id,
            user_id=test_user.id,
            operation_id=uuid4(),
            agent_id=agent.id,
            tool_set_id=own.id,
        )
    )
    db_session.commit()

    rows = {row["id"]: row for row in admin_client.get("/api/v1/tool-sets").json()}
    assert rows[str(own.id)]["private"] is True
    assert rows[str(named.id)]["private"] is False

    def refusals(set_id: UUID) -> list[str]:
        return [
            sample["preview"]["controlling"]["key"]
            for sample in _samples(admin_client, **_invitee(tool_set_id=str(set_id)))
            if sample["preview"]["controlling"]
            and sample["preview"]["outcome"] == "blocked"
        ]

    assert set(refusals(own.id)) == {"private_selection"}
    assert "private_selection" not in refusals(named.id)

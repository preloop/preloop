"""Outcomes per tool match the live evaluator, and change only when reviewed."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_approval_workflow,
    crud_mcp_server,
    crud_mcp_tool,
    crud_permission,
    crud_role,
    crud_tool_access_rule,
    crud_user,
    crud_user_role,
    tool_inventory,
    tool_sets,
)
from preloop.plugins import account_hooks
from preloop.route_fields import ROUTE_FIELDS
from preloop.services import tool_outcomes
from preloop.services.effective_access import preview_access
from preloop.services.policy_evaluator import evaluate_policy
from preloop.services.policy_reads import PolicyReads
from preloop.services.subject_governance import set_subject_governance

ROOT = "/api/v1/mcp-servers"
INVENTORY = ROOT + "/inventory"
MINE = "/api/v1/auth/users/me/servers"

ROUTE_NAMES = {"approval_route_id", "approval_workflow_id"}

#: Tool, server hint, saved rules as (action, condition, extra fields).
TOOLS: list[tuple[str, dict[str, bool] | None, list[tuple[str, str | None, dict]]]] = [
    ("get_order", {"readOnlyHint": True}, []),
    ("list_orders", {"readOnlyHint": True}, [("allow", None, {})]),
    ("get_secret", {"readOnlyHint": True}, [("deny", "true", {})]),
    (
        "refund",
        {"readOnlyHint": False},
        [("require_approval", "args.amount > 100", {})],
    ),
    ("cancel", {"destructiveHint": True}, [("require_approval", None, {})]),
    (
        "send_mail",
        {"readOnlyHint": False},
        [("require_approval", None, {"approval_behavior": "attended_only"})],
    ),
    ("export", None, [("deny", None, {"is_enabled": False})]),
    (
        "ship",
        None,
        [("deny", 'args.country == "XX"', {}), ("allow", None, {"priority": 1})],
    ),
    ("archive", None, []),
    ("legacy", None, []),
    ("off", None, []),
]


@pytest.fixture
def shop(
    client: TestClient, db_session: Session, test_user: models.User
) -> models.MCPServer:
    """Seed one server whose tools cover every kind of rule."""
    db, account_id = db_session, test_user.account_id
    route = crud_approval_workflow.create(
        db,
        obj_in={
            "name": "Shop leads",
            "approval_type": "standard",
            "approval_mode": "standard",
            "is_default": True,
            "approvals_required": 1,
            "approver_user_ids": [str(test_user.id)],
        },
        account_id=str(account_id),
    )
    return add_server(db, account_id, "Shop", "shop", route.id)


def add_server(
    db: Session,
    account_id: UUID,
    name: str,
    prefix: str,
    route: UUID | None,
    *,
    copies: int = 1,
    mode: str = "shared",
) -> models.MCPServer:
    """Create a server with ``copies`` of every example tool."""
    server = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": account_id,
            "name": name,
            "tool_prefix": prefix,
            "url": "https://example.com/mcp",
            "status": "active",
            "last_scan_at": "2026-01-01T00:00:00Z",
            "connection_mode": mode,
            "auth_type": "bearer" if mode == "per_member" else "none",
        },
    )
    tools = [
        (f"{tool}_{copy}" if copies > 1 else tool, hints, rules, tool)
        for copy in range(copies)
        for tool, hints, rules in TOOLS
    ]
    crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            dict(
                name=tool,
                description=f"What {tool} does.\nMore text.",
                input_schema={"type": "object", "properties": {}},
                annotations=hints,
                discovered_at="2026-01-01",
            )
            for tool, hints, _, _ in tools
        ],
    )
    for tool, _, rules, kind in tools:
        if not rules and kind not in {"legacy", "off"}:
            continue
        config = models.ToolConfiguration(
            account_id=account_id,
            tool_name=f"{prefix}_{tool}",
            tool_source="mcp",
            mcp_server_id=server.id,
            upstream_name=tool,
            is_enabled=kind != "off",
            approval_workflow_id=route if kind == "legacy" else None,
        )
        db.add(config)
        db.flush()
        for action, condition, extra in rules:
            db.add(
                models.ToolAccessRule(
                    tool_configuration_id=config.id,
                    account_id=account_id,
                    action=action,
                    condition_expression=condition,
                    condition_type="cel",
                    **{"priority": 0, "is_enabled": True, **extra},
                )
            )
    db.commit()
    return server


def rows_of(client: TestClient, server: models.MCPServer, **params: Any) -> dict:
    """Read a server's tools by their name on the server."""
    response = client.get(
        INVENTORY,
        params={
            "tools": True,
            "outcomes": True,
            "server_id": str(server.id),
            **params,
        },
    )
    assert response.status_code == 200, response.text
    return {row["upstream_name"]: row for row in response.json()["items"]}


def rule_count(db: Session) -> int:
    """Count every saved rule."""
    return db.scalar(select(func.count()).select_from(models.ToolAccessRule)) or 0


@contextmanager
def queries(db: Session) -> Generator[list[str], None, None]:
    """Collect the statements sent while the block runs."""
    seen: list[str] = []

    def note(_c: Any, _u: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


def reader(
    app: FastAPI,
    db: Session,
    account_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    *permissions: str,
) -> models.User:
    """Sign in a member who holds only these permissions."""
    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    user = crud_user.create(
        db,
        obj_in=dict(
            username=f"member-{uuid4().hex[:6]}",
            email=f"{uuid4().hex[:6]}@example.com",
            account_id=account_id,
            is_active=True,
        ),
    )
    role = crud_role.create(
        db, obj_in=dict(account_id=account_id, name=f"Role {uuid4().hex[:6]}")
    )
    for name in permissions:
        permission = crud_permission.get_by_name(db, name=name)
        assert permission, name
        crud_role.assign_permission(db, role_id=role.id, permission_id=permission.id)
    crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)
    app.dependency_overrides[get_current_active_user] = lambda: user
    return user


def test_every_tool_says_what_happens(
    client: TestClient, shop: models.MCPServer
) -> None:
    """Four outcomes, a sentence for each, and the server's own grouping."""
    rows = rows_of(client, shop)
    assert {name: row["outcome"] for name, row in rows.items()} == {
        "get_order": "allowed",
        "list_orders": "allowed",
        "get_secret": "blocked",
        "refund": "depends",
        "cancel": "approval",
        "send_mail": "depends",
        "export": "allowed",
        "ship": "depends",
        "archive": "allowed",
        "legacy": "approval",
        "off": "blocked",
    }
    assert rows["refund"]["outcome_reason"] == (
        "Needs approval when amount > 100. Otherwise allowed."
    )
    assert rows["cancel"]["outcome_reason"] == (
        "A rule asks for approval. Goes to Shop leads."
    )
    assert rows["ship"]["outcome_reason"] == (
        'Blocked when country is "XX". Otherwise allowed.'
    )
    assert "Unattended runs are blocked" in rows["send_mail"]["outcome_reason"]
    assert rows["off"]["outcome_reason"] == "The tool is turned off."
    assert rows["get_order"]["description"] == "What get_order does. More text."
    assert {name: row["control"] for name, row in rows.items()} == {
        "get_order": "choose",
        "list_orders": "choose",
        "get_secret": "choose",
        "refund": "rule",
        "cancel": "choose",
        "send_mail": "rule",
        "export": "rule",
        "ship": "rule",
        "archive": "choose",
        "legacy": "choose",
        "off": "none",
    }
    assert rows["refund"]["rule_id"] and rows["get_order"]["rule_id"] is None
    kinds = {name: row["kind"] for name, row in rows.items()}
    assert kinds["get_order"] == "read"
    assert kinds["refund"] == kinds["cancel"] == "change"
    assert kinds["archive"] == "unmarked"


def test_counts_and_filters(client: TestClient, shop: models.MCPServer) -> None:
    """Counts per group ignore the outcome filter; the filter pages exactly."""
    params = {"tools": True, "outcomes": True, "server_id": str(shop.id)}
    counts = client.get(INVENTORY, params={**params, "count": True}).json()
    assert counts["groups"] == {
        "read": {"allowed": 2, "blocked": 1},
        "change": {"depends": 2, "approval": 1},
        "unmarked": {"allowed": 2, "depends": 1, "approval": 1, "blocked": 1},
    }
    assert counts["rule_access"] == "write"
    held = client.get(
        INVENTORY, params={**params, "count": True, "outcome": "approval"}
    ).json()
    assert held["matched"] == 2 and held["groups"] == counts["groups"]
    assert set(rows_of(client, shop, outcome="approval,depends")) == {
        "cancel",
        "legacy",
        "refund",
        "send_mail",
        "ship",
    }
    assert set(rows_of(client, shop, outcome="blocked", kind="read")) == {"get_secret"}
    assert rows_of(client, shop, outcome="blocked", query="zzz") == {}
    ordered = [row["kind"] for row in rows_of(client, shop, sort="kind").values()]
    assert ordered == ["read"] * 3 + ["change"] * 3 + ["unmarked"] * 5
    bad = client.get(INVENTORY, params={**params, "outcome": "maybe"})
    assert bad.status_code == 422
    plain = client.get(INVENTORY, params={"tools": True}).json()
    assert "outcome" not in plain["items"][0]


def test_bulk_equals_the_evaluator(
    db_session: Session, test_user: models.User, shop: models.MCPServer
) -> None:
    """Shared reads never change a decision, for the account or for a member."""
    for unknown in ("allow", "require_approval", "deny"):
        account = crud_account.get(db_session, id=test_user.account_id)
        meta = dict(account.meta_data or {})
        meta["subject_governance"] = {"account_defaults": {"unknown_tools": unknown}}
        crud_account.update(db_session, db_obj=account, obj_in={"meta_data": meta})
        rows = tool_inventory.inventory(
            db_session, test_user, tools=True, server_id=shop.id, everything=True
        )["items"]
        reads = PolicyReads.for_tools(
            db_session,
            test_user.account_id,
            [(r["source_id"], r["upstream_name"], r["name"]) for r in rows],
        )
        for row in rows:
            call = dict(
                tool_name=row["name"],
                tool_args={},
                account_id=test_user.account_id,
                server_name=shop.name,
                tool_source="mcp",
                mcp_server_id=shop.id,
                upstream_name=row["upstream_name"],
                record=False,
            )
            single = evaluate_policy(db_session, **call)
            shared = evaluate_policy(db_session, **call, reads=reads)
            assert tuple(shared) == tuple(single), row["name"]
            assert shared.source == single.source
        found = tool_outcomes.member_outcomes(
            db_session, test_user, rows, show_conditions=True, show_routes=True
        )
        for row in rows:
            alone = preview_access(
                db_session,
                account_id=test_user.account_id,
                subject_kind="member",
                subject_id=str(test_user.id),
                tool_id=f"{shop.id}/{row['upstream_name']}",
                arguments={},
                arguments_known=False,
                show_conditions=True,
                condition_words=tool_outcomes._CONDITION_WORDS,
            )
            assert found[row["id"]] == tool_outcomes.member_outcome(
                alone, show_rules=True, show_routes=True
            )


def test_queries_do_not_grow_with_tools(
    db_session: Session, test_user: models.User
) -> None:
    """Thousands of tools cost the same number of reads as a few."""
    totals = []
    for copies in (1, 12):
        server = add_server(
            db_session,
            test_user.account_id,
            f"Size {copies}",
            f"s{copies}",
            None,
            copies=copies,
        )
        rows = tool_inventory.inventory(
            db_session, test_user, tools=True, server_id=server.id, everything=True
        )["items"]
        assert len(rows) == copies * len(TOOLS)
        with queries(db_session) as seen:
            tool_outcomes.account_outcomes(db_session, test_user.account_id, rows)
            tool_outcomes.member_outcomes(db_session, test_user, rows)
        totals.append(len(seen))
    assert totals[1] <= totals[0], totals


def test_single_callers_make_it_depend(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
) -> None:
    """A rule for one member is named, and never replaced by the control."""
    account = crud_account.get(db_session, id=test_user.account_id)
    meta = set_subject_governance(
        dict(account.meta_data or {}),
        subject_type="members",
        subject_id=str(test_user.id),
        config={
            "tool_rules": {
                "shop_archive": [
                    {
                        "id": str(uuid4()),
                        "action": "deny",
                        "source": "mcp",
                        "priority": 0,
                        "is_enabled": True,
                        "condition_expression": None,
                    }
                ],
                "shop_get_secret": [
                    {
                        "id": str(uuid4()),
                        "action": "allow",
                        "source": "mcp",
                        "priority": 0,
                        "is_enabled": True,
                        "condition_expression": None,
                    }
                ],
            }
        },
    )
    crud_account.update(db_session, db_obj=account, obj_in={"meta_data": meta})
    rows = rows_of(client, shop)
    assert rows["archive"]["outcome"] == "depends"
    assert rows["archive"]["control"] == "rule"
    assert rows["archive"]["outcome_reason"] == "Me: blocked. Everyone else: allowed."
    assert rows["get_secret"]["outcome"] == "blocked", "an account block wins"
    review = client.post(
        f"{ROOT}/{shop.id}/tool-outcomes/review",
        json={"outcome": "blocked", "tools": [rows["archive"]["id"]]},
    ).json()
    assert review["changes"] == [] and review["kept"][0]["name"] == "shop_archive"


def test_change_one_tool_and_undo(
    client: TestClient, db_session: Session, shop: models.MCPServer
) -> None:
    """The saved outcome is read back, and Undo restores the former rule."""
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    for name, wish, former in (
        ("archive", "approval", "allowed"),
        ("cancel", "allowed", "approval"),
        ("legacy", "blocked", "approval"),
    ):
        before = rows_of(client, shop)[name]
        body = {"outcome": wish, "tools": [before["id"]]}
        review = client.post(base + "/review", json=body).json()
        assert [row["from"] for row in review["changes"]] == [former]
        assert review["route"] == ("Shop leads" if wish == "approval" else None)
        saved = client.post(
            base + "/apply", json={**body, "revision": review["revision"]}
        ).json()
        assert saved["items"][0]["outcome"] == wish
        assert rows_of(client, shop)[name]["outcome"] == wish
        # A second click on the same review finds other rules.
        again = client.post(
            base + "/apply", json={**body, "revision": review["revision"]}
        )
        assert again.status_code == 409
        undone = client.post(base + "/undo", json=saved["undo"])
        assert undone.status_code == 200, undone.text
        after = rows_of(client, shop)[name]
        assert (after["outcome"], after["outcome_reason"]) == (
            before["outcome"],
            before["outcome_reason"],
        )
        assert client.post(base + "/undo", json=saved["undo"]).status_code == 409


def assert_both_route_names(value: Any) -> int:
    """Every old route field in a response has its new name beside it."""
    if isinstance(value, list):
        return sum(assert_both_route_names(item) for item in value)
    if not isinstance(value, dict):
        return 0
    found = 0
    for old in value.keys() & ROUTE_FIELDS.keys():
        assert value.get(ROUTE_FIELDS[old], "missing") == value[old], old
        found += 1
    return found + sum(assert_both_route_names(item) for item in value.values())


@pytest.mark.parametrize(
    "names",
    [
        ("approval_route_id",),
        ("approval_workflow_id",),
        ("approval_route_id", "approval_workflow_id"),
    ],
)
def test_either_route_name_changes_undoes_and_proposes(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, ...],
) -> None:
    """The chosen route is used, not the default, whichever name carries it."""
    chosen = crud_approval_workflow.create(
        db_session,
        obj_in={
            "name": "Night shift",
            "approval_type": "standard",
            "approver_user_ids": [str(test_user.id)],
        },
        account_id=str(test_user.account_id),
    )
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    rows = rows_of(client, shop)
    route = dict.fromkeys(names, str(chosen.id))
    body = {"outcome": "approval", "tools": [rows["archive"]["id"]], **route}
    review = client.post(base + "/review", json=body)
    assert review.status_code == 200, review.text
    assert review.json()["route"] == "Night shift"
    confirmed = {**body, "revision": review.json()["revision"]}

    test_user._auth_session_digest = "synthetic"
    monkeypatch.setattr(
        "preloop.services.policy_proposal_delivery.notify", lambda *_: None
    )
    sent = client.post(base + "/propose", json=confirmed)
    assert sent.status_code == 201, sent.text

    saved = client.post(base + "/apply", json=confirmed)
    assert saved.status_code == 200, saved.text
    rule = crud_tool_access_rule.get(db_session, id=saved.json()["undo"]["rule_id"])
    assert rule.approval_workflow_id == chosen.id

    # Undo a later change with a receipt in the same spelling.
    blocked = {"outcome": "blocked", "tools": body["tools"]}
    revision = client.post(base + "/review", json=blocked).json()["revision"]
    undo = client.post(base + "/apply", json={**blocked, "revision": revision}).json()[
        "undo"
    ]
    assert undo["previous"]["approval_route_id"] == str(chosen.id)
    assert undo["previous"]["approval_workflow_id"] == str(chosen.id)
    previous = {k: v for k, v in undo["previous"].items() if k not in ROUTE_NAMES}
    receipt = {**undo, "previous": {**previous, **route}}
    undone = client.post(base + "/undo", json=receipt)
    assert undone.status_code == 200, undone.text
    db_session.expire_all()
    rule = crud_tool_access_rule.get(db_session, id=undo["rule_id"])
    assert (rule.action, rule.approval_workflow_id) == ("require_approval", chosen.id)


def test_two_different_routes_are_refused(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
) -> None:
    """Conflicting names never pick one, and nothing is saved."""
    test_user._auth_session_digest = "synthetic"
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    rows = rows_of(client, shop)
    before = rule_count(db_session)
    for other in (str(uuid4()), None):
        routes = {"approval_route_id": str(uuid4()), "approval_workflow_id": other}
        body = {"outcome": "approval", "tools": [rows["archive"]["id"]], **routes}
        receipt = {
            "tool_id": rows["archive"]["id"],
            "rule_id": str(uuid4()),
            "outcome": "blocked",
            "previous": {"action": "require_approval", **routes},
        }
        for step, data in (
            ("review", body),
            ("apply", {**body, "revision": "x"}),
            ("propose", {**body, "revision": "x"}),
            ("undo", receipt),
        ):
            refused = client.post(f"{base}/{step}", json=data)
            assert refused.status_code == 422, step
            assert refused.json()["error_code"] == "approval_route_conflict", step
    assert rule_count(db_session) == before


def test_responses_carry_both_route_names(
    client: TestClient, shop: models.MCPServer
) -> None:
    """Tool lists, one tool with its rules, reviews, saves and My access."""
    rows = rows_of(client, shop)
    assert_both_route_names(list(rows.values()))
    detail = client.get(f"{INVENTORY}/{rows['cancel']['id']}").json()
    assert detail["access_rules"]
    assert assert_both_route_names(detail) >= 2, "the tool and its rule"
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    body = {"outcome": "allowed", "tools": [rows["cancel"]["id"]]}
    review = client.post(base + "/review", json=body).json()
    assert_both_route_names(review)
    saved = client.post(
        base + "/apply", json={**body, "revision": review["revision"]}
    ).json()
    assert assert_both_route_names(saved) == 1
    assert_both_route_names(client.post(base + "/undo", json=saved["undo"]).json())
    assert_both_route_names(client.get(MINE).json())
    assert_both_route_names(client.get(f"{MINE}/{shop.id}/tools").json())


def test_undo_never_overwrites_a_later_edit(
    client: TestClient, db_session: Session, shop: models.MCPServer
) -> None:
    """Somebody else's newer rule stays."""
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    row = rows_of(client, shop)["list_orders"]
    body = {"outcome": "blocked", "tools": [row["id"]]}
    review = client.post(base + "/review", json=body).json()
    saved = client.post(
        base + "/apply", json={**body, "revision": review["revision"]}
    ).json()
    rule = crud_tool_access_rule.get(db_session, id=saved["undo"]["rule_id"])
    crud_tool_access_rule.update(
        db_session, db_obj=rule, obj_in={"condition_expression": "args.id == 1"}
    )
    assert client.post(base + "/undo", json=saved["undo"]).status_code == 409
    assert rows_of(client, shop)["list_orders"]["outcome"] == "depends"


def test_a_group_keeps_conditional_rules(
    client: TestClient, db_session: Session, shop: models.MCPServer
) -> None:
    """Every tool of the group is listed as changed, unchanged or kept."""
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    body = {"outcome": "approval", "kind": "unmarked"}
    review = client.post(base + "/review", json=body).json()
    assert [row["name"] for row in review["changes"]] == ["shop_archive"]
    assert [row["name"] for row in review["unchanged"]] == ["shop_legacy"]
    assert {row["name"]: row["reason"] for row in review["kept"]} == {
        "shop_export": "Has its own rules",
        "shop_off": "The tool is turned off",
        "shop_ship": "Has its own rules",
    }
    before = rule_count(db_session)
    saved = client.post(base + "/apply", json={**body, "revision": review["revision"]})
    assert saved.status_code == 200, saved.text
    assert rule_count(db_session) == before + 1
    rows = rows_of(client, shop)
    assert rows["ship"]["outcome"] == "depends"
    assert rows["archive"]["outcome"] == "approval"


@pytest.mark.parametrize(
    "selection",
    [
        {},
        {"tools": []},
        {"tools": None, "kind": None},
        {"kind": ""},
        {"kind": "read", "tools": [str(uuid4())]},
    ],
)
def test_an_empty_selection_changes_nothing(
    client: TestClient,
    db_session: Session,
    shop: models.MCPServer,
    selection: dict[str, Any],
) -> None:
    """Nothing selected is an error, never every tool."""
    before = rule_count(db_session)
    for step in ("review", "apply"):
        response = client.post(
            f"{ROOT}/{shop.id}/tool-outcomes/{step}",
            json={"outcome": "allowed", "revision": "x", **selection}
            if step == "apply"
            else {"outcome": "allowed", **selection},
        )
        assert response.status_code == 422
    unknown = client.post(
        f"{ROOT}/{shop.id}/tool-outcomes/review",
        json={"outcome": "allowed", "tools": [str(uuid4())]},
    )
    assert unknown.status_code == 404
    assert rule_count(db_session) == before


def test_approval_needs_a_route(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Calls never wait for nobody, and the list says so when they would."""
    server = add_server(db_session, test_user.account_id, "Bare", "bare", None)
    rows = rows_of(client, server)
    assert rows["cancel"]["outcome_reason"].endswith(tool_outcomes.NO_ROUTE)
    response = client.post(
        f"{ROOT}/{server.id}/tool-outcomes/review",
        json={"outcome": "approval", "tools": [rows["archive"]["id"]]},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "approval_route_missing"
    assert "Set up an approval route first" in detail["message"]


def make_route(db: Session, user: models.User, name: str) -> models.ApprovalWorkflow:
    """Create a route that is ready but not the default."""
    route = crud_approval_workflow.create(
        db,
        obj_in={
            "name": name,
            "approval_type": "standard",
            "approver_user_ids": [str(user.id)],
        },
        account_id=str(user.account_id),
    )
    # The first route becomes the default. Accounts lose theirs by deleting it.
    route.is_default = False
    db.commit()
    return route


def test_the_only_route_is_used_without_a_default(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """One ready route needs no default mark before calls can wait for it."""
    route = make_route(db_session, test_user, "Owners")
    server = add_server(db_session, test_user.account_id, "Bare", "bare", None)
    base = f"{ROOT}/{server.id}/tool-outcomes"
    body = {
        "outcome": "approval",
        "tools": [rows_of(client, server)["archive"]["id"]],
    }
    review = client.post(base + "/review", json=body)
    assert review.status_code == 200, review.text
    assert review.json()["route"] == "Owners"
    assert "routes" not in review.json()
    saved = client.post(
        base + "/apply", json={**body, "revision": review.json()["revision"]}
    )
    assert saved.json()["items"][0]["outcome"] == "approval"
    rule = crud_tool_access_rule.get(db_session, id=saved.json()["undo"]["rule_id"])
    assert rule.approval_workflow_id == route.id


def test_several_routes_without_a_default_ask_which_one(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person chooses; nothing is saved or proposed before that."""
    test_user._auth_session_digest = "synthetic"
    late = make_route(db_session, test_user, "Night shift")
    make_route(db_session, test_user, "Day shift")
    server = add_server(db_session, test_user.account_id, "Bare", "bare", None)
    base = f"{ROOT}/{server.id}/tool-outcomes"
    body = {
        "outcome": "approval",
        "tools": [rows_of(client, server)["archive"]["id"]],
    }
    review = client.post(base + "/review", json=body).json()
    assert review["route"] is None
    assert [row["name"] for row in review["routes"]] == ["Day shift", "Night shift"]
    before = rule_count(db_session)
    for step in ("apply", "propose"):
        refused = client.post(
            f"{base}/{step}", json={**body, "revision": review["revision"]}
        )
        assert refused.status_code == 422, step
        assert refused.json()["detail"] == "Choose the approval route first."
    assert rule_count(db_session) == before

    body["approval_workflow_id"] = str(late.id)
    review = client.post(base + "/review", json=body).json()
    assert review["route"] == "Night shift"
    assert "routes" not in review
    saved = client.post(base + "/apply", json={**body, "revision": review["revision"]})
    assert saved.json()["items"][0]["outcome"] == "approval"

    # A rule writer who may not see routes gets no names to choose from.
    reader(
        app,
        db_session,
        test_user.account_id,
        monkeypatch,
        "view_mcp_servers",
        "view_tools",
        "view_policies",
        "manage_policies",
    )
    del body["approval_workflow_id"]
    hidden = client.post(base + "/review", json=body)
    assert hidden.status_code in (403, 422)
    assert "shift" not in hidden.text


def test_only_rule_writers_change_outcomes(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Readers get no change, proposers get a proposal, nothing is saved."""
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    target = rows_of(client, shop)["archive"]["id"]
    body = {"outcome": "blocked", "tools": [target]}
    revision = client.post(base + "/review", json=body).json()["revision"]
    before = rule_count(db_session)
    params = {"tools": True, "outcomes": True, "count": True}

    reader(
        app,
        db_session,
        test_user.account_id,
        monkeypatch,
        "view_mcp_servers",
        "view_tools",
    )
    assert client.get(INVENTORY, params=params).json()["rule_access"] is None
    rows = rows_of(client, shop)
    assert rows["refund"]["outcome"] == "depends"
    assert "amount" not in rows["refund"]["outcome_reason"], "conditions stay private"
    assert "Shop leads" not in rows["cancel"]["outcome_reason"]
    assert client.post(base + "/review", json=body).status_code == 403
    confirmed = {**body, "revision": revision}
    undo = {
        "tool_id": target,
        "rule_id": str(uuid4()),
        "outcome": "blocked",
        "previous": None,
    }
    assert client.post(base + "/apply", json=confirmed).status_code == 403
    assert client.post(base + "/undo", json=undo).status_code == 403
    assert client.post(base + "/propose", json=confirmed).status_code == 403

    user = reader(
        app,
        db_session,
        test_user.account_id,
        monkeypatch,
        "view_mcp_servers",
        "view_tools",
        "view_policies",
    )
    assert client.get(INVENTORY, params=params).json()["rule_access"] == "propose"
    review = client.post(base + "/review", json=body).json()
    assert review["rule_access"] == "propose"
    confirmed["revision"] = review["revision"]
    assert client.post(base + "/apply", json=confirmed).status_code == 403
    assert client.post(base + "/propose", json=confirmed).status_code == 403, (
        "a proposal needs a console session"
    )
    user._auth_session_digest = "synthetic"
    monkeypatch.setattr(
        "preloop.services.policy_proposal_delivery.notify", lambda *_: None
    )
    sent = client.post(base + "/propose", json=confirmed)
    assert sent.status_code == 201, sent.text
    assert sent.json()["status"] == "pending"
    assert rule_count(db_session) == before
    held = client.post(
        base + "/review", json={"outcome": "approval", "kind": "unmarked"}
    ).json()
    assert held["route"] is None, "routes stay private"
    second = client.post(
        base + "/propose",
        json={
            "outcome": "approval",
            "kind": "unmarked",
            "revision": held["revision"],
        },
    )
    assert second.status_code == 201, second.text


def test_other_accounts_are_not_found(
    client: TestClient, db_session: Session, shop: models.MCPServer
) -> None:
    """A server of another account is as good as missing."""
    other = crud_account.create(db_session, obj_in={})
    server = add_server(db_session, other.id, "Other", "other", None)
    body = {"outcome": "allowed", "kind": "read"}
    for step, extra in (("review", {}), ("apply", {"revision": "x"})):
        response = client.post(
            f"{ROOT}/{server.id}/tool-outcomes/{step}", json={**body, **extra}
        )
        assert response.status_code == 404
    assert client.get(f"{MINE}/{server.id}/tools").status_code == 404


def test_my_servers(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member sees their own outcomes, sign-in and nothing they cannot use."""
    account_id = test_user.account_id
    own = add_server(db_session, account_id, "Calendar", "cal", None, mode="per_member")
    hidden = add_server(db_session, account_id, "Vault", "vault", None)
    member = reader(app, db_session, account_id, monkeypatch)
    response = client.get(MINE)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    cards = {card["name"]: card for card in response.json()["items"]}
    assert response.json()["can_browse"] is False
    assert cards["Shop"]["callable"] == 9 and cards["Shop"]["sign_in"] is None
    assert cards["Shop"]["outcomes"] == {"allowed": 4, "approval": 3, "depends": 2}
    assert "blocked" not in cards["Shop"]["outcomes"]
    assert cards["Calendar"]["sign_in"]["state"] == "disconnected"
    tools = client.get(f"{MINE}/{own.id}/tools").json()
    assert tools["items"] and all(row["after_sign_in"] for row in tools["items"])
    page = client.get(f"{MINE}/{shop.id}/tools", params={"limit": 4}).json()
    assert page["matched"] == 9 and page["nextCursor"] == "4"
    assert "shop_get_secret" not in str(page)
    held = client.get(
        f"{MINE}/{shop.id}/tools", params={"outcome": "approval,depends"}
    ).json()
    assert "shop_cancel" in {row["name"] for row in held["items"]}
    assert "Shop leads" not in str(held), "routes stay private"

    # A tool set narrows what this member can call, and says so.
    chosen = tool_sets.save(
        db_session,
        account_id,
        test_user.id,
        None,
        name="Support",
        slug="support",
        description="",
        enabled=True,
        include_builtins=False,
        members={(shop.id, name) for name in ("get_order", "refund", "archive")},
        rules={(shop.id, "archive"): "require_approval"},
    )
    tool_sets.bind_principal(db_session, account_id, "users", member.id, chosen.id)
    db_session.commit()
    cards = client.get(MINE).json()["items"]
    assert [card["name"] for card in cards] == ["Shop"], "the others stay unnamed"
    assert cards[0]["callable"] == 3
    tools = client.get(f"{MINE}/{shop.id}/tools").json()["items"]
    assert {row["name"]: row["outcome_reason"] for row in tools} == {
        "shop_archive": "Your tool set Support asks for approval.",
        "shop_get_order": "No rule stops it.",
        "shop_refund": "Needs approval when its arguments match a rule.",
    }
    assert client.get(f"{MINE}/{hidden.id}/tools").status_code == 404


@pytest.mark.parametrize(
    "held",
    [
        (),
        ("view_mcp_servers", "view_tools"),
        ("view_mcp_servers", "view_tools", "view_approvals"),
        ("view_mcp_servers", "view_tools", "view_policies"),
    ],
    ids=["member", "tool reader", "restricted approver", "rule reader"],
)
def test_hidden_names_stay_hidden(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
    monkeypatch: pytest.MonkeyPatch,
    held: tuple[str, ...],
) -> None:
    """Rules, agents, flows and people are named only to who may see them."""
    account_id = test_user.account_id
    now = datetime.now(UTC)
    agent = models.ManagedAgent(
        account_id=account_id,
        owner_user_id=test_user.id,
        agent_kind="custom",
        session_source_type="custom",
        session_source_id="hidden",
        session_reference="hidden",
        display_name="Hidden agent",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
        tags={},
    )
    db_session.add(agent)
    test_user.full_name = "Hidden person"
    # An admin's own words on a rule can name anybody.
    for rule in db_session.scalars(select(models.ToolAccessRule)):
        rule.description = "Written for Hidden flow"
    db_session.flush()

    def own_rule(action: str) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "action": action,
            "source": "mcp",
            "priority": 0,
            "is_enabled": True,
            "description": "Hidden caller rule",
            "condition_expression": None,
        }

    account = crud_account.get(db_session, id=account_id)
    meta = dict(account.meta_data or {})
    for kind, key in (("managed_agents", agent.id), ("members", test_user.id)):
        meta = set_subject_governance(
            meta,
            subject_type=kind,
            subject_id=str(key),
            config={
                "tool_rules": {
                    "shop_archive": [own_rule("deny")],
                    "shop_get_order": [own_rule("require_approval")],
                }
            },
        )
    crud_account.update(db_session, db_obj=account, obj_in={"meta_data": meta})
    db_session.commit()

    reader(app, db_session, account_id, monkeypatch, *held)
    seen = [
        client.get(MINE).json(),
        client.get(f"{MINE}/{shop.id}/tools").json(),
    ]
    assert seen[1]["items"]
    if "view_tools" in held:
        rows = rows_of(client, shop)
        assert rows["archive"]["outcome"] == "depends"
        assert "own rule" in rows["archive"]["outcome_reason"]
        seen.append(rows)
        if "view_policies" not in held:
            assert not any(row["rule_id"] for row in rows.values())
            assert "Shop leads" not in str(rows) or "view_approvals" in held
    if "view_policies" in held:
        review = client.post(
            f"{ROOT}/{shop.id}/tool-outcomes/review",
            json={"outcome": "blocked", "kind": "unmarked"},
        ).json()
        assert "shop_archive" in {row["name"] for row in review["kept"]}
        seen.append(review)
        # This reader may open account rules, so their words are not hidden.
        text = str(seen).replace("Written for Hidden flow", "")
    else:
        text = str(seen)
    assert "Hidden" not in text
    assert str(agent.id) not in text and str(test_user.id) not in text


def test_undo_does_not_carry_hidden_rule_text(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Someone who may save rules but not read them gets no former rule text."""
    for rule in db_session.scalars(select(models.ToolAccessRule)):
        rule.description = "Written for Hidden flow"
    db_session.commit()
    reader(
        app,
        db_session,
        test_user.account_id,
        monkeypatch,
        "view_mcp_servers",
        "view_tools",
        "manage_tools",
        "manage_policies",
        "view_approvals",
    )
    rows = rows_of(client, shop)
    base = f"{ROOT}/{shop.id}/tool-outcomes"
    for name, undoable in (("cancel", False), ("archive", True)):
        body = {"outcome": "blocked", "tools": [rows[name]["id"]]}
        review = client.post(base + "/review", json=body).json()
        saved = client.post(
            base + "/apply", json={**body, "revision": review["revision"]}
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["items"][0]["outcome"] == "blocked"
        assert bool(saved.json()["undo"]) is undoable
        assert "Hidden" not in saved.text and "Hidden" not in str(review)


@pytest.mark.parametrize("lost", ["view_policies", "view_approvals", "view_tools"])
def test_my_servers_obey_the_account_authorizer(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    shop: models.MCPServer,
    monkeypatch: pytest.MonkeyPatch,
    lost: str,
) -> None:
    """A role grant is not enough when the account refuses the permission."""
    for rule in db_session.scalars(select(models.ToolAccessRule)):
        rule.description = "Written for Hidden flow"
    db_session.commit()
    member = reader(
        app,
        db_session,
        test_user.account_id,
        monkeypatch,
        "view_mcp_servers",
        "view_tools",
        "view_policies",
        "view_approvals",
    )
    denied: set[str] = set()

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action not in denied:
            return account_hooks.ALLOW
        assert (ctx.account_id, ctx.user.id) == (member.account_id, member.id)
        return account_hooks.Decision("deny")

    def read() -> tuple[str, dict[str, Any]]:
        tools = client.get(f"{MINE}/{shop.id}/tools").json()
        return str(tools), client.get(MINE).json()

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorize)
    try:
        text, servers = read()
        assert "amount > 100" in text and "Hidden flow" in text
        assert "Shop leads" in text and "shop_get_secret" in text
        assert servers["can_browse"] is True

        denied.add(lost)
        text, servers = read()
        assert "shop_cancel" in text, "the member still sees their own tools"
        assert ("amount > 100" in text) is (lost != "view_policies")
        assert ("Hidden flow" in text) is (lost != "view_policies")
        assert ("Shop leads" in text) is (lost != "view_approvals")
        assert ("shop_get_secret" in text) is (lost != "view_tools")
        assert servers["can_browse"] is (lost != "view_tools")
    finally:
        account_hooks.register_authorizer(previous)

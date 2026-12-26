"""Spending follows the same reader across session and agent routes."""

from contextlib import nullcontext
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import console_preference, flow_conversation, session_binding
from preloop.plugins import account_hooks
from preloop.schemas.flow_conversation import InteractiveSettings
from preloop.utils import permissions
from tests.endpoints.test_agent_page_activity import _agent
from tests.endpoints.test_session_binding_repair import FLOWS, _pair, _runtime
from tests.endpoints.test_session_case import CASE
from tests.endpoints.test_session_reader import QUERY, RESOLVE
from tests.endpoints.test_session_saved_search_api import _act_as, _colleague
from tests.flow_fixtures import running_execution


def _receipt(
    db: Session,
    user: models.User,
    cost: float | None,
    *,
    runtime: UUID | None = None,
    execution: models.FlowExecution | None = None,
    currency: str = "USD",
    purpose: str | None = None,
) -> None:
    """Store a synthetic metered model call."""
    crud.crud_api_usage.log_gateway_request(
        db,
        account_id=str(user.account_id),
        user_id=str(user.id),
        runtime_session_id=str(runtime) if runtime else None,
        flow_execution_id=str(execution.id) if execution else None,
        endpoint="/example",
        method="POST",
        duration=0.1,
        status_code=200,
        model_alias="example",
        total_tokens=34,
        currency=currency,
        meta_data={"purpose": purpose} if purpose else None,
        estimated_cost=cost,
    )


def _veto(monkeypatch: pytest.MonkeyPatch, user: models.User) -> None:
    """Refuse only spending for the active member."""

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        if action == "view_cost":
            assert ctx.account_id == user.account_id and ctx.user.id == user.id
            assert resource is None
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)


@pytest.mark.parametrize(
    "access",
    [
        "viewer",
        "team",
        "foreign_team",
        "foreign_role",
        "inactive_grant",
        "inactive_member",
        "veto",
        "oss",
    ],
)
def test_spending_authority(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """A grant and account approval are both needed, even for cost order."""
    db = db_session
    user = _colleague(db, test_user.account_id)
    _act_as(app, user)
    vars(user)["_auth_session_digest"] = "synthetic-browser"
    console_preference.update(
        db,
        user,
        revision=console_preference.get(db, user).revision,
        changes={"new_console": True},
    )
    agent, runtime = _agent(db, user, owner=user.id)
    _receipt(db, user, 12.34, runtime=runtime.id)
    crud.crud_runtime_session_activity.log_tool_call(
        db,
        account_id=user.account_id,
        runtime_session_id=runtime.id,
        server_name="example",
        tool_name="lookup",
        status="succeeded",
    )
    crud.crud_runtime_session_activity.log_model_gateway_call(
        db,
        account_id=user.account_id,
        runtime_session_id=runtime.id,
        status="success",
        metadata={
            "model_alias": "example",
            "total_tokens": 34,
            "estimated_cost": 12.34,
        },
    )
    if access == "oss":
        if not permissions.members_have_full_access():
            pytest.skip("Requires the plugin-absent reader")
    else:
        # Keep the actual seeded role resolver in the OSS test app.
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    if access in {"foreign_team", "foreign_role"}:
        foreign = crud.crud_account.create(
            db, obj_in={"organization_name": "Other", "is_active": True}
        )
    if access == "foreign_role":
        role = crud.crud_role.create(
            db, obj_in={"name": "Usage", "account_id": foreign.id}
        )
        grant = crud.crud_permission.get_by_name(db, name="view_cost")
        assert grant
        crud.crud_role.assign_permission(db, role_id=role.id, permission_id=grant.id)
        crud.crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)
    elif access not in {"viewer", "oss"}:
        account = foreign.id if access == "foreign_team" else user.account_id
        team = crud.crud_team.create(
            db, obj_in={"account_id": account, "name": "Usage"}
        )
        admin = crud.crud_role.get_by_name(db, name="admin")
        assert admin
        crud.crud_team.add_member(db, team_id=team.id, user_id=user.id)
        crud.crud_team_role.assign_role(db, team_id=team.id, role_id=admin.id)
        if access == "inactive_grant":
            grant = crud.crud_permission.get_by_name(db, name="view_cost")
            assert grant
            crud.crud_permission.update(db, db_obj=grant, obj_in={"is_active": False})
    if access == "inactive_member":
        crud.crud_user.update(db, db_obj=user, obj_in={"is_active": False})
    if access == "veto":
        _veto(monkeypatch, user)
    assert permissions.user_holds_permission(db, user, "view_cost") == (
        access in {"team", "inactive_member", "veto", "oss"}
    )

    path = f"/api/v1/agents/{agent.id}/activity"
    turns_path = f"/api/v1/runtime-sessions/{runtime.id}/turns"
    count_only = {"count_only": True}
    reads = {
        "page": client.post(QUERY, json={"filters": {"sort": "requests"}}),
        "count": client.post(QUERY, json=count_only),
        "resolved": client.get(RESOLVE, params={"session_id": str(runtime.id)}),
        "case": client.get(CASE + str(runtime.id)),
        "nested": client.get(path + "/sessions"),
        "nested_count": client.get(path + "/sessions", params=count_only),
        "turns": client.get(turns_path),
        "turn_count": client.get(turns_path, params=count_only),
    }
    order = {"filters": {"sort": "cost"}, "limit": 1}
    ordered = (
        client.post(QUERY, json=order),
        client.post(QUERY, json={**order, **count_only}),
    )
    summary = client.get(path)
    summary_count = client.get(path, params=count_only)
    assert summary.status_code == summary_count.status_code == 200
    activity = summary.json()["totals"]
    assert summary_count.json()["totals"] == activity

    if access == "inactive_member":
        # _act_as bypasses authentication. Session reads still require active
        # membership, while the agent summary independently gates each fact.
        for response in (*reads.values(), *ordered):
            assert response.status_code == 403, response.request.url
            assert response.json() == {"detail": "Active membership required"}
        assert activity == {
            "sessions": None,
            "tool_calls": None,
            "estimated_cost": None,
            "held": None,
            "denied": None,
            "last_seen": None,
        }
        for response in (summary, summary_count):
            assert response.json()["cases_visible"] is False
            assert response.json()["cases"] == []
            assert response.json()["case_count"] is None
    else:
        allowed = access in {"team", "oss"}
        for name, response in reads.items():
            assert response.status_code == 200, name
        page = reads["page"].json()
        count = reads["count"].json()
        assert page["total"] == count["total"] == 1
        (row,) = page["items"]
        resolved = reads["resolved"].json()
        case = reads["case"].json()
        nested_page = reads["nested"].json()
        assert reads["nested_count"].json() == {"total": 1}
        assert nested_page["total"] == 1
        (nested,) = nested_page["items"]
        turns = reads["turns"].json()
        turn_count = reads["turn_count"].json()
        assert turns["total"] == turn_count["total"] == 1
        assert count["items"] == turn_count["items"] == []
        (turn,) = turns["items"]
        for reader in (page, count, row, resolved, nested, turns, turn_count):
            assert reader["cost_withheld"] is not allowed
        for item in (row, resolved, nested):
            assert item["request_count"] == 1 and item["model"] == "example"
        assert case["result"]["state"] == row["state"]
        assert activity["sessions"] == activity["tool_calls"] == 1
        assert nested["tool_calls"] == 1
        assert nested["tool_names"] == ["lookup"]
        assert turn["total_tokens"] == 34
        amounts = [
            item["estimated_cost"]
            for item in (row, resolved, case["cost"], activity, nested, turn)
        ]
        assert amounts == [12.34 if allowed else None] * 6
        assert case["cost"]["visible"] is allowed
        assert bool(case["cost"]["spend_href"]) is allowed
        if allowed:
            for response in ordered:
                assert response.status_code == 200
                assert response.json()["total"] == 1
            assert ordered[0].json()["items"][0]["estimated_cost"] == 12.34
            assert ordered[1].json()["items"] == []
        else:
            for response in ordered:
                assert response.status_code == 403
                assert response.json() == {"detail": "Cost is unavailable"}


def _resumed(
    db: Session, owner: models.User, *, repaired: bool
) -> tuple[models.FlowConversation, list[models.RuntimeSession]]:
    """Resume twice with a combined runtime and execution receipt per run."""
    with patch.object(session_binding, "bind_run") if repaired else nullcontext():
        thread, run, first = _pair(db, owner)
        flow = crud.crud_flow.get(db, id=thread.flow_id)
        assert flow
        runtimes = [first]
        _receipt(db, owner, 0.125, runtime=first.id, execution=run)
        for _ in range(2):
            flow_conversation.admit(
                db, thread, text="Resume", request_id=uuid4(), starting=True
            )
            run = running_execution(db, flow)
            flow_conversation.bind_execution(db, thread, UUID(str(run.id)))
            runtime = _runtime(db, thread, run)
            runtimes.append(runtime)
            _receipt(db, owner, 0.125, runtime=runtime.id, execution=run)
        db.commit()
    result = session_binding.reconcile(db, account_id=owner.account_id, apply=repaired)
    assert result.eligible == result.inserted == (3 if repaired else 0)
    db.commit()
    return thread, runtimes


@pytest.mark.parametrize("repaired", [False, True])
def test_resumed_session_aliases(
    client: TestClient, db_session: Session, test_user: models.User, repaired: bool
) -> None:
    """One hosted session on every deep link, separate runtimes in Classic."""
    thread, runtimes = _resumed(db_session, test_user, repaired=repaired)
    ids = [str(runtime.id) for runtime in runtimes]
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    page = client.post(QUERY, json={}).json()
    assert page["total"] == 1
    (row,) = page["items"]
    assert row["id"] == ids[0] and row["turn_count"] == 3
    assert (row["request_count"], row["estimated_cost"]) == (3, 0.375)
    totals = []
    for alias in [f"thread-{thread.id}", *ids]:
        resolved = client.get(RESOLVE, params={"session_id": alias}).json()
        assert resolved["id"] == ids[0]
        assert (resolved["request_count"], resolved["estimated_cost"]) == (3, 0.375)
        case = client.get(CASE + alias).json()
        assert case["id"] == ids[0]
        assert case["result"]["run_href"] == f"/console/runs/{thread.execution_id}"
        cost = case["cost"]
        totals.append((cost["requests"], cost["estimated_cost"]))
    assert totals == [(3, 0.375)] * 4

    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": False},
    )
    classic = client.get("/api/v1/runtime-sessions").json()
    assert classic["total"] == 3
    assert {item["id"] for item in classic["items"]} == set(ids)
    assert all(
        item["total_requests"] == 1 and item["estimated_cost"] == 0.125
        for item in classic["items"]
    )
    conversations = client.get("/api/v1/flow-conversations").json()
    assert [item["id"] for item in conversations] == [str(thread.id)]


def test_hosted_receipt_scope(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep execution-only calls once, even with repeated turns, and reject conflicts."""
    db = db_session
    peer = _colleague(db, test_user.account_id)
    thread, run, runtime = _pair(db, test_user)
    flow_conversation.admit(db, thread, text="More", request_id=uuid4(), starting=False)
    _receipt(db, test_user, 0.125, execution=run)
    _receipt(db, test_user, 0.25, runtime=runtime.id)
    _receipt(db, test_user, 8, runtime=runtime.id, purpose="session_summary")
    _receipt(db, test_viewer_user, 16, execution=run)
    _receipt(db, peer, 32, execution=run)
    _receipt(db, peer, 64, runtime=runtime.id)
    crud.crud_api_usage.create(
        db,
        obj_in=dict(
            account_id=thread.account_id,
            runtime_session_id=runtime.id,
            endpoint="/example",
            method="GET",
            status_code=200,
            duration=0.1,
            action_type="tool_call",
            estimated_cost=128,
        ),
    )
    alias = f"thread-{thread.id}"
    row = client.get(RESOLVE, params={"session_id": alias}).json()
    assert (row["request_count"], row["estimated_cost"]) == (2, 0.375)
    assert row["turn_count"] == 2
    cost = client.get(CASE + alias).json()["cost"]
    assert (cost["requests"], cost["estimated_cost"]) == (2, 0.375)
    with monkeypatch.context() as scoped:
        _veto(scoped, test_user)
        hidden = client.get(CASE + alias).json()
        assert not hidden["cost"]["visible"]
        assert hidden["cost"]["estimated_cost"] is None
        turns = client.get(f"/api/v1/flow-conversations/{thread.id}/turns").json()
        assert len(turns["items"]) == 2
        assert turns["cost_withheld"] is True
        assert all(item["estimated_cost"] is None for item in turns["items"])
        assert any(item["total_tokens"] for item in turns["items"])

    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    account = crud.crud_account.get(db, id=test_user.account_id)
    assert account
    crud.crud_account.update(
        db, db_obj=account, obj_in={"members_view_others_work": False}
    )
    for other in (peer, test_viewer_user):
        _act_as(app, other)
        assert client.get(CASE + alias).status_code == 404
        assert (
            client.get(RESOLVE, params={"session_id": str(runtime.id)}).status_code
            == 404
        )
        assert client.post(QUERY, json={}).json()["total"] == 0


def test_ambiguous_execution_only(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Two threads claiming the same unbound run cannot both receive its cost."""
    db = db_session
    with patch.object(session_binding, "bind_run"):
        thread, run, runtime = _pair(db, test_user)
        flow = crud.crud_flow.get(db, id=thread.flow_id)
        assert flow
        other = flow_conversation.create(
            db,
            conversation_id=uuid4(),
            flow=flow,
            owner=test_user,
            policy=InteractiveSettings(enabled=True),
        )
        flow_conversation.admit(
            db, other, text="Example", request_id=uuid4(), starting=True
        )
        flow_conversation.bind_execution(db, other, UUID(str(run.id)))
    _receipt(db, test_user, 0.25, execution=run)
    _receipt(db, test_user, 0.125, runtime=runtime.id, execution=run)
    for target in (thread, other):
        cost = client.get(CASE + f"thread-{target.id}").json()["cost"]
        assert cost["requests"] == 0 and cost["estimated_cost"] is None
    assert client.get(CASE + str(runtime.id)).json()["cost"]["requests"] == 1
    assert session_binding.reconcile(db, account_id=thread.account_id).examined == 1


def test_thread_price_coverage(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Distinguish no usage, unpriced work, zero, partial and incompatible units."""
    db = db_session
    thread, run, runtime = _pair(db, test_user)
    alias = f"thread-{thread.id}"

    def check(count: int, unpriced: int, amount: float | None, unit: str) -> None:
        cost = client.get(CASE + alias).json()["cost"]
        assert cost["visible"] and cost["metered"] == (count > 0)
        assert cost["requests"] == count and cost["unpriced_requests"] == unpriced
        assert cost["estimated_cost"] == amount and cost["currency"] == unit
        (row,) = client.post(QUERY, json={"filters": {"sort": "cost"}}).json()["items"]
        assert row["request_count"] == count and row["estimated_cost"] == amount
        assert row["cost_withheld"] is False
        assert row["currency"] == unit and row["unpriced_requests"] == unpriced

    check(0, 0, None, "USD")
    _receipt(db, test_user, None, execution=run)
    check(1, 1, None, "USD")
    _receipt(db, test_user, 0, runtime=runtime.id, currency="eur")
    check(2, 1, 0, "EUR")
    _receipt(db, test_user, 0.5, execution=run, currency="EUR")
    check(3, 1, 0.5, "EUR")
    _receipt(db, test_user, 1, execution=run, currency="USD")
    check(4, 1, None, "MIXED")

    flow = crud.crud_flow.get(db, id=thread.flow_id)
    assert flow
    FLOWS.update(db, db_obj=flow, obj_in={"builtin_agent": True})
    for name in (alias, str(runtime.id)):
        assert client.get(CASE + name).status_code == 404
    assert client.post(QUERY, json={}).json()["total"] == 0


def test_a_refused_request_is_not_missing_a_price(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A refusal used no tokens, so the session agrees with Gateway traffic."""
    thread, run, _ = _pair(db_session, test_user)
    _, single = _agent(db_session, test_user)
    for where in (
        {"flow_execution_id": str(run.id)},
        {"runtime_session_id": str(single.id)},
    ):
        for status, tokens in ((403, 0), (403, None), (200, 12)):
            crud.crud_api_usage.log_gateway_request(
                db_session,
                account_id=str(test_user.account_id),
                user_id=str(test_user.id),
                endpoint="/example",
                method="POST",
                duration=0.1,
                status_code=status,
                model_alias="example",
                total_tokens=tokens,
                estimated_cost=None,
                **where,
            )
    rows = {r["id"]: r for r in client.post(QUERY, json={}).json()["items"]}
    for name in (f"thread-{thread.id}", str(single.id)):
        case = client.get(CASE + name).json()["cost"]
        for view in (case, *(row for id, row in rows.items() if id == name)):
            assert view["unpriced_requests"] == 1
            assert view["failed_requests"] == 2
    assert str(single.id) in rows


def test_cost_cursor_rechecks_current_scope(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signed cursor cannot retain either prices or access to a hidden flow."""
    thread, run, runtime = _pair(db_session, test_user)
    _receipt(db_session, test_user, 2, execution=run, runtime=runtime.id)
    _, single = _agent(db_session, test_user)
    _receipt(db_session, test_user, 1, runtime=single.id)
    order = {"limit": 1, "filters": {"sort": "cost", "model": "example"}}
    page = client.post(QUERY, json=order).json()
    assert page["items"][0]["id"] == str(runtime.id) and page["next_cursor"]

    def restrict(
        ctx: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        if (
            action == "view_cost"
            or ctx.attributes.get("resource_type") == account_hooks.VISIBLE_FLOW
        ):
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", restrict)
    next_page = client.post(QUERY, json={**order, "cursor": page["next_cursor"]})
    assert next_page.status_code == 403
    assert client.get(CASE + f"thread-{thread.id}").status_code == 404
    assert (
        client.get(RESOLVE, params={"session_id": str(runtime.id)}).status_code == 404
    )
    visible = client.post(QUERY, json={"filters": {"model": "example"}}).json()
    assert visible["total"] == 1
    assert visible["items"][0]["id"] == str(single.id)
    assert visible["items"][0]["estimated_cost"] is None

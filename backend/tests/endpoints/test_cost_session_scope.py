"""Cost and account usage must agree about access to identifiable work."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_user
from preloop.api.endpoints import account, cost
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.plugins import account_hooks
from preloop.utils import permissions
from tests.endpoints.test_model_interaction_visibility import (
    _members,
    _model,
    _session,
    _usage,
)
from tests.models.crud.test_report_visibility import _reserve, _run

COST = "/cost/summary"
ACCOUNT = "/account/gateway-usage/summary"
SESSIONS = "view_runtime_sessions"


def _client(
    db: Session, user: models.User, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    """Use the seeded role resolver and the same membership on both routes."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    app = FastAPI()
    app.include_router(cost.router)
    app.include_router(account.router)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[cost.get_db_session] = lambda: db
    end = datetime.now(UTC) + timedelta(minutes=5)
    client = TestClient(app)
    client.params = {
        "start_date": (end - timedelta(days=1)).isoformat(),
        "end_date": end.isoformat(),
    }
    return client


def _read(client: TestClient, path: str = COST, **params: Any) -> dict[str, Any]:
    """Read an exact window so repeat requests exercise the worker cache."""
    response = client.get(path, params=params)
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, dict)
    return body


def _import(db: Session, user: models.User, conversation: str, **links: Any) -> None:
    """Record a separate imported charge without running an ingest job."""
    crud.crud_api_usage.log_imported_usage_event(
        db,
        account_id=str(user.account_id),
        timestamp=datetime.now(UTC) - timedelta(minutes=2),
        source="example",
        conversation_id=conversation,
        model_alias="sample",
        cost_basis="estimated",
        cost_usd=2,
        total_tokens=10,
        **links,
    )


@pytest.mark.parametrize("projection", ["full", "sections"])
@pytest.mark.parametrize("access", ["missing", "veto", "own", "all", "oss"])
def test_cost_session_pages(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    projection: str,
    access: str,
) -> None:
    """Count and page only visible sessions while retaining account totals."""
    db = db_session
    grants = ["view_cost"]
    if access not in {"missing", "oss"}:
        grants.append(SESSIONS)
    if access == "all":
        grants.append("view_others_work")
    user, peer = _members(db, *grants)
    client = _client(db, user, monkeypatch)
    if access == "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    if access == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == SESSIONS else "allow"
            ),
        )
    model = _model(db, user)
    mine, theirs = _session(db, user, "Mine"), _session(db, peer, "Peer")
    foreign = _session(db, test_user, "Foreign")
    _usage(db, model, 1, None, runtime_session_id=foreign.id)
    _usage(db, model, 2, 0, runtime_session_id=theirs.id)
    _usage(db, model, 3, 5, runtime_session_id=mine.id)
    _usage(db, model, 4, 3)
    _usage(db, _model(db, test_user), 1, 99, runtime_session_id=foreign.id)
    visible = (
        [theirs, mine]
        if access in {"all", "oss"}
        else [mine]
        if access == "own"
        else []
    )
    for offset in (0, 1):
        params: dict[str, Any] = dict(
            breakdown="sessions", session_limit=1, session_offset=offset
        )
        control = _read(client, ACCOUNT, **params)
        body = _read(client, projection=projection, **params)
        assert control["total_sessions"] == (None if offset else len(visible))
        assert [row["title"] for row in control["usage_by_session"]] == [
            s.title for s in visible[offset : offset + 1]
        ]
        if projection == "full":
            assert body["total_requests"] == 4 and body["estimated_cost"] == 8
            assert body["token_usage"]["total_tokens"] == 136
            assert body["unpriced_requests"] == 1
        assert body["total_sessions"] == control["total_sessions"]
        assert body["usage_by_session"] == control["usage_by_session"]


@pytest.mark.parametrize("first_veto", [False, True])
@pytest.mark.parametrize("projection", ["full", "sections", "attribution"])
def test_warm_cost_session_veto(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    first_veto: bool,
    projection: str,
) -> None:
    """Allow, veto and restore the same grant in both cache priming orders."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS, "view_others_work")
    client = _client(db, user, monkeypatch)
    session = _session(db, peer, "Peer")
    _usage(db, _model(db, user), runtime_session_id=session.id)
    _import(db, user, "peer-thread", runtime_session_id=session.id)
    _import(db, user, "plain")
    params: dict[str, Any] = {"projection": projection}
    if projection == "sections":
        params["breakdown"] = ["imported", "sessions"]
    veto = first_veto
    assert session.title
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if veto and action == SESSIONS else "allow"
        ),
    )
    for veto in (first_veto, not first_veto, first_veto):
        body = _read(client, **params)
        if projection == "attribution":
            (row,) = body["attribution"]
            assert row["name"] == ("Other" if veto else "Peer")
            assert row["estimated_cost"] == 12.34
            continue
        imported = body["imported_usage"]
        assert imported["event_count"] == 2 and imported["imported_cost"] == 4
        assert imported["usage_by_model"][0]["total_tokens"] == 20
        assert {r["conversation_id"] for r in imported["usage_by_conversation"]} == (
            {"plain"} if veto else {"plain", "peer-thread"}
        )
        account_summary = _read(client, ACCOUNT)
        assert account_summary["estimated_cost"] == 12.34
        assert account_summary["usage_by_session"] == body["usage_by_session"]
        if projection == "full":
            assert body["estimated_cost"] == account_summary["estimated_cost"]
        assert bool(body["usage_by_session"]) is not veto
        assert (session.title in str(body)) is not veto
        assert (str(session.id) in str(body)) is not veto


@pytest.mark.parametrize("change", ["grant", "scope", "cost", "veto", "suspended"])
def test_access_change_on_hit(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Recheck the active reader and both decisions before serving a warm window."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS, "view_others_work")
    client = _client(db, user, monkeypatch)
    _usage(db, _model(db, user), runtime_session_id=_session(db, peer, "Peer").id)
    assert _read(client)["usage_by_session"]
    assert _read(client, projection="headline")["total_requests"] == 1
    if change == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    elif change == "suspended":
        crud.crud_person.set_status(
            db, person_id=user.person_id, status="suspended", commit=False
        )
    else:
        name = {"grant": SESSIONS, "scope": "view_others_work", "cost": "view_cost"}[
            change
        ]
        (role,) = crud.crud_user_role.get_user_roles(db, user_id=user.id)
        permission = crud.crud_permission.get_by_name(db, name=name)
        assert permission is not None
        assert crud.crud_role.remove_permission(
            db, role_id=role.id, permission_id=permission.id
        )
        if change in {"grant", "scope"}:
            assert _read(client, ACCOUNT)["usage_by_session"] == []
            assert _read(client)["usage_by_session"] == []
            crud.crud_role.assign_permission(
                db, role_id=role.id, permission_id=permission.id
            )
            assert _read(client)["usage_by_session"]
            return
    assert client.get(ACCOUNT).status_code == 403
    for projection in ("full", "headline"):
        assert client.get(COST, params={"projection": projection}).status_code == 403
    if change == "veto":
        monkeypatch.setattr(account_hooks, "_authorizer", None)
        assert (
            _read(client)["usage_by_session"]
            == _read(client, ACCOUNT)["usage_by_session"]
        )


def test_reassigned_session(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two restricted readers must follow changing ownership on the same window."""
    db = db_session
    a, b = _members(db, "view_cost", SESSIONS)
    (role,) = crud.crud_user_role.get_user_roles(db, user_id=a.id)
    crud.crud_user_role.assign_role(db, role_id=role.id, user_id=b.id)
    first, second = _client(db, a, monkeypatch), _client(db, b, monkeypatch)
    second.params = first.params
    session = _session(db, a, "Example")
    _usage(db, _model(db, a), runtime_session_id=session.id)
    _import(db, a, "thread", runtime_session_id=session.id)
    agent = crud.crud_managed_agent.get_by_source(
        db,
        account_id=str(a.account_id),
        session_source_type="custom",
        session_source_id=str(session.runtime_principal_id),
    )
    assert agent is not None

    def check(client: TestClient, owns: bool) -> None:
        """Check each identifying projection independently."""
        assert bool(_read(client, ACCOUNT)["usage_by_session"]) is owns
        assert bool(_read(client)["usage_by_session"]) is owns
        imported = _read(client, projection="sections", breakdown="imported")[
            "imported_usage"
        ]
        assert bool(imported["usage_by_conversation"]) is owns
        (row,) = _read(client, projection="attribution")["attribution"]
        assert row["agent_id"] == (str(agent.id) if owns else None)

    check(first, True)
    check(second, False)
    crud.crud_managed_agent.update_operator_state(
        db,
        account_id=str(a.account_id),
        agent_id=str(agent.id),
        owner_user_id=b.id,
        set_owner=True,
    )
    check(first, False)
    check(second, True)


@pytest.mark.parametrize("projection", ["sessions", "imported", "attribution"])
def test_legacy_links(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    projection: str,
) -> None:
    """Check execution links even with a visible session or a principal alone."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS)
    client = _client(db, user, monkeypatch)
    model = _model(db, user)
    mine = _session(db, user, "Mine")
    for label, owner in (("visible", user), ("hidden", peer)):
        run = _run(db, user.account_id, label, 1)
        CRUDBase(models.Flow).update(
            db, db_obj=run.flow, obj_in={"created_by_user_id": owner.id}
        )
        for kind, link in (
            ("direct", dict(flow_execution_id=run.id, flow_id=run.flow_id)),
            ("mixed", dict(flow_execution_id=run.id, runtime_session_id=mine.id)),
            (
                "principal",
                dict(
                    runtime_principal_type="flow_execution",
                    runtime_principal_id=f"{str(run.id).upper()}:client",
                    runtime_principal_name=label,
                ),
            ),
        ):
            _usage(db, model, estimated_cost=1, **link)
            _import(db, user, f"{label}-{kind}", **link)
    _usage(
        db,
        model,
        estimated_cost=2,
        runtime_principal_type="custom",
        runtime_principal_id="plain",
        runtime_principal_name="Plain",
    )
    _usage(db, model, estimated_cost=4, is_retry=True)
    if projection == "attribution":
        rows = _read(client, projection=projection, exclude_retries=True)["attribution"]
        assert sum(row["estimated_cost"] for row in rows) == 8
        assert sum(row["request_count"] for row in rows) == 7
        assert {row["name"] for row in rows} == {"visible", "Mine", "Plain", "Other"}
        assert (
            next(row for row in rows if row["name"] == "Other")["estimated_cost"] == 3
        )
        assert (
            sum(
                row["estimated_cost"]
                for row in _read(client, projection=projection)["attribution"]
            )
            == 12
        )
    elif projection == "imported":
        block = _read(client, breakdown="imported")["imported_usage"]
        assert block["imported_cost"] == 12
        assert {r["conversation_id"] for r in block["usage_by_conversation"]} == {
            "visible-direct",
            "visible-mixed",
            "visible-principal",
        }
    else:
        body = _read(client, breakdown="sessions")
        assert body["usage_by_session"] == _read(client, ACCOUNT)["usage_by_session"]
        assert len(body["usage_by_session"]) == 2


def test_imported_aliases_and_parent(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing direct FK must not expose a known restricted conversation key."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS)
    client = _client(db, user, monkeypatch)
    mine, theirs = _session(db, user, "Mine"), _session(db, peer, "Peer")
    _import(db, user, "linked", runtime_session_id=theirs.id)
    _import(db, user, "linked", runtime_principal_id="plain")
    _import(db, user, str(theirs.session_source_id))
    _import(
        db, user, "child", runtime_session_id=mine.id, parent_conversation_id="linked"
    )
    _import(db, user, "ordinary", parent_conversation_id="child")
    _import(
        db,
        test_user,
        "ordinary",
        runtime_session_id=_session(db, test_user, "Foreign").id,
    )
    body = _read(client, projection="sections", breakdown="imported")
    block = body["imported_usage"]
    assert block["imported_cost"] == 10 and block["event_count"] == 5
    rows = {r["conversation_id"]: r for r in block["usage_by_conversation"]}
    assert rows["child"]["parent_conversation_id"] is None
    assert rows["ordinary"]["parent_conversation_id"] == "child"
    assert set(rows) == {"ordinary", "child"}
    filtered = _read(client, breakdown="imported", runtime_principal_id="plain")
    assert filtered["imported_usage"]["event_count"] == 1
    assert not filtered["imported_usage"]["usage_by_conversation"]


def test_in_flight_cost_veto(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent readers can share accounting work without sharing session rows."""
    from concurrent.futures import Future, ThreadPoolExecutor
    from threading import Event

    db = db_session
    user, _ = _members(db, "view_cost", SESSIONS, "view_others_work")
    client = _client(db, user, monkeypatch)
    _usage(db, _model(db, user), runtime_session_id=_session(db, user, "Mine").id)
    ready, release = Event(), Event()
    build = cost._build_cost_summary

    def pause_first(*args: Any, **kwargs: Any) -> cost.CostResult:
        """Hold the first result only after its database work finishes."""
        result = build(*args, **kwargs)
        if not ready.is_set():
            ready.set()
            assert release.wait(5)
        return result

    class Pending(Future[cost.CostResult]):
        def result(self, timeout: float | None = None) -> cost.CostResult:
            """Release the first request if another caller tries to join it."""
            release.set()
            return super().result(timeout=5)

    monkeypatch.setattr(cost, "Future", Pending)
    monkeypatch.setattr(cost, "_build_cost_summary", pause_first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(_read, client, breakdown="sessions")
        try:
            assert ready.wait(5)
            monkeypatch.setattr(
                account_hooks,
                "_authorizer",
                lambda ctx, action, resource: account_hooks.Decision(
                    "deny" if action == SESSIONS else "allow"
                ),
            )
            second = _read(client, breakdown="sessions")
        finally:
            release.set()
        assert first.result(5)["usage_by_session"]
        assert not second["usage_by_session"]


@pytest.mark.parametrize("reserved", [False, True])
def test_late_import_link(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, reserved: bool
) -> None:
    """An old unlinked import may acquire a restricted execution after a read."""
    db = db_session
    grants = [SESSIONS, "view_others_work"] if reserved else []
    user, _ = _members(db, "view_cost", *grants)
    client = _client(db, user, monkeypatch)
    run = _run(db, user.account_id, "Run", 1)
    if reserved:
        _reserve(db, run.flow, monkeypatch)
    _import(db, user, "thread")
    _import(db, user, "plain")
    before = _read(client, breakdown="imported")["imported_usage"]
    assert len(before["usage_by_conversation"]) == 2
    assert (
        crud.crud_api_usage.link_imported_rows_to_flow_execution(
            db,
            account_id=user.account_id,
            providers=["example"],
            conversation_id="thread",
            flow_id=run.flow_id,
            flow_execution_id=run.id,
        )
        == 1
    )
    block = _read(client, breakdown="imported")["imported_usage"]
    assert block["imported_cost"] == 4
    assert [r["conversation_id"] for r in block["usage_by_conversation"]] == ["plain"]


def test_safe_cache_across_readers(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session access has no bearing on the cached account and comparison totals."""
    db = db_session
    user, peer = _members(db, "view_cost")
    (role,) = crud.crud_user_role.get_user_roles(db, user_id=user.id)
    crud.crud_user_role.assign_role(db, role_id=role.id, user_id=peer.id)
    first, second = _client(db, user, monkeypatch), _client(db, peer, monkeypatch)
    second.params = first.params
    model = _model(db, user)
    _usage(db, model, 2, 5, runtime_session_id=_session(db, peer, "Peer").id)
    _usage(db, model, 3, 7, is_retry=True)
    _usage(db, model, 2000, 3)
    spy = Mock(wraps=crud.crud_api_usage.get_gateway_usage_summary)
    monkeypatch.setattr(crud.crud_api_usage, "get_gateway_usage_summary", spy)
    end = datetime.now(UTC) - timedelta(days=1)
    for client in (first, second):
        result = _read(
            client,
            include_breakdown=False,
            exclude_retries=True,
            compare_start_date=(end - timedelta(days=1)).isoformat(),
            compare_end_date=end.isoformat(),
        )
        assert result["estimated_cost"] == 5 and not result["usage_by_session"]
        assert result["previous"]["estimated_cost"] == 3
    assert spy.call_count == 2


def test_foreign_import_links(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a broad session grant requires valid ordinary links in this account."""
    db = db_session
    user, _ = _members(db, "view_cost", SESSIONS, "view_others_work")
    client = _client(db, user, monkeypatch)
    run = _run(db, test_user.account_id, "Foreign", 1)
    _import(
        db,
        user,
        "foreign-principal",
        runtime_principal_type="flow_execution",
        runtime_principal_id=f"{run.id}:idle",
    )
    _import(db, user, "foreign-run", flow_execution_id=run.id)
    _import(
        db,
        user,
        "foreign-session",
        runtime_session_id=_session(db, test_user, "Foreign").id,
    )
    _import(db, user, "plain")
    block = _read(client, breakdown="imported")["imported_usage"]
    assert block["imported_cost"] == 8
    assert [r["conversation_id"] for r in block["usage_by_conversation"]] == ["plain"]


def test_late_protected_session(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late execution link can also change an ordinary gateway session."""
    db = db_session
    user, _ = _members(db, "view_cost", SESSIONS, "view_others_work")
    client = _client(db, user, monkeypatch)
    run = _run(db, user.account_id, "Run", 1)
    _reserve(db, run.flow, monkeypatch)
    session = _session(db, user, "Example")
    _usage(db, _model(db, user), runtime_session_id=session.id)
    _import(db, user, "thread", runtime_session_id=session.id)
    assert _read(client)["usage_by_session"]
    assert (
        _read(client, projection="attribution")["attribution"][0]["name"] == "Example"
    )
    assert (
        crud.crud_api_usage.link_imported_rows_to_flow_execution(
            db,
            account_id=user.account_id,
            providers=["example"],
            conversation_id="thread",
            flow_id=run.flow_id,
            flow_execution_id=run.id,
        )
        == 1
    )
    assert _read(client, ACCOUNT)["usage_by_session"] == []
    after = _read(client)
    assert (
        after["estimated_cost"] == 12.34
        and after["imported_usage"]["imported_cost"] == 2
    )
    assert not after["imported_usage"]["usage_by_conversation"]
    assert not after["usage_by_session"]
    assert _read(client, projection="attribution")["attribution"][0]["name"] == "Other"


@pytest.mark.parametrize("access", ["missing", "veto", "own", "all", "oss"])
def test_tool_attribution(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """An invocation's named principal can itself be a legacy execution ID."""
    db = db_session
    grants = ["view_cost"]
    if access not in {"missing", "oss"}:
        grants.append(SESSIONS)
    if access in {"all", "veto"}:
        grants.append("view_others_work")
    user, peer = _members(db, *grants)
    client = _client(db, user, monkeypatch)
    if access == "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    decisions: list[str] = []

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Record independent decisions for each request."""
        decisions.append(action)
        if access == "veto" and action == SESSIONS:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    mine, theirs = _session(db, user, "Mine"), _session(db, peer, "Peer")
    run = _run(db, peer.account_id, "Run", 1)
    crud.crud_runtime_session.update(
        db,
        db_obj=theirs,
        obj_in=dict(
            runtime_principal_type="flow_execution",
            runtime_principal_id=f"{run.id}:client",
            runtime_principal_name="Run",
        ),
    )
    for session in (mine, theirs):
        crud.crud_runtime_session_activity.create(
            db,
            obj_in=dict(
                account_id=user.account_id,
                runtime_session_id=session.id,
                timestamp=datetime.now(UTC),
                activity_type="tool_call",
                tool_name="example",
                status="succeeded",
            ),
        )
    expected = set()
    if access in {"own", "all", "oss"}:
        expected.add(mine.runtime_principal_id)
    if access in {"all", "oss"}:
        expected.add(f"{run.id}:client")
    for path, params in (
        (COST, {"projection": "full", "breakdown": "tools"}),
        (COST, {"projection": "sections", "breakdown": "tools"}),
        (ACCOUNT, {"breakdown": "tools"}),
        (ACCOUNT, {}),
    ):
        decisions.clear()
        (tool,) = _read(client, path, **params)["usage_by_tool"]
        assert tool["invocation_count"] == 2
        assert {
            row["runtime_principal_id"] for row in tool["usage_by_agent"]
        } == expected, (path, params)
        assert decisions.count("view_cost") == 1
        assert decisions.count(SESSIONS) == int(access != "missing")

    decisions.clear()
    (counter,) = _read(client, ACCOUNT, breakdown="tool_invocations")["usage_by_tool"]
    assert counter["invocation_count"] == 2
    assert not counter["usage_by_agent"]
    assert SESSIONS not in decisions


def test_spend_detail_obeys_session_visibility_before_paging(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gateway requests and work links share the summary's session boundary."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS)
    client = _client(db, user, monkeypatch)
    model = _model(db, user)
    mine, hidden = _session(db, user, "Mine"), _session(db, peer, "Hidden")
    denied = _usage(db, model, 1, 7, runtime_session_id=hidden.id)
    owned = _usage(db, model, 2, 0, runtime_session_id=mine.id)
    plain = _usage(db, model, 3, None)
    traffic = "/account/gateway-usage/requests"
    work = "/cost/spend/work"
    for veto in (False, True):
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource, veto=veto: account_hooks.Decision(
                "deny" if veto and action == SESSIONS else "allow"
            ),
        )
        expected = [plain] if veto else [owned, plain]
        assert _read(client, traffic + "/count")["count"] == len(expected)
        assert _read(client, traffic + "/count", search=str(denied.id))["count"] == 0
        for offset, row in enumerate(expected):
            page = _read(client, traffic, limit=1, offset=offset)
            assert page["has_more"] is (offset + 1 < len(expected))
            assert [item["api_usage_id"] for item in page["items"]] == [str(row.id)]
        unpriced = _read(client, traffic, result="unpriced")
        assert [r["api_usage_id"] for r in unpriced["items"]] == [str(plain.id)]
        detail = _read(client, work, dimension="model", key="sample", range="7d")
        assert detail["total"] == len(expected)
        assert {unit["id"] for unit in detail["units"]} == {
            str(row.runtime_session_id or row.id) for row in expected
        }
        summary = _read(client, session_limit=1)
        assert summary["total_sessions"] == int(not veto)
        assert summary["estimated_cost"] == 7
        assert summary["total_requests"] == 3 and summary["unpriced_requests"] == 1


def test_spend_group_does_not_name_a_private_execution(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve agent spend but withhold legacy run identities before search."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS)
    client = _client(db, user, monkeypatch)
    model = _model(db, user)
    for label, owner in (("visible", user), ("hidden", peer)):
        run = _run(db, user.account_id, label, 1)
        CRUDBase(models.Flow).update(
            db, db_obj=run.flow, obj_in={"created_by_user_id": owner.id}
        )
        _usage(
            db,
            model,
            estimated_cost=1,
            runtime_principal_type="flow_execution",
            runtime_principal_id=f"{run.id}:client",
            runtime_principal_name=label,
        )
    groups = "/cost/spend/groups"
    page = _read(client, groups, dimension="agent", range="7d")
    assert page["total_usd"] == 2
    # The visible run is with the flow runs; the private one is not counted there.
    assert {(g["key"], g["label"], g["amount"]) for g in page["groups"]} == {
        ("flow_runs", "Flow runs", 1.0),
        (None, "No agent", 1.0),
    }
    assert (
        _read(
            client, groups + "/count", dimension="agent", range="7d", search="hidden"
        )["count"]
        == 0
    )

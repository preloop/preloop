"""Shared cost reports keep totals while protecting personal work."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_settings, cost
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_api_usage,
    crud_issue_cost,
    crud_runtime_session,
    crud_runtime_session_activity,
    spend_groups,
)
from preloop.models.crud.base import CRUDBase
from preloop.plugins import account_hooks
from tests.endpoints import test_conversation_visibility as visibility
from tests.endpoints.test_conversation_visibility import (
    _bind,
    _flow,
    _reader,
    _switch,
    _thread,
)
from tests.endpoints.test_session_saved_search_api import _colleague
from tests.endpoints.test_work_cases import _run
from tests.models.crud.test_overview_pulse import _call, _pr
from tests.permission_helpers import grant_permission

api = visibility.api
host = visibility.host

GROUPS = "/cost/spend/groups"
WORK = "/cost/spend/work"
TRAFFIC = "/account/gateway-usage/requests"


def _request(
    db: Session,
    user: models.User,
    *,
    minutes: int = 1,
    amount: float | None = 1.0,
    **links: Any,
) -> models.ApiUsage:
    """Store an inert gateway fact without a search document."""
    row = crud_api_usage.log_gateway_request(
        db,
        account_id=str(user.account_id),
        user_id=str(user.id),
        method="POST",
        endpoint="/openai/v1/responses",
        duration=0.1,
        status_code=200,
        total_tokens=10,
        estimated_cost=amount,
        model_alias="example-model",
        **links,
    )
    row.timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=minutes)
    db.flush()
    return row


def _read(client: TestClient, path: str, **params: Any) -> dict[str, Any]:
    """Get one authorized report."""
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_shared_totals_and_personal_history(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reporting permission never serves as the personal history grant."""
    db = db_session
    api.include_router(cost.router)
    api.include_router(agent_settings.router)
    peer = _colleague(db, test_user.account_id, role_name="admin")
    _switch(db, test_user, True)
    private = _thread(db, test_user, host)
    runtime = _bind(db, private, 1)
    run_id = str(private.execution_id)
    details: dict[str, Any] = dict(
        flow_id=str(host.id),
        flow_execution_id=run_id,
        runtime_session_id=str(runtime.id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=run_id,
        runtime_principal_name="Restricted label",
    )
    _request(db, test_user, amount=6, cost_source="provider", **details)
    _request(db, test_user, amount=None, cost_source="unpriced", **details)
    _request(db, test_user, amount=2, cost_source="subscription", **details)
    _request(db, test_user, minutes=8 * 1440, amount=4, **details)
    shared = _flow(db, test_user)
    _request(
        db,
        test_user,
        amount=3,
        flow_id=str(shared.id),
        runtime_principal_id="shared",
        runtime_principal_name="Shared",
    )
    for member in (test_user, peer):
        client = _reader(api, member)
        assert _read(client, TRAFFIC + "/count")["count"] == 1
        for dimension in ("flow", "agent", "person", "model"):
            query = {"dimension": dimension, "range": "7d"}
            groups = _read(client, GROUPS, **query)
            assert groups["total_usd"] == 11 and groups["unpriced_requests"] == 1
            if dimension in ("person", "model"):
                assert len(groups["groups"]) == 1
                assert groups["groups"][0]["requests"] == 4
                continue
            unnamed, ordinary = groups["groups"]
            assert unnamed["key"] is None and unnamed["label"] == f"No {dimension}"
            assert unnamed["amount"] == 8 and unnamed["trend"] == 1
            assert unnamed["unpriced"] == 1 and unnamed["state"] == "Partial"
            assert ordinary["amount"] == 3
            secret = str(host.id) if dimension == "flow" else run_id
            for needle in (secret, host.name, "Restricted label"):
                assert not _read(client, GROUPS, search=needle, **query)["groups"]
                assert (
                    _read(client, GROUPS + "/count", search=needle, **query)["count"]
                    == 0
                )
            work = _read(client, WORK, key=secret, **query)
            assert work["total"] == 0 and not work["units"] and secret not in str(work)
            assert _read(client, WORK, **query)["total"] == 0
        series = _read(client, "/cost/spend/series", range="7d")
        assert series["total"] == 11 and series["unpriced_requests"] == 1
        coverage = _read(client, "/account/gateway-usage/coverage")
        assert coverage["actual"] == 1 and coverage["unpriced"] == 1
        assert coverage["requests"] == 5
        # Exercise the real owner and eligibility checks with inert claims.
        claims = SimpleNamespace(sub=str(member.id), refresh=False, exp=1, claims={})
        monkeypatch.setattr(
            agent_settings.agent, "decode_token", lambda _, claims=claims: claims
        )
        spend = client.get(
            f"/agent/conversations/{private.id}/spend",
            headers={"Authorization": "Bearer synthetic.test.only"},
        )
        assert spend.status_code == (200 if member == test_user else 404)
        personal = client.get(f"/runtime-sessions/{runtime.id}/control")
        assert personal.status_code == (200 if member == test_user else 404)


def test_paging_and_filtering(
    api: FastAPI, db_session: Session, test_user: models.User, host: models.Flow
) -> None:
    """Newer, larger protected rows cannot consume a page or match a filter."""
    db = db_session
    api.include_router(cost.router)
    client = _reader(api, _colleague(db, test_user.account_id, role_name="admin"))
    public = _flow(db, test_user)
    private = _run(db, host)
    shared = _run(db, public)
    for run in (private, shared):
        crud_issue_cost.upsert_fact(
            db,
            values=dict(
                account_id=test_user.account_id,
                execution_id=run.id,
                flow_id=run.flow_id,
                status="FAILED",
                start_time=datetime.now(UTC),
                link="pull_request",
                pr_key=f"https://example.com/repo/pull/{1 if run == private else 2}",
            ),
        )
    first = _request(
        db,
        test_user,
        minutes=3,
        amount=2,
        flow_id=str(public.id),
        flow_execution_id=str(shared.id),
        runtime_principal_name=host.name,
        runtime_principal_id="ordinary",
    )
    second = _request(db, test_user, minutes=4, runtime_principal_name="Unassigned")
    protected = _request(
        db,
        test_user,
        amount=9,
        flow_id=str(public.id),
        flow_execution_id=str(private.id),
        runtime_principal_name="Protected",
        runtime_principal_id="ordinary",
        provider_name="only-hidden",
    )
    for selection in (
        {"search": "Protected"},
        {"search": str(protected.id)},
        {"provider_name": "only-hidden"},
    ):
        assert _read(client, TRAFFIC + "/count", **selection)["count"] == 0
        assert not _read(client, TRAFFIC, **selection)["items"]
    assert _read(client, TRAFFIC, search=host.name)["items"][0]["api_usage_id"] == str(
        first.id
    )
    assert _read(client, TRAFFIC + "/count")["count"] == 2
    for offset, row in enumerate((first, second)):
        page = _read(client, TRAFFIC, offset=offset, limit=1)
        assert page["has_more"] == (offset == 0)
        assert [item["api_usage_id"] for item in page["items"]] == [str(row.id)]
        for dimension, key in (
            ("person", str(test_user.id)),
            ("model", "example-model"),
        ):
            work = _read(
                client, WORK, dimension=dimension, key=key, limit=1, offset=offset
            )
            assert work["total"] == 2 and len(work["units"]) == 1
            assert work["units"][0]["id"] == str(shared.id if not offset else second.id)
            assert str(private.id) not in str(work) and "/pull/1" not in str(work)
    for dimension, key in (("agent", "ordinary"), ("flow", str(public.id))):
        assert _read(client, WORK, dimension=dimension, key=key)["total"] == 1
        assert _read(client, GROUPS + "/count", dimension=dimension)["count"] == 2
        for offset, expected in enumerate((None, key)):
            group = _read(client, GROUPS, dimension=dimension, offset=offset, limit=1)
            assert group["groups"][0]["key"] == expected
            if expected is None:
                assert group["groups"][0]["label"] == f"No {dimension}"
            assert group["groups"][0]["amount"] == (2 if offset else 10)
            assert group["has_more"] == (offset == 0)


def test_authoritative_associations(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
    test_viewer_user: models.User,
) -> None:
    """Check all populated links, including earlier activity and ancestors."""
    db = db_session
    api.include_router(cost.router)
    private = _run(db, host)
    ordinary = _run(db, _flow(db, test_user))
    foreign = _run(db, _flow(db, test_viewer_user))
    _request(db, test_viewer_user, amount=100, flow_execution_id=str(foreign.id))

    def runtime(**values: Any) -> models.RuntimeSession:
        """Seed historical aliases, including parents no new write may attach."""
        return CRUDBase(models.RuntimeSession).create(
            db,
            obj_in=dict(
                account_id=test_user.account_id,
                started_at=datetime.now(UTC),
                session_source_type=values.pop("kind", "custom"),
                session_source_id=values.pop("source", str(uuid4())),
                **values,
            ),
            commit=False,
        )

    source = runtime(kind="flow_execution", source=str(private.id))
    child = runtime(parent_session_id=source.id)
    rooted = runtime()
    rooted.root_session_id = source.id
    foreign_session = crud_runtime_session.upsert_by_source(
        db,
        account_id=test_viewer_user.account_id,
        started_at=datetime.now(UTC),
        session_source_type="custom",
        session_source_id=str(uuid4()),
    )
    historical = runtime()
    _request(
        db,
        test_user,
        minutes=90 * 1440,
        flow_id=str(host.id),
        runtime_session_id=str(historical.id),
    )
    activity = runtime()
    crud_runtime_session_activity.log_tool_call(
        db,
        account_id=test_user.account_id,
        runtime_session_id=activity.id,
        status="failed",
        server_name=None,
        tool_name=None,
        flow_execution_id=private.id,
    )
    for alias in (
        source,
        child,
        runtime(parent_session_id=child.id),
        rooted,
        runtime(parent_session_id=foreign_session.id),
        foreign_session,
        historical,
        activity,
        runtime(
            runtime_principal_type="flow_execution",
            runtime_principal_id=str(private.id).upper() + ":worker",
        ),
    ):
        _request(db, test_user, runtime_session_id=str(alias.id))
    for run_id in (
        str(private.id),
        str(private.id).upper() + "-worker",
        str(foreign.id),
        str(uuid4()),
        "invalid",
    ):
        _request(
            db,
            test_user,
            runtime_principal_type="flow_execution",
            runtime_principal_id=run_id,
        )
    key = crud_api_key.create(
        db,
        obj_in=dict(
            name="Restricted key",
            account_id=test_user.account_id,
            is_active=False,
            context_data={"builtin_agent": True},
        ),
    )
    _request(db, test_user, api_key_id=str(key.id))
    _request(db, test_user, flow_id=str(host.id))
    _request(db, test_user, flow_execution_id=str(private.id))
    _request(db, test_user, flow_execution_id=str(foreign.id))
    _request(db, test_user, flow_id=str(foreign.flow_id))
    client = _reader(api, test_user)
    assert _read(client, TRAFFIC + "/count", api_key_id=str(key.id))["count"] == 0
    assert _read(client, TRAFFIC + "/count")["count"] == 0
    assert _read(client, WORK, dimension="model", key="example-model")["total"] == 0
    visible = _request(
        db,
        test_user,
        runtime_session_id=str(runtime().id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(ordinary.id).upper() + ":worker",
    )
    assert [item["api_usage_id"] for item in _read(client, TRAFFIC)["items"]] == [
        str(visible.id)
    ]
    grant_permission(db, test_viewer_user, "view_cost")
    other = _reader(api, test_viewer_user)
    assert _read(other, TRAFFIC + "/count")["count"] == 1
    assert _read(other, GROUPS)["total_usd"] == 100


def test_reporting_denied(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refusal still applies to every independent read after a successful read."""
    api.include_router(cost.router)
    _request(db_session, test_user)
    client = _reader(api, test_user)
    assert _read(client, TRAFFIC + "/count")["count"] == 1

    def policy(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Deny cost while leaving the other permissions intact."""
        if action == "view_cost":
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", policy)
    for path in (
        GROUPS,
        GROUPS + "/count",
        WORK,
        TRAFFIC,
        TRAFFIC + "/count",
        "/account/gateway-usage/coverage",
        "/cost/spend/series",
    ):
        assert client.get(path).status_code == 403


def test_briefing_projections(
    client: TestClient, db_session: Session, test_user: models.User, host: models.Flow
) -> None:
    """Shared inventory and activity include ordinary work and no private links."""
    db = db_session
    _switch(db, test_user, True)
    shared = _flow(db, test_user)

    for number, flow in enumerate((shared, host), 1):
        thread = _thread(db, test_user, flow)
        session = _bind(db, thread, 1)
        _call(db, session, _pr("example/project", number, "opened"), datetime.now(UTC))
        _request(
            db,
            test_user,
            flow_id=str(flow.id),
            flow_execution_id=str(thread.execution_id),
            runtime_session_id=str(session.id),
        )
    base = "/api/v1/console/briefing/"
    assert _read(client, base + "inventory")["details"]["counts"]["flows"] == 1
    page = _read(client, base + "inventory/page", tab="flows")
    assert [row["id"] for row in page["items"]] == [str(shared.id)]
    assert page["items"][0]["spend"] == 1
    for kind in ("run", "session"):
        activity = _read(client, base + "activity", kind=kind, limit=1)
        assert activity["details"]["counts"]["total"] == 1
        assert activity["next_cursor"] is None
        for restricted in (host.id, thread.execution_id, session.id):
            assert str(restricted) not in str(activity)
    delivery = _read(client, base + "delivery", limit=1)
    assert delivery["headline"] == 1 and delivery["next_cursor"] is None
    assert delivery["items"][0]["session_id"] != str(session.id)
    assert _read(client, base + "usage")["details"]["current"]["requests"] == 2


def test_traffic_statement_count(
    db_session: Session, test_user: models.User, host: models.Flow
) -> None:
    """One bounded page and one count resolve multiple alias chains in SQL."""
    db = db_session
    shared = _flow(db, test_user)
    for flow in (host, shared, shared, shared):
        session = _bind(db, _thread(db, test_user, flow), 1)
        _request(db, test_user, runtime_session_id=str(session.id))
    account_id = str(test_user.account_id)
    end = datetime.now(UTC)
    start = end - timedelta(days=1)
    statements = 0

    def record(*args: Any) -> None:
        """Count statements without retaining any query details."""
        nonlocal statements
        statements += 1

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        page, more = spend_groups.list_traffic(
            db, account_id=account_id, start=start, end=end, limit=2
        )
        count = spend_groups.count_traffic(
            db, account_id=account_id, start=start, end=end
        )
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(page) == 2 and more and count == 3
    assert statements == 2

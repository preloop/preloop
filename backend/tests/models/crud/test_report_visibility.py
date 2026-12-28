"""Accounting and identifying reports have different visibility contracts."""

import csv
import io
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Select, event, select
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import fleet_activity, spend_visibility
from preloop.models.crud.api_usage import ModelSessionScope
from preloop.models.crud.base import CRUDBase
from preloop.services.fleet_code_activity import build_code_activity
from preloop.services.fleet_usage import build_fleet_usage
from preloop.services.model_gateway_usage import ModelGatewayUsageService
from tests.permission_helpers import grant_permission

NOW = datetime.now(UTC)
START = NOW - timedelta(hours=1)
END = NOW + timedelta(minutes=1)


def _reserve(db: Session, flow: models.Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the current host private without changing historical attribution."""
    CRUDBase(models.Flow).update(db, db_obj=flow, obj_in={"builtin_agent": True})


def _run(
    db: Session, account_id: UUID, name: str, minutes: int
) -> models.FlowExecution:
    """Store inert history, without launching a flow."""
    flow = CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            account_id=account_id,
            name=name,
            prompt_template="",
            agent_config={},
            is_enabled=False,
        ),
    )
    return CRUDBase(models.FlowExecution).create(
        db,
        obj_in=dict(
            flow_id=flow.id,
            status="SUCCEEDED",
            start_time=NOW.replace(tzinfo=None) - timedelta(minutes=minutes),
            agent_session_reference=name,
        ),
    )


def _session(db: Session, **fields: Any) -> models.RuntimeSession:
    """Seed history independently of live session registration checks."""
    return CRUDBase(models.RuntimeSession).create(db, obj_in=fields)


def _usage(
    db: Session, account_id: UUID, minutes: int, **links: Any
) -> models.ApiUsage:
    """Store a priced row and an existing searchable document."""
    row = crud.crud_api_usage.create(
        db,
        obj_in=dict(
            account_id=account_id,
            action_type="model_gateway",
            endpoint="/example",
            method="POST",
            status_code=links.pop("status_code", 429),
            duration=0.1,
            model_alias="sample",
            provider_name="example",
            prompt_tokens=8,
            completion_tokens=2,
            total_tokens=10,
            estimated_cost=links.pop("estimated_cost", 1.25),
            cache_creation_tokens=2,
            timestamp=NOW.replace(tzinfo=None) - timedelta(minutes=minutes),
            **links,
        ),
    )
    crud.crud_gateway_usage_search_document.upsert_for_api_usage(
        db,
        api_usage=row,
        searchable_text="sample " + (row.runtime_principal_name or ""),
    )
    return row


@pytest.fixture
def history(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """Two ordinary keys behind newer rows with independent private links."""
    db = db_session
    account = crud.crud_account.get(db, id=test_user.account_id)
    assert account is not None
    model = CRUDBase(models.AIModel).create(
        db,
        obj_in=dict(
            account_id=account.id,
            name="Sample",
            provider_name="example",
            model_identifier="sample",
        ),
    )
    visible = _run(db, account.id, "Ordinary", 9)
    hidden = _run(db, account.id, "Withheld", 1)
    _reserve(db, hidden.flow, monkeypatch)
    session = _session(
        db,
        account_id=account.id,
        session_source_type="flow_execution",
        session_source_id=f"{hidden.id}:client",
        session_reference="Withheld",
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(hidden.id),
        runtime_principal_name="Withheld",
        started_at=NOW,
    )
    plain = _session(
        db,
        account_id=account.id,
        session_source_type="custom",
        session_source_id="plain",
        runtime_principal_type="custom",
        runtime_principal_id="plain",
        runtime_principal_name="Ordinary",
        started_at=NOW,
    )
    first = _usage(
        db,
        account.id,
        8,
        ai_model_id=model.id,
        flow_id=visible.flow_id,
        flow_execution_id=visible.id,
    )
    second = _usage(
        db, account.id, 9, ai_model_id=model.id, runtime_session_id=plain.id
    )
    private_links: tuple[dict[str, Any], ...] = (
        dict(flow_id=hidden.flow_id),
        dict(flow_execution_id=hidden.id),
        dict(runtime_session_id=session.id),
        dict(flow_id=visible.flow_id, flow_execution_id=hidden.id),
        dict(
            runtime_principal_type="flow_execution",
            runtime_principal_id=f"{hidden.id}:idle",
        ),
    )
    for index, links in enumerate(private_links):
        _usage(
            db,
            account.id,
            index + 1,
            ai_model_id=model.id,
            runtime_principal_name="Withheld",
            **links,
        )
    return dict(
        account=account,
        model=model,
        visible=visible,
        hidden=hidden,
        session=session,
        plain=plain,
        first=first,
        second=second,
    )


@pytest.mark.parametrize("walk,scan", [(2000, 20000), (2000, 1), (0, 1)])
def test_session_pages_and_model_totals(
    db_session: Session,
    history: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    walk: int,
    scan: int,
) -> None:
    """The recency walk, fallback, deep pages and model slices agree."""
    usage = crud.crud_api_usage
    monkeypatch.setattr(usage, "_SESSION_PAGE_WALK_MAX", walk)
    monkeypatch.setattr(usage, "_SESSION_KEY_SCAN_MAX_ROWS", scan)
    service = ModelGatewayUsageService(db_session)
    account = history["account"]
    window: dict[str, Any] = dict(start_date=START, end_date=END)
    first = service.get_account_summary(account=account, session_limit=1, **window)
    assert first.total_requests == 7
    assert first.estimated_cost == first.budget.current_spend_usd == 8.75
    assert first.token_usage.total_tokens == 70
    assert first.usage_by_model[0].request_count == 7
    assert first.total_sessions == 2
    assert [r.flow_execution_id for r in first.usage_by_session] == [
        str(history["visible"].id)
    ]
    assert [
        (r.flow_name, r.request_count) for r in first.usage_by_flow if r.flow_id
    ] == [("Ordinary", 1)]
    second = service.get_account_summary(
        account=account,
        session_limit=1,
        session_offset=1,
        breakdowns={"sessions"},
        **window,
    )
    assert second.total_sessions is None
    assert [r.runtime_session_id for r in second.usage_by_session] == [
        str(history["plain"].id)
    ]
    summary = service.get_ai_model_summary(
        ai_model=history["model"], can_view_cost=True, **window
    )
    assert summary.estimated_cost == 8.75
    assert len(summary.usage_by_session) == 2
    assert "Withheld" not in summary.model_dump_json()
    assert (
        usage.get_gateway_spend(db_session, account_id=str(account.id), start=START)
        == 8.75
    )


def test_search_counts_and_lookahead(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Both the text query and the bounded model id probe page visible hits."""
    service = ModelGatewayUsageService(db_session)
    options: dict[str, Any] = dict(
        account=history["account"], start_date=START, end_date=END, limit=1
    )
    for query in ("sample", None):
        model = None if query else str(history["model"].id)
        page = service.search_account_interactions(
            **options, query=query, ai_model_id=model
        )
        assert [hit.api_usage_id for hit in page.items] == [str(history["first"].id)]
        assert page.has_more and page.total == (2 if query else None)
        last = service.search_account_interactions(
            **options, query=query, ai_model_id=model, offset=1
        )
        assert not last.has_more and last.total == 2
        assert last.items[0].api_usage_id == str(history["second"].id)
    assert service.search_account_interactions(**options, query="Withheld").total == 0
    assert not service.search_account_interactions(
        **options, runtime_session_id=str(history["session"].id), include_total=False
    ).items


def test_model_probe_combines_private_sources_and_session_scope(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Skip newer protected flows and ordinary linked rows before lookahead."""
    db = db_session
    account, model = history["account"], history["model"]
    zero = _usage(
        db,
        account.id,
        10,
        ai_model_id=model.id,
        status_code=200,
        estimated_cost=0.0,
        cost_source="override",
    )
    unknown = _usage(
        db, account.id, 11, ai_model_id=model.id, status_code=200, estimated_cost=None
    )
    read = ModelGatewayUsageService(db).search_account_interactions
    options: dict[str, Any] = dict(
        account=account,
        ai_model_id=str(model.id),
        start_date=START,
        end_date=END,
        session_scope=ModelSessionScope(allowed=False),
        model_cost_visible=True,
    )
    for query in (None, "sample"):
        first = read(**options, limit=1, query=query)
        assert first.total == (2 if query else None) and first.has_more
        (hit,) = first.items
        assert hit.api_usage_id == str(zero.id)
        assert hit.estimated_cost == 0 and hit.rate_source == "override"
        assert not hit.unpriced
        last = read(**options, limit=1, offset=1, query=query)
        assert last.total == 2 and not last.has_more
        assert [row.api_usage_id for row in last.items] == [str(unknown.id)]
        assert last.items[0].estimated_cost is None and last.items[0].unpriced
        count = read(**options, limit=0, query=query)
        assert count.total == 2 and not count.items
    unpriced = read(**options, limit=1, result="unpriced")
    assert unpriced.total == 1 and not unpriced.has_more
    assert [row.api_usage_id for row in unpriced.items] == [str(unknown.id)]


def test_customer_window_checks_keys_and_earlier_session_conflicts(
    db_session: Session, history: dict[str, Any]
) -> None:
    """An ordinary flow cannot override another protected source on either page."""
    account = history["account"]
    model = history["model"]
    run = history["visible"]
    db = db_session
    ordinary, private = [
        CRUDBase(models.ApiKey).create(
            db,
            obj_in=dict(
                account_id=account.id,
                name=name,
                context_data={"builtin_agent": protected},
            ),
        )
        for name, protected in (("Ordinary", False), ("Private", True))
    ]
    linked = dict(ai_model_id=model.id, flow_id=run.flow_id)
    visible = _usage(
        db,
        account.id,
        4,
        **linked,
        api_key_id=ordinary.id,
        runtime_principal_type="flow_execution",
        runtime_principal_id=f"{str(run.id).upper()}:client",
        estimated_cost=0.0,
    )
    _usage(db, account.id, 3, **linked, api_key_id=private.id)
    _usage(db, account.id, 2, **linked, runtime_principal_type="flow_execution")
    # An older row doesn't contribute to the window, but its private key
    # still disqualifies the otherwise ordinary session in that window.
    _usage(
        db,
        account.id,
        120,
        runtime_session_id=history["plain"].id,
        api_key_id=private.id,
    )
    totals = crud.crud_api_usage.get_gateway_usage_by_flow(
        db, account_id=str(account.id), start_date=START, end_date=END
    )
    assert [
        (r["flow_id"], r["request_count"], r["estimated_cost"]) for r in totals
    ] == [(str(run.flow_id), 2, 1.25)]
    page = ModelGatewayUsageService(db).search_account_interactions(
        account=account,
        ai_model_id=str(model.id),
        start_date=START,
        end_date=END,
        limit=2,
    )
    assert [row.api_usage_id for row in page.items] == [
        str(visible.id),
        str(history["first"].id),
    ]
    assert not page.has_more and page.total == 2


@contextmanager
def _report_reads(db: Session, expected: int = 1) -> Iterator[None]:
    """Count every cursor execution, including any extra setup or lookup."""
    statements: list[str] = []

    def record(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        statements.append(statement.split(None, 1)[0].upper())

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        yield
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) == expected
    assert set(statements) <= {"SELECT", "WITH"}


def test_complete_report_receipt_visibility(
    db_session: Session,
    create_account: Callable[..., models.Account],
    create_user: Callable[..., models.User],
) -> None:
    """Filter charges by principal or member while checking all linked history."""
    from preloop.models.crud.weekly_report_data import usage_snapshot

    db = db_session
    account = create_account()
    member = create_user(account=account, hashed_password=None).id
    other = create_user(account=account, hashed_password=None).id
    foreign = create_account().id
    account_id = account.id
    flow = _run(db, account_id, "Example", 10).flow_id

    def session(name: str, **edges: UUID) -> UUID:
        """Create an inert node and keep its ID across fixture commits."""
        return _session(
            db,
            account_id=account_id,
            session_source_type="custom",
            session_source_id=name,
            started_at=START,
            **edges,
        ).id

    clean = session("clean")
    parent = session("parent")
    root = session("root")
    via_parent = session("left", parent_session_id=parent, root_session_id=clean)
    via_root = session("right", parent_session_id=clean, root_session_id=root)
    writer = session("writer", parent_session_id=clean, root_session_id=clean)
    ordinary, marked = [
        CRUDBase(models.ApiKey)
        .create(
            db,
            obj_in=dict(
                account_id=account_id,
                name=name,
                is_active=False,
                context_data={"builtin_agent": protected},
            ),
        )
        .id
        for name, protected in (("Ordinary", False), ("Marked", True))
    ]

    # These older links differ only by key. The later veto lacks a principal ID.
    for key in (ordinary, marked):
        _usage(
            db,
            account_id,
            120,
            user_id=other,
            runtime_session_id=parent,
            api_key_id=key,
            runtime_principal_id="outside",
        )
    _usage(
        db,
        account_id,
        -60,
        runtime_session_id=root,
        runtime_principal_type="flow_execution",
    )
    # A conflict in another account cannot veto a shared reference here.
    _usage(db, foreign, 2, runtime_session_id=clean, api_key_id=marked)

    selected: dict[str, Any] = dict(
        user_id=member,
        flow_id=flow,
        runtime_principal_type="custom",
        runtime_principal_id="selected",
        runtime_principal_name="Selected",
    )

    def charge(cost: float, **overrides: Any) -> models.ApiUsage:
        """Store a distinct receipt even when the references repeat."""
        return _usage(db, account_id, 1, estimated_cost=cost, **(selected | overrides))

    charge(4, runtime_session_id=via_parent)
    charge(8, runtime_session_id=via_root)
    for _ in range(2):
        charge(1, runtime_session_id=writer, cache_read_tokens=1)
    charge(16, api_key_id=marked)
    charge(0.5, api_key_id=ordinary)
    charge(2, flow_id=None, runtime_session_id=clean)
    charge(0.25, flow_id=None)
    charge(7, user_id=other)
    # This member's other principal must not supply the name for positive writes.
    zero = charge(
        5,
        runtime_session_id=writer,
        runtime_principal_id="second",
        runtime_principal_name="Zero",
    )
    crud.crud_api_usage.update(db, db_obj=zero, obj_in={"cache_creation_tokens": 0})
    charge(32, runtime_session_id=clean, meta_data={"purpose": "governance_review"})

    usage = crud.crud_api_usage
    window: dict[str, Any] = dict(
        account_id=str(account_id),
        start_date=START,
        end_date=END,
        limit=None,
    )
    with _report_reads(db):
        flows = usage.get_gateway_usage_by_flow(
            db, **window, runtime_principal_id="selected"
        )
    assert flows == [
        dict(
            flow_id=str(flow),
            flow_name="Example",
            request_count=4,
            estimated_cost=9.5,
            prompt_tokens=32,
            completion_tokens=8,
            total_tokens=40,
            cache_read_tokens=2,
            cache_write_tokens=8,
            uncached_input_tokens=22,
        ),
        dict(
            flow_id=None,
            flow_name=None,
            request_count=2,
            estimated_cost=2.25,
            prompt_tokens=16,
            completion_tokens=4,
            total_tokens=20,
            cache_read_tokens=0,
            cache_write_tokens=4,
            uncached_input_tokens=12,
        ),
    ]

    with _report_reads(db):
        writers = usage.list_top_sessions_by_cache_write(
            db, account_id=account_id, start=START, end=END
        )
    assert writers == [
        dict(
            runtime_session_id=str(writer),
            runtime_principal_name="Selected",
            cache_write_tokens=4,
        ),
        dict(
            runtime_session_id=str(clean),
            runtime_principal_name="Selected",
            cache_write_tokens=2,
        ),
    ]

    with _report_reads(db):
        agents = usage.get_gateway_usage_by_agent(db, **window, user_id=str(member))
    assert [(row["name"], row["request_count"]) for row in agents] == [
        ("Selected", 5),
        ("Zero", 1),
        (None, 3),
    ]
    assert agents[-1] == dict(
        identity="",
        name=None,
        agent_id=None,
        request_count=3,
        other_count=0,
        total_count=9,
    )

    # One read each for the ledger, models, named flows and known agents.
    with _report_reads(db, expected=4):
        snapshot = usage_snapshot(
            db, account_id=account_id, start=START, end=END, user_id=member
        )
    assert snapshot["request_count"] == 9
    assert snapshot["total_gateway_cost_usd"] == 37.75
    assert snapshot["subscription_fees_usd"] == 0.0
    assert snapshot["agents"] == agents[:-1]
    assert snapshot["flows"] == [
        dict(
            identity=str(flow),
            name="Example",
            flow_id=str(flow),
            flow_name="Example",
            request_count=4,
            estimated_cost=7.5,
        )
    ]


def test_weekly_fees_only_read_overlapping_usd_subscriptions(
    db_session: Session,
    create_account: Callable[..., models.Account],
    create_user: Callable[..., models.User],
) -> None:
    """Skip unrelated plans and accrue assigned fees even with no gateway usage."""
    from preloop.models.crud.weekly_report_data import usage_snapshot

    db = db_session
    account = create_account()
    member = create_user(account=account, hashed_password=None).id
    account_id = account.id
    foreign_id = create_account().id
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    subscriptions = CRUDBase(models.ProviderSubscription)
    plan = dict(provider="openai", price_source="manual", price_amount=31)
    for fields in (
        dict(account_id=foreign_id),
        dict(account_id=account_id, currency="EUR"),
        dict(account_id=account_id, started_on=end.date()),
        dict(account_id=account_id, ended_on=(start - timedelta(days=1)).date()),
    ):
        subscriptions.create(db, obj_in={**plan, **fields})

    window: dict[str, Any] = dict(
        account_id=account_id, start=start, end=end, user_id=member
    )
    with _report_reads(db, expected=4):
        snapshot = usage_snapshot(db, **window)
    assert snapshot["subscription_fees_usd"] == 0.0

    subscription = subscriptions.create(db, obj_in={**plan, "account_id": account_id})
    CRUDBase(models.ProviderSubscriptionSeat).create(
        db,
        obj_in=dict(
            account_id=account_id,
            subscription_id=subscription.id,
            assigned_user_id=member,
            identity_source="manual",
        ),
    )
    # The subscription and seat read runs once when a matching plan exists.
    with _report_reads(db, expected=5):
        snapshot = usage_snapshot(db, **window)
    assert snapshot["request_count"] == 0
    assert snapshot["subscription_fees_usd"] == 1.0


def test_cost_visibility_candidates_follow_filters(
    db_session: Session,
    history: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only matching sessions enter the history walk for each projection."""
    db = db_session
    account_id = history["account"].id
    selected = history["plain"].id
    old = _session(
        db,
        account_id=account_id,
        session_source_type="custom",
        session_source_id="older",
        started_at=START - timedelta(days=30),
    )
    for session_id, minutes in ((old.id, 120), (selected, 2), (selected, 3)):
        _usage(
            db,
            account_id,
            minutes,
            runtime_session_id=session_id,
            runtime_principal_id="selected",
        )
    resolve = spend_visibility.ordinary_sessions

    def only_selected(
        account_id: UUID | str, candidates: Select[tuple[UUID | None]], **options: Any
    ) -> Select[tuple[UUID]]:
        """Reject the entire projection if it sends extra sessions to resolve."""
        ids = candidates.subquery()
        unexpected = select(ids.c[0]).where(ids.c[0].is_distinct_from(selected))
        return resolve(account_id, candidates, **options).where(~unexpected.exists())

    monkeypatch.setattr(spend_visibility, "ordinary_sessions", only_selected)
    window: dict[str, Any] = dict(
        account_id=str(account_id),
        start_date=START,
        end_date=END,
        runtime_principal_id="selected",
    )
    usage = crud.crud_api_usage
    assert usage.count_gateway_sessions(db, **window) == 1
    (row,) = usage.get_gateway_usage_by_session(db, **window, session_offset=0, limit=1)
    assert row["runtime_session_id"] == str(selected) and row["request_count"] == 2
    (group,) = usage.get_cost_attribution(db, **window, exclude_retries=False)
    assert group["key"] != "other" and group["request_count"] == 2

    # The rate-limit report also excludes successful calls from its history
    # candidates, even inside the same time and principal selection.
    _usage(
        db,
        account_id,
        1,
        runtime_session_id=old.id,
        runtime_principal_id="selected",
        status_code=200,
    )
    limits = usage.get_rate_limit_summary(db, **window)
    (limited,) = limits["by_session"]
    assert limited["runtime_session_id"] == str(selected)
    assert limited["rate_limited_requests"] == 2


@pytest.mark.parametrize("evidence", ["receipt", "history_alias"])
def test_cost_visibility_keeps_older_ancestor_evidence(
    db_session: Session, history: dict[str, Any], evidence: str
) -> None:
    """A competing historical reference can hide a whole branch after a read."""
    db = db_session
    account_id = history["account"].id
    ancestor = history["plain"]
    parent = _session(
        db,
        account_id=account_id,
        session_source_type="custom",
        session_source_id="parent",
        root_session_id=ancestor.id,
        started_at=START,
    )
    child = _session(
        db,
        account_id=account_id,
        session_source_type="custom",
        session_source_id="child",
        parent_session_id=parent.id,
        started_at=START,
    )
    _usage(
        db,
        account_id,
        1,
        runtime_session_id=child.id,
        flow_id=history["visible"].flow_id,
        runtime_principal_id="selected",
    )
    window: dict[str, Any] = dict(
        account_id=str(account_id),
        start_date=START,
        end_date=END,
        runtime_principal_id="selected",
    )
    usage = crud.crud_api_usage

    def check(visible: bool) -> None:
        """Page, count and named attribution must all follow the current links."""
        hits = crud.crud_gateway_usage_search_document.search_account_documents(
            db, **window, limit=12, include_total=False, withhold_cost=True
        )
        assert [row["runtime_session_id"] for row in hits["items"]] == (
            [str(child.id)] if visible else []
        )
        linked = usage.get_gateway_usage_by_flow(
            db, **window, limit=None, attributed_flows_only=True
        )
        assert [row["request_count"] for row in linked] == ([1] if visible else [])
        assert usage.count_gateway_sessions(db, **window) == int(visible)
        page = usage.get_gateway_usage_by_session(db, **window, session_offset=0)
        assert [row["runtime_session_id"] for row in page] == (
            [str(child.id)] if visible else []
        )
        (group,) = usage.get_cost_attribution(db, **window, exclude_retries=True)
        assert group["key"] == (
            f"flow:{history['visible'].flow_id}" if visible else "other"
        )
        assert group["estimated_cost"] == 1.25
        limits = usage.get_rate_limit_summary(db, **window)
        assert limits["totals"]["rate_limited_requests"] == 1
        assert [row["runtime_session_id"] for row in limits["by_session"]] == (
            [str(child.id)] if visible else []
        )

    check(True)
    if evidence == "receipt":
        _usage(
            db,
            account_id,
            90 * 1440,
            runtime_session_id=ancestor.id,
            flow_id=history["visible"].flow_id,
            runtime_principal_type="flow_execution",
            runtime_principal_id=f"{str(history['hidden'].id).upper()}:client",
        )
    else:
        CRUDBase(models.FlowExecution).update(
            db,
            db_obj=history["hidden"],
            obj_in={
                "trigger_event_details": {
                    "_agent_control": {"history_session_id": str(ancestor.id)}
                }
            },
        )
    check(False)


def test_cost_and_rate_limit_breakdowns(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Preserve billed amounts and model totals while withholding private links."""
    usage = crud.crud_api_usage
    filters: dict[str, Any] = dict(
        account_id=str(history["account"].id), start_date=START, end_date=END
    )
    rows = usage.get_cost_attribution(
        db_session, **filters, runtime_principal_id=None, exclude_retries=False
    )
    assert sum(row["estimated_cost"] for row in rows) == 8.75
    assert {row["key"]: row["request_count"] for row in rows} == {
        "other": 5,
        f"flow:{history['visible'].flow_id}": 1,
        'principal:["custom", "plain"]': 1,
    }
    limits = usage.get_rate_limit_summary(db_session, **filters)
    assert limits["totals"]["rate_limited_requests"] == 7
    assert limits["by_model"][0]["rate_limited_requests"] == 7
    assert sum(r["rate_limited_requests"] for r in limits["by_session"]) == 2
    assert "Withheld" not in str(limits)
    assert not usage.get_gateway_usage_by_execution(
        db_session, flow_id=str(history["hidden"].flow_id), **filters
    )


def test_fleet_flow_receipt_veto(db_session: Session, history: dict[str, Any]) -> None:
    """An old conflicting receipt still vetoes a windowed execution-only link."""
    account_id = history["account"].id
    plain = history["plain"].id
    _usage(
        db_session,
        account_id,
        5,
        flow_execution_id=history["visible"].id,
        runtime_session_id=plain,
    )

    def requests() -> list[int]:
        return [
            row["request_count"]
            for row in fleet_activity.usage_totals(
                db_session,
                account_id=account_id,
                grouping="flow",
                since=START,
                until=END,
                limit=10,
            )
        ]

    assert requests() == [2]
    _usage(
        db_session,
        account_id,
        120,
        flow_execution_id=history["hidden"].id,
        runtime_session_id=plain,
    )
    assert requests() == [1]


def test_fleet_sources_and_totals(
    db_session: Session, history: dict[str, Any], test_user: models.User
) -> None:
    """Backfill capped named sources without changing provider accounting."""
    filters: dict[str, Any] = dict(
        account_id=test_user.account_id, since=START, until=END, limit=1
    )
    runs = fleet_activity.flow_runs(db_session, **filters)
    ordinary = history["visible"].flow_id
    assert [r.flow_id for r in runs] == [ordinary]
    activity = build_code_activity(db_session, user=test_user, now=END)
    assert [f.resource_id for f in activity.flows] == [str(ordinary)]
    assert activity.flows[0].run_count == 1
    totals = build_fleet_usage(db_session, user=test_user, now=END)
    assert set(totals.flows) == {f"flow:{ordinary}"}
    assert totals.flows[f"flow:{ordinary}"].request_count == 1
    assert totals.providers["provider:example"].request_count == 7
    for result in (activity, totals):
        assert str(history["hidden"].flow_id) not in result.model_dump_json()
        assert "Withheld" not in result.model_dump_json()


def test_cost_links_and_aggregate_coverage(
    db_session: Session, history: dict[str, Any], test_user: models.User
) -> None:
    """Issue billing and work attribution keep the cost of unnamed contributors."""
    from preloop.services import issue_cost_rollup, work_item_cost

    account_id = test_user.account_id
    tracker = CRUDBase(models.Tracker).create(
        db_session,
        obj_in=dict(account_id=account_id, name="Sample", tracker_type="jira"),
    )
    rollup = crud.crud_issue_cost.get_or_create_rollup(
        db_session, account_id=account_id, tracker_id=tracker.id, issue_key="TEST-1"
    )
    for run in (history["hidden"], history["visible"]):
        crud.crud_issue_cost.upsert_fact(
            db_session,
            values=dict(
                account_id=account_id,
                execution_id=run.id,
                flow_id=run.flow_id,
                rollup_id=rollup.id,
                link="lifecycle",
                status="FAILED",
                start_time=NOW,
                estimated_cost=1.25,
                total_tokens=10,
                failure_category="timeout",
            ),
        )
    crud.crud_issue_cost.recompute_rollup(db_session, rollup_id=rollup.id)
    issue = issue_cost_rollup.build_report(
        db_session,
        account_id=account_id,
        include_execution_ids=True,
        include_failure_categories=True,
    )
    assert issue.issues[0].estimated_cost == 2.5
    assert issue.issues[0].run_count == 2
    assert issue.issues[0].failure_categories == {"timeout": 2}
    assert issue.issues[0].execution_ids == [history["visible"].id]
    assert sum(row.estimated_cost for row in issue.by_flow) == 2.5
    assert {row.id for row in issue.by_flow} == {None, history["visible"].flow_id}
    filtered = issue_cost_rollup.build_report(
        db_session, account_id=account_id, flow_id=history["hidden"].flow_id
    )
    assert filtered.flow_id is None
    assert filtered.issues[0].estimated_cost == 1.25
    details = issue_cost_rollup.list_issue_executions(
        db_session, account_id=account_id, rollup_id=rollup.id
    )
    assert details and [r.execution_id for r in details] == [history["visible"].id]
    work = work_item_cost.build_report(
        db_session, account_id=account_id, user=test_user, start=START, end=END
    )
    assert work.estimated_cost == 3.75
    assert [(row.label, row.estimated_cost) for row in work.groups[0].flows] == [
        ("Ordinary", 1.25)
    ]
    for result in (issue, work):
        assert str(history["hidden"].flow_id) not in result.model_dump_json()
        assert "Withheld" not in result.model_dump_json()


def test_linked_reports_and_inert_activity(
    db_session: Session, history: dict[str, Any], test_user: models.User
) -> None:
    """Tool and imported rows retain their totals and only ordinary links."""
    from preloop.models.crud.weekly_report_data import usage_snapshot

    account_id = test_user.account_id
    usage = crud.crud_api_usage
    for name in ("plain", "session"):
        session = history[name]
        usage.create(
            db_session,
            obj_in=dict(
                action_type=usage.IMPORTED_USAGE_ACTION_TYPE,
                account_id=account_id,
                endpoint="/import",
                method="POST",
                status_code=200,
                duration=0.1,
                runtime_session_id=session.id,
                conversation_id=name,
                cost_basis="estimated",
                estimated_cost=1.5,
                timestamp=NOW.replace(tzinfo=None)
                - timedelta(minutes=int(name == "plain")),
            ),
        )
        crud.crud_runtime_session_activity.create(
            db_session,
            obj_in=dict(
                account_id=account_id,
                runtime_session_id=session.id,
                timestamp=NOW,
                activity_type="tool_call",
                tool_name="create_issue",
                status="succeeded",
                flow_execution_id=history["hidden"].id if name == "session" else None,
            ),
        )
    filters: dict[str, Any] = dict(
        account_id=str(account_id), start_date=START, end_date=END
    )
    rows = usage.get_imported_usage_by_conversation(db_session, **filters, limit=1)
    assert [r["conversation_id"] for r in rows] == ["plain"]
    assert usage.get_imported_usage_summary(db_session, **filters)["event_count"] == 2
    summary = ModelGatewayUsageService(db_session).get_account_summary(
        account=history["account"], start_date=START, end_date=END, breakdowns={"tools"}
    )
    tool = summary.usage_by_tool[0]
    assert tool.invocation_count == 2
    assert [r.runtime_principal_id for r in tool.usage_by_agent] == ["plain"]
    window: dict[str, Any] = dict(account_id=account_id, start=START, end=END)
    snapshot = usage_snapshot(db_session, **window)
    assert snapshot["request_count"] == 7
    assert "Withheld" not in str(snapshot)
    assert [row["request_count"] for row in snapshot["flows"]] == [1]
    top = usage.list_top_sessions_by_cache_write(db_session, **window)
    assert [r["runtime_session_id"] for r in top] == [str(history["plain"].id)]


def test_cross_account_links(db_session: Session, history: dict[str, Any]) -> None:
    """Neither a foreign resource nor its name can grant access through a bad link."""
    other = crud.crud_account.create(
        db_session, obj_in={"organization_name": "Another"}
    )
    run = _run(db_session, other.id, "Foreign", 1)
    session = _session(
        db_session,
        account_id=other.id,
        session_source_type="custom",
        session_source_id="test",
        session_reference="Foreign",
        started_at=NOW,
    )
    for links in (
        dict(flow_id=run.flow_id),
        dict(flow_execution_id=run.id),
        dict(runtime_session_id=session.id),
    ):
        _usage(db_session, history["account"].id, 1, **links)
    _usage(db_session, other.id, 1, flow_id=run.flow_id, flow_execution_id=run.id)
    service = ModelGatewayUsageService(db_session)
    scope: dict[str, Any] = dict(start_date=START, end_date=END, session_limit=10)
    ours = service.get_account_summary(account=history["account"], **scope)
    assert (ours.total_requests, ours.total_sessions) == (10, 2)
    linked = service.get_account_summary(
        account=history["account"],
        **scope,
        breakdowns={"flows"},
        attributed_flows_only=True,
    )
    assert linked.usage_by_flow == [row for row in ours.usage_by_flow if row.flow_id]
    assert "Foreign" not in ours.model_dump_json()
    assert service.search_account_interactions(account=history["account"]).total == 2
    theirs = service.get_account_summary(account=other, **scope)
    assert (theirs.total_requests, theirs.total_sessions) == (1, 1)
    assert theirs.usage_by_session[0].flow_name == "Foreign"


def test_authorized_readers_share_safe_cached_pages(
    db_session: Session,
    history: dict[str, Any],
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A same-account reader gets ordinary details and a denial precedes cache hits."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from preloop.api.auth import get_current_active_user
    from preloop.api.endpoints import ai_models, cost
    from preloop.models.db.session import get_db_session
    from preloop.plugins import account_hooks

    peer = CRUDBase(models.User).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="peer",
            email="peer@example.com",
            is_active=True,
        ),
    )
    grant_permission(db_session, peer, "view_cost")
    grant_permission(db_session, peer, "view_ai_models")
    grant_permission(db_session, peer, "view_runtime_sessions")
    app = FastAPI()
    app.include_router(cost.router)
    app.include_router(ai_models.router)
    app.dependency_overrides[get_db_session] = lambda: db_session
    monkeypatch.setattr(cost, "_SUMMARY_CACHE", {})
    paths = ("/cost/summary", f"/ai-models/{history['model'].id}/summary")
    dates = dict(start_date=START.isoformat(), end_date=END.isoformat())
    app.dependency_overrides[get_current_active_user] = lambda: app.state.reader
    with TestClient(app) as client:
        for reader in (test_user, peer):
            app.state.reader = reader
            for path in paths:
                response = client.get(path, params=dates)
                assert response.status_code == 200
                assert response.json()["estimated_cost"] == 8.75
                assert len(response.json()["usage_by_session"]) == 2
                assert "Withheld" not in response.text
                assert str(history["hidden"].id) not in response.text
        assert len(cost._SUMMARY_CACHE) == 1
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision("deny"),
        )
        for path in paths:
            assert client.get(path, params=dates).status_code == 403
        assert not build_code_activity(db_session, user=peer, now=END).flows


def test_additional_runtime_links(db_session: Session, history: dict[str, Any]) -> None:
    """A separate association can make otherwise unmarked history private."""
    account = history["account"]
    for source in ("activity", "usage", "child", "principal"):
        session = _session(
            db_session,
            account_id=account.id,
            session_source_type="custom",
            session_source_id=source,
            started_at=NOW,
            parent_session_id=history["session"].id if source == "child" else None,
        )
        _usage(db_session, account.id, 1, runtime_session_id=session.id)
        if source == "activity":
            crud.crud_runtime_session_activity.create(
                db_session,
                obj_in=dict(
                    account_id=account.id,
                    runtime_session_id=session.id,
                    flow_execution_id=history["hidden"].id,
                    activity_type="model_call",
                    timestamp=NOW,
                ),
            )
        elif source == "usage":
            _usage(
                db_session,
                account.id,
                90,
                runtime_session_id=session.id,
                flow_id=history["hidden"].flow_id,
            )
        elif source == "principal":
            _usage(
                db_session,
                account.id,
                90,
                runtime_session_id=session.id,
                runtime_principal_type="flow_execution",
                runtime_principal_id=f"{str(history['hidden'].id).upper()}:client",
            )
    summary = ModelGatewayUsageService(db_session).get_account_summary(
        account=account, start_date=START, end_date=END, session_limit=5
    )
    assert summary.total_requests == 11
    assert summary.total_sessions == len(summary.usage_by_session) == 2


def test_fleet_keeps_model_evidence_and_scopes(
    db_session: Session, history: dict[str, Any], test_user: models.User
) -> None:
    """The model stays active even if all its calls lack a visible host."""
    from preloop.services.fleet_map import build_fleet_map

    model = CRUDBase(models.AIModel).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            name="Second",
            provider_name="example",
            model_identifier="second",
        ),
    )
    _usage(
        db_session,
        test_user.account_id,
        1,
        ai_model_id=model.id,
        flow_execution_id=history["hidden"].id,
    )
    graph = build_fleet_map(
        db_session, user=test_user, now=END, active_within_minutes=60
    )
    assert "model:second" in {node.id for node in graph.nodes}
    activity = build_code_activity(db_session, user=test_user, now=END)
    assert activity.flows[0].model_node_ids == ["model:sample"]
    assert str(history["hidden"].flow_id) not in graph.model_dump_json()
    scoped = build_fleet_usage(
        db_session, user=test_user, now=END, user_ids=[str(test_user.id)]
    )
    assert not scoped.flows
    assert not any(row.request_count for row in scoped.models.values())


def test_accounting_and_stored_search_documents(
    db_session: Session, history: dict[str, Any]
) -> None:
    """An unpriced request stays unknown and a covered call keeps its estimate."""
    from preloop.services.gateway_usage_export import export_gateway_usage

    account, run = history["account"], history["hidden"]
    missing = _usage(
        db_session, account.id, 1, flow_execution_id=run.id, estimated_cost=None
    )
    _usage(
        db_session,
        account.id,
        2,
        flow_id=run.flow_id,
        cost_source="subscription",
        estimated_cost=0.0,
        meta_data={"api_equivalent_cost": 4.5},
    )
    usage = crud.crud_api_usage
    totals = usage.get_gateway_usage_summary(
        db_session, account_id=str(account.id), start_date=START, end_date=END
    )
    assert (totals["request_count"], totals["estimated_cost"]) == (9, 8.75)
    assert (totals["unpriced_requests"], totals["unpriced_tokens"]) == (1, 10)
    assert (
        usage.get_subscription_absorbed_cost(
            db_session, account_id=account.id, start=START, end=END
        )
        == 4.5
    )
    exported = export_gateway_usage(
        db_session, account=account, start_date=START, end_date=END
    )
    records = list(csv.DictReader(io.StringIO(exported)))
    assert len(records) == 9
    costs = {row["id"]: row["estimated_cost"] for row in records}
    assert costs[str(missing.id)] == ""
    assert sum(float(value) for value in costs.values() if value) == 8.75
    assert str(run.id) not in exported and "Withheld" not in exported
    search = crud.crud_gateway_usage_search_document
    assert (
        search.search_account_documents(db_session, account_id=str(account.id))["total"]
        == 2
    )
    assert (
        search.get_by_api_usage_id(db_session, api_usage_id=str(missing.id)) is not None
    )


def test_ordinary_principal_with_similar_label(
    db_session: Session, history: dict[str, Any]
) -> None:
    """An ordinary execution retains its labels even when the words overlap."""
    account, run = history["account"], history["visible"]
    row = _usage(
        db_session,
        account.id,
        1,
        runtime_principal_type="flow_execution",
        runtime_principal_id=f"{str(run.id).upper()}-client",
        runtime_principal_name="Withheld",
    )
    page = ModelGatewayUsageService(db_session).search_account_interactions(
        account=account, query="Withheld", start_date=START, end_date=END
    )
    assert [item.api_usage_id for item in page.items] == [str(row.id)]


def test_cached_breakdown_tracks_resource_visibility(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same warm worker must not serve an obsolete identifying projection."""
    from preloop.api.endpoints import cost

    monkeypatch.setattr(cost, "_SUMMARY_CACHE", {})
    run = _run(db_session, test_user.account_id, "Example", 1)
    _usage(
        db_session,
        test_user.account_id,
        1,
        flow_id=run.flow_id,
        flow_execution_id=run.id,
    )

    def summary() -> Any:
        return cost._cached_cost_summary(
            db_session,
            account=test_user.account,
            start_date=START,
            end_date=END,
            runtime_principal_id=None,
            exclude_retries=False,
            include_breakdown=True,
            breakdown=None,
        )

    before = summary()
    assert [group.flow_execution_id for group in before.usage_by_session] == [
        str(run.id)
    ]
    _reserve(db_session, run.flow, monkeypatch)
    after = summary()
    assert after.estimated_cost == before.estimated_cost == 1.25
    assert not after.usage_by_session
    assert str(run.flow_id) not in after.model_dump_json()


def test_search_lookahead_limits_history_to_ordered_candidates(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Hidden hits can exhaust a probe without filling the visible page."""
    search = crud.crud_gateway_usage_search_document.search_account_documents
    account_id = str(history["account"].id)
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        page = search(db_session, account_id=account_id, include_total=False, limit=1)
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert page["has_more"] and page["total"] is None
    assert [row["api_usage_id"] for row in page["items"]] == [str(history["first"].id)]
    assert "gateway_candidates" in statements[0].split("LIMIT")[0]
    assert "JOIN LATERAL" in statements[0]
    assert "api_usage.id = gateway_candidates.id" in statements[0]

    assert "api_usage.runtime_session_id = runtime_session.id" in statements[0]

    last = search(
        db_session, account_id=account_id, include_total=False, limit=1, offset=1
    )
    assert not last["has_more"]
    assert [row["api_usage_id"] for row in last["items"]] == [str(history["second"].id)]
    denied = search(
        db_session,
        account_id=account_id,
        include_total=False,
        limit=1,
        session_scope=ModelSessionScope(allowed=False),
    )
    assert denied["items"] == [] and not denied["has_more"]


def test_inventory_flow_selection_keeps_all_age_vetoes(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Only the unattributed group is omitted, including for mixed sessions."""
    db = db_session
    account = history["account"]
    service = ModelGatewayUsageService(db)
    args: dict[str, Any] = dict(
        account=account, start_date=START, end_date=END, breakdowns={"flows"}
    )
    plain = history["plain"].id
    _usage(
        db, account.id, 5, flow_id=history["visible"].flow_id, runtime_session_id=plain
    )
    full = service.get_account_summary(**args)
    assert any(row.flow_id is None for row in full.usage_by_flow)
    linked = service.get_account_summary(**args, attributed_flows_only=True)
    assert linked.usage_by_flow == [row for row in full.usage_by_flow if row.flow_id]
    assert [row.request_count for row in linked.usage_by_flow] == [2]
    assert linked.model_dump(exclude={"usage_by_flow"}) == full.model_dump(
        exclude={"usage_by_flow"}
    )

    # No flow_id and outside the report, but still a veto for a named flow.
    _usage(
        db,
        account.id,
        120,
        flow_execution_id=history["hidden"].id,
        runtime_session_id=plain,
    )
    restricted = service.get_account_summary(**args, attributed_flows_only=True)
    assert [row.request_count for row in restricted.usage_by_flow] == [1]


def test_inventory_veto_looks_up_history_by_ancestor(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Probe only named candidates without a primary-key join for linked rows."""
    db = db_session
    account_id = str(history["account"].id)
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        rows = crud.crud_api_usage.get_gateway_usage_by_flow(
            db,
            account_id=account_id,
            start_date=START,
            end_date=END,
            limit=None,
            attributed_flows_only=True,
        )
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert [row["request_count"] for row in rows] == [1]
    (statement,) = statements
    assert "api_usage.runtime_session_id = runtime_session.id" in statement
    assert "CASE WHEN (api_usage.runtime_session_id IS NULL)" in statement


def test_named_fleet_gateway_edges_keep_history_before_the_cap(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Exclude unusable edges before the cap and retain older ancestor vetoes."""
    account_id = history["account"].id
    plain = history["plain"]
    args: dict[str, Any] = dict(account_id=account_id, since=START, until=END)
    _usage(db_session, account_id, 0, ai_model_id=history["model"].id)
    _usage(db_session, account_id, 0, flow_id=history["visible"].flow_id)
    _usage(
        db_session,
        account_id,
        2,
        runtime_session_id=plain.id,
        flow_execution_id=history["visible"].id,
        ai_model_id=history["model"].id,
    )
    (ordinary,) = fleet_activity.gateway_edges(db_session, **args, limit=1)
    assert ordinary.flow_id == history["visible"].flow_id
    assert ordinary.ai_model_id == history["model"].id
    assert ordinary.requests == 2

    _usage(
        db_session,
        account_id,
        120,
        runtime_session_id=plain.id,
        flow_execution_id=history["hidden"].id,
    )
    (remaining,) = fleet_activity.gateway_edges(db_session, **args, limit=1)
    assert remaining.flow_id == ordinary.flow_id and remaining.requests == 1
    all_edges = fleet_activity.gateway_edges(
        db_session, **args, limit=100, named_flows=False
    )
    assert sum(row.requests for row in all_edges) == 10


def test_fleet_identity_reads_defer_configuration(
    db_session: Session, history: dict[str, Any]
) -> None:
    """Map labels and flow authorization do not require encrypted webhook values."""
    from sqlalchemy import inspect

    from preloop.models.crud import fleet_map

    account_id = str(history["account"].id)
    flow = history["visible"].flow
    model = history["model"]
    flow_id, model_id = str(flow.id), model.id
    db_session.expunge(flow)
    db_session.expunge(model)

    (host,) = fleet_activity.flows_by_ids(
        db_session, account_id=account_id, flow_ids={flow_id}
    )
    assert "webhook_config" in inspect(host).unloaded
    (label,) = fleet_map.models_by_id(
        db_session, account_id=account_id, model_ids={model_id}
    )
    assert set(inspect(label).dict) - {"_sa_instance_state"} == {
        "id",
        "model_identifier",
        "name",
    }

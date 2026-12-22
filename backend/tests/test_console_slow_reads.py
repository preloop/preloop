"""Subscription, attribution, model directory and flow list reads.

Each read is compared with the query it replaced, kept here as the reference,
on receipts in every price and visibility state. The plan checks pin why the
new form is cheaper: a stored request document is read once, or not at all.
"""

from datetime import datetime, timedelta
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Float, case, cast, event, func, select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage, crud_flow_execution
from preloop.models.crud.api_usage import (
    ModelSessionScope,
    _cost_visibility,
    cache_split_columns,
    exclude_customer_overhead_condition,
    gateway_action_condition,
)
from preloop.models.models.flow_execution import TRIGGER_SUBJECT_KEY
from preloop.services.shared_read import InFlight
from tests.test_console_large_account_reads import (
    NOW,
    _nodes,
    _only_index,
    _plans,
    _receipt,
    large_table_costs,  # noqa: F401
    shared_receipts,  # noqa: F401
)

WINDOW: dict[str, Any] = dict(
    start_date=(NOW - timedelta(days=30)).replace(tzinfo=None),
    end_date=NOW.replace(tzinfo=None),
)
ALL: dict[str, Any] = dict(runtime_principal_id=None, exclude_retries=False)


def _subscription_reference(db: Session, account_id: Any) -> dict[str, Any]:
    """The previous aggregate, which looked into each document five times."""
    usage = models.ApiUsage
    equivalent = usage.meta_data["api_equivalent_cost"]
    covered = func.jsonb_typeof(equivalent) == "number"
    row = db.execute(
        select(
            func.count(usage.id).label("request_count"),
            func.sum(usage.prompt_tokens).label("prompt_tokens"),
            func.sum(usage.completion_tokens).label("completion_tokens"),
            func.sum(usage.total_tokens).label("total_tokens"),
            func.sum(case((covered, 1), else_=0)).label("coverage_rows"),
            func.sum(case((covered, cast(equivalent.astext, Float)))).label(
                "api_equivalent_cost"
            ),
        ).where(
            gateway_action_condition(),
            usage.account_id == account_id,
            usage.cost_source == "subscription",
            exclude_customer_overhead_condition(),
            usage.timestamp >= WINDOW["start_date"],
            usage.timestamp < WINDOW["end_date"],
        )
    ).one()
    return dict(row._mapping)


def _subscription_receipts(db: Session, user: models.User, other: Any) -> None:
    """Every form of stored metadata, most of them without an estimate."""
    fields = dict(cost_source="subscription", estimated_cost=0)
    documents: list[Any] = [
        {"api_equivalent_cost": 1.25},
        {"api_equivalent_cost": 0},
        {"api_equivalent_cost": 2, "purpose": "chat", "request": "x" * 9000},
        {"api_equivalent_cost": "3.5"},
        {"api_equivalent_cost": None},
        {"api_equivalent_cost": {"value": 4}},
        {},
        None,
        {"api_equivalent_cost": 100, "purpose": "replay_validation"},
        {"api_equivalent_cost": 200, "purpose": "governance_review"},
        {"api_equivalent_cost": 300, "purpose": "governance_later"},
    ]
    for i, document in enumerate(documents):
        _receipt(db, user.account_id, 10 + i, meta_data=document, **fields)
    db.flush()
    # Legacy non-object documents hold no key, whatever text they contain.
    for i, raw in enumerate(
        ("null", '"purpose"', "7", '["purpose"]', '[{"api_equivalent_cost": 5}]')
    ):
        row = _receipt(db, user.account_id, 40 + i, **fields)
        db.flush()
        db.execute(
            text("UPDATE api_usage SET meta_data = CAST(:raw AS jsonb) WHERE id = :id"),
            {"raw": raw, "id": row.id},
        )
    retry = {"api_equivalent_cost": 0.5}
    _receipt(db, user.account_id, 50, is_retry=True, meta_data=retry, **fields)
    _receipt(db, other, 51, meta_data={"api_equivalent_cost": 1000}, **fields)
    _receipt(db, user.account_id, 60, meta_data={"api_equivalent_cost": 9})
    db.flush()


def _summary(db: Session, account_id: Any, **filters: Any) -> dict[str, Any]:
    return crud_api_usage.get_subscription_usage_summary(
        db,
        account_id=account_id,
        start=WINDOW["start_date"],
        end=WINDOW["end_date"],
        **filters,
    )


def test_subscription_totals_match_for_every_stored_document(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Reading each document once keeps every count, sum and exclusion."""
    account = test_viewer_user.account_id
    _subscription_receipts(db_session, test_viewer_user, test_user.account_id)
    got = _summary(db_session, account)
    assert got == _subscription_reference(db_session, account)
    # 11 documents less three overhead purposes, five legacy ones, one retry.
    assert got["request_count"] == 14
    assert got["coverage_rows"] == 4
    assert got["api_equivalent_cost"] == pytest.approx(3.75)
    assert _summary(db_session, account, exclude_retries=True)["request_count"] == 13
    assert _summary(db_session, account, runtime_principal_id="none") == {
        "request_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "coverage_rows": 0,
        "api_equivalent_cost": 0.0,
    }


def test_subscription_reads_each_document_once(
    db_session: Session,
    test_viewer_user: models.User,
    large_table_costs: None,  # noqa: F811
) -> None:
    """Each expression on ``meta_data`` reads the whole stored value again."""
    _only_index(db_session, "api_usage", "ix_api_usage_gateway_subscription")
    captured: list[str] = []
    connection = db_session.connection()

    def capture(c: Any, cur: Any, sql: str, params: Any, ctx: Any, many: bool) -> None:
        plan = c.exec_driver_sql("EXPLAIN (VERBOSE) " + sql, params).scalars().all()
        captured.append("\n".join(plan))

    event.listen(connection, "before_cursor_execute", capture, once=True)
    _summary(db_session, test_viewer_user.account_id)
    (plan,) = captured
    assert plan.count("api_usage.meta_data") == 1, plan
    assert "ix_api_usage_gateway_subscription" in plan


def _attribution_reference(
    db: Session, account_id: Any, scope: ModelSessionScope | None, **filters: Any
) -> dict[tuple[Any, ...], tuple[Any, ...]]:
    """The previous grouping, with the visibility check on each receipt."""
    usage = models.ApiUsage
    window = crud_api_usage._cost_filters(
        account_id=account_id, **{**WINDOW, **ALL, **filters}
    )
    visible = _cost_visibility(account_id, window, scope).label("identifiable")
    links = [
        case((usage.flow_id.is_(None), column)).label(column.key)
        for column in (
            usage.runtime_session_id,
            usage.runtime_principal_type,
            usage.runtime_principal_id,
        )
    ]
    keys = [usage.flow_id, visible, *links]
    rows = db.execute(
        select(
            *keys,
            func.max(usage.runtime_principal_name),
            func.count(),
            func.sum(usage.prompt_tokens),
            func.sum(usage.completion_tokens),
            func.sum(usage.total_tokens),
            func.sum(usage.estimated_cost),
            *cache_split_columns(),
        )
        .where(*window)
        .group_by(*keys)
    ).all()
    return {tuple(row[:5]): tuple(row[5:]) for row in rows}


def _expected_groups(reference: dict[tuple[Any, ...], tuple[Any, ...]]) -> Any:
    """Fold the reference into flow, principal and Other totals."""
    groups: dict[str, list[float]] = {}
    for (flow, visible, _session, kind, principal), row in reference.items():
        name = "other"
        if visible and flow:
            name = f"flow:{flow}"
        elif visible and kind and principal and row[0]:
            name = f"principal:{kind}/{principal}"
        total = groups.setdefault(name, [0.0] * 5)
        for i, value in enumerate(row[1:6]):
            total[i] += float(value or 0)
    return groups


@pytest.fixture
def attributed(
    db_session: Session,
    shared_receipts: dict[str, Any],  # noqa: F811
    test_viewer_user: models.User,
) -> dict[str, Any]:
    """Add unlinked, retried and overhead receipts to the shared ones."""
    account = shared_receipts["account"]
    named = dict(runtime_principal_type="custom", runtime_principal_name="Solo")
    _receipt(db_session, account, 95, runtime_principal_id="solo", **named)
    _receipt(
        db_session,
        account,
        96,
        runtime_principal_id="solo",
        cache_read_tokens=3,
        is_retry=True,
        **named,
    )
    for i, purpose in enumerate(("replay_validation", "governance_review")):
        _receipt(db_session, account, 97 + i, meta_data={"purpose": purpose})
    _receipt(db_session, account, 99, flow_id=shared_receipts["flow"])
    db_session.flush()
    return dict(shared_receipts, user=test_viewer_user.id)


@pytest.mark.parametrize("reader", ["account", "no sessions", "another member"])
@pytest.mark.parametrize("exclude_retries", [False, True])
def test_attribution_matches_the_receipt_by_receipt_read(
    db_session: Session,
    attributed: dict[str, Any],
    reader: str,
    exclude_retries: bool,
) -> None:
    """Slices keep each total, and hide the same work from the same reader."""
    scope = {
        "account": None,
        "no sessions": ModelSessionScope(allowed=False),
        "another member": ModelSessionScope(allowed=True, owner_user_id=uuid4()),
    }[reader]
    account = str(attributed["account"])
    options = {**WINDOW, **ALL, "exclude_retries": exclude_retries}
    rows = crud_api_usage.get_cost_attribution(
        db_session, account_id=account, session_scope=scope, **options
    )
    got = {
        row["key"]: [
            row["request_count"],
            row["prompt_tokens"],
            row["completion_tokens"],
            row["total_tokens"],
            row["estimated_cost"],
        ]
        for row in rows
    }
    reference = _expected_groups(
        _attribution_reference(
            db_session, account, scope, exclude_retries=exclude_retries
        )
    )
    assert sorted(got.values()) == [
        pytest.approx(v) for v in sorted(reference.values())
    ]
    assert all(
        isinstance(row[key], int)
        for row in rows
        for key in ("request_count", "total_tokens", "cache_read_tokens")
    )
    # Hidden work is still charged, but only ever as Other.
    assert got["other"][0] > 0
    assert ("Example" in {row["name"] for row in rows}) == (reader == "account")
    solo = [row for row in rows if row["name"] == "Solo"]
    assert solo and solo[0]["cache_read_tokens"] == (0 if exclude_retries else 3)


@pytest.mark.parametrize(
    "covering", ["ix_api_usage_customer_flow_totals", "ix_api_usage_spend_groups"]
)
def test_attribution_reads_receipts_from_covering_indexes(
    db_session: Session,
    attributed: dict[str, Any],
    large_table_costs: None,  # noqa: F811
    covering: str,
) -> None:
    """Each half of the read finds all its columns in its own index.

    With both present the planner is free to swap them on a few test rows, so
    each is checked alone, without the primary key as a third way in.
    """
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    db_session.execute(
        text("ALTER TABLE api_usage DROP CONSTRAINT api_usage_pkey CASCADE")
    )
    _only_index(db_session, "api_usage", covering)
    plans = _plans(
        db_session,
        lambda: crud_api_usage.get_cost_attribution(
            db_session, account_id=str(attributed["account"]), **WINDOW, **ALL
        ),
    )
    scans = {
        (node.get("Index Name"), node["Node Type"])
        for plan in plans
        for node in _nodes(plan)
        if node.get("Relation Name") == "api_usage"
    }
    assert (covering, "Index Only Scan") in scans, scans


def test_attribution_without_retries_reads_each_receipt_once(
    db_session: Session, attributed: dict[str, Any]
) -> None:
    """No covering index holds the retry flag, so two scans would be waste."""
    db_session.execute(text("SET LOCAL enable_indexonlyscan = off"))

    def scans(exclude_retries: bool) -> int:
        """Count the plan nodes that read the receipts of the window."""
        found: list[str] = []
        connection = db_session.connection()

        def capture(c: Any, _: Any, sql: str, params: Any, *rest: Any) -> None:
            if "principal_name" in sql and not sql.startswith("EXPLAIN"):
                rows = c.exec_driver_sql("EXPLAIN (VERBOSE) " + sql, params)
                found.extend(rows.scalars().all())

        event.listen(connection, "before_cursor_execute", capture)
        try:
            crud_api_usage.get_cost_attribution(
                db_session,
                account_id=str(attributed["account"]),
                **WINDOW,
                runtime_principal_id=None,
                exclude_retries=exclude_retries,
            )
        finally:
            event.remove(connection, "before_cursor_execute", capture)
        # Each read of the window filters on its start, whatever the plan is.
        nodes = "\n".join(found).split("->")
        return sum(
            " on public.api_usage" in node and 'timestamp" >= ' in node
            for node in nodes
        )

    # The visibility check reads the sessions of the window in both cases.
    assert (scans(False), scans(True)) == (3, 2)


@pytest.fixture
def flows_with_runs(
    db_session: Session,
    shared_receipts: dict[str, Any],  # noqa: F811
) -> SimpleNamespace:
    """A flow with a tied last start, one with skips only, one that never ran."""
    db = db_session
    account = shared_receipts["account"]
    ran = db.get(models.Flow, shared_receipts["flow"])
    assert ran is not None
    db.delete(db.get(models.FlowExecution, shared_receipts["run"]))
    flows = [ran]
    for name in ("skips", "never"):
        flow = models.Flow(
            name=name,
            account_id=account,
            prompt_template="x",
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        )
        db.add(flow)
        flows.append(flow)
    db.flush()

    def run(flow: models.Flow, days: float, status: str, **details: Any) -> Any:
        start = (NOW - timedelta(days=days)).replace(tzinfo=None)
        row = models.FlowExecution(
            flow_id=flow.id,
            status=status,
            start_time=start,
            end_time=start,
            trigger_event_details=details,
        )
        db.add(row)
        db.flush()
        return row

    run(ran, 40, "FAILED")
    run(ran, 3, "FAILED", **{TRIGGER_SUBJECT_KEY: {"text": "older"}})
    tied = [
        run(
            ran,
            1,
            status,
            **{TRIGGER_SUBJECT_KEY: {"text": status, "url": "https://example.com/1"}},
        )
        for status in ("SUCCEEDED", "FAILED")
    ]
    skipped = run(flows[1], 2, "SKIPPED", payload={"precheck": {"skip_count": 4}})
    last = max(tied, key=lambda row: row.id)
    return SimpleNamespace(
        ran=ran, skips=flows[1], never=flows[2], last=last, skipped=skipped
    )


def test_last_run_of_each_flow_is_one_index_probe(
    db_session: Session,
    flows_with_runs: SimpleNamespace,
    large_table_costs: None,  # noqa: F811
) -> None:
    """The newest run, ties by id, without reading the flow's other payloads."""
    case_ = flows_with_runs
    ids = [case_.ran.id, case_.skips.id, case_.never.id]
    runs = crud_flow_execution.get_last_runs_for_flows(db_session, ids)
    assert set(runs) == {str(case_.ran.id), str(case_.skips.id)}
    last = runs[str(case_.ran.id)]
    assert last["id"] == str(case_.last.id)
    assert last["trigger_subject"] == case_.last.status
    assert last["trigger_subject_url"] == "https://example.com/1"
    assert last["trigger_subject_ci"] is None
    assert runs[str(case_.skips.id)]["id"] == str(case_.skipped.id)
    # The console passes ids; other callers pass their text form.
    assert runs == crud_flow_execution.get_last_runs_for_flows(
        db_session, [str(i) for i in ids]
    )
    _only_index(db_session, "flow_execution", "ix_flow_execution_flow_start_id")
    (plan,) = _plans(
        db_session,
        lambda: crud_flow_execution.get_last_runs_for_flows(db_session, ids),
    )
    scans = [n for n in _nodes(plan) if n.get("Relation Name") == "flow_execution"]
    assert [n["Index Name"] for n in scans] == ["ix_flow_execution_flow_start_id"]
    assert not [n for n in _nodes(plan) if n["Node Type"] in ("Sort", "Unique")]


def test_window_counts_come_from_the_lifetime_scan(
    db_session: Session, flows_with_runs: SimpleNamespace
) -> None:
    """One read of the runs answers both periods; a skip is not a run."""
    case_ = flows_with_runs
    ids = [case_.ran.id, case_.skips.id, case_.never.id]
    stats: list[Any] = []
    plans = _plans(
        db_session,
        lambda: stats.extend(
            crud_flow_execution.get_execution_stats_for_flows(
                db_session,
                ids,
                start_date=WINDOW["start_date"],
                include_lifetime_usage=False,
            )
        ),
    )
    # Runs, skips and window spend.
    assert len(plans) == 3
    by_flow = {row.flow_id: row for row in stats}
    assert set(by_flow) == {case_.ran.id, case_.skips.id}
    ran, skips = by_flow[case_.ran.id], by_flow[case_.skips.id]
    assert (ran.lifetime_runs, ran.lifetime_failed) == (4, 3)
    assert (ran.runs, ran.failed) == (3, 2)
    assert ran.last_run_at == case_.last.start_time
    assert (skips.total_execs, skips.lifetime_runs, skips.runs) == (1, 0, 0)
    assert skips.last_run_at is None and skips.skipped_count == 4


def test_concurrent_readers_share_only_a_running_read() -> None:
    """A finished or failed read is never handed to a later caller."""
    shared: InFlight[int] = InFlight()
    entered, release = Event(), Event()
    calls: list[str] = []
    results: list[Any] = []

    def load() -> int:
        calls.append("first")
        entered.set()
        assert release.wait(10)
        return 1

    owner = Thread(target=lambda: results.append(shared.read("a", load)))
    owner.start()
    assert entered.wait(10)
    # Another key (another account, model set or window) reads for itself.
    assert shared.read("b", lambda: 2) == 2
    running = shared._running["a"]
    joined = Event()
    original = running.result

    def result(timeout: float | None = None) -> int:
        joined.set()
        return original(timeout)

    running.result = result  # type: ignore[method-assign]
    waiter = Thread(target=lambda: results.append(shared.read("a", lambda: 99)))
    waiter.start()
    assert joined.wait(10)
    release.set()
    owner.join(10)
    waiter.join(10)
    assert results == [1, 1] and calls == ["first"]
    assert shared.read("a", lambda: 3) == 3

    def fail() -> int:
        raise ValueError("read failed")

    with pytest.raises(ValueError, match="read failed"):
        shared.read("a", fail)
    assert shared.read("a", lambda: 4) == 4
    assert not shared._running


def test_directory_shares_usage_by_visible_models_and_window(
    client: Any, db_session: Session, test_user: models.User, monkeypatch: Any
) -> None:
    """The key carries the account, the models this reader sees and the dates."""
    from preloop.api.endpoints import ai_models
    from tests.endpoints.test_model_directory import PATH, register

    hidden = register(db_session, test_user, "hidden")
    visible = register(db_session, test_user, "visible")
    keys: list[Any] = []
    read = ai_models._DIRECTORY_USAGE.read

    def spy(key: Any, load: Any) -> Any:
        keys.append(key)
        return read(key, load)

    monkeypatch.setattr(ai_models._DIRECTORY_USAGE, "read", spy)
    window = "?start_date=2026-01-01T00:00:00Z&end_date=2026-01-31T00:00:00Z"
    assert client.get(PATH + window).status_code == 200
    assert client.get(PATH + window + "&count_only=true").status_code == 200
    monkeypatch.setattr(
        "preloop.plugins.account_hooks.filter_viewable",
        lambda _db, _user, _kind, items: [m for m in items if m.id != hidden.id],
    )
    assert client.get(PATH + window).status_code == 200
    assert keys[0] == keys[1] != keys[2]
    assert keys[0][0] == str(test_user.account_id)
    assert set(keys[0][1]) == {str(hidden.id), str(visible.id)}
    assert keys[2][1] == (str(visible.id),)
    assert datetime(2026, 1, 1) == keys[0][2].replace(tzinfo=None)

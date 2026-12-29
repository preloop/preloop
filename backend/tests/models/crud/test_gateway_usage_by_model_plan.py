"""The customer gateway aggregates can use covering indexes in any plan.

``GET /ai-models/overview`` aggregates a 30-day window per model through
``get_gateway_usage_by_model``. ``ix_api_usage_customer_totals`` covers every
column it reads, but PostgreSQL only uses a partial index whose predicate it
can prove from the query's constants. psycopg prepares a statement after a few
executions, and a generic prepared plan sees bound parameters, not constants:
with ``action_type = $1`` and ``meta_data ->> $2 <> $3`` the covering index is
unusable and every request reads the heap. The assertion is the plan.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage
from preloop.models.crud.base import CRUDBase

COVERING = ("ix_api_usage_customer_totals", "ix_api_usage_customer_model_totals")
FLOW_INDEX = "ix_api_usage_customer_flow_totals"
SESSION_INDEX = "ix_api_usage_runtime_session_id"
HISTORY_INDEXES = {
    "ix_api_usage_flow_id": "flow_id",
    "ix_api_usage_flow_execution_id": "flow_execution_id",
    "ix_api_usage_run_principal": "account_id",
}
ACCOUNT = "00000000-0000-0000-0000-0000000000a1"
MODELS = [f"00000000-0000-0000-0000-0000000000b{n}" for n in range(3)]


def _captured_select(
    db_session: Session,
    method: str = "get_gateway_usage_by_model",
    *,
    expected_count: int | None = None,
    **kwargs: Any,
) -> tuple[str, dict[str, Any]]:
    """Capture the executed aggregate including any leading visibility CTEs."""
    statements: list[tuple[str, dict[str, Any]]] = []

    def _record(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: dict[str, Any],
        context: Any,
        executemany: bool,
    ) -> None:
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append((statement, parameters))

    bind = db_session.get_bind()
    end = datetime.now(timezone.utc)
    event.listen(bind, "before_cursor_execute", _record)
    try:
        getattr(crud_api_usage, method)(
            db_session,
            account_id=ACCOUNT,
            **(
                {"start": end - timedelta(days=30), "end": end}
                if method == "get_subscription_usage_summary"
                else {"start_date": end - timedelta(days=30), "end_date": end}
            ),
            **kwargs,
        )
    finally:
        event.remove(bind, "before_cursor_execute", _record)
    assert statements, "aggregate was not issued"
    if expected_count is not None:
        assert len(statements) == expected_count
    return statements[0]


def _generic_sql(statement: str, parameters: dict[str, Any]) -> str:
    """Number every driver bind, keeping casts and reusing repeated names.

    This includes JSON keys, principal markers and expanded suffix lists.
    Only literals already in the executed query may inform the generic plan.
    """
    numbers: dict[str, int] = {}
    # psycopg2 leaves both arms of these counts untyped. PostgreSQL resolves
    # that CASE to text before applying SUM. One integer arm types both.
    count_flags = {
        then_name
        for then_name, else_name in re.findall(
            r"\bTHEN %\(([^)]+)\)s ELSE %\(([^)]+)\)s END\b", statement
        )
        if type(parameters[then_name]) is int and type(parameters[else_name]) is int
    }

    def _placeholder(match: re.Match[str]) -> str:
        name = match.group(1)
        number = numbers.setdefault(name, len(numbers) + 1)
        if name in count_flags:
            return f"${number}::INTEGER"
        return f"${number}"

    generic = re.sub(r"%\(([^)]+)\)s", _placeholder, statement)
    assert numbers.keys() == parameters.keys()
    assert any(name.startswith("account_id") for name in numbers), numbers
    assert any(name.startswith("timestamp") for name in numbers), numbers
    return generic


def _isolate_indexes(db_session: Session, keep: tuple[str, ...]) -> None:
    """Test eligibility independently of cost. The fixture rolls this back."""
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    db_session.execute(
        text(
            """
            UPDATE pg_index AS i SET indisvalid = false
            FROM pg_class AS c
            WHERE c.oid = i.indexrelid
              AND i.indrelid = 'api_usage'::regclass
              AND NOT (c.relname = ANY(:keep))
            """
        ),
        {"keep": list(keep)},
    )


def _generic_plan(
    db_session: Session, statement: str, parameters: dict[str, Any]
) -> str:
    """Explain a generic prepared plan with only the selected indexes available."""
    generic = _generic_sql(statement, parameters)
    _isolate_indexes(db_session, COVERING)
    rows = db_session.connection().exec_driver_sql("EXPLAIN (GENERIC_PLAN) " + generic)
    return "\n".join(row[0] for row in rows)


def _prepare_flow_usage(db_session: Session) -> None:
    """Give the generic plan its own usage statistics and the real indexes.

    With all-null session statistics the history index can look cheaper for
    the candidate scan. Copy the valid index definitions so all reads
    use the same data, independent of earlier tests and index bloat.
    """
    keep = (FLOW_INDEX, "api_usage_pkey", SESSION_INDEX, *HISTORY_INDEXES)
    indexes = db_session.execute(
        text(
            """
            SELECT c.relnamespace::regnamespace::text, pg_get_indexdef(c.oid)
            FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE i.indrelid = 'api_usage'::regclass AND c.relname = ANY(:keep)
              AND i.indisvalid AND i.indisready
            """
        ),
        {"keep": list(keep)},
    ).all()
    assert len(indexes) == len(keep)
    connection = db_session.connection()
    connection.exec_driver_sql(
        "CREATE TEMP TABLE api_usage (LIKE api_usage INCLUDING DEFAULTS) ON COMMIT DROP"
    )
    assert db_session.scalar(
        text("SELECT 'api_usage'::regclass = 'pg_temp.api_usage'::regclass")
    )
    for schema, definition in indexes:
        source = f" ON {schema}.api_usage "
        assert source in definition
        connection.exec_driver_sql(
            definition.replace(source, " ON pg_temp.api_usage ", 1)
        )

    # Interleave daily requests for eight accounts across 90 days. Every
    # seventh request has a session, both inside and outside the 30-day window.
    now = datetime.now(timezone.utc)
    first_account = UUID(ACCOUNT).int
    crud_api_usage.create_many(
        db_session,
        rows=[
            dict(
                id=UUID(int=n),
                account_id=UUID(int=first_account + n % 8),
                runtime_session_id=UUID(int=1000 + n) if n % 7 == 0 else None,
                action_type="model_gateway" if n % 5 else "api_request",
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                timestamp=now - timedelta(hours=3 * n),
            )
            for n in range(1, 90 * 8 + 1)
        ],
    )
    connection.exec_driver_sql("ANALYZE pg_temp.api_usage")


def _nodes(plan: dict[str, Any], *, subplans: bool = True) -> Iterator[dict[str, Any]]:
    """Walk a PostgreSQL JSON plan, optionally following only data inputs."""
    yield plan
    for child in plan.get("Plans", []):
        if subplans or child["Parent Relationship"] not in ("InitPlan", "SubPlan"):
            yield from _nodes(child, subplans=subplans)


def _usage_scans(
    node: dict[str, Any], filters: str = ""
) -> Iterator[tuple[dict[str, Any], str]]:
    """Pair each usage scan with filters on its own input path.

    A lateral lookup filters the account and session above the index scan.
    Never borrow predicates across a join, union or independent subplan.
    """
    filters += " " + node.get("Filter", "")
    if node.get("Relation Name") == "api_usage":
        yield node, filters
    children = node.get("Plans", [])
    for child in children:
        own_input = len(children) == 1 and child["Parent Relationship"] in (
            "Outer",
            "Subquery",
        )
        yield from _usage_scans(child, filters if own_input else "")


def _assert_history_scan(history: dict[str, Any], filters: str) -> str:
    """Require a keyed flow, execution or sparse principal lookup."""
    if history["Node Type"] == "Bitmap Heap Scan":
        inputs = [
            child
            for child in history["Plans"]
            if child["Parent Relationship"] not in ("InitPlan", "SubPlan")
        ]
        assert len(inputs) == 1, history
        index = inputs[0]
        assert index["Node Type"] == "Bitmap Index Scan"
        assert history.get("Recheck Cond") == index.get("Index Cond"), history
    else:
        assert history["Node Type"] in ("Index Scan", "Index Only Scan"), history
        index = history
    name = index["Index Name"]
    assert name in HISTORY_INDEXES, index
    key = HISTORY_INDEXES[name]
    condition = index.get("Index Cond", "")
    assert re.search(rf"\b{key} = ", condition), index
    if key != "account_id":
        # The partial principal index already excludes null sessions.
        assert "account_id =" in filters, filters
        assert "runtime_session_id IS NOT NULL" in filters, filters
    return name


def _flow_scans(plan: dict[str, Any]) -> dict[str, Any]:
    """Check candidate and history reads and return the grouped window."""
    (group,) = (
        node
        for node in _nodes(plan, subplans=False)
        if node["Node Type"] == "Aggregate"
        and "api_usage.flow_id" in node.get("Group Key", [])
    )
    (window,) = (
        node
        for node in _nodes(group, subplans=False)
        if node.get("Relation Name") == "api_usage"
    )
    # Resolve candidate sessions from the same customer window. Only the
    # private-host history walk is gated on having a reserved flow.
    recursive = [
        node for node in _nodes(plan) if node["Node Type"] == "Recursive Union"
    ]
    reads = [scan for tree in recursive for scan in _usage_scans(tree)]
    (candidates,) = [
        node
        for node, filters in reads
        if "timestamp" in node.get("Index Cond", "") + filters
    ]
    history = [(node, filters) for node, filters in reads if node is not candidates]
    assert history
    if "Actual Loops" in plan:
        # Even a tiny table may get a different plan. With no reserved
        # flows, none of the history branches may touch a single receipt.
        for node, _ in history:
            assert node["Actual Loops"] == 0, node
    else:
        indexes = {_assert_history_scan(node, filters) for node, filters in history}
        assert indexes == HISTORY_INDEXES.keys(), indexes

    # Only the session conflict check and original receipt key remain.
    accounted = {id(node) for node, _ in reads} | {id(window)}
    probes = [
        node
        for node in _nodes(plan)
        if node.get("Relation Name") == "api_usage" and id(node) not in accounted
    ]
    assert len(probes) == 2
    if "Actual Loops" not in plan:
        assert candidates["Node Type"] == "Index Only Scan"
        assert candidates["Index Name"] == FLOW_INDEX
        assert candidates["Index Cond"] == window["Index Cond"]
        checks = {n["Index Name"]: n for n in probes}
        assert "id = api_usage.id" in checks["api_usage_pkey"]["Index Cond"]
        conflict = checks[SESSION_INDEX]
        assert "runtime_session_id =" in conflict["Index Cond"]
        for node in probes:
            assert "account_id =" in node["Filter"]
        assert "api_key_id" in conflict["Filter"]
        assert any(
            n.get("Relation Name") == "api_key"
            for n in _nodes(checks["api_usage_pkey"])
        )
    else:
        assert candidates["Actual Loops"] == candidates["Actual Rows"] == 1
        assert all(node["Actual Loops"] == 1 for node in probes)
    return window


def test_history_requires_a_bound_on_every_index_scan() -> None:
    """A filter, sibling subplan or recheck alone cannot bound the index."""
    filters = "(account_id = $1) AND (runtime_session_id IS NOT NULL)"
    flow = {
        "Node Type": "Index Scan",
        "Relation Name": "api_usage",
        "Index Name": "ix_api_usage_flow_id",
        "Index Cond": "(flow_id = reserved.id)",
        "Parent Relationship": "Outer",
    }
    wrapper = {
        "Filter": filters,
        "Plans": [{"Parent Relationship": "Subquery", "Plans": [flow]}],
    }
    (scan,) = _usage_scans(wrapper)
    _assert_history_scan(*scan)
    sibling = {"Parent Relationship": "SubPlan", "Filter": filters}
    (unfiltered,) = _usage_scans({"Plans": [flow, sibling]})
    with pytest.raises(AssertionError):
        _assert_history_scan(*unfiltered)
    with pytest.raises(AssertionError):
        _assert_history_scan({**flow, "Node Type": "Seq Scan"}, filters)
    with pytest.raises(AssertionError):
        _assert_history_scan({**flow, "Index Cond": ""}, filters)
    with pytest.raises(AssertionError):
        _assert_history_scan(flow, "(account_id = $1)")
    with pytest.raises(AssertionError):
        _assert_history_scan(flow, "(runtime_session_id IS NOT NULL)")

    principal = {
        "Node Type": "Index Scan",
        "Index Name": "ix_api_usage_run_principal",
        "Index Cond": "(account_id = $1)",
    }
    _assert_history_scan(principal, "")
    with pytest.raises(AssertionError):
        _assert_history_scan({**principal, "Index Name": SESSION_INDEX}, filters)
    with pytest.raises(AssertionError):
        _assert_history_scan({**principal, "Index Cond": ""}, filters)

    child = {**flow, "Node Type": "Bitmap Index Scan"}
    bitmap = {
        "Node Type": "Bitmap Heap Scan",
        "Recheck Cond": child["Index Cond"],
        "Plans": [child],
    }
    _assert_history_scan(bitmap, filters)
    unrelated = {**child, "Parent Relationship": "SubPlan"}
    unbounded = {**child, "Index Cond": ""}
    with pytest.raises(AssertionError):
        _assert_history_scan({**bitmap, "Plans": [unbounded, unrelated]}, filters)
    with pytest.raises(AssertionError):
        _assert_history_scan({**bitmap, "Recheck Cond": ""}, filters)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"ai_model_ids": MODELS},
        {
            "ai_model_ids": MODELS,
            "failed_since": {MODELS[0]: datetime(2026, 1, 1, tzinfo=timezone.utc)},
        },
    ],
    ids=["account", "model_ids", "failed_since"],
)
def test_generic_plan_is_index_only_on_the_covering_index(db_session, kwargs):
    """Prepared statements keep the aggregate off the heap."""
    statement, parameters = _captured_select(db_session, **kwargs)
    plan = _generic_plan(db_session, statement, parameters)
    assert any(f"Index Only Scan using {index}" in plan for index in COVERING), plan


def test_model_totals_and_failures_share_one_statement(
    db_session: Session,
) -> None:
    """The all-model cost breakdown needs only one database round trip."""
    _captured_select(db_session, expected_count=1, limit=None)


def test_index_predicate_is_spelled_with_literals(db_session):
    """The partial-index predicate reaches PostgreSQL as constants."""
    statement, parameters = _captured_select(db_session, ai_model_ids=MODELS)
    assert "api_usage.action_type = 'model_gateway'" in statement
    assert "(api_usage.meta_data ->> 'purpose') IS NULL" in statement
    assert "!= 'replay_validation'" in statement
    assert not any(
        value in ("model_gateway", "purpose", "replay_validation")
        for value in parameters.values()
    )


def test_model_keyed_covering_index_is_built_valid(db_session):
    """The model-keyed covering index exists, is valid, and has the predicate."""
    row = db_session.execute(
        text(
            """
            SELECT i.indisvalid, pg_get_indexdef(i.indexrelid)
            FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE c.relname = 'ix_api_usage_gateway_model_totals'
            """
        )
    ).one()
    valid, definition = row
    assert valid is True
    assert '(account_id, ai_model_id, "timestamp")' in definition
    for column in ("estimated_cost", "cache_creation_tokens", "status_code"):
        assert column in definition, definition
    assert "replay_validation" in definition


@pytest.mark.parametrize(
    "method",
    [
        "get_gateway_usage_summary",
        "get_gateway_usage_timeseries",
        "get_gateway_usage_by_flow",
        "get_unpriced_model_breakdown",
    ],
)
def test_cost_headline_and_timeseries_use_customer_covering_index(
    db_session: Session, method: str
) -> None:
    """Prepared Cost aggregates can exclude overhead off the heap."""
    statement, parameters = _captured_select(db_session, method=method)
    if method == "get_gateway_usage_by_flow":
        generic = _generic_sql(statement, parameters)
        _prepare_flow_usage(db_session)
        result = (
            db_session.connection()
            .exec_driver_sql("EXPLAIN (GENERIC_PLAN, FORMAT JSON) " + generic)
            .scalar_one()
        )
        window = _flow_scans(result[0]["Plan"])
        assert window["Node Type"] == "Index Only Scan", window
        assert window["Index Name"] == FLOW_INDEX
        condition = window["Index Cond"]
        for key in ("account_id =", '"timestamp" >=', '"timestamp" <'):
            assert re.search(rf"{key} \$\d+", condition), condition
        for column in (
            "flow_id",
            "flow_execution_id",
            "runtime_session_id",
            "runtime_principal_type",
            "runtime_principal_id",
        ):
            assert re.search(rf"\b{column}\b", window["Filter"]), window
        return
    plan = _generic_plan(db_session, statement, parameters)
    assert any(f"Index Only Scan using {index}" in plan for index in COVERING), plan


def test_flow_window_without_reserved_hosts_skips_usage_history(
    db_session: Session,
) -> None:
    """A populated session exercises the guard with all indexes available."""
    account = CRUDBase(models.Account).create(db_session, obj_in={"id": UUID(ACCOUNT)})
    session = CRUDBase(models.RuntimeSession).create(
        db_session,
        obj_in=dict(
            account_id=account.id,
            session_source_type="custom",
            session_source_id="sample",
            started_at=datetime.now(timezone.utc),
        ),
    )
    crud_api_usage.create(
        db_session,
        obj_in=dict(
            account_id=account.id,
            runtime_session_id=session.id,
            action_type="model_gateway",
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=0.1,
            timestamp=datetime.now(timezone.utc) - timedelta(minutes=1),
        ),
    )
    statement, parameters = _captured_select(db_session, "get_gateway_usage_by_flow")
    result = (
        db_session.connection()
        .exec_driver_sql(
            "EXPLAIN (ANALYZE, TIMING OFF, SUMMARY OFF, FORMAT JSON) " + statement,
            parameters,
        )
        .scalar_one()
    )
    window = _flow_scans(result[0]["Plan"])
    assert window["Actual Loops"] == window["Actual Rows"] == 1


def test_old_replay_covering_index_requires_heap_for_governance_filter(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older covering index cannot filter governance without reading metadata."""
    monkeypatch.setattr(
        sys.modules[__name__],
        "COVERING",
        ("ix_api_usage_gateway_totals", "ix_api_usage_gateway_model_totals"),
    )
    statement, parameters = _captured_select(db_session)
    plan = _generic_plan(db_session, statement, parameters)
    assert "Index Only Scan" not in plan, plan
    assert "governance_" in plan, plan


def test_subscription_totals_use_sparse_index_in_generic_plan(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading absent subscription usage must not scan all gateway history."""
    monkeypatch.setattr(
        sys.modules[__name__], "COVERING", ("ix_api_usage_gateway_subscription",)
    )
    statement, parameters = _captured_select(
        db_session, method="get_subscription_usage_summary"
    )
    plan = _generic_plan(db_session, statement, parameters)
    assert "Index Scan using ix_api_usage_gateway_subscription" in plan, plan


ZERO_PRICED = "ix_api_usage_customer_zero_status"


def test_zero_priced_count_reads_only_its_own_index(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The $0 count never walks the subscription rows it leaves out.

    On an account that routes subscriptions through the gateway those rows
    are most of the traffic. Counting them to subtract them dominated the
    30-day breakdown, so the count has an index of exactly the rows it wants
    and no reason to touch the subscription one.
    """
    monkeypatch.setattr(
        sys.modules[__name__],
        "COVERING",
        (
            "ix_api_usage_customer_totals",
            "ix_api_usage_gateway_subscription",
            ZERO_PRICED,
        ),
    )
    statement, parameters = _captured_select(db_session)
    plan = _generic_plan(db_session, statement, parameters)
    assert f"Index Only Scan using {ZERO_PRICED}" in plan, plan
    assert "Index Only Scan using ix_api_usage_customer_totals" in plan, plan
    assert "ix_api_usage_gateway_subscription" not in plan, plan
    # Constants, so a generic prepared plan can prove the index predicate.
    assert "api_usage.estimated_cost = 0" in statement
    assert "api_usage.cost_source IS DISTINCT FROM 'subscription'" in statement
    assert "subscription" not in parameters.values()


def test_zero_priced_index_is_built_valid(db_session: Session) -> None:
    """The index exists, is valid, covers the model identity and is partial."""
    valid, definition = db_session.execute(
        text(
            """
            SELECT i.indisvalid, pg_get_indexdef(i.indexrelid)
            FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE c.relname = :name
            """
        ),
        {"name": ZERO_PRICED},
    ).one()
    assert valid is True
    assert '(account_id, "timestamp")' in definition
    assert (
        "INCLUDE (ai_model_id, model_alias, provider_name, status_code)" in definition
    )
    for clause in ("governance_", "replay_validation", "IS DISTINCT FROM"):
        assert clause in definition, definition

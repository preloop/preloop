"""Model detail lists stay on an index page, however many requests the model has.

Issue #1688: ``GET /ai-models/{id}/interactions`` and
``GET /ai-models/{id}/runtime-sessions`` walked every gateway row of a busy
model (and the interaction count sequentially scanned the search corpus).
A model with 50,000 usage rows must still be answered from
``ix_api_usage_account_model_ts`` with a LIMIT, and must not scan
``api_usage`` or ``gateway_usage_search_document`` from one end to the other.
The assertion is the plan, not the wall clock.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, Select, event, text
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_gateway_usage_search_document,
    crud_runtime_session,
)
from preloop.services.model_gateway_usage import model_detail_window

ROWS = 50_000
# Same model, outside the queried window. An ``ai_model_id`` index would
# still read these. The model/time index does not.
OLD_ROWS = 400_000
# A second model, inside the window, with a session id. That keeps both the
# timestamp index and ``runtime_session_id IS NOT NULL`` from being a cheap
# stand-in for "this model's recent rows".
OTHER_ROWS = 200_000
SESSIONS = 40
PAGE_SIZE = 10
INDEX = "ix_api_usage_account_model_ts"


def test_omitted_model_detail_window_is_seven_days() -> None:
    """Callers that name no dates get 7 days, not the 30-day usage default."""
    start, end = model_detail_window(None, None)
    assert start is not None and end is not None
    assert abs((end - start) - timedelta(days=7)) < timedelta(seconds=2)
    explicit = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert model_detail_window(explicit, explicit) == (explicit, explicit)


def _committed_seed(engine: Engine) -> dict[str, Any]:
    """Insert the busy model outside the test transaction and analyze it.

    ``ANALYZE`` only sees committed rows. A seed that stays inside the test's
    rollback looks empty to the planner, which then picks a one-row index
    and never considers ``ix_api_usage_account_model_ts``.
    """
    side = Session(bind=engine)
    account_id = side.execute(text("SELECT gen_random_uuid()")).scalar()
    model_id = side.execute(text("SELECT gen_random_uuid()")).scalar()
    assert isinstance(account_id, UUID) and isinstance(model_id, UUID)
    try:
        side.execute(
            text(
                """
                INSERT INTO account (
                    id, root_account_id, hierarchy_path, hierarchy_depth,
                    organization_name, is_active, email_verified, is_superuser
                )
                VALUES (
                    :id, :id, ARRAY[:id]::uuid[], 0,
                    'example.com busy model', true, false, false
                )
                """
            ),
            {"id": account_id},
        )
        side.execute(
            text(
                """
                INSERT INTO ai_model (
                    id, name, provider_name, model_identifier, account_id,
                    is_default, created_at, updated_at
                )
                VALUES (
                    :id, 'Busy', 'example', 'busy-model', :account,
                    false, now(), now()
                )
                """
            ),
            {"id": model_id, "account": account_id},
        )
        side.commit()
        _seed(side, account_id, model_id)
        side.commit()
    except Exception:
        side.rollback()
        _delete_seed(side, account_id)
        side.commit()
        side.close()
        raise
    side.close()
    # ANALYZE inside a transaction does not set the visibility map, so the
    # planner will not pick an index-only scan of the model index. VACUUM
    # cannot run inside a transaction block.
    autocommit = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        # PARALLEL 0: a parallel vacuum allocates dynamic shared memory,
        # and a small container /dev/shm fails that allocation.
        autocommit.execute(text("VACUUM (PARALLEL 0, ANALYZE) api_usage"))
        autocommit.execute(
            text("VACUUM (PARALLEL 0, ANALYZE) gateway_usage_search_document")
        )
        autocommit.execute(text("VACUUM (PARALLEL 0, ANALYZE) runtime_session"))
    except Exception:
        cleanup = Session(bind=engine)
        try:
            _delete_seed(cleanup, account_id)
            cleanup.commit()
        finally:
            cleanup.close()
        raise
    finally:
        autocommit.close()
    return {"account_id": account_id, "model_id": model_id, "engine": engine}


def _delete_seed(side: Session, account_id: UUID) -> None:
    side.execute(
        text(
            """
            DELETE FROM gateway_usage_search_document d
            USING api_usage u
            WHERE d.api_usage_id = u.id AND u.account_id = :id
            """
        ),
        {"id": account_id},
    )
    side.execute(
        text("DELETE FROM api_usage WHERE account_id = :id"), {"id": account_id}
    )
    side.execute(
        text("DELETE FROM runtime_session WHERE account_id = :id"),
        {"id": account_id},
    )
    side.execute(
        text("DELETE FROM ai_model WHERE account_id = :id"), {"id": account_id}
    )
    side.execute(text("DELETE FROM account WHERE id = :id"), {"id": account_id})


def _seed(db_session: Session, account_id: UUID, model_id: UUID) -> None:
    db_session.execute(
        text(
            """
            CREATE TEMP TABLE model_detail_sessions (n int PRIMARY KEY, id uuid)
            ON COMMIT DROP
            """
        )
    )
    db_session.execute(
        text(
            """
            INSERT INTO model_detail_sessions (n, id)
            SELECT g, gen_random_uuid() FROM generate_series(1, :n) AS g
            """
        ),
        {"n": SESSIONS},
    )
    db_session.execute(
        text(
            """
            INSERT INTO runtime_session (
                id, account_id, session_source_type, session_source_id,
                started_at, created_at, updated_at
            )
            SELECT id, :account, 'custom', 'busy-' || n, now(), now(), now()
            FROM model_detail_sessions
            """
        ),
        {"account": account_id},
    )
    db_session.execute(
        text(
            """
            INSERT INTO api_usage (
                id, account_id, ai_model_id, runtime_session_id, endpoint,
                method, status_code, duration, action_type, timestamp,
                prompt_tokens, completion_tokens, total_tokens,
                estimated_cost, provider_name, model_alias,
                created_at, updated_at
            )
            SELECT
                gen_random_uuid(),
                :account,
                :model,
                s.id,
                '/openai/v1/chat/completions',
                'POST',
                200,
                0.1,
                'model_gateway',
                CASE
                    WHEN g <= :rows THEN now() - (g % 7) * interval '1 day'
                    ELSE now() - interval '400 days'
                END,
                10, 1, 11, 0.0001, 'example', 'busy', now(), now()
            FROM generate_series(1, :rows + :old) AS g
            JOIN model_detail_sessions s ON s.n = (g % :sessions) + 1
            """
        ),
        {
            "account": account_id,
            "model": model_id,
            "rows": ROWS,
            "old": OLD_ROWS,
            "sessions": SESSIONS,
        },
    )
    other_model = db_session.execute(text("SELECT gen_random_uuid()")).scalar()
    db_session.execute(
        text(
            """
            INSERT INTO ai_model (
                id, name, provider_name, model_identifier, account_id,
                is_default, created_at, updated_at
            )
            VALUES (
                :id, 'Other', 'example', 'other-model', :account,
                false, now(), now()
            )
            """
        ),
        {"id": other_model, "account": account_id},
    )
    other_session = db_session.execute(text("SELECT gen_random_uuid()")).scalar()
    db_session.execute(
        text(
            """
            INSERT INTO runtime_session (
                id, account_id, session_source_type, session_source_id,
                started_at, created_at, updated_at
            )
            VALUES (
                :id, :account, 'custom', 'other-session', now(), now(), now()
            )
            """
        ),
        {"id": other_session, "account": account_id},
    )
    db_session.execute(
        text(
            """
            INSERT INTO api_usage (
                id, account_id, ai_model_id, runtime_session_id, endpoint,
                method, status_code, duration, action_type, timestamp,
                prompt_tokens, completion_tokens, total_tokens,
                estimated_cost, provider_name, model_alias,
                created_at, updated_at
            )
            SELECT
                gen_random_uuid(), :account, :model, :session,
                '/openai/v1/chat/completions', 'POST', 200, 0.1,
                'model_gateway',
                now() - (g % 7) * interval '1 day',
                1, 1, 2, 0, 'example', 'other', now(), now()
            FROM generate_series(1, :rows) AS g
            """
        ),
        {
            "account": account_id,
            "model": other_model,
            "session": other_session,
            "rows": OTHER_ROWS,
        },
    )
    db_session.execute(
        text(
            """
            INSERT INTO gateway_usage_search_document (
                id, api_usage_id, content_hash, searchable_text,
                created_at, updated_at
            )
            SELECT
                gen_random_uuid(), u.id, md5(u.id::text), 'captured prompt',
                now(), now()
            FROM api_usage u
            WHERE u.account_id = :account
              AND u.ai_model_id = :model
              AND u.timestamp > now() - interval '40 days'
            """
        ),
        {"account": account_id, "model": model_id},
    )
    db_session.flush()


Statement = tuple[str, dict[str, Any], tuple[str, ...]]
Plan = dict[str, Any]
SessionWindow = tuple[str, str, datetime, datetime]


def _capture(
    db_session: Session, call: Callable[[], dict[str, Any]]
) -> tuple[dict[str, Any], list[Statement]]:
    """Record the outer projection separately from any visibility CTEs."""
    statements: list[Statement] = []

    def _record(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: dict[str, Any],
        context: Any,
        executemany: bool,
    ) -> None:
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            query = context.compiled.statement if context.compiled else None
            columns = (
                tuple(query.selected_columns.keys())
                if isinstance(query, Select)
                else ()
            )
            statements.append((statement, parameters, columns))

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", _record)
    try:
        result = call()
    finally:
        event.remove(bind, "before_cursor_execute", _record)
    return result, statements


def _nodes(plan: Plan) -> Iterator[Plan]:
    """Visit every plan node, including subplans for access checks."""
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _assert_probes(
    db_session: Session,
    statements: list[Statement],
    projection: tuple[str, ...],
    *,
    session_window: SessionWindow | None = None,
) -> None:
    """Check the page query itself, separately from later hydration."""
    matched = []
    for statement, parameters, columns in statements:
        assert not re.search(r"\bselect\s+count\(", statement, re.I), (
            "exact count still runs"
        )
        if columns == projection:
            matched.append((statement, parameters))
    assert matched, "page probe was not issued"
    assert len(matched) == 1, "page probe was issued more than once"
    raw = db_session.connection().connection.driver_connection
    assert raw is not None
    with raw.cursor() as cursor:
        # The fixture is the whole table, so a single-column index can cost
        # less than ``ix_api_usage_account_model_ts`` even though it reads
        # every other model. Hide those indexes for this EXPLAIN only. The
        # test transaction rolls the change back. A seq scan stays legal as
        # the last resort, so a probe this index cannot serve still fails.
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute(
            """
            UPDATE pg_index AS i
            SET indisvalid = false
            FROM pg_class AS c
            WHERE c.oid = i.indexrelid
              AND i.indrelid = 'api_usage'::regclass
              AND c.relname <> 'ix_api_usage_account_model_ts'
              AND c.relname <> 'api_usage_pkey'
              AND c.relname <> 'ix_api_usage_runtime_session_id'
            """
        )
        for statement, parameters in matched:
            # The recursive history check is gated on reserved flows. Verify
            # that it does no work here, even if its plan contains a scan.
            cursor.execute(
                "EXPLAIN (ANALYZE, TIMING OFF, SUMMARY OFF, FORMAT JSON) " + statement,
                parameters,
            )
            plan = cursor.fetchone()[0][0]["Plan"]
            _assert_page_plan(
                plan,
                statement,
                interaction=projection == ("id",),
                session_window=session_window,
            )


def _assert_session_bitmap(
    plan: Plan, heap: Plan, active: list[Plan], window: SessionWindow
) -> Plan:
    """Prove the session aggregate reads exactly the indexed window once."""

    def outer(parent: Plan, kind: str, rows: int) -> Plan:
        """Follow the sole data input, keeping visibility checks separate."""
        inputs: list[Plan] = []
        for child in parent.get("Plans", []):
            if child.get("Parent Relationship") in ("InitPlan", "SubPlan"):
                assert child.get("Subplan Name"), child
                if child["Parent Relationship"] == "SubPlan":
                    assert child["Subplan Name"] in parent.get("Filter", ""), parent
                    # The fixture has no private sessions to exclude.
                    assert child["Actual Loops"] in (0, 1), child
                    assert child["Actual Rows"] == 0, child
            else:
                inputs.append(child)
        assert len(inputs) == 1, parent
        node = inputs[0]
        assert node.get("Parent Relationship") == "Outer", node
        assert node["Node Type"] == kind, node
        assert node["Actual Loops"] == 1 and node["Actual Rows"] == rows, node
        # Both counters must be present on the filtered bitmap heap.
        default = None if node is heap else 0
        assert node.get("Rows Removed by Filter", default) == 0, node
        assert node.get("Rows Removed by Index Recheck", default) == 0, node
        return node

    assert plan["Actual Loops"] == 1, plan
    sort = outer(plan, "Sort", PAGE_SIZE + 1)
    group = outer(sort, "Aggregate", SESSIONS)
    alias = heap["Alias"]
    assert group.get("Group Key") == [f"{alias}.runtime_session_id"], group
    assert sort.get("Sort Key") == [
        f'(max({alias}."timestamp")) DESC',
        f"{alias}.runtime_session_id DESC",
    ], sort
    assert outer(group, "Bitmap Heap Scan", ROWS) is heap, group
    assert heap.get("Index Name") is None, heap
    assert heap.get("Lossy Heap Blocks") == 0, heap
    assert 0 < heap.get("Exact Heap Blocks", 0) <= ROWS, heap
    index = outer(heap, "Bitmap Index Scan", ROWS)
    assert not index.get("Plans"), index
    for node in active:
        if node is not index:
            assert node["Node Type"] != "Bitmap Index Scan", node
            assert node.get("Index Name") != INDEX, node

    def timestamp(value: datetime) -> str:
        """Render a UTC timestamp literal without trailing fractional zeros."""
        stamp = value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        return f"'{stamp.rstrip('0').rstrip('.')}+00'::timestamp with time zone"

    account, model, start, end = window
    bounds = (
        f"(account_id = '{account}'::uuid) AND (ai_model_id = '{model}'::uuid)"
        f' AND ("timestamp" >= {timestamp(start)}) AND ("timestamp" < {timestamp(end)})'
    )
    assert index.get("Index Cond") == f"({bounds})", index
    # The heap can also recheck the partial index's gateway predicate.
    assert heap.get("Recheck Cond") in (
        f"({bounds})",
        f"({bounds} AND ((action_type)::text = 'model_gateway'::text))",
    ), heap
    return index


def _assert_page_plan(
    plan: Plan,
    statement: str,
    *,
    interaction: bool,
    session_window: SessionWindow | None = None,
) -> None:
    """Require one bounded usage scan across the entire executed plan."""
    lookahead = PAGE_SIZE + 1
    assert plan["Node Type"] == "Limit" and plan["Actual Rows"] == lookahead, plan
    active = [node for node in _nodes(plan) if node["Actual Loops"]]
    usage = [node for node in active if node.get("Relation Name") == "api_usage"]
    documents = [
        node
        for node in active
        if node.get("Relation Name") == "gateway_usage_search_document"
    ]
    assert all(node["Node Type"] != "Seq Scan" for node in usage + documents), plan
    # Resolving historical conflicts must be a keyed lookup for each
    # candidate, never another pass over account or model history.
    if interaction:
        (history,) = [
            row for row in usage if row.get("Parent Relationship") == "SubPlan"
        ]
        usage.remove(history)
        (lookup,) = [
            node
            for node in _nodes(history)
            if node.get("Index Name") == "ix_api_usage_runtime_session_id"
        ]
        assert "runtime_session_id =" in lookup["Index Cond"], lookup
        assert history["Actual Loops"] == lookup["Actual Loops"] == lookahead
        assert history["Actual Rows"] == 0
        assert "account_id =" in history["Filter"]
    (scan,) = usage
    if not interaction and scan["Node Type"] == "Bitmap Heap Scan":
        assert session_window is not None
        scan = _assert_session_bitmap(plan, scan, active, session_window)
    assert scan.get("Index Name") == INDEX and scan["Actual Loops"] == 1, plan
    assert not scan.get("Rows Removed by Filter"), plan
    for key in ("account_id =", "ai_model_id =", '"timestamp" >=', '"timestamp" <'):
        assert key in scan["Index Cond"], plan
    if interaction:
        assert "ORDER BY api_usage.timestamp DESC, api_usage.id DESC" in statement
        assert scan["Actual Rows"] == lookahead, plan
        assert len(documents) == 1, plan
        document = documents[0]
        assert "api_usage_id = api_usage.id" in document.get("Index Cond", ""), plan
        assert document["Actual Loops"] == lookahead, plan
        assert document["Actual Rows"] == 1, plan
    else:
        assert "max(api_usage.timestamp)" in statement
        assert scan["Actual Rows"] == ROWS, plan
        assert not documents, plan
        assert not any(node.get("Join Type") for node in active), plan


def test_busy_model_lists_use_the_model_time_index(db_session: Session) -> None:
    """50k rows for one model: both lists are an index page, not a full scan."""
    engine = db_session.get_bind().engine
    seeded = _committed_seed(engine)
    account_id = str(seeded["account_id"])
    model_id = str(seeded["model_id"])
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=30)
    try:
        _assert_busy_model_lists(db_session, account_id, model_id, start, end)
    finally:
        side = Session(bind=engine)
        _delete_seed(side, seeded["account_id"])
        side.commit()
        side.close()


def _assert_busy_model_lists(
    db_session: Session, account_id: str, model_id: str, start: datetime, end: datetime
) -> None:
    interactions, interaction_sql = _capture(
        db_session,
        lambda: crud_gateway_usage_search_document.list_model_interaction_page(
            db_session,
            account_id=account_id,
            ai_model_id=model_id,
            start_date=start,
            end_date=end,
            limit=PAGE_SIZE,
            offset=0,
        ),
    )
    assert len(interactions["items"]) == PAGE_SIZE
    assert interactions["has_more"] is True
    assert interactions["total"] is None
    _assert_probes(db_session, interaction_sql, ("id",))

    sessions, session_sql = _capture(
        db_session,
        lambda: crud_runtime_session.list_account_sessions(
            db_session,
            account_id=account_id,
            start_date=start,
            end_date=end,
            ai_model_id=model_id,
            limit=PAGE_SIZE,
            offset=0,
        ),
    )
    assert len(sessions["items"]) == PAGE_SIZE
    assert sessions["has_more"] is True
    assert sessions["total"] is None
    _assert_probes(
        db_session,
        session_sql,
        ("runtime_session_id", "last_request_at"),
        session_window=(account_id, model_id, start, end),
    )


def _session_bitmap_plan() -> tuple[Plan, SessionWindow]:
    """Build an executed session ranking with a separate visibility subplan."""
    account, model = str(UUID(int=1)), str(UUID(int=2))
    start = datetime(2026, 1, 1, microsecond=123400, tzinfo=timezone.utc)
    window = (account, model, start, start + timedelta(days=30))
    bounds = (
        f"(account_id = '{account}'::uuid) AND (ai_model_id = '{model}'::uuid)"
        ' AND ("timestamp" >= '
        "'2026-01-01 00:00:00.1234+00'::timestamp with time zone)"
        ' AND ("timestamp" < '
        "'2026-01-31 00:00:00.1234+00'::timestamp with time zone)"
    )
    outer = {"Parent Relationship": "Outer", "Actual Loops": 1}
    index = {
        **outer,
        "Node Type": "Bitmap Index Scan",
        "Actual Rows": ROWS,
        "Index Name": INDEX,
        "Index Cond": f"({bounds})",
    }
    visibility = {
        "Node Type": "Result",
        "Parent Relationship": "SubPlan",
        "Subplan Name": "SubPlan 1",
        "Actual Loops": 1,
        "Actual Rows": 0,
    }
    heap = {
        **outer,
        "Node Type": "Bitmap Heap Scan",
        "Relation Name": "api_usage",
        "Alias": "api_usage",
        "Actual Rows": ROWS,
        "Recheck Cond": f"({bounds} AND ((action_type)::text = 'model_gateway'::text))",
        "Filter": "((runtime_session_id IS NOT NULL) AND (NOT (hashed SubPlan 1)))",
        "Rows Removed by Filter": 0,
        "Rows Removed by Index Recheck": 0,
        "Exact Heap Blocks": 1000,
        "Lossy Heap Blocks": 0,
        "Plans": [index, visibility],
    }
    group = {
        **outer,
        "Node Type": "Aggregate",
        "Group Key": ["api_usage.runtime_session_id"],
        "Actual Rows": SESSIONS,
        "Plans": [heap],
    }
    sort = {
        **outer,
        "Node Type": "Sort",
        "Sort Key": [
            '(max(api_usage."timestamp")) DESC',
            "api_usage.runtime_session_id DESC",
        ],
        "Actual Rows": PAGE_SIZE + 1,
        "Plans": [group],
    }
    return {
        "Node Type": "Limit",
        "Actual Loops": 1,
        "Actual Rows": PAGE_SIZE + 1,
        "Plans": [sort],
    }, window


def _check_session_plan(plan: Plan, window: SessionWindow) -> None:
    """Apply the same session checks as the captured page probe."""
    _assert_page_plan(
        plan, "max(api_usage.timestamp)", interaction=False, session_window=window
    )


def test_session_bitmap_uses_exact_model_window() -> None:
    """An exact bitmap supplies the whole window before the session limit."""
    plan, window = _session_bitmap_plan()
    _check_session_plan(plan, window)
    _, _, _, heap, index, _ = _nodes(plan)
    heap["Recheck Cond"] = index["Index Cond"]
    _check_session_plan(plan, window)


def test_session_bitmap_rejects_unbounded_inputs() -> None:
    """Only the sole Outer bitmap input can prove which index did the work."""
    plan, window = _session_bitmap_plan()
    _, _, _, heap, index, visibility = _nodes(plan)
    sibling = {**index, **visibility, "Node Type": "Bitmap Index Scan"}
    wrong = {**index, "Index Name": "ix_api_usage_runtime_session_id"}
    for children in (
        [],
        [wrong],
        [sibling],
        [wrong, sibling],
        [index, wrong],
        [index, sibling],
        [{**index, "Node Type": "BitmapAnd", "Plans": [index]}],
        [{**index, "Plans": [wrong]}],
        [index, {**visibility, "Plans": [wrong]}],
    ):
        heap["Plans"] = children
        with pytest.raises(AssertionError):
            _check_session_plan(plan, window)


def test_session_bitmap_rejects_wrong_window() -> None:
    """Neither node may drop or widen a bound, even if both agree."""
    plan, window = _session_bitmap_plan()
    _, _, _, heap, index, _ = _nodes(plan)
    bounds = index["Index Cond"]
    for old, new in (
        (window[0], window[1]),
        (window[1], window[0]),
        ("2026-01-01", "2025-12-01"),
        ("2026-01-31", "2026-02-01"),
        (">=", ">"),
        ("<", "<="),
        (" AND ", " OR "),
    ):
        wrong = bounds.replace(old, new)
        for child, recheck in ((wrong, bounds), (bounds, wrong), (wrong, wrong)):
            index["Index Cond"] = child
            heap["Recheck Cond"] = recheck
            with pytest.raises(AssertionError):
                _check_session_plan(plan, window)


def test_session_bitmap_rejects_extra_work() -> None:
    """Actual counts, loops and exact heap statistics must rule out extra work."""
    plan, window = _session_bitmap_plan()
    _, sort, group, heap, index, visibility = _nodes(plan)
    for node, field, value in (
        (plan, "Actual Rows", PAGE_SIZE),
        (plan, "Actual Loops", 2),
        (sort, "Actual Rows", SESSIONS),
        (sort, "Sort Key", ["api_usage.runtime_session_id DESC"]),
        (group, "Group Key", ["api_usage.ai_model_id"]),
        (group, "Actual Rows", SESSIONS - 1),
        (group, "Node Type", "Result"),
        (heap, "Parent Relationship", "SubPlan"),
        (heap, "Actual Loops", 2),
        (heap, "Actual Rows", ROWS - 1),
        (heap, "Lossy Heap Blocks", 1),
        (heap, "Exact Heap Blocks", 0),
        (heap, "Rows Removed by Filter", 1),
        (heap, "Rows Removed by Index Recheck", 1),
        (heap, "Recheck Cond", ""),
        (index, "Index Cond", ""),
        (index, "Actual Loops", 0),
        (index, "Actual Loops", 2),
        (index, "Actual Rows", ROWS + 1),
        (visibility, "Actual Loops", ROWS),
        (visibility, "Actual Rows", 1),
        (visibility, "Join Type", "Inner"),
        (visibility, "Relation Name", "gateway_usage_search_document"),
    ):
        original = node.copy()
        node[field] = value
        with pytest.raises(AssertionError):
            _check_session_plan(plan, window)
        node.clear()
        node.update(original)

    for field in (
        "Lossy Heap Blocks",
        "Exact Heap Blocks",
        "Rows Removed by Filter",
        "Rows Removed by Index Recheck",
    ):
        value = heap.pop(field)
        with pytest.raises(AssertionError):
            _check_session_plan(plan, window)
        heap[field] = value

"""The agents list reads each principal's usage from the right indexes.

``GET /agents`` sums each listed principal's gateway usage and reads its
latest request. With only ``ix_api_usage_account_principal_ts`` every usage
row was a heap fetch: 175k buffers and 2.2 s on a cold prod cache (#1694).
``ix_api_usage_principal_totals`` carries the summed columns, so both LATERAL
reads must plan as index-only scans. The assertion is the plan.
Subscription totals use a separate partial index so each principal does not
filter its entire gateway history from heap rows.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Iterator
from unittest.mock import Mock

import pytest

from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.orm import Session

from preloop.models.crud.managed_agent import (
    _AgentSessionOwnership,
    _usage_aggregates_for_principals,
)

INDEX = "ix_api_usage_principal_totals"
SUBSCRIPTION_INDEX = "ix_api_usage_principal_subscription"
ACCOUNT = "00000000-0000-0000-0000-0000000000a1"
PRINCIPALS = [("claude_code", "principal-1"), ("codex", "principal-2")]


def _captured_usage_select(
    db_session: Session, account_id: str = ACCOUNT
) -> tuple[str, dict]:
    statements: list[tuple[str, dict]] = []

    def _record(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        if "principal_usage_totals" in statement:
            statements.append((statement, parameters))

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", _record)
    try:
        _usage_aggregates_for_principals(
            db_session,
            account_id=account_id,
            principals=PRINCIPALS,
            start_date=datetime(2026, 1, 1, tzinfo=UTC),
        )
    finally:
        event.remove(bind, "before_cursor_execute", _record)
    assert len(statements) == 1, statements
    return statements[0]


def _literal(value: object) -> str:
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def test_windowed_usage_reads_subscription_rows_once() -> None:
    """Inventory computes coverage and the subscription estimate in one scan."""
    db = Mock(spec=Session)
    db.execute.return_value.all.return_value = []
    _usage_aggregates_for_principals(
        db,
        account_id=ACCOUNT,
        principals=PRINCIPALS,
        start_date=datetime(2026, 1, 1, tzinfo=UTC),
        ownership=_AgentSessionOwnership(),
        include_latest_model=False,
    )
    statements = [str(call.args[0]) for call in db.execute.call_args_list]
    scans = [s for s in statements if "api_usage.cost_source = 'subscription'" in s]
    assert len(scans) == 1
    statement = scans[0]
    assert statement.count("api_usage.cost_source = 'subscription'") == 1
    assert "covered_null_cost" in statement
    assert "sub_equivalent" in statement


def test_gateway_predicate_is_a_literal(db_session: Session) -> None:
    """Prepared statements can match the partial index predicate."""
    statement, parameters = _captured_usage_select(db_session)
    assert "api_usage.action_type = 'model_gateway'" in statement
    assert "model_gateway" not in parameters.values()


USAGE_PLAN_ACCOUNT = "00000000-0000-0000-0000-0000000000b2"


@contextmanager
def _private_usage_table(engine: Engine) -> Iterator[Connection]:
    """Plan against a private, vacuumed copy of ``api_usage``.

    An index-only scan is only cheaper than a plain index scan when the
    visibility map says the heap pages are all-visible, so the rows must be
    committed and vacuumed, as production tables are. ``PARALLEL 0``: a
    parallel vacuum allocates dynamic shared memory, which a small container
    ``/dev/shm`` cannot provide.

    The shared table is not usable for this. Earlier tests insert and roll
    back usage rows; vacuum frees their index entries but does not shrink a
    B-tree, and the planner costs an index-only scan by index pages. The
    covering index is the widest, so it bloats the most, and the plan depended
    on which tests ran first. Rebuilding the shared indexes instead waits on
    any transaction another test left open on the table.

    A temporary ``api_usage`` comes first on this connection's search path,
    so the unqualified query plans against it. It carries every index of the
    real table under the same name, and only this test's rows. The connection
    goes back to a shared pool, so ``DISCARD ALL`` drops the copy and resets
    the planner settings before it does.

    Args:
        engine: Engine whose pool provides the connection.

    Yields:
        An autocommit connection on which ``api_usage`` is the private copy.
    """
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text("DROP TABLE IF EXISTS pg_temp.api_usage"))
        schema, definitions = connection.execute(
            text(
                """
                SELECT schemaname, array_agg(indexdef)
                FROM pg_indexes
                WHERE tablename = 'api_usage'
                  AND schemaname = current_schema()
                GROUP BY schemaname
                """
            )
        ).one()
        connection.execute(
            text(
                "CREATE TEMPORARY TABLE api_usage "
                f"(LIKE {schema}.api_usage INCLUDING DEFAULTS)"
            )
        )
        table = re.compile(rf" ON (ONLY )?{re.escape(schema)}\.api_usage ")
        for definition in definitions:
            connection.execute(
                text(table.sub(" ON pg_temp.api_usage ", definition, count=1))
            )
        connection.execute(
            text(
                """
                INSERT INTO pg_temp.api_usage (
                    id, account_id, endpoint, method, status_code, duration,
                    action_type, runtime_principal_type, runtime_principal_id,
                    cost_source,
                    prompt_tokens, completion_tokens, total_tokens,
                    estimated_cost, model_alias, provider_name, timestamp
                )
                SELECT gen_random_uuid(), :account, '/v1/messages', 'POST',
                       CASE WHEN n % 20 = 0 THEN 500 ELSE 200 END, 0.1,
                       CASE WHEN n % 5 = 0 THEN 'api_request'
                            ELSE 'model_gateway' END,
                       (ARRAY['claude_code', 'codex', 'flow_execution'])[n % 3 + 1],
                       'principal-' || (n % 7),
                       CASE WHEN n % 4 = 0 THEN 'subscription' ELSE NULL END,
                       10, 5, 15, 0.001, 'model', 'provider',
                       now() - n * interval '1 minute'
                FROM generate_series(1, 5000) AS n
                """
            ),
            {"account": USAGE_PLAN_ACCOUNT},
        )
        connection.execute(text("VACUUM (PARALLEL 0, ANALYZE) pg_temp.api_usage"))
        connection.execute(text("SET enable_seqscan = off"))
        connection.execute(text("SET enable_bitmapscan = off"))
        try:
            yield connection
        finally:
            connection.execute(text("DISCARD ALL"))


@pytest.fixture
def vacuumed_usage(db_engine: Engine) -> Iterator[Connection]:
    """Yield a connection on which ``api_usage`` is a private vacuumed copy.

    Args:
        db_engine: Session-wide test engine.

    Yields:
        The connection from :func:`_private_usage_table`.
    """
    with _private_usage_table(db_engine) as connection:
        yield connection


def test_private_usage_table_leaves_pooled_connection_clean(
    db_engine: Engine,
) -> None:
    """The pooled connection loses the copy and the planner settings."""
    with _private_usage_table(db_engine) as connection:
        raw = connection.connection.dbapi_connection
        assert raw is not None
        with raw.cursor() as cursor:
            cursor.execute("SELECT to_regclass('pg_temp.api_usage') IS NOT NULL")
            assert cursor.fetchone()[0] is True
    # The pool has the connection back in transactional mode; close the
    # transaction these reads open so it is not left idle in transaction.
    try:
        with raw.cursor() as cursor:
            cursor.execute("SELECT to_regclass('pg_temp.api_usage')")
            assert cursor.fetchone()[0] is None
            cursor.execute("SHOW enable_seqscan")
            assert cursor.fetchone()[0] == "on"
            cursor.execute("SHOW enable_bitmapscan")
            assert cursor.fetchone()[0] == "on"
    finally:
        raw.rollback()


def test_principal_totals_plan_is_index_only(
    db_session: Session, vacuumed_usage: Connection
) -> None:
    """The planner picks the covering index over every valid competitor.

    All ``api_usage`` indexes stay valid, including the principal-keyed
    ``ix_api_usage_account_principal_ts`` and ``..._principal_id_ts``, on a
    populated, vacuumed table; only sequential and bitmap scans are off.
    """
    statement, parameters = _captured_usage_select(db_session, USAGE_PLAN_ACCOUNT)
    inlined = re.sub(
        r"%\(([^)]+)\)s", lambda m: _literal(parameters[m.group(1)]), statement
    )
    rows = vacuumed_usage.exec_driver_sql("EXPLAIN " + inlined)
    plan = "\n".join(row[0] for row in rows)
    assert plan.count(f"Index Only Scan using {INDEX}") == 2, plan
    assert f"Index Scan using {SUBSCRIPTION_INDEX}" in plan, plan
    subscription = plan.split(f"Index Scan using {SUBSCRIPTION_INDEX}", 1)[1]
    assert "Index Cond:" in subscription, plan
    assert "runtime_principal_type" in subscription.split("Index Cond:", 1)[1], plan
    assert "runtime_principal_id" in subscription.split("Index Cond:", 1)[1], plan

    # The app also uses prepared statements. Their generic plan must still
    # recognize the literal partial-index predicates, even with unknown
    # account and principal parameter values.
    placeholders: dict[str, int] = {}

    def generic_parameter(match: re.Match[str]) -> str:
        name = match.group(1)
        value = parameters[name]
        # SQLAlchemy 2.0 does not render the numeric casts that 2.1 adds.
        # Untyped CASE parameters resolve to text, making SUM(text) invalid.
        # Inline query constants; leave account/principal/window inputs unknown.
        if isinstance(value, (int, float)):
            return _literal(value)
        number = placeholders.setdefault(name, len(placeholders) + 1)
        return f"${number}"

    generic_sql = re.sub(r"%\(([^)]+)\)s", generic_parameter, statement)
    generic_plan = "\n".join(
        row[0]
        for row in vacuumed_usage.exec_driver_sql(
            "EXPLAIN (GENERIC_PLAN TRUE) " + generic_sql
        )
    )
    assert f"Index Scan using {SUBSCRIPTION_INDEX}" in generic_plan, generic_plan


def test_subscription_price_reuses_numeric_filter(db_session: Session) -> None:
    """Coverage and sum must share a single numeric JSON projection."""
    statement, _ = _captured_usage_select(db_session)
    assert statement.count("jsonb_path_query_first(") == 1
    assert "jsonb_typeof(" not in statement

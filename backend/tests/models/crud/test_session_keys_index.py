"""The Spend session reads stay on one account's index range (20261203)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import CRUDApiUsage

INDEX = "ix_api_usage_customer_session_keys"


def test_index_carries_the_session_read_predicate(db_session: Session) -> None:
    definition = db_session.execute(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"),
        {"name": INDEX},
    ).scalar_one()
    assert '(account_id, "timestamp" DESC)' in definition
    assert "INCLUDE (runtime_session_id, flow_execution_id)" in definition
    assert "'governance_'" in definition
    assert "runtime_session_id IS NOT NULL" in definition


def test_session_key_walk_can_use_the_index(db_session: Session) -> None:
    """With every competing index out of the way, the planner can still use
    the partial index, which proves the read's predicate implies the index's
    (a sequential scan would be the only option otherwise)."""
    now = datetime.now(UTC).replace(tzinfo=None)
    conditions = CRUDApiUsage._session_usage_conditions(
        account_id="00000000-0000-0000-0000-000000000065",
        start_date=now - timedelta(days=30),
        end_date=now,
    )
    usage = models.ApiUsage
    query = (
        select(usage.runtime_session_id, usage.flow_execution_id, usage.timestamp)
        .where(*conditions)
        .order_by(usage.timestamp.desc())
        .limit(20)
    )
    connection = db_session.connection()
    sql = query.compile(connection, compile_kwargs={"literal_binds": True})
    # Leave the partial index as the only index the planner may pick. On a
    # near-empty table PostgreSQL otherwise costs any api_usage index about
    # the same (CI picked ix_api_usage_account_principal_id_ts), so asserting
    # on the chosen index was planner-dependent. Indexes that back
    # constraints stay; the DROPs roll back with the test transaction.
    competing = db_session.execute(
        text(
            "SELECT i.indexname FROM pg_indexes i "
            "WHERE i.tablename = 'api_usage' AND i.indexname <> :name "
            "AND NOT EXISTS (SELECT 1 FROM pg_constraint c "
            "WHERE c.conindid = to_regclass(quote_ident(i.schemaname) "
            "|| '.' || quote_ident(i.indexname)))"
        ),
        {"name": INDEX},
    ).scalars()
    for index_name in list(competing):
        db_session.execute(text(f'DROP INDEX IF EXISTS "{index_name}"'))
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    # text() would reinterpret :$ in the visibility regex as a bind parameter.
    result = connection.exec_driver_sql(f"EXPLAIN (FORMAT JSON) {sql}").scalar_one()
    # The visibility CTE can use the same index. Check the walk feeding LIMIT.
    plan = result[0]["Plan"]
    (walk,) = (node for node in plan["Plans"] if node["Parent Relationship"] == "Outer")
    assert walk.get("Index Name") == INDEX, walk

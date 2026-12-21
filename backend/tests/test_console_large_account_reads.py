"""Audit and Spend reads on the shape of a large, shared installation.

A synthetic single-tenant fixture seeded in time order answers every read in
milliseconds: its heap is clustered and each lookup finds what it needs at
once. A restored copy of a large installation did not, because:

- tenants share the tables, so one account's rows are a fraction of each
  index range and its gateway receipts sit about one per heap page;
- a busy day is almost all unlinked audit rows, with a few approval-only
  children whose ``approval_created`` parent is far back or missing;
- most approvals carry no correlation id.

At test scale these tests pin the plans that shape needs, with sequential
scans disabled so the cost model behaves as on a large table, and the counts
and lookups the faster reads must keep.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Iterator
from uuid import uuid4

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import audit_events, crud_audit_log, spend_groups

NOW = datetime(2026, 12, 19, 22, 45, tzinfo=UTC)
DAY = dict(start=NOW - timedelta(days=1), end=NOW)


def _audit(
    db: Session,
    user: models.User,
    when: datetime,
    action: str = "tool_call",
    **details: Any,
) -> models.AuditLog:
    """Record a synthetic row through the real audit writer."""
    log = crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action=action,
        resource_type="tool",
        resource_id="lookup",
        status="success",
        details=details,
        commit=False,
    )
    log.timestamp = when.replace(tzinfo=None)
    db.flush()
    return log


def _approval(db: Session, user: models.User, **values: Any) -> models.ApprovalRequest:
    """An approval without a correlation id unless one is given."""
    workflow = models.ApprovalWorkflow(
        account_id=user.account_id,
        name=f"Review {uuid4()}",
        approval_type="manual",
        channel="email",
    )
    db.add(workflow)
    db.flush()
    approval = models.ApprovalRequest(
        account_id=user.account_id,
        approval_workflow_id=workflow.id,
        tool_name="lookup",
        tool_args={},
        status="approved",
        requested_at=(NOW - timedelta(hours=2)).replace(tzinfo=None),
        resolved_at=(NOW - timedelta(hours=1)).replace(tzinfo=None),
        **values,
    )
    db.add(approval)
    db.flush()
    return approval


@pytest.fixture
def busy_day(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> dict[str, Any]:
    """Two tenants interleaved; one has a day of mostly unlinked rows."""
    approval = _approval(db_session, test_viewer_user)
    old = _approval(db_session, test_viewer_user)
    _approval(db_session, test_viewer_user, correlation_id="call-one")
    # The legacy parent of one child is a year back; the other has none.
    _audit(
        db_session,
        test_viewer_user,
        NOW - timedelta(days=365),
        action="approval_created",
        approval_id=str(old.id),
        correlation_id="legacy-call",
    )
    for i in range(30):
        for user in (test_viewer_user, test_user):
            _audit(db_session, user, NOW - timedelta(minutes=10 + i), agent_name="a")
    children = [
        _audit(
            db_session,
            test_viewer_user,
            NOW - timedelta(minutes=5),
            approval_id=str(approval.id),
        ),
        _audit(
            db_session,
            test_viewer_user,
            NOW - timedelta(minutes=4),
            approval_id=str(old.id),
        ),
        _audit(
            db_session,
            test_viewer_user,
            NOW - timedelta(minutes=3),
            correlation_id="call-one",
        ),
        _audit(
            db_session,
            test_viewer_user,
            NOW - timedelta(minutes=2),
            correlation_id="call-one",
        ),
    ]
    return dict(account=test_viewer_user.account_id, children=children, old=old)


@pytest.fixture
def large_table_costs(db_session: Session) -> Iterator[None]:
    """Make the small test tables cost like large ones for the planner."""
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    yield


def _plans(db: Session, read: Callable[[], Any]) -> list[dict[str, Any]]:
    """Run a read and return the plan of every SELECT it issued."""
    captured: list[tuple[str, Any]] = []
    connection = db.connection()

    def capture(
        conn: Any, cursor: Any, sql: str, params: Any, ctx: Any, many: bool
    ) -> None:
        if (
            sql.lstrip().upper().startswith(("SELECT", "WITH"))
            and "set_config(" not in sql
        ):
            captured.append((sql, params))

    event.listen(connection, "before_cursor_execute", capture)
    try:
        read()
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    return [
        connection.exec_driver_sql("EXPLAIN (FORMAT JSON) " + sql, params).scalar()[0][
            "Plan"
        ]
        for sql, params in captured
    ]


def _only_index(db: Session, table: str, *keep: str) -> None:
    """Drop, inside the test's transaction, every other index of a table.

    The planner's choice between indexes follows the statistics of a few test
    rows; with the alternatives gone, a plan that still reads ``keep`` proves
    its partial predicate is implied by the query, as it must be on a copy.
    """
    for (name,) in db.execute(
        text(
            "SELECT i.relname FROM pg_index x"
            " JOIN pg_class i ON i.oid = x.indexrelid"
            " WHERE x.indrelid = CAST(:table AS regclass) AND NOT x.indisprimary"
            " AND NOT x.indisunique AND i.relname != ALL(:keep)"
        ),
        {"table": table, "keep": list(keep)},
    ).all():
        db.execute(text(f'DROP INDEX "{name}"'))


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _indexes(plans: list[dict[str, Any]]) -> set[str]:
    return {n["Index Name"] for p in plans for n in _nodes(p) if "Index Name" in n}


def test_counts_are_exact_without_reading_unlinked_rows(
    db_session: Session, busy_day: dict[str, Any]
) -> None:
    """Unlinked rows count as the window less the linked rows, per account."""
    account = busy_day["account"]
    # 30 unlinked rows, the two approval children, one call and one decision.
    expected = 30 + 2 + 1 + 1
    assert audit_events.count_groups(db_session, account, DAY, cap=5) == (
        expected,
        False,
    )
    assert audit_events.read(db_session, account, DAY, count=True) == expected
    page = audit_events.read(db_session, account, DAY, limit=100)
    assert len({r[0].group_id for r in page}) == len(page) == expected


def test_json_filtered_counts_stop_at_the_cap(
    db_session: Session, busy_day: dict[str, Any]
) -> None:
    """A count that must read row JSON says "more than" past its cap."""
    account = busy_day["account"]
    filters = {**DAY, "agent": "a"}
    assert audit_events.count_groups(db_session, account, filters, cap=5) == (5, True)
    assert audit_events.count_groups(db_session, account, filters, cap=None) == (
        30,
        False,
    )


def test_legacy_child_joins_its_latest_parent_call(
    db_session: Session, busy_day: dict[str, Any], test_viewer_user: models.User
) -> None:
    """An approval-only child takes the newest correlation of its parent."""
    old = busy_day["old"]
    _audit(
        db_session,
        test_viewer_user,
        NOW - timedelta(days=200),
        action="approval_created",
        approval_id=str(old.id),
        correlation_id="newer-call",
    )
    page = audit_events.read(db_session, busy_day["account"], DAY, limit=100)
    groups = {r[1].id: r[0].group_id for r in page if r[1] is not None}
    assert groups[busy_day["children"][1].id] == "call:newer-call"


def test_timeline_reads_linked_rows_and_parents_by_index(
    db_session: Session, busy_day: dict[str, Any], large_table_costs: None
) -> None:
    """Pages and counts find linked rows by time and parents by approval id."""
    account = busy_day["account"]
    _only_index(
        db_session,
        "audit_log",
        "ix_audit_log_linked_time",
        "ix_audit_log_account_approval",
        "ix_audit_log_action",
    )
    for filters in (DAY, {**DAY, "decider": "Jane"}):
        plans = _plans(
            db_session,
            lambda f=filters: (
                audit_events.read(db_session, account, f, limit=51),
                audit_events.count_groups(db_session, account, f, cap=10),
            ),
        )
        nodes = [n for p in plans for n in _nodes(p)]
        assert "ix_audit_log_linked_time" in _indexes(plans)
        # A parent is found by its approval id alone; ANDing the action index
        # cost a scan of every approval creation, once per child.
        assert not [n for n in nodes if n["Node Type"] == "BitmapAnd"]


def test_spend_groups_read_the_covering_index(
    db_session: Session, test_viewer_user: models.User, large_table_costs: None
) -> None:
    """Spend groupings read their window of receipts from the covering index."""
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    db_session.add(
        models.ApiUsage(
            user_id=test_viewer_user.id,
            account_id=test_viewer_user.account_id,
            endpoint="/example",
            status_code=200,
            duration=1,
            method="POST",
            action_type="model_gateway",
            timestamp=(NOW - timedelta(hours=1)).replace(tzinfo=None),
            estimated_cost=1,
            model_alias="example",
        )
    )
    db_session.flush()
    _only_index(db_session, "api_usage", "ix_api_usage_spend_groups")
    window: dict[str, Any] = dict(
        account_id=str(test_viewer_user.account_id),
        start=NOW - timedelta(days=30),
        end=NOW,
    )
    # People are read through the per-user index, already fast on a copy.
    for dimension in ("agent", "flow", "model"):
        plans = _plans(
            db_session,
            lambda d=dimension: (
                spend_groups.spend_groups(
                    db_session,
                    dimension=d,
                    prior_start=NOW - timedelta(days=60),
                    **window,
                ),
                spend_groups.group_labels(db_session, dimension=d, **window),
            ),
        )
        scans = [
            n
            for p in plans
            for n in _nodes(p)
            if n.get("Relation Name") == "api_usage" and "Scan" in n["Node Type"]
        ]
        assert scans, dimension
        names = {scan.get("Index Name") for scan in scans}
        assert "ix_api_usage_spend_groups" in names, (dimension, names)


def test_legacy_parent_is_probed_by_approval_id_alone() -> None:
    """The parent lookup filters on the action only after the id probe.

    On a copy of a large installation a WHERE on the action let PostgreSQL
    AND the action index, every approval creation of the table, into each
    child's lookup; that took most of a 24 hour page. Tiny tables never plan
    that BitmapAnd, so the statement's shape is pinned here instead.
    """
    sql = str(
        audit_events._legacy_correlation(uuid4(), "x").compile(
            dialect=postgresql.dialect()
        )
    )
    where = sql[sql.index("WHERE", sql.index("FROM")) :]
    assert "FILTER (WHERE" in sql
    assert "approval_created" not in where


def test_refused_receipts_do_not_probe_the_session_index() -> None:
    """Unlinked receipts are recognised on the row, not through an index.

    ``runtime_session_id IS NULL`` let PostgreSQL AND the session id index,
    one entry per receipt of every tenant, into the Spend agent and flow
    reads on a copy of a large installation. Tiny tables never plan it, so
    the statement's shape is pinned here instead.
    """
    from preloop.models.crud.spend_visibility import report_usage

    receipts, _ = report_usage(uuid4(), text("true"))
    sql = str(select(1).select_from(receipts).compile(dialect=postgresql.dialect()))
    assert "num_nulls(api_usage.runtime_session_id) = " in sql


def test_a_group_count_counts_that_group(
    db_session: Session, busy_day: dict[str, Any]
) -> None:
    """``read(count=True, group=...)`` stays scoped to the group."""
    account = busy_day["account"]
    assert (
        audit_events.read(db_session, account, DAY, group="call:call-one", count=True)
        == 1
    )
    assert (
        audit_events.read(db_session, account, DAY, group="call:none", count=True) == 0
    )

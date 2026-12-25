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


def test_text_search_finds_what_the_single_read_found(
    db_session: Session,
    busy_day: dict[str, Any],
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unlinked rows are searched apart; the lines and counts stay the same."""
    account = busy_day["account"]
    test_viewer_user.full_name = "Jane Doe"
    at = NOW - timedelta(minutes=50)
    plain = _audit(db_session, test_viewer_user, at, tool_name="refund_100%")
    named = _audit(db_session, test_viewer_user, at, managed_agent_name="Orders bot")
    keyed = _audit(
        db_session,
        test_viewer_user,
        at,
        runtime_principal_type="api_key",
        runtime_principal_name="Orders key",
    )
    other = _audit(db_session, test_viewer_user, at, agent_name="b")
    other.user_id = None
    db_session.flush()
    searches = {
        "refund_100%": 1,
        "orders bot": 1,
        "ORDERS KEY": 0,
        str(plain.id): 1,
        str(named.id)[:13]: 1,
        "call-one": 1,
        "legacy": None,
        str(busy_day["old"].id): None,
        "approved": None,
        "jane": None,
        plain.action: None,
        # Text cannot match across the end of one column and the next.
        f"{plain.resource_type}refund": 0,
        f"{plain.action}{plain.resource_id or plain.resource_type}": 0,
        "no such thing": 0,
    }
    assert keyed.details["runtime_principal_name"] == "Orders key"

    def lines(q: str) -> tuple[list[Any], tuple[int, bool], list[Any]]:
        filters = {**DAY, "q": q}
        page = audit_events.read(db_session, account, filters, limit=100)
        first = audit_events.read(db_session, account, filters, limit=2)
        after = (
            audit_events.read(
                db_session,
                account,
                filters,
                limit=2,
                before=(first[-1][0].stamp, first[-1][0].id),
            )
            if first
            else []
        )
        return (
            [r[0].group_id for r in page],
            audit_events.count_groups(db_session, account, filters),
            [r[0].group_id for r in first + after],
        )

    split = {q: lines(q) for q in searches}
    monkeypatch.setattr(audit_events, "_splits", lambda filters: False)
    for q, expected in searches.items():
        assert split[q] == lines(q), q
        assert split[q][1] == (len(split[q][0]), False), q
        assert expected is None or len(split[q][0]) == expected, q


def test_text_search_count_stops_before_the_joins(
    db_session: Session, busy_day: dict[str, Any]
) -> None:
    """Past the cap a count reads unlinked rows only, never the linked ones."""
    account = busy_day["account"]
    filters = {**DAY, "q": "a"}
    counted: list[Any] = []
    plans = _plans(
        db_session,
        lambda: counted.append(
            audit_events.count_groups(db_session, account, filters, cap=5)
        ),
    )
    assert counted == [(5, True)]
    assert len(plans) == 1
    assert not any(
        n.get("Relation Name") == "approval_request" for n in _nodes(plans[0])
    )


def test_text_search_reads_linked_rows_by_index(
    db_session: Session, busy_day: dict[str, Any], large_table_costs: None
) -> None:
    """The rows that need joins come from their own small index."""
    _only_index(
        db_session,
        "audit_log",
        "ix_audit_log_linked_time",
        "ix_audit_log_account_approval",
    )
    plans = _plans(
        db_session,
        lambda: audit_events.count_groups(
            db_session, busy_day["account"], {**DAY, "q": "no such thing"}, cap=5
        ),
    )
    assert "ix_audit_log_linked_time" in _indexes(plans)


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


# --- Cost of work, work items and agent activity on a large account. ---
#
# On a restored copy of a large installation one account had about 330
# thousand session receipts a month, one per heap page, with a metadata
# document of about 5 kB. A work item read or a session share selects about a
# hundred thousand of them, and PostgreSQL estimated a few dozen: it checked
# the visibility of every receipt again by primary key, compared each one with
# every visible session, and sorted the wide rows. The reads below fold the
# receipts into slices first; these tests keep each result identical to the
# receipt-by-receipt read on a fixture with that mix, and pin the shapes.


def _receipt(
    db: Session,
    account_id: Any,
    minutes: int,
    **fields: Any,
) -> models.ApiUsage:
    values: dict[str, Any] = dict(
        account_id=account_id,
        action_type="model_gateway",
        endpoint="/v1/messages",
        method="POST",
        status_code=200,
        duration=0.1,
        model_alias="example-model",
        prompt_tokens=8,
        completion_tokens=2,
        total_tokens=10,
        estimated_cost=1.25,
        currency="USD",
        cost_source="catalog",
        timestamp=(NOW - timedelta(minutes=minutes)).replace(tzinfo=None),
    )
    values.update(fields)
    row = models.ApiUsage(**values)
    db.add(row)
    return row


@pytest.fixture
def shared_receipts(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> dict[str, Any]:
    """Many receipts per contributor, in every visibility and price state.

    - a visible session with subscription receipts, an unpriced one, an
      unknown price, a second currency in one slice and two principals;
    - a session whose parent was reached through a protected key, so its
      named dimensions are hidden;
    - a flow run with an unlinked receipt through a protected key (refused)
      and ordinary ones;
    - another tenant's receipts on the same sessions, interleaved.
    """
    from preloop.models.crud import crud_flow, crud_flow_execution
    from preloop.models.schemas.flow import FlowCreate
    from preloop.models.schemas.flow_execution import FlowExecutionCreate

    db = db_session
    account = test_viewer_user.account_id
    other = test_user.account_id
    flow = crud_flow.create(
        db=db,
        flow_in=FlowCreate(
            name="Example flow",
            prompt_template="example",
            trigger_event_source="github",
            trigger_event_types=["issue_opened"],
            agent_type="openhands",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            is_enabled=True,
            account_id=account,
        ),
        account_id=account,
    )
    run = crud_flow_execution.create(
        db,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id, status="SUCCEEDED", trigger_event_details={}
        ),
    )
    keys = {}
    for name, protected in (("ordinary", False), ("protected", True)):
        key = models.ApiKey(
            account_id=account,
            user_id=test_viewer_user.id,
            name=name,
            key_hash=uuid4().hex,
            is_active=False,
            context_data={"builtin_agent": protected},
        )
        db.add(key)
        keys[name] = key
    db.flush()

    def session(name: str, **edges: Any) -> Any:
        row = models.RuntimeSession(
            account_id=account,
            session_source_type="custom",
            session_source_id=name,
            started_at=(NOW - timedelta(days=2)).replace(tzinfo=None),
            **edges,
        )
        db.add(row)
        db.flush()
        return row.id

    clean = session("clean")
    parent = session("parent")
    hidden = session("hidden", parent_session_id=parent, root_session_id=parent)
    # The parent's older receipt through a protected key vetoes its subtree.
    _receipt(
        db, account, 3000, runtime_session_id=parent, api_key_id=keys["protected"].id
    )
    principal = dict(runtime_principal_type="custom", runtime_principal_name="Example")
    for i in range(24):
        common = dict(user_id=test_viewer_user.id, api_key_id=keys["ordinary"].id)
        named = dict(principal, runtime_principal_id=f"agent-{i % 2}")
        _receipt(
            db,
            account,
            60 + i,
            runtime_session_id=clean,
            cost_source="subscription",
            estimated_cost=0,
            meta_data={"api_equivalent_cost": 0.5 + i / 100},
            **common,
            **named,
        )
        _receipt(db, account, 61 + i, runtime_session_id=hidden, **common, **named)
        _receipt(db, account, 62 + i, flow_execution_id=run.id, flow_id=flow.id)
        _receipt(db, other, 63 + i, runtime_session_id=clean)
    _receipt(db, account, 90, runtime_session_id=clean, cost_source="unpriced")
    _receipt(db, account, 91, runtime_session_id=clean, estimated_cost=None)
    _receipt(
        db, account, 92, runtime_session_id=clean, currency="EUR", model_alias="eu"
    )
    _receipt(db, account, 93, runtime_session_id=clean, model_alias="eu")
    _receipt(db, account, 94, flow_execution_id=run.id, api_key_id=keys["protected"].id)
    db.flush()
    return dict(account=account, clean=clean, hidden=hidden, run=run.id, flow=flow.id)


def _receipt_by_receipt(
    db: Session, *, identify: bool, **window: Any
) -> list[dict[str, Any]]:
    """The previous read: visibility and price columns checked per receipt."""
    from sqlalchemy import and_, case, func, or_

    from preloop.models.crud.api_usage import (
        exclude_customer_overhead_condition,
        gateway_action_condition,
    )
    from preloop.models.crud.fleet_activity import _missing_cost, _naive, _totals
    from preloop.models.crud.pull_request_cost import coverage_columns
    from preloop.models.crud.spend_visibility import report_usage

    usage, execution = models.ApiUsage, models.FlowExecution
    account_id = window["account_id"]
    owner = []
    if window["execution_ids"]:
        owner.append(usage.flow_execution_id.in_(list(window["execution_ids"])))
    if window["session_ids"]:
        owner.append(
            usage.flow_execution_id.is_(None)
            & usage.runtime_session_id.in_(list(window["session_ids"]))
        )
    selection = and_(
        usage.account_id == account_id,
        gateway_action_condition(),
        exclude_customer_overhead_condition(),
        or_(*owner),
        usage.timestamp >= _naive(window["since"]),
        usage.timestamp <= _naive(window["until"]),
    )
    receipts, visible = report_usage(account_id, selection)
    identifiable = visible.label("identifiable")
    flow_id = func.coalesce(usage.flow_id, execution.flow_id)
    model = func.coalesce(usage.model_alias, "unknown")
    rows = (
        select(
            usage.flow_execution_id.label("flow_execution_id"),
            identifiable,
            usage.runtime_session_id.label("runtime_session_id"),
            flow_id.label("flow_id"),
            model.label("model"),
            usage.user_id.label("user_id"),
            usage.runtime_principal_type.label("principal_type"),
            usage.runtime_principal_id.label("principal_id"),
            func.max(usage.runtime_principal_name).label("principal_name"),
            func.sum(usage.total_tokens).label("total_tokens"),
            *coverage_columns(usage)[1:],
            *_totals(usage, missing_cost=_missing_cost(usage, lookup_budget=False)),
        )
        .select_from(receipts)
        .outerjoin(execution, execution.id == usage.flow_execution_id)
        .where(selection)
        .group_by(
            identifiable,
            usage.flow_execution_id,
            usage.runtime_session_id,
            flow_id,
            model,
            usage.user_id,
            usage.runtime_principal_type,
            usage.runtime_principal_id,
        )
        .subquery()
    )
    named = {"flow_id", "principal_type", "principal_id", "principal_name"}
    projection = select(
        *(
            case((rows.c.identifiable & identify, column)).label(column.key)
            if column.key in named
            else column
            for column in rows.c
            if column.key != "identifiable"
        )
    )
    return [dict(r) for r in db.execute(projection).mappings()]


def _comparable(rows: list[Any]) -> list[dict[str, Any]]:
    def key(row: dict[str, Any]) -> tuple[str, ...]:
        return tuple(str(row[k]) for k in sorted(row) if k not in _AMOUNTS)

    result = []
    for row in sorted((dict(r) for r in rows), key=key):
        for name in _AMOUNTS:
            if row.get(name) is not None:
                row[name] = pytest.approx(float(row[name]))
        result.append(row)
    return result


_AMOUNTS = {"estimated_cost", "usd", "api_equivalent_cost"}


@pytest.mark.parametrize("identify", [True, False])
def test_contributor_slices_match_the_receipt_by_receipt_read(
    db_session: Session, shared_receipts: dict[str, Any], identify: bool
) -> None:
    """Folding receipts into slices first changes no row, total or name."""
    from preloop.models.crud.work_item_cost import contributor_usage

    window: dict[str, Any] = dict(
        account_id=shared_receipts["account"],
        execution_ids={shared_receipts["run"]} if identify else set(),
        session_ids={shared_receipts["clean"], shared_receipts["hidden"]},
        since=NOW - timedelta(days=1),
        until=NOW,
    )
    rows = contributor_usage(db_session, limit=1000, identify=identify, **window)
    expected = _receipt_by_receipt(db_session, identify=identify, **window)
    assert len(rows) == len(expected) > 5
    assert _comparable(rows) == _comparable(expected)
    # The fixture covers each state the slices must keep apart.
    named: dict[Any, set[Any]] = {}
    for row in rows:
        named.setdefault(row["runtime_session_id"], set()).add(row["principal_id"])
    if identify:
        assert named[shared_receipts["clean"]] > {None}
        assert named[shared_receipts["hidden"]] == {None}
        assert any(r["flow_id"] is None for r in rows if r["flow_execution_id"])
        assert any(r["flow_id"] for r in rows if r["flow_execution_id"])
    else:
        assert not any(r["principal_id"] or r["flow_id"] for r in rows)
    assert any(r["currency"] is None and r["partial"] for r in rows)
    assert any(r["api_equivalent_cost"] for r in rows)
    assert all(isinstance(r["request_count"], int) for r in rows)


def test_contributor_reads_each_receipt_once(
    db_session: Session, shared_receipts: dict[str, Any], large_table_costs: None
) -> None:
    """No receipt is fetched again by its id, and shares skip visibility.

    The receipt-by-receipt read joined a per-receipt veto on the primary key:
    on a copy of a large installation that was a probe per receipt, about a
    hundred thousand, through a cache that never hit.
    """
    from preloop.models.crud.work_item_cost import contributor_usage

    window: dict[str, Any] = dict(
        account_id=shared_receipts["account"],
        execution_ids={shared_receipts["run"]},
        session_ids={shared_receipts["clean"], shared_receipts["hidden"]},
        since=NOW - timedelta(days=1),
        until=NOW,
        limit=1000,
    )
    plans = _plans(db_session, lambda: contributor_usage(db_session, **window))
    assert "api_usage_pkey" not in _indexes(plans)
    window["execution_ids"] = set()
    plans = _plans(
        db_session, lambda: contributor_usage(db_session, identify=False, **window)
    )
    relations = [
        n.get("Relation Name") for p in plans for n in _nodes(p) if "Relation Name" in n
    ]
    assert relations == ["api_usage"]


def test_session_shares_read_only_wanted_sessions(
    db_session: Session,
    shared_receipts: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project or key filter drops sessions before their usage is read.

    A kept session still divides its spend among all its pull requests, so
    each share is the one the unfiltered read gives.
    """
    from preloop.services import work_item_cost

    account = shared_receipts["account"]
    first = "https://github.com/example/api/pull/1"
    second = "https://github.com/example/web/pull/2"
    for session, urls in (
        (shared_receipts["clean"], (first, second)),
        (shared_receipts["hidden"], (second,)),
    ):
        for url in urls:
            db_session.add(
                models.RuntimeSessionActivity(
                    account_id=account,
                    runtime_session_id=session,
                    activity_type="tool_call",
                    tool_name="create_pull_request",
                    status="succeeded",
                    metadata_={
                        "work_ref": {
                            "kind": "pull_request",
                            "host": "github.com",
                            "repo": "/".join(url.split("/")[3:5]),
                            "ref": "#" + url.rsplit("/", 1)[1],
                        }
                    },
                    timestamp=(NOW - timedelta(minutes=30)).replace(tzinfo=None),
                )
            )
    db_session.flush()
    read: list[set[Any]] = []
    original = work_item_cost.crud.contributor_usage

    def spy(*args: Any, **kwargs: Any) -> Any:
        read.append(set(kwargs["session_ids"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(work_item_cost.crud, "contributor_usage", spy)
    window = (account, NOW - timedelta(days=1), NOW)
    every = work_item_cost.session_shares(db_session, *window)
    some = work_item_cost.session_shares(
        db_session, *window, wanted=lambda key: key == first
    )
    assert read == [
        {shared_receipts["clean"], shared_receipts["hidden"]},
        {shared_receipts["clean"]},
    ]
    assert every is not None and some is not None
    kept = [s for s in some if s["key"] == first]
    assert kept == [s for s in every if s["key"] == first]
    assert [s["share"] for s in kept] == [0.5]


def test_session_shares_leave_out_an_overflow_without_reading_it(
    db_session: Session,
    shared_receipts: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At the call limit the index count says so; no stored call is read."""
    from preloop.services import work_item_cost

    account = shared_receipts["account"]
    for minutes in (10, 11):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=account,
                runtime_session_id=shared_receipts["clean"],
                activity_type="tool_call",
                tool_name="create_pull_request",
                status="succeeded",
                metadata_={"work_ref": {"kind": "pull_request"}},
                timestamp=(NOW - timedelta(minutes=minutes)).replace(tzinfo=None),
            )
        )
    db_session.flush()
    monkeypatch.setattr(work_item_cost, "LINK_LIMIT", 2)
    fetched: list[int] = []
    original = work_item_cost.crud.work_ref_calls
    monkeypatch.setattr(
        work_item_cost.crud,
        "work_ref_calls",
        lambda *a, **kw: fetched.append(1) or original(*a, **kw),
    )
    window = (account, NOW - timedelta(days=1), NOW)
    assert work_item_cost.session_shares(db_session, *window) is None
    assert fetched == []
    monkeypatch.setattr(work_item_cost, "LINK_LIMIT", 3)
    assert work_item_cost.session_shares(db_session, *window) == []
    assert fetched == [1]


def test_decider_filter_builds_its_approvals_once() -> None:
    """The deciders' approvals are one InitPlan array, not a semijoin.

    As a semijoin PostgreSQL estimated the deciders at one row and re-ran
    the subquery inside a nested loop, 63 times for one day's count on a
    copy of a large installation. Tiny tables never plan that loop, so the
    statement's shape is pinned here instead.
    """
    events = audit_events._events(uuid4(), {**DAY, "decider": "Jane"})
    sql = str(select(events).compile(dialect=postgresql.dialect()))
    assert sql.count("= ANY (array((SELECT") == 2
    assert " IN (SELECT anon" not in sql


def test_decider_filter_keeps_its_rows(
    db_session: Session, busy_day: dict[str, Any], test_viewer_user: models.User
) -> None:
    """A decider's approval and its call stay selected; others do not."""
    account = busy_day["account"]
    approval = db_session.scalars(
        select(models.ApprovalRequest).where(
            models.ApprovalRequest.account_id == account,
            models.ApprovalRequest.correlation_id == "call-one",
        )
    ).one()
    approval.resolved_at = (NOW - timedelta(minutes=1)).replace(tzinfo=None)
    db_session.add(
        models.ApprovalEvent(
            account_id=account,
            approval_request_id=approval.id,
            event_type="approved",
            detail="approved",
            actor_id=test_viewer_user.id,
            timestamp=(NOW - timedelta(minutes=1)).replace(tzinfo=None),
        )
    )
    db_session.flush()
    name = test_viewer_user.full_name or test_viewer_user.username
    chosen = {**DAY, "decider": name[1:-1]}
    nobody = {**DAY, "decider": "no such decider"}
    page = audit_events.read(db_session, account, chosen, limit=50)
    assert page
    assert audit_events.count_groups(db_session, account, chosen)[0] == 1
    assert audit_events.read(db_session, account, nobody, limit=50) == []
    assert audit_events.count_groups(db_session, account, nobody)[0] == 0

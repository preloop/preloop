"""Home's activity reads stay in proportion to what they show."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, case, event, func, insert, literal, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import briefing_activity, briefing_traffic, crud_account
from preloop.models.crud.console_briefing import Read
from preloop.models.crud.console_inbox import InboxAccess
from preloop.models.models.audit_log import ACTIVITY_ERROR_STATUSES
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _member
from tests.models.crud.test_overview_pulse import _audit, _session

RIGHTS = {"audit", "flows", "cost", "agents", "models", "sessions", "people"}
#: Routine events, far more than any page or filtered selection needs.
ROUTINE = 6000
#: Refused calls, each with a request of its own.
REFUSED = 60
#: Events carry about this much detail. With narrow rows a small test table fits
#: so few pages that opening all of them costs the planner no more than an index.
PADDING = {"padding": "x" * 1000}
KINDS = ("tool", "audit", "approval", "session", "run")


def _read(db: Session, user: models.User, now: datetime, **values: Any) -> Read:
    """Build a reader of 30 days who may see everything unless told otherwise."""
    fields = {
        "owner": None,
        "rights": set(RIGHTS),
        "inbox": InboxAccess(view_approvals=True),
        "period": "30d",
        "limit": 6,
        "cursor": None,
        **values,
    }
    return Read(db, user, "scope", now=now, **fields)


def _routine(db: Session, account: UUID, now: datetime) -> None:
    """Record many allowed model requests, evenly over 29 days."""
    log = models.AuditLog
    n = func.generate_series(1, ROUTINE).column_valued("n")
    db.execute(
        insert(log).from_select(
            [
                "id",
                "account_id",
                "action",
                "resource_type",
                "status",
                "details",
                "timestamp",
            ],
            select(
                func.gen_random_uuid(),
                literal(account),
                literal("model_gateway_request"),
                literal("model_gateway"),
                literal("success"),
                literal({"runtime_principal_type": "managed_agent", **PADDING}, JSONB),
                literal(now.replace(tzinfo=None))
                - n * literal(timedelta(days=29) / ROUTINE),
            ),
        )
    )


def _seed_events(db: Session, account: UUID, agent: UUID, now: datetime) -> None:
    """Record a busy account's events, and a busier neighbour's.

    Alone in the table, an account's events are as cheap to find by time or by
    action only. Failures stay rare, as they are in practice.
    """
    log = models.AuditLog
    _routine(db, account, now)
    by_agent = {"managed_agent_id": str(agent)}
    for index in range(REFUSED):
        at = now - timedelta(hours=6 * index + 1)
        for status, tool, details in (
            ("declined", "example", {"correlation_id": f"call-{index}"}),
            ("executed", "create_issue", by_agent),
            ("failed", "example", by_agent),
        ):
            details = {**details, **PADDING}
            _audit(db, account, "tool_call", status, at, details, tool)
    db.flush()
    names = ["action", "resource_type", "resource_id", "status", "details", "timestamp"]
    copies = func.generate_series(1, 20).table_valued("n").render_derived()
    db.execute(
        insert(log).from_select(
            ["id", "account_id", *names],
            select(
                func.gen_random_uuid(),
                literal(uuid4()),
                *(getattr(log, name) for name in names),
            )
            .select_from(log)
            .join(copies, copies.c.n <= case((log.status == "executed", 20), else_=3)),
        )
    )


def _seed_account(db: Session, account: UUID, agent: UUID, now: datetime) -> Any:
    """Add what the events refer to: a person, an agent, requests and a run."""
    crud_account.create(
        db, obj_in={"id": account, "organization_name": "Example"}, commit=False
    )
    user = _member(db, account)
    workflow = _seed(db, user, "workflow")
    recent = (now - timedelta(hours=1)).replace(tzinfo=None)
    _seed(db, user, "failed").start_time = recent
    _session(db, account, "example").started_at = recent
    db.add(
        models.ManagedAgent(
            id=agent,
            account_id=account,
            session_source_type="client",
            session_source_id="example",
            display_name="example",
            agent_kind="example",
            owner_user_id=user.id,
            lifecycle_updated_at=recent,
            last_seen_at=recent,
        )
    )
    for index in range(REFUSED):
        at = (now - timedelta(hours=6 * index + 1)).replace(tzinfo=None)
        db.add(
            models.ApprovalRequest(
                account_id=account,
                approval_workflow_id=workflow.id,
                status="declined",
                tool_name="example",
                tool_args={},
                correlation_id=f"call-{index}",
                requested_at=at,
                resolved_at=at,
            )
        )
    db.flush()
    return user


@pytest.fixture(scope="module")
def busy(db_engine: Engine) -> Iterator[tuple[Session, models.User, UUID]]:
    """Read a busy account from a private, vacuumed copy of ``audit_log``.

    The planner prefers an index-only scan only where VACUUM marked the pages
    visible. In the shared table that depends on what other tests left behind,
    or still hold open. A temporary table comes first on the search path and
    holds these rows only. Everything else is rolled back.
    """
    now = datetime.now(UTC)
    account, agent = uuid4(), uuid4()
    with db_engine.connect() as connection:
        level = connection.get_isolation_level()
        connection.rollback()
        connection.execution_options(isolation_level="AUTOCOMMIT")
        definitions = connection.scalars(
            text(
                "SELECT indexdef FROM pg_indexes WHERE tablename = 'audit_log' "
                "AND schemaname = current_schema()"
            )
        ).all()
        try:
            connection.execute(
                text("CREATE TEMP TABLE audit_log (LIKE audit_log INCLUDING DEFAULTS)")
            )
            for definition in definitions:
                connection.exec_driver_sql(
                    re.sub(
                        r" ON (?:ONLY )?\S+ ",
                        " ON pg_temp.audit_log ",
                        definition,
                        count=1,
                    ).replace("%", "%%")
                )
            with Session(connection) as db:
                _seed_events(db, account, agent, now)
                db.commit()
            # PARALLEL 0: a small container /dev/shm fails a parallel vacuum.
            connection.execute(text("VACUUM (PARALLEL 0, ANALYZE) pg_temp.audit_log"))
            connection.commit()
            connection.execution_options(isolation_level=level)
            with connection.begin() as transaction:
                with Session(
                    connection, join_transaction_mode="create_savepoint"
                ) as db:
                    user = _seed_account(db, account, agent, now)
                    db.execute(text("ANALYZE approval_request"))
                    # Ask for what an index can do, as on a table too large to scan.
                    db.execute(text("SET LOCAL enable_seqscan = off"))
                    db.execute(text("SET LOCAL jit = off"))
                    yield db, user, agent
                transaction.rollback()
        finally:
            connection.rollback()
            connection.execution_options(isolation_level="AUTOCOMMIT")
            connection.execute(text("DISCARD ALL"))
            connection.commit()
            connection.execution_options(isolation_level=level)


@contextmanager
def _statements(db: Session) -> Iterator[list[tuple[str, Any]]]:
    """Collect the statements a read sends."""
    seen: list[tuple[str, Any]] = []
    connection = db.connection()

    def record(_c: Any, _cur: Any, sql: str, params: Any, *_: Any) -> None:
        seen.append((sql, params))

    event.listen(connection, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(connection, "before_cursor_execute", record)


def _nodes(db: Session, sql: str, params: Any) -> Iterator[dict[str, Any]]:
    """Run one statement again and walk its plan."""
    pending = [
        db.connection()
        .exec_driver_sql("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + sql, params)
        .scalar_one()[0]["Plan"]
    ]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(node.get("Plans", ()))


def _cost(db: Session, seen: list[tuple[str, Any]]) -> tuple[int, int]:
    """Return the most audit events and join candidates one statement handled.

    Rows answered by an index alone are not opened, so they do not count.
    """
    opened, discarded = [0], [0]
    for sql, params in seen:
        if "audit_log" not in sql or not sql.lstrip().startswith(("SELECT", "WITH")):
            continue
        rows = joins = 0
        for node in _nodes(db, sql, params):
            loops = node["Actual Loops"]
            joins += node.get("Rows Removed by Join Filter", 0) * loops
            if (
                node.get("Relation Name") == "audit_log"
                and node["Node Type"] != "Index Only Scan"
            ):
                rows += loops * (
                    node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
                )
        opened.append(rows)
        discarded.append(joins)
    return max(opened), max(discarded)


@pytest.mark.parametrize("lean", [False, True])
@pytest.mark.parametrize(
    ("kind", "mode", "one_agent"),
    [
        (None, "all", False),
        (None, "errors", False),
        (None, "work", False),
        (None, "all", True),
        (None, "errors", True),
        *((kind, "all", False) for kind in KINDS),
    ],
)
def test_activity_opens_only_the_events_it_shows(
    busy: tuple[Session, models.User, UUID],
    monkeypatch: pytest.MonkeyPatch,
    kind: str | None,
    mode: str,
    one_agent: bool,
    lean: bool,
) -> None:
    """No selection reads the account's whole period, on any page."""
    monkeypatch.setattr(briefing_activity, "MAX_EVENTS", 50)
    db, user, agent = busy
    now = datetime.now(UTC)
    cursor = None
    for _ in range(2):
        read = _read(db, user, now, cursor=cursor)
        with _statements(db) as seen:
            result = briefing_activity.activity(
                read, kind, agent if one_agent else None, mode, lean=lean
            )
        assert result.items
        opened, discarded = _cost(db, seen)
        assert opened < ROUTINE / 5
        # Each refused call finds its request without trying all the others.
        assert discarded < REFUSED * 10
        cursor = result.next_cursor
        if cursor is None:
            break


def test_usage_counts_tool_calls_without_opening_them(
    busy: tuple[Session, models.User, UUID],
) -> None:
    """The call total beside the spend comes from the index of tool calls."""
    db, user, _ = busy
    read = _read(db, user, datetime.now(UTC))
    with _statements(db) as seen:
        result = briefing_traffic.usage(read, "dollars")
    assert result.details["tool_calls"] == 3 * REFUSED
    assert _cost(db, seen) == (0, 0)


def test_error_index_covers_every_error_status() -> None:
    """A status outside the partial index would fall back to a full read."""
    assert briefing_activity.ERROR_STATES == ACTIVITY_ERROR_STATUSES
    assert set(briefing_traffic.ERRORS) <= set(ACTIVITY_ERROR_STATUSES)


def _mixed(
    db: Session, user: models.User, other: models.User, now: datetime
) -> dict[str, Any]:
    """Record every kind of event, many at the same instant, in two accounts."""
    agent = _seed(db, user, "agent")
    colleague = _member(db, user.account_id)
    workflow = _seed(db, user, "workflow")
    shared = now - timedelta(minutes=5)
    for account in (user.account_id, other.account_id):
        for index in range(4):
            for action, status, tool, details in (
                ("tool_call", "executed", "create_issue", {}),
                ("tool_call", "failed", "example", {}),
                ("tool_call", "executed", "example", {"managed_agent_id": "x"}),
                ("permission_check", "success", None, {}),
                ("policy_deny", "success", "example", {}),
                (
                    "read",
                    "success",
                    None,
                    {"actor_managed_agent_id": str(agent.id)},
                ),
                (
                    "model_gateway_request",
                    "success",
                    None,
                    {
                        "runtime_principal_type": "managed_agent",
                        "runtime_principal_id": str(agent.id),
                    },
                ),
            ):
                at = shared if index % 2 else shared - timedelta(days=index)
                _audit(db, account, action, status, at, details, tool)
    for person, status in ((user, "failed"), (colleague, "executed")):
        db.add(
            models.AuditLog(
                account_id=user.account_id,
                user_id=person.id,
                action="tool_call",
                resource_id="create_issue",
                status=status,
                details={},
                timestamp=shared.replace(tzinfo=None),
            )
        )
    for _ in range(3):
        db.add(
            models.ApprovalRequest(
                account_id=user.account_id,
                approval_workflow_id=workflow.id,
                status="approved",
                tool_name="example",
                tool_args={},
                requested_at=shared.replace(tzinfo=None),
                resolved_at=shared.replace(tzinfo=None),
            )
        )
        _seed(db, user, "failed").start_time = shared.replace(tzinfo=None)
        session = _session(db, user.account_id, "example")
        session.started_at = shared.replace(tzinfo=None)
    db.flush()
    return {"agent": agent, "colleague": colleague}


def _walk(
    db: Session, user: models.User, now: datetime, *selection: Any, **values: Any
) -> tuple[list[str], Any]:
    """Follow every page and return the ids in order, with the first answer."""
    ids: list[str] = []
    first = cursor = None
    for _ in range(100):
        read = _read(db, user, now, cursor=cursor, limit=2, **values)
        result = briefing_activity.activity(read, *selection)
        first = first or result
        ids += [uid for item in result.items for uid in item["ids"]]
        cursor = result.next_cursor
        if cursor is None:
            return ids, first
    raise AssertionError("The pages never end.")


@pytest.mark.parametrize("cap", [1, 3, 500])
def test_pages_and_bars_agree_for_every_selection(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    cap: int,
) -> None:
    """Each event is shown once, counted once, and only in its own account."""
    monkeypatch.setattr(briefing_activity, "MAX_EVENTS", cap)
    now = datetime.now(UTC)
    agent = _mixed(db_session, test_user, test_viewer_user, now)["agent"]
    totals = {}
    for kind in (None, *KINDS):
        for mode in ("all", "errors", "work"):
            for one in (None, agent.id):
                ids, first = _walk(db_session, test_user, now, kind, one, mode)
                counts = first.details["counts"]
                bars = first.details["histogram"]
                assert len(ids) == len(set(ids)) == counts["total"]
                for key, values in bars.items():
                    assert sum(value or 0 for value in values) == counts[key]
                totals[kind, mode, one] = counts
    for mode in ("all", "errors", "work"):
        for one in (None, agent.id):
            parts = [totals[kind, mode, one]["total"] for kind in KINDS]
            assert totals[None, mode, one]["total"] == sum(parts)
    everything = totals[None, "all", None]
    assert everything == {
        "total": 28 + 2 + 9,
        "calls": 14,
        "errors": 5,
        "work": 5,
        "sessions": 3,
        "decided": 3,
        "audit": 30,
        "failed_runs": 3,
    }
    assert totals[None, "work", None]["total"] == everything["work"]
    assert totals[None, "errors", None]["errors"] == everything["errors"]
    # Four model requests, and four reads that only name the agent as a label.
    assert totals[None, "all", agent.id]["total"] == 8


def test_member_pages_hold_only_their_own_events(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Without the audit right, a label never turns an event into one's own."""
    now = datetime.now(UTC)
    seeded = _mixed(db_session, test_user, test_viewer_user, now)
    rights = RIGHTS - {"audit"}
    mine = {"owner": test_user.id, "rights": rights}
    ids, first = _walk(db_session, test_user, now, "audit", None, "all", **mine)
    # The agent belongs to this person. Its reads are named by the label only.
    assert len(ids) == 4 and first.details["personal"]
    ids, _ = _walk(db_session, test_user, now, "tool", None, "all", **mine)
    assert len(ids) == 1
    ids, _ = _walk(db_session, test_user, now, None, None, "work", **mine)
    assert ids == []
    agent = seeded["agent"].id
    ids, _ = _walk(db_session, test_user, now, None, agent, "all", **mine)
    assert len(ids) == 4
    with pytest.raises(PermissionError):
        _walk(db_session, test_user, now, None, uuid4(), "all", **mine)
    person = seeded["colleague"]
    theirs = {"owner": person.id, "rights": rights}
    ids, _ = _walk(db_session, person, now, "audit", None, "all", **theirs)
    assert ids == []
    ids, _ = _walk(db_session, person, now, None, None, "work", **theirs)
    assert len(ids) == 1

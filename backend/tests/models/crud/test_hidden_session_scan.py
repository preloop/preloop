"""Account-wide lists must hide reserved sessions without reading every receipt."""

from datetime import UTC, datetime, timedelta
from typing import Any, Iterator
from uuid import UUID, uuid4

from sqlalchemy import event, insert, select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.flow_visibility import ordinary_session_id

NOW = datetime.now(UTC).replace(tzinfo=None)
RECEIPTS = 6000


def _create(db: Session, model: Any, **values: Any) -> Any:
    return CRUDBase(model).create(db, obj_in=values, commit=False)


def _flow(db: Session, account_id: UUID, *, reserved: bool = False) -> models.Flow:
    return _create(
        db,
        models.Flow,
        account_id=account_id,
        name=f"Example {uuid4()}",
        prompt_template="",
        agent_config={},
        is_enabled=True,
        builtin_agent=reserved,
    )


def _run(db: Session, flow: models.Flow, **values: Any) -> models.FlowExecution:
    return _create(
        db, models.FlowExecution, flow_id=flow.id, status="SUCCEEDED", **values
    )


def _session(db: Session, account_id: UUID, **values: Any) -> UUID:
    fields = {
        "session_source_type": "local",
        "session_source_id": str(uuid4()),
        "started_at": NOW,
        "title": "Example",
        **values,
    }
    row = _create(db, models.RuntimeSession, account_id=account_id, **fields)
    return UUID(str(row.id))


def _receipt(account_id: UUID, session_id: UUID | None, **link: Any) -> dict[str, Any]:
    return dict(
        id=uuid4(),
        account_id=account_id,
        runtime_session_id=session_id,
        endpoint="/example",
        method="GET",
        status_code=200,
        duration=0,
        action_type="model_gateway",
        timestamp=NOW - timedelta(days=9),
        flow_id=link.get("flow_id"),
        flow_execution_id=link.get("flow_execution_id"),
        runtime_principal_type=link.get("runtime_principal_type"),
        runtime_principal_id=link.get("runtime_principal_id"),
    )


def _listed(db: Session, account_id: UUID) -> set[UUID]:
    """The rule in the form the session list uses."""
    session = models.RuntimeSession
    return set(
        db.scalars(
            select(session.id).where(
                session.account_id == account_id,
                ordinary_session_id(session.id, account_id),
            )
        )
    )


def _read_one_by_one(db: Session, account_id: UUID) -> set[UUID]:
    """The same rule in the form a read of one session uses."""
    session = models.RuntimeSession
    ids = db.scalars(select(session.id).where(session.account_id == account_id)).all()
    return {
        key
        for key in ids
        if db.scalar(select(ordinary_session_id(key, account_id, target_id=key)))
    }


def test_every_link_to_a_reserved_run_hides_the_session(
    db_session: Session, test_user: models.User, create_user: Any
) -> None:
    """Each kind of link hides on its own; near misses stay listed."""
    db = db_session
    aid = UUID(str(test_user.account_id))
    other = UUID(str(create_user().account_id))
    reserved, shared = _flow(db, aid, reserved=True), _flow(db, aid)
    run, ordinary = _run(db, reserved), _run(db, shared)
    key = str(run.id)
    principal = dict(runtime_principal_type="flow_execution")

    # What the session itself says about its run.
    hidden = {
        f"source{suffix}": _session(
            db,
            aid,
            session_source_type="flow_execution",
            session_source_id=f"{identity}{suffix}",
        )
        for identity, suffix in (
            (key, ""),
            (key, ":native"),
            (key, "-idle"),
            (key.upper(), ":upper"),
        )
    }
    for name, identity in (
        ("principal", key),
        ("principal client", f"{key}:one"),
        ("principal idle", f"{key}-one"),
        ("principal upper", key.upper()),
    ):
        hidden[name] = _session(db, aid, runtime_principal_id=identity, **principal)

    # What one receipt says, alone and against a conflicting ordinary link.
    links: dict[str, dict[str, Any]] = {
        "receipt flow": dict(flow_id=reserved.id),
        "receipt flow, other run": dict(
            flow_id=reserved.id, flow_execution_id=ordinary.id
        ),
        "receipt run": dict(flow_execution_id=run.id),
        "receipt run, other flow": dict(flow_execution_id=run.id, flow_id=shared.id),
        "receipt principal and run": dict(
            flow_execution_id=run.id, runtime_principal_id=key, **principal
        ),
        "receipt principal": dict(runtime_principal_id=key, **principal),
        "receipt principal client": dict(
            runtime_principal_id=f"{key}:one", **principal
        ),
        "receipt principal idle": dict(runtime_principal_id=f"{key}-one", **principal),
        "receipt principal upper": dict(runtime_principal_id=key.upper(), **principal),
        "receipt principal, other run": dict(
            runtime_principal_id=key, flow_execution_id=ordinary.id, **principal
        ),
    }
    receipts = []
    for name, link in links.items():
        hidden[name] = _session(db, aid)
        receipts.append(_receipt(aid, hidden[name], **link))
        receipts.append(_receipt(aid, None, **link))

    # What an activity, a binding, a command or a conversation says.
    hidden["activity"] = _session(db, aid)
    _create(
        db,
        models.RuntimeSessionActivity,
        account_id=aid,
        runtime_session_id=hidden["activity"],
        flow_execution_id=run.id,
        activity_type="example",
    )
    for name, field in (
        ("live", "runtime_session_id"),
        ("history", "history_session_id"),
    ):
        hidden[name] = _session(db, aid)
        _run(
            db,
            reserved,
            trigger_event_details={"_agent_control": {field: str(hidden[name])}},
        )

    for name, owner in (
        ("command", dict(account_id=aid)),
        ("consumed command", dict(account_id=other, consuming_account_id=aid)),
    ):
        hidden[name] = _session(db, aid)
        _create(
            db,
            models.AgentControlCommand,
            runtime_session_id=hidden[name],
            flow_execution_id=run.id,
            command_id=str(uuid4()),
            envelope={},
            **owner,
        )
    hidden["conversation"] = _session(db, aid)
    thread = _create(
        db,
        models.FlowConversation,
        account_id=aid,
        owner_user_id=test_user.id,
        flow_id=reserved.id,
        max_turns=5,
        idle_timeout_seconds=60,
        state="ended",
    )
    _create(
        db,
        models.SessionBinding,
        account_id=aid,
        runtime_session_id=hidden["conversation"],
        conversation_id=thread.id,
        execution_id=ordinary.id,
        first_turn=1,
    )

    # Descendants, through either ancestor and at any depth, also in a cycle.
    for name in ("source", "receipt principal", "activity", "history"):
        hidden[f"child of {name}"] = _session(db, aid, parent_session_id=hidden[name])
        hidden[f"root {name}"] = _session(db, aid, root_session_id=hidden[name])
    parent = hidden["child of source"]
    for depth in range(4):
        parent = _session(db, aid, parent_session_id=parent)
        hidden[f"depth {depth}"] = parent
    start = db.get(models.RuntimeSession, hidden["child of source"])
    start.parent_session_id = parent
    start.root_session_id = hidden["source"]

    # Near misses: an ordinary run, a longer id, another type, another account.
    visible = {
        "plain": _session(db, aid),
        "ordinary run": _session(
            db,
            aid,
            session_source_type="flow_execution",
            session_source_id=str(ordinary.id),
        ),
        "longer id": _session(
            db,
            aid,
            session_source_type="flow_execution",
            session_source_id=f"{key}0",
        ),
        "other type": _session(db, aid, session_source_id=key),
    }
    visible["child of plain"] = _session(
        db, aid, parent_session_id=visible["plain"], root_session_id=visible["plain"]
    )
    for name, link in (
        ("ordinary receipt", dict(flow_id=shared.id, flow_execution_id=ordinary.id)),
        (
            "ordinary principal",
            dict(runtime_principal_id=str(ordinary.id), **principal),
        ),
        ("longer principal", dict(runtime_principal_id=f"{key}0", **principal)),
        (
            "user principal",
            dict(runtime_principal_type="user", runtime_principal_id=key),
        ),
    ):
        visible[name] = _session(db, aid)
        receipts.append(_receipt(aid, visible[name], **link))
    # A receipt of another account says nothing about this account's session.
    visible["foreign receipt"] = _session(db, aid)
    for link in (
        dict(flow_id=reserved.id),
        dict(flow_execution_id=run.id),
        dict(runtime_principal_id=key, **principal),
    ):
        receipts.append(_receipt(other, visible["foreign receipt"], **link))
    foreign = _session(
        db, other, session_source_type="flow_execution", session_source_id=key
    )
    db.execute(insert(models.ApiUsage), receipts)
    db.flush()

    listed = _listed(db, aid)
    assert {name for name, key in hidden.items() if key in listed} == set()
    assert {name for name, key in visible.items() if key not in listed} == set()
    assert listed == set(visible.values()) == _read_one_by_one(db, aid)
    assert _listed(db, other) == {foreign}

    page = crud_runtime_session.list_account_sessions(db, account_id=str(aid))
    assert page["total"] == len(visible)
    assert {UUID(item["id"]) for item in page["items"]} == set(visible.values())


def _plan(db: Session, sql: str, params: Any) -> dict[str, Any]:
    explained = "EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + sql
    return db.connection().exec_driver_sql(explained, params).scalar()[0]["Plan"]


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _read(plan: dict[str, Any], table: str) -> int:
    """Rows of a table, or entries of its indexes, that a statement read."""
    return sum(
        node["Actual Loops"]
        * (
            node["Actual Rows"]
            + node.get("Rows Removed by Filter", 0)
            + node.get("Rows Removed by Index Recheck", 0)
        )
        for node in _nodes(plan)
        if node.get("Relation Name") == table
        or node.get("Index Name", "").startswith(f"ix_{table}")
    )


def test_the_list_does_not_read_the_receipts_of_a_large_account(
    db_session: Session, test_user: models.User
) -> None:
    """One reserved run must not make the list read every receipt."""
    db = db_session
    aid = UUID(str(test_user.account_id))
    reserved, shared = _flow(db, aid, reserved=True), _flow(db, aid)
    run, ordinary = _run(db, reserved), _run(db, shared)
    busy = [_session(db, aid, started_at=NOW - timedelta(days=9)) for _ in range(20)]
    recent = [_session(db, aid) for _ in range(5)]
    private = [_session(db, aid) for _ in range(3)]
    own = dict(
        flow_id=shared.id,
        flow_execution_id=ordinary.id,
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(ordinary.id),
    )
    db.execute(
        insert(models.ApiUsage),
        [_receipt(aid, busy[i % len(busy)], **own) for i in range(RECEIPTS)]
        + [
            _receipt(aid, private[0], flow_id=reserved.id),
            _receipt(aid, private[1], flow_execution_id=run.id),
            _receipt(
                aid,
                private[2],
                runtime_principal_type="flow_execution",
                runtime_principal_id=str(run.id),
            ),
        ],
    )
    db.flush()
    db.execute(text("ANALYZE api_usage, runtime_session, flow, flow_execution"))
    # A few thousand rows with one common flow are cheap to scan. Make the test
    # table cost like a large one, so that the plan does not depend on its size.
    db.execute(text("SET LOCAL enable_seqscan = off"))

    captured: list[tuple[str, Any]] = []

    def capture(
        conn: Any, cursor: Any, sql: str, params: Any, ctx: Any, many: bool
    ) -> None:
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            captured.append((sql, params))

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        page = crud_runtime_session.list_account_sessions(
            db, account_id=str(aid), limit=len(recent)
        )
    finally:
        event.remove(connection, "before_cursor_execute", capture)

    assert page["total"] == len(busy) + len(recent)
    assert {UUID(item["id"]) for item in page["items"]} == set(recent)
    work = [_read(_plan(db, sql, params), "api_usage") for sql, params in captured]
    assert sum(work) < RECEIPTS / 20, work

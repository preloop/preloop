"""Account-wide lists must hide reserved sessions without reading every receipt."""

import random
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any, Iterator
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, insert, select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    agent_settings,
    crud_runtime_session,
    session_discovery,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.flow_visibility import ordinary_session_id
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService

NOW = datetime.now(UTC).replace(tzinfo=None)
RECEIPTS = 6000
SESSIONS = 6000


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


def _read_one_by_one(
    db: Session, account_id: UUID, ids: Collection[UUID] | None = None
) -> set[UUID]:
    """The same rule in the form a read of one session uses."""
    session = models.RuntimeSession
    if ids is None:
        ids = db.scalars(
            select(session.id).where(session.account_id == account_id)
        ).all()
    return {
        key
        for key in ids
        if db.scalar(select(ordinary_session_id(key, account_id, target_id=key)))
    }


def _read_as_a_set(db: Session, account_id: UUID, ids: Collection[UUID]) -> set[UUID]:
    """The same rule in the form a read of several known sessions uses."""
    key = models.RuntimeSession.id
    named = select(key).where(ordinary_session_id(key, account_id, target_ids=ids))
    found = set(db.scalars(named))
    # A select of the ids must answer like the ids themselves.
    chosen = ordinary_session_id(
        key, account_id, target_ids=select(key).where(key.in_(ids))
    )
    assert set(db.scalars(select(key).where(chosen))) == found
    return found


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

    # Naming the sessions gives the same answer, together and one at a time. A
    # session named alone still finds an ancestor that was not named. The rule
    # does not filter by account: each reader does, in either form.
    everything = {*hidden.values(), *visible.values(), foreign}
    assert _read_as_a_set(db, aid, everything) == listed | {foreign}
    for account in (aid, other):
        assert _read_as_a_set(db, account, everything) == _read_one_by_one(
            db, account, everything
        )
    for name, key in {**hidden, **visible}.items():
        expected = {key} if name in visible else set()
        assert _read_as_a_set(db, aid, [key]) == expected, name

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


def _private_to_reader(db: Session, account_id: UUID, key: UUID) -> bool:
    """The unchanged rule for one session, with the owner exception."""
    [hidden] = agent_settings.private_aliases(db, account_id, target_id=key)
    return bool(db.scalar(select(hidden.exists())))


@pytest.mark.parametrize("seed", range(4))
def test_known_sessions_follow_the_rule_for_one_session(
    db_session: Session, test_user: models.User, create_user: Any, seed: int
) -> None:
    """Random families, with cycles and parents in another account."""
    db, rng = db_session, random.Random(seed)
    aid = UUID(str(test_user.account_id))
    other = UUID(str(create_user().account_id))
    host = _flow(db, aid, reserved=True)
    runs = {aid: _run(db, host), other: _run(db, _flow(db, other, reserved=True))}
    rows = {}
    for number in range(48):
        owner = other if number % 6 == 0 else aid
        link = (
            dict(
                session_source_type="flow_execution",
                session_source_id=f"{runs[owner].id}:{number}",
            )
            if number % 8 == 0 or number % 11 == 0
            else {}
        )
        rows[_session(db, owner, **link)] = owner
    keys = list(rows)
    for key in keys:
        row = db.get(models.RuntimeSession, key)
        # Any row can be its own parent, close a cycle or cross the account.
        row.parent_session_id = rng.choice([None, *rng.sample(keys, 2)])
        row.root_session_id = rng.choice([None, None, None, rng.choice(keys)])
    # One private conversation that its owner may read.
    thread = _create(
        db,
        models.FlowConversation,
        account_id=aid,
        owner_user_id=test_user.id,
        flow_id=host.id,
        max_turns=5,
        idle_timeout_seconds=60,
        state="ended",
    )
    bound = _session(
        db,
        aid,
        session_source_type="flow_execution",
        session_source_id=str(runs[aid].id),
        parent_session_id=rng.choice(keys),
    )
    _create(
        db,
        models.SessionBinding,
        account_id=aid,
        runtime_session_id=bound,
        conversation_id=thread.id,
        execution_id=runs[aid].id,
        first_turn=1,
    )
    rows[bound] = aid
    for key in keys[1:4]:
        db.get(models.RuntimeSession, key).parent_session_id = bound
    keys.append(bound)
    # An ordinary receipt on every session counts its calls and hides nothing.
    ordinary_run = _run(db, _flow(db, aid)).id
    db.execute(
        insert(models.ApiUsage),
        [_receipt(aid, key, flow_execution_id=ordinary_run) for key in keys],
    )
    db.flush()

    ordinary = {
        account: _read_one_by_one(db, account, keys) for account in (aid, other)
    }
    for account, visible in ordinary.items():
        owned = {key for key in keys if rows[key] == account}
        assert _listed(db, account) == visible & owned
        assert visible & owned and owned - visible
        for size in (1, 2, 7, len(keys)):
            chosen = set(rng.sample(keys, size))
            assert _read_as_a_set(db, account, chosen) == visible & chosen
    assert _read_as_a_set(db, aid, []) == set()

    parents = {
        key: db.get(models.RuntimeSession, key).parent_session_id
        for key, owner in rows.items()
        if owner == aid
    }

    def family(start: UUID, private: set[UUID]) -> set[UUID]:
        """Ancestors, siblings and children the reader may see."""
        above, node = set[UUID](), start
        while node in parents and node not in above and node not in private:
            above.add(node)
            node = parents[node]
        links = above | {parents[key] for key in above} - {None}
        return above | {
            key
            for key, parent in parents.items()
            if parent in links and key not in private
        }

    for owner in (None, (test_user.id, host.id)):
        with patch.object(agent_settings, "history_owner", return_value=owner):
            private = {key for key in parents if _private_to_reader(db, aid, key)}
            assert (bound in private) == (owner is None)
            for chosen in ([bound], rng.sample(keys, 9), keys):
                page = crud_runtime_session.list_account_sessions(
                    db,
                    account_id=str(aid),
                    session_ids=[str(key) for key in chosen],
                    limit=100,
                )
                assert {UUID(item["id"]) for item in page["items"]} == (
                    set(chosen) & set(parents)
                ) - private
                counts = crud_runtime_session.get_flow_tool_call_counts(
                    db, account_id=aid, runtime_session_ids=chosen
                )
                assert {UUID(key) for key in counts} == (
                    ordinary[aid] & set(chosen) & set(parents)
                )
            for key in keys:
                found, _ = session_discovery.family_ids(
                    db, account_id=str(aid), session_ids=[str(key)]
                )
                assert {UUID(item) for item in found} == family(key, private)


@pytest.mark.parametrize("owns_history", [False, True])
def test_opening_a_session_reads_only_its_family(
    db_session: Session, test_user: models.User, owns_history: bool
) -> None:
    """Opening one session must not check every session of the account."""
    db = db_session
    aid = UUID(str(test_user.account_id))
    reserved, shared = _flow(db, aid, reserved=True), _flow(db, aid)
    run, ordinary = _run(db, reserved), _run(db, shared)
    others = [uuid4() for _ in range(SESSIONS)]
    db.execute(
        insert(models.RuntimeSession),
        [
            dict(
                id=key,
                account_id=aid,
                session_source_type="local",
                session_source_id=str(key),
                started_at=NOW,
            )
            for key in others
        ],
    )
    parent = _session(db, aid)
    opened = _session(db, aid, parent_session_id=parent)
    child = _session(db, aid, parent_session_id=opened)
    siblings = {_session(db, aid, parent_session_id=parent) for _ in range(10)}
    private = _session(
        db,
        aid,
        parent_session_id=opened,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
    )
    own = dict(flow_id=shared.id, flow_execution_id=ordinary.id)
    db.execute(
        insert(models.ApiUsage),
        [_receipt(aid, others[i % 600], **own) for i in range(RECEIPTS)]
        # Every member shares this parent. Its receipts must be read once.
        + [_receipt(aid, parent, **own) for _ in range(200)]
        + [_receipt(aid, opened, **own), _receipt(aid, private, flow_id=reserved.id)],
    )
    db.flush()
    db.execute(text("ANALYZE api_usage, runtime_session, flow, flow_execution"))
    db.execute(text("SET LOCAL enable_seqscan = off"))
    account = db.get(models.Account, aid)

    captured: list[tuple[str, Any]] = []

    def capture(
        conn: Any, cursor: Any, sql: str, params: Any, ctx: Any, many: bool
    ) -> None:
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            captured.append((sql, params))

    connection = db.connection()
    owner = (test_user.id, reserved.id) if owns_history else None
    event.listen(connection, "before_cursor_execute", capture)
    try:
        with patch.object(agent_settings, "history_owner", return_value=owner):
            detail = RuntimeSessionExplorerService(db).get_account_session_detail(
                account=account, runtime_session_id=str(opened), can_view_cost=True
            )
    finally:
        event.remove(connection, "before_cursor_execute", capture)

    assert {UUID(row.id) for row in detail.related_sessions} == {
        parent,
        child,
        *siblings,
    }
    plans = [_plan(db, sql, params) for sql, params in captured]
    # Below one read of the shared parent's receipts per member of the family.
    for table, limit in (("runtime_session", 500), ("api_usage", 1000)):
        work = [_read(plan, table) for plan in plans]
        assert max(work) < limit, (table, work)

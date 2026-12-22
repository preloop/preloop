"""Home reads agent states without the totals of the Agents page.

``activity_statuses`` reads only the timestamps the shared rule needs, so it
has to agree with ``list_for_account`` for every kind of agent.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage, crud_managed_agent
from preloop.models.crud.managed_agent import agent_activity_status
from preloop.plugins import account_hooks

KIND = "claude_code"
MINUTES_ACTIVE, MINUTES_RECENT, MINUTES_OLD = 3, 180, 4000


class _Fleet:
    """Builds one agent per case, with times in minutes before now."""

    def __init__(self, db: Session, user: Any) -> None:
        self.db = db
        self.user = user
        self.now = datetime.now(UTC).replace(tzinfo=None)

    def ago(self, minutes: int) -> datetime:
        return self.now - timedelta(minutes=minutes)

    def session(self, source_id: str, quiet: int = MINUTES_OLD, **values: Any) -> Any:
        row = models.RuntimeSession(
            account_id=self.user.account_id,
            session_source_type=KIND,
            session_source_id=source_id,
            started_at=self.ago(MINUTES_OLD),
            last_activity_at=self.ago(quiet),
            **values,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def agent(
        self,
        *,
        bound: bool = True,
        quiet: int = MINUTES_OLD,
        ended: bool = False,
        lifecycle: str = "active",
        base: Optional[str] = None,
        account_id: Any = None,
    ) -> models.ManagedAgent:
        base = base or f"agent-{uuid4().hex[:12]}"
        session = self.session(base, quiet) if bound else None
        if session is not None and ended:
            session.ended_at = self.ago(1)
        row = models.ManagedAgent(
            id=uuid4(),
            account_id=account_id or self.user.account_id,
            runtime_session_id=session.id if session else None,
            agent_kind=KIND,
            session_source_type=KIND,
            session_source_id=base,
            display_name="Sample agent",
            enrolled_via="runtime_session_token",
            lifecycle_state=lifecycle,
            lifecycle_updated_at=self.now,
            # Always fresh: being seen is not being active.
            last_seen_at=self.now,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def call(
        self, minutes: int, *, session_id: Any = None, principal: Optional[str] = None
    ) -> None:
        row = crud_api_usage.log_gateway_request(
            self.db,
            endpoint="/openai/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.1,
            account_id=str(self.user.account_id),
            runtime_session_id=str(session_id) if session_id else None,
            model_alias="sample",
            provider_name="sample",
            prompt_tokens=10,
            completion_tokens=1,
            total_tokens=11,
            estimated_cost=0.001,
            runtime_principal_type=KIND if principal else None,
            runtime_principal_id=principal,
        )
        row.timestamp = self.ago(minutes)
        self.db.flush()

    def tool(self, agent: models.ManagedAgent, minutes: int) -> None:
        crud_managed_agent.record_mcp_call(
            self.db,
            account_id=str(self.user.account_id),
            agent_id=str(agent.id),
            api_key_id=None,
            succeeded=True,
            elapsed_ms=1,
        )
        self.db.query(models.AgentUsageTotal).filter_by(
            principal_id=str(agent.id), session_id=None
        ).update({"last_request_at": self.ago(minutes)})
        self.db.flush()


@pytest.fixture(autouse=True)
def _no_hooks() -> Iterator[None]:
    account_hooks.reset_account_hooks()
    yield
    account_hooks.reset_account_hooks()


def _ready(db: Session, ready: bool) -> None:
    state = db.get(models.AgentUsageBackfill, "agents")
    assert state is not None
    state.ready = ready
    db.flush()


def _every_kind(fleet: _Fleet) -> dict[str, tuple[models.ManagedAgent, str]]:
    """One agent per path to a state, with the state it must show."""
    cases: dict[str, tuple[models.ManagedAgent, str]] = {}

    def add(name: str, expected: str, **values: Any) -> models.ManagedAgent:
        agent = fleet.agent(**values)
        cases[name] = (agent, expected)
        return agent

    for lifecycle in ("decommissioned", "suspended"):
        agent = add(lifecycle, lifecycle, lifecycle=lifecycle, ended=True)
        fleet.call(MINUTES_ACTIVE, session_id=agent.runtime_session_id)
    agent = add("ended with fresh traffic", "ended", ended=True)
    fleet.call(MINUTES_ACTIVE, session_id=agent.runtime_session_id)

    add("fresh session without traffic", "idle", quiet=MINUTES_ACTIVE)
    add("no session, no traffic", "idle", bound=False)
    for label, minutes, expected in (
        ("active", MINUTES_ACTIVE, "active_now"),
        ("recent", MINUTES_RECENT, "recently_active"),
        ("old", MINUTES_OLD, "idle"),
    ):
        agent = add(f"{label}: unlabelled call in the bound session", expected)
        fleet.call(minutes, session_id=agent.runtime_session_id)
        agent = add(f"{label}: own principal, no session", expected, bound=False)
        fleet.call(minutes, principal=agent.session_source_id)
        agent = add(f"{label}: tools only", expected)
        fleet.tool(agent, minutes)
        agent = add(f"{label}: session activity after an old call", expected)
        fleet.call(MINUTES_OLD, principal=agent.session_source_id)
        session = fleet.db.get(models.RuntimeSession, agent.runtime_session_id)
        session.last_activity_at = fleet.ago(minutes)
        for separator in (":", "-"):
            agent = add(f"{label}: per-run session {separator}", expected)
            run = f"{agent.session_source_id}{separator}run1"
            fleet.call(minutes, session_id=fleet.session(run).id, principal=run)
        agent = add(f"{label}: unlabelled call in an owned session", expected)
        owned = fleet.session(
            f"other-{uuid4().hex[:8]}",
            runtime_principal_type="managed_agent",
            runtime_principal_id=str(agent.id),
        )
        fleet.call(minutes, session_id=owned.id)

    # A call in an owned session counts for the agent whose principal wrote it.
    guest = add("writes in another agent's session", "active_now", bound=False)
    host = add("hosts another agent's call", "idle")
    owned = fleet.session(f"{host.session_source_id}:shared")
    fleet.call(MINUTES_ACTIVE, session_id=owned.id, principal=guest.session_source_id)
    # In the bound session it also ranks, and so dates, the bound agent.
    host = add("another agent's call in the bound session", "active_now")
    fleet.call(
        MINUTES_ACTIVE,
        session_id=host.runtime_session_id,
        principal=guest.session_source_id,
    )
    # The longest base owns the run.
    short = add("shorter base", "idle")
    longer = add("longer base", "active_now", base=f"{short.session_source_id}-team")
    run = f"{longer.session_source_id}:run"
    fleet.call(MINUTES_ACTIVE, session_id=fleet.session(run).id, principal=run)
    return cases


@pytest.mark.parametrize("ready", [False, True])
def test_home_and_the_agents_page_agree_on_every_kind_of_agent(
    db_session: Session, test_user: Any, ready: bool
) -> None:
    """Both reads give the expected state, from raw rows and from counters."""
    cases = _every_kind(_Fleet(db_session, test_user))
    _ready(db_session, ready)
    account_id = str(test_user.account_id)
    expected = {name: state for name, (_, state) in cases.items()}
    ids = [str(agent.id) for agent, _ in cases.values()]

    listed = {
        row["id"]: row
        for row in crud_managed_agent.list_for_account(
            db_session, account_id=account_id, page_ids=ids, limit=None
        )["items"]
    }
    narrow = crud_managed_agent.activity_statuses(
        db_session, account_id=account_id, agent_ids=ids
    )

    by_name = {name: str(agent.id) for name, (agent, _) in cases.items()}
    assert {n: listed[i]["activity_status"] for n, i in by_name.items()} == expected
    assert {n: narrow[i] for n, i in by_name.items()} == expected
    assert all(
        row["is_active_now"] == (row["activity_status"] == "active_now")
        for row in listed.values()
    )


def test_shared_and_foreign_agents_have_no_activity_here(
    db_session: Session, test_user: Any
) -> None:
    """Neither read shows activity for an agent another account shares."""
    fleet = _Fleet(db_session, test_user)
    other = models.Account(organization_name="Example")
    db_session.add(other)
    db_session.flush()
    shared = fleet.agent(bound=False, account_id=other.id)

    class Visible(account_hooks.VisibilityProvider):
        def extra_visible_ids(self, db: Any, account_id: Any, kind: str) -> list[Any]:
            return [shared.id] if kind == account_hooks.VISIBLE_MANAGED_AGENT else []

    account_hooks.register_visibility_provider(Visible())
    account_id, ids = str(test_user.account_id), [str(shared.id)]
    (row,) = crud_managed_agent.list_for_account(
        db_session, account_id=account_id, page_ids=ids, limit=None
    )["items"]
    assert row["is_shared"] is True and "activity_status" not in row
    assert not crud_managed_agent.activity_statuses(
        db_session, account_id=account_id, agent_ids=ids
    )


@pytest.mark.parametrize("ready", [False, True])
def test_sessions_are_resolved_only_when_they_can_change_the_state(
    db_session: Session, test_user: Any, ready: bool
) -> None:
    """The number of statements does not grow with agents or their sessions."""
    fleet = _Fleet(db_session, test_user)
    settled = []
    for _ in range(4):
        agent = fleet.agent()
        fleet.call(MINUTES_ACTIVE, session_id=agent.runtime_session_id)
        settled.append(str(agent.id))
    quiet = []
    for index in range(4):
        agent = fleet.agent()
        for run in range(index):
            owned = fleet.session(f"{agent.session_source_id}:{run}")
            fleet.call(MINUTES_RECENT, session_id=owned.id)
        quiet.append(str(agent.id))
    _ready(db_session, ready)
    account_id = str(test_user.account_id)
    statements: list[str] = []

    def record(_c: Any, _u: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    def read(ids: list[str]) -> int:
        statements.clear()
        crud_managed_agent.activity_statuses(
            db_session, account_id=account_id, agent_ids=ids
        )
        return len(statements)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        assert read([]) == 0
        # Counter readiness and one row per agent; then two for the sessions the
        # quiet agents own and one for the newest request in them.
        assert read(settled) == 2
        assert read(quiet) == read(settled + quiet) == 5
        assert not any("estimated_cost" in statement for statement in statements)
    finally:
        event.remove(connection, "before_cursor_execute", record)


def test_window_edges() -> None:
    """The last instant of each window still belongs to it."""
    now = datetime(2026, 1, 2, tzinfo=UTC)

    def state(age: timedelta) -> str:
        return agent_activity_status(
            lifecycle_state="active",
            ended_at=None,
            last_activity_at=None,
            last_request_at=(now - age).replace(tzinfo=None),
            has_traffic=True,
            now=now,
        )

    tick = timedelta(microseconds=1)
    assert state(timedelta(minutes=10)) == "active_now"
    assert state(timedelta(minutes=10) + tick) == "recently_active"
    assert state(timedelta(hours=24)) == "recently_active"
    assert state(timedelta(hours=24) + tick) == "idle"

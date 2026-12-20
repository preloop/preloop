"""Reproduce the large account console query plans on a disposable scale DB.

Run with --seed once on an empty migrated console_scale_test, then without it
to repeat. Use the same database after upgrading the index migration. The
instrumentation executes each SELECT twice, so use PostgreSQL execution times,
not the instrumented request's wall clock.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime, timedelta
from typing import Any

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import (
    agent_activity,
    audit_events,
    session_collection,
    spend_groups,
    tool_inventory,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.console_inventory import insert_batch
from preloop.models.db.session import get_session_factory
from preloop.services import work_item_cost
from tests.e2e_support.seed_console_scale import (
    ACCOUNT,
    CLOCK,
    OWNER,
    SERVER,
    Profile,
    fixture_id,
    require_local,
    seed,
)

RUNS = 6000
USAGE = 40000


class Monthly(Profile):
    """Use a thirty-day window and a mix of linked and standalone events."""

    def time(self, kind: str, i: int) -> datetime:
        """Spread each collection uniformly across the window."""
        return self.clock - timedelta(days=30 * i / getattr(self, kind))

    def row(self, kind: str, i: int) -> dict[str, Any]:
        """Include searchable agents and approval children."""
        row = super().row(kind, i)
        if kind == "events":
            row["details"]["agent_name"] = f"agent-{i % 20}"
            if i % 20 == 0:
                row["details"]["approval_id"] = str(
                    fixture_id("approvals", i // 20 % self.approvals)
                )
        return row


def seed_month(db: Session) -> None:
    """Add votes and attributed receipts to a fresh console fixture."""
    seed(db, Monthly(events=1000010, runs=RUNS, sessions=RUNS))
    insert_batch(
        db,
        crud.crud_approval_event,
        [
            dict(
                id=fixture_id("votes", i),
                actor_id=OWNER,
                account_id=ACCOUNT,
                approval_request_id=fixture_id("approvals", i),
                event_type="vote_received",
                detail="Approved",
                timestamp=CLOCK,
            )
            for i in range(500)
        ],
    )
    for j in range(0, USAGE, 1000):
        insert_batch(
            db,
            crud.crud_api_usage,
            [
                dict(
                    id=fixture_id("usage", i),
                    account_id=ACCOUNT,
                    user_id=OWNER,
                    endpoint="/example",
                    method="POST",
                    duration=1,
                    status_code=200,
                    action_type="model_gateway",
                    estimated_cost=0.02,
                    model_alias="example",
                    flow_id=fixture_id("flows", 0),
                    flow_execution_id=fixture_id("runs", i % RUNS),
                    runtime_session_id=fixture_id("sessions", i % RUNS),
                    runtime_principal_type="agent",
                    runtime_principal_id=f"agent-{i % 20}",
                    runtime_principal_name=f"Agent {i % 20}",
                    timestamp=CLOCK - timedelta(days=i * 30 / USAGE),
                )
                for i in range(j, j + 1000)
            ],
        )
    for j in range(0, RUNS, 1000):
        insert_batch(
            db,
            CRUDBase(models.IssueCostExecution),
            [
                dict(
                    id=fixture_id("links", i),
                    execution_id=fixture_id("runs", i),
                    account_id=ACCOUNT,
                    flow_id=fixture_id("flows", 0),
                    pr_key=f"https://github.com/example/project/pull/{i % 300 + 1}",
                    link="pull_request",
                    status="SUCCEEDED",
                    start_time=CLOCK.replace(tzinfo=UTC)
                    - timedelta(days=i * 30 / RUNS),
                )
                for i in range(j, j + 1000)
            ],
        )


def plans(db: Session) -> None:
    """Print per-statement plans with actual rows, buffers and sort methods."""
    from preloop.api.endpoints import work_cases

    user = crud.crud_user.get(db, id=OWNER, account_id=str(ACCOUNT))
    if user is None:
        raise ValueError("Seed the scale fixture first")

    def capture(
        conn: Any, cursor: Any, sql: str, params: Any, context: Any, many: bool
    ) -> None:
        """Explain the actual bound SELECT through the same connection."""
        if sql.lstrip().startswith(("SELECT", "WITH")) and "set_config(" not in sql:
            with conn.connection.cursor() as plan:
                plan.execute("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) " + sql, params)
                for (line,) in plan.fetchall():
                    print(line)

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        end = CLOCK.replace(tzinfo=UTC) + timedelta(seconds=1)
        start = end - timedelta(days=30)
        for selection in ({}, {"agent": "agent-1"}, {"decider": str(OWNER)}):
            for count in (False, True):
                print("Audit", list(selection), count)
                audit_events.read(
                    db,
                    ACCOUNT,
                    dict(start=end - timedelta(days=1), end=end, **selection),
                    count=count,
                )
        for dimension in ("person", "model", "flow", "agent"):
            print("Spend", dimension)
            args: dict[str, Any] = dict(
                account_id=str(ACCOUNT), dimension=dimension, start=start, end=end
            )
            spend_groups.spend_groups(
                db, prior_start=start - timedelta(days=30), **args
            )
            print("Count", dimension)
            if hasattr(spend_groups, "group_labels"):
                spend_groups.group_labels(db, **args)
            else:
                spend_groups.spend_groups(
                    db, prior_start=start - timedelta(days=30), **args
                )
        print("Work items")
        work_item_cost.build_report(
            db, account_id=ACCOUNT, user=user, start=start, end=end
        )
        print("Case approval")
        work_cases.read_approval_case(
            fixture_id("approvals", 1), current_user=user, db=db
        )
        print("Case run")
        work_cases.read_run_case(fixture_id("runs", 1), current_user=user, db=db)
        print("Case session")
        work_cases.read_session_case(
            str(fixture_id("sessions", 1)), current_user=user, db=db
        )
        print("Server")
        tool_inventory.recent_calls(db, user, SERVER)
        print("Activity")
        scope = session_collection.ReaderScope(
            ACCOUNT, OWNER, False, None, None, [], False, False, True, False
        )
        agent_activity.range_facts(
            db,
            account_id=ACCOUNT,
            agent_id=fixture_id("agent"),
            scope=scope,
            cases_visible=True,
            since=start,
            until=end,
            include_key_calls=True,
        )
    finally:
        event.remove(connection, "before_cursor_execute", capture)


def main() -> None:
    """Keep the original scale tool's local database restrictions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", action="store_true")
    args = parser.parse_args()
    require_local()
    factory = get_session_factory()
    if args.seed:
        with factory.begin() as db:
            seed_month(db)
    with factory() as db:
        plans(db)


if __name__ == "__main__":
    main()

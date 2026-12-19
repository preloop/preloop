"""Build the disposable Northwind console inventory. See TESTING.md."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

from preloop.api.auth.jwt import get_password_hash
from preloop.models import crud, models
from preloop.models.crud import (
    audit_chain,
    console_outcome,
    console_plan,
    runtime_session_artifact,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.console_inventory import insert_batch, inventory
from preloop.models.db.session import get_session_factory
from sqlalchemy.orm import Session

MARKER = "console_scale_v1"
CLOCK = datetime(2026, 12, 16)
BATCH = 1000


@cache
def _base(kind: str) -> int:
    """Reserve the bottom 40 bits for a stable, sortable sequence."""
    return uuid5(NAMESPACE_URL, f"https://example.com/{MARKER}/{kind}").int >> 40 << 40


def fixture_id(kind: str, index: int = 0) -> UUID:
    """Return a reproducible identifier within a collection's range."""
    return UUID(int=_base(kind) + index)


ACCOUNT = fixture_id("account")
OTHER = fixture_id("account", 1)
OWNER = fixture_id("user")
SERVER = fixture_id("server")
WORKFLOW = fixture_id("workflow")


@dataclass(frozen=True)
class Profile:
    """Assumed sizes and UTC reference instant for one run."""

    flows: int = 500
    runs: int = 50_000
    sessions: int = 20_000
    tools: int = 300
    approvals: int = 5_000
    events: int = 200_000
    clock: datetime = CLOCK
    seed: int = 3238

    def counts(self) -> dict[str, int]:
        """Get just the independent row targets."""
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if f.name not in {"clock", "seed"}
        }

    def time(self, kind: str, i: int) -> datetime:
        """Spread six-way ties across two months, including rows 50 and 51."""
        groups = max(1, (getattr(self, kind) - 1) // 6)
        return self.clock - timedelta(days=59 * (i // 6) / groups)

    def row(self, kind: str, i: int) -> dict[str, Any]:
        """Build a row with resolved parents and no upstream work."""
        stamp = self.time(kind, i)
        base = dict(id=fixture_id(kind, i), created_at=stamp, updated_at=stamp)
        owned = dict(**base, account_id=ACCOUNT)
        if kind == "flows":
            return dict(
                **owned,
                name=f"Northwind flow {i:04}",
                created_by_user_id=OWNER,
                trigger_event_source="manual",
                prompt_template="Review inventory",
                agent_config={"limits": {"max_usd": 10}},
                is_enabled=i % 5 != 4,
            )
        if kind == "runs":
            # Keep the first two pages on a single busy flow.
            flow = 0 if i < 100 or i % 3 == 0 else (i + self.seed) % self.flows
            failed = i % 3 == 1
            cause = ("timeout", "budget", "agent_error")[(i // 3 + self.seed) % 3]
            return dict(
                **base,
                flow_id=fixture_id("flows", flow),
                status="FAILED" if failed else "SUCCEEDED",
                start_time=stamp,
                end_time=stamp + timedelta(seconds=20),
                failure_category=cause if failed else None,
                error_message=f"Northwind {cause}" if failed else None,
                model_output_summary="Northwind review complete",
                estimated_cost=0.25,
            )
        if kind == "sessions":
            live = i % 12 == 0
            return dict(
                **owned,
                session_source_type="cli",
                session_source_id=str(base["id"]),
                title=f"Northwind session {i:05}",
                started_at=stamp - timedelta(minutes=5),
                last_activity_at=stamp,
                ended_at=None if live else stamp,
                turn_state="working" if live else "ended",
            )
        if kind == "tools":
            return dict(
                **base,
                mcp_server_id=SERVER,
                name=f"northwind_lookup_{i:03}",
                description=f"Northwind inventory lookup {i:03}",
                input_schema={"type": "object", "properties": {}},
                discovered_at=stamp.isoformat(),
            )
        if kind == "approvals":
            status = ("pending", "approved", "declined", "expired")[i % 4]
            return dict(
                **owned,
                approval_workflow_id=WORKFLOW,
                execution_id=str(fixture_id("runs", i % self.runs))
                if self.runs
                else None,
                runtime_session_id=fixture_id("sessions", i % self.sessions)
                if self.sessions
                else None,
                tool_name=f"northwind_lookup_{i % self.tools:03}"
                if self.tools
                else "Bash",
                tool_args={"item": i},
                status=status,
                requested_at=stamp,
                resolved_at=None
                if status == "pending"
                else stamp + timedelta(seconds=30),
                expires_at=self.clock + timedelta(days=7)
                if status == "pending"
                else stamp + timedelta(seconds=30),
            )
        if kind == "events":
            return dict(
                **owned,
                user_id=OWNER,
                timestamp=stamp,
                action="tool_call",
                resource_type="tool",
                resource_id=f"northwind_lookup_{i % self.tools:03}"
                if self.tools
                else "Bash",
                status=("success", "denied", "failure")[(i + self.seed) % 3],
                details={"item": i, "source": "Northwind"},
            )
        raise ValueError(kind)


def require_local() -> None:
    """Refuse remote endpoints, overrides and ordinary databases."""
    url = urlsplit(os.getenv("DATABASE_URL", ""))
    if (
        os.getenv("TESTING") != "true"
        or url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or url.scheme not in {"postgresql", "postgresql+psycopg"}
        or url.path != "/console_scale_test"
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "Use TESTING=true and an isolated local console_scale_test database"
        )


def _accounts(db: Session, clock: datetime) -> None:
    """Create two independent local identities, with an empty comparison scope."""
    password = get_password_hash("synthetic-console-scale-password")
    role = crud.crud_role.get_by_name(db, name="owner")
    for i, account in enumerate((ACCOUNT, OTHER)):
        username = ("northwind-scale", "northwind-empty")[i]
        obj = crud.crud_account.create(
            db,
            commit=False,
            obj_in=dict(
                id=account,
                organization_name=("Northwind", "Empty fixture")[i],
                created=clock - timedelta(days=60),
                meta_data={MARKER: True},
            ),
        )
        user = crud.crud_user.create(
            db,
            commit=False,
            obj_in=dict(
                id=fixture_id("user", i),
                account_id=account,
                username=username,
                email=f"{username}@example.com",
                is_active=True,
                email_verified=True,
                hashed_password=password,
                user_source="local",
            ),
        )
        CRUDBase(models.Account).update(
            db, db_obj=obj, obj_in={"primary_user_id": user.id}, commit=False
        )
        if role:
            crud.crud_user_role.create_many(
                db, rows=[dict(user_id=user.id, role_id=role.id)]
            )
        if account == ACCOUNT:
            # Follow Start's team selection. Progress is derived from real setup.
            console_outcome.merge(db, user, ["team"])
            console_plan.ensure_steps(db, ACCOUNT, OWNER, {"outcomes": ["team"]})
            _date_plan(db, clock)
    crud.crud_mcp_server.create_many(
        db,
        rows=[
            dict(
                id=SERVER,
                account_id=ACCOUNT,
                name="Northwind",
                url="http://127.0.0.1:1/mcp",
                transport="http-streaming",
                status="active",
            )
        ],
    )
    crud.crud_approval_workflow.create_many(
        db,
        rows=[
            dict(
                id=WORKFLOW,
                account_id=ACCOUNT,
                name="Northwind review",
                approval_type="manual",
                approver_user_ids=[str(OWNER)],
            )
        ],
    )
    crud.crud_budget_policy.create_many(
        db,
        rows=[
            dict(
                account_id=ACCOUNT,
                id=fixture_id("budget"),
                subject_type="account",
                period="monthly",
                hard_limit_usd=1000,
                soft_limit_usd=800,
            )
        ],
    )


def _date_plan(db: Session, clock: datetime) -> None:
    """Replace the creation defaults with the synthetic clock and stable keys."""
    (choice,) = console_outcome.list_outcomes(db, ACCOUNT)
    instant = clock.replace(tzinfo=UTC)
    CRUDBase(models.ConsoleOutcome).update(
        db,
        db_obj=choice,
        commit=False,
        obj_in={"id": fixture_id("outcome"), "chosen_at": instant},
    )
    steps = console_plan.list_steps(db, ACCOUNT)
    for i, key in enumerate(console_plan.STEP_KEYS):
        step = steps[key]
        CRUDBase(models.ConsolePlanStep).update(
            db,
            db_obj=step,
            commit=False,
            obj_in={
                "id": fixture_id("step", i),
                "history": [{**step.history[0], "at": instant.isoformat()}],
            },
        )


def _verify_plan(db: Session, clock: datetime) -> None:
    """Reject missing or edited selections before accepting or resizing a seed."""
    choices = console_outcome.list_outcomes(db, ACCOUNT)
    steps = console_plan.list_steps(db, ACCOUNT)
    instant = clock.replace(tzinfo=UTC)
    if (
        len(choices) != 1
        or choices[0].id != fixture_id("outcome")
        or choices[0].choice != "team"
        or choices[0].chosen_by_id != OWNER
        or choices[0].chosen_at != instant
        or choices[0].revision != 1
        or choices[0].targets
        or console_outcome.list_outcomes(db, OTHER)
        or console_plan.list_steps(db, OTHER)
        or set(steps) != set(console_plan.STEP_KEYS)
        or any(
            steps[key].id != fixture_id("step", i)
            or steps[key].owner_id != OWNER
            or steps[key].revision != 1
            or steps[key].scope != {"outcomes": ["team"]}
            or steps[key].history
            != [{"action": "created", "actor": str(OWNER), "at": instant.isoformat()}]
            for i, key in enumerate(console_plan.STEP_KEYS)
        )
    ):
        raise ValueError("Refusing non-fixture plan")


COLLECTIONS: dict[str, CRUDBase[Any]] = {
    "flows": crud.crud_flow,
    "runs": crud.crud_flow_execution,
    "sessions": crud.crud_runtime_session,
    "tools": crud.crud_mcp_tool,
    "approvals": crud.crud_approval_request,
    "events": crud.crud_audit_log,
}


def _verify(db: Session, counts: dict[str, int], setup_events: int) -> None:
    """Unique keys within contiguous ranges prove exact fixture membership."""
    generated = dict(counts, events=counts["events"] - setup_events)
    ranges = {
        name: (fixture_id(name), fixture_id(name, n - 1))
        for name, n in generated.items()
    }
    if inventory(
        db, ACCOUNT, ranges=ranges, audit_exceptions=setup_events
    ) != counts or any(inventory(db, OTHER).values()):
        raise ValueError("Unexpected totals or non-fixture records")


def seed(db: Session, profile: Profile, batch_size: int = BATCH) -> Profile:
    """Create or replace the fixture atomically in the caller's transaction.

    Args:
        db: Dedicated local test session.
        profile: Exact inventory to generate.
        batch_size: Maximum number of row dictionaries materialized at once.

    Returns:
        The verified profile.

    Raises:
        ValueError: Unsafe database contents, sealed history or invalid sizes.
    """
    counts = profile.counts()
    if not 1 <= batch_size <= 5000 or any(not 0 <= n < 2**40 for n in counts.values()):
        raise ValueError("Invalid batch size or inventory size")
    if profile.runs and not profile.flows:
        raise ValueError("Runs require flows")
    accounts = crud.crud_account.get_multi(db, limit=3)
    if not accounts:
        _accounts(db, profile.clock)
    elif {a.id for a in accounts} != {ACCOUNT, OTHER} or any(
        not (a.meta_data or {}).get(MARKER) for a in accounts
    ):
        raise ValueError("Refusing non-fixture accounts")
    account = crud.crud_account.lock_for_update(db, account_id=ACCOUNT)
    spec = dict(counts=counts, clock=profile.clock.isoformat(), seed=profile.seed)
    previous = account.meta_data.get("console_profile")
    setup_events = account.meta_data.get("setup_events", 0)
    if accounts:
        if not previous or any(
            crud.crud_user.count_by_account(db, account_id=str(a.id)) != 1
            or a.primary_user_id != fixture_id("user", int(a.id == OTHER))
            for a in accounts
        ):
            raise ValueError("Refusing non-fixture data")
        _verify(db, previous["counts"], setup_events)
        _verify_plan(db, datetime.fromisoformat(previous["clock"]))
        if previous == spec:
            return profile
        if audit_chain.get_state(db, account_id=ACCOUNT, create=False):
            raise ValueError("Use a fresh database for sealed history")
        if previous["clock"] != spec["clock"]:
            _date_plan(db, profile.clock)
        for kind, reader in reversed(COLLECTIONS.items()):
            total = previous["counts"][kind] - (setup_events if kind == "events" else 0)
            for start in range(0, total, batch_size):
                stop = min(start + batch_size, total)
                reader.delete_where_in(
                    db,
                    column="id",
                    values=[fixture_id(kind, i) for i in range(start, stop)],
                )
    for kind, reader in COLLECTIONS.items():
        total = counts[kind]
        if kind == "events":
            setup_events = crud.crud_audit_log.count_by_account(db, account_id=ACCOUNT)
            total -= setup_events
            if total < 0:
                raise ValueError("Audit target below setup event count")
        for start in range(0, total, batch_size):
            rows = [
                profile.row(kind, i)
                for i in range(start, min(start + batch_size, total))
            ]
            if insert_batch(db, reader, rows) != len(rows):
                raise ValueError(f"Incomplete {kind} batch")
    # Exercise multiple pages of session files with and without retained bytes.
    for i in range(min(profile.sessions, 120)):
        file = runtime_session_artifact.store(
            db,
            account_id=ACCOUNT,
            runtime_session_id=fixture_id("sessions", i),
            kind="document",
            source="test",
            source_ref="notes",
            content_type="text/plain",
            plaintext=b"Review notes",
            manifest={},
            name=f"Review notes {i + 1}.txt",
            labels={"site": "docs"},
            expires_at=profile.clock.replace(tzinfo=UTC) + timedelta(days=7),
            commit=False,
        )
        file.created_at = profile.time("sessions", i).replace(tzinfo=UTC)
        if i % 4 == 0:
            file.availability = "expired"
            file.ciphertext = None
    _verify(db, counts, setup_events)
    _verify_plan(db, profile.clock)
    crud.crud_account.save_metadata(
        db,
        account=account,
        meta_data={
            **account.meta_data,
            "console_profile": spec,
            "setup_events": setup_events,
        },
    )
    return profile


def main() -> None:
    """Parse an explicit UTC clock and size overrides, then commit once."""
    parser = argparse.ArgumentParser(description=__doc__)
    for key, default in Profile().counts().items():
        parser.add_argument(f"--{key}", type=int, default=default)
    parser.add_argument("--clock", type=datetime.fromisoformat, default=CLOCK)
    parser.add_argument("--seed", type=int, default=3238)
    parser.add_argument("--batch-size", type=int, default=BATCH)
    args = vars(parser.parse_args())
    batch_size = args.pop("batch_size")
    if args["clock"].tzinfo:
        args["clock"] = args["clock"].astimezone(UTC).replace(tzinfo=None)
    require_local()
    with get_session_factory().begin() as db:
        profile = seed(db, Profile(**args), batch_size)
    print(json.dumps(vars(profile), default=str))


if __name__ == "__main__":
    main()

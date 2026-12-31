"""Contract tests for the disposable console performance fixture."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import Table
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import audit_chain
from preloop.models.crud.console_inventory import inventory
from scripts.init_system_roles import initialize_system_roles
from tests.e2e_support import seed_console_scale
from tests.e2e_support.seed_console_scale import (
    ACCOUNT,
    OTHER,
    Profile,
    fixture_id,
    require_local,
    seed,
)

SMALL = Profile(flows=5, runs=104, sessions=52, tools=3, approvals=10, events=110)


@pytest.fixture(name="db_session")
def isolated_seed_session(db_session: Session) -> Session:
    """Give the seeder a private inventory, including the normal system roles.

    Other tests can commit accounts on independent connections. The outer
    test transaction rolls back our writes but can still see those accounts.
    Map the whole model graph to PostgreSQL's connection-local temporary
    schema so the same rollback also discards the tables.
    """
    roots: tuple[type[models.Base], ...] = (
        *(reader.model for reader in seed_console_scale.COLLECTIONS.values()),
        models.UserRole,
        models.TeamRole,
        models.TeamMembership,
        models.RolePermission,
        models.BudgetPolicy,
        models.AuditChainState,
        models.RuntimeSessionArtifact,
        models.ConsoleOutcome,
        models.ConsolePlanStep,
        models.UserGuidePreference,
        # Creating a new person also saves their default console.
        models.ConsolePreference,
        # Home derives team plan evidence from independent account queries.
        models.DiscoveryDevice,
        models.ExpectedDevice,
        models.ManagedAgent,
        models.ToolAccessRule,
        models.ExtensionEnforcementPolicy,
        models.AgentApproval,
        models.ExtensionApproval,
        models.ClaudeOrgConnection,
        models.ReviewPublicationReceipt,
        # The scoped runtime session read also checks these sources.
        models.FlowConversation,
        models.SessionBinding,
        models.ApiUsage,
        models.RuntimeSessionActivity,
        models.AgentControlCommand,
    )
    pending = [cast(Table, model.__table__) for model in roots]
    tables: set[Table] = set()
    while pending:
        table = pending.pop()
        if table not in tables:
            tables.add(table)
            pending.extend(fk.column.table for fk in table.foreign_keys)

    connection = db_session.connection().execution_options(
        schema_translate_map={None: "pg_temp"}
    )
    models.Base.metadata.create_all(connection, tables=list(tables), checkfirst=False)
    if not initialize_system_roles(db_session):
        pytest.fail("Could not initialize system roles in the seed fixture")
    return db_session


def test_replace_and_verify(db_session: Session) -> None:
    """Check all six totals, repeatability, ownership and boundary ties."""
    db = db_session
    assert Profile() == Profile(500, 50000, 20000, 300, 5000, 200000)
    assert seed(db, SMALL, batch_size=7) == SMALL
    for i, state in enumerate(("expired", "available")):
        files = seed_console_scale.runtime_session_artifact.list_for_session(
            db, account_id=ACCOUNT, runtime_session_id=fixture_id("sessions", i)
        )
        assert len(files) == 1 and files[0].availability == state
    roles = crud.crud_user_role.get_user_roles(db, user_id=seed_console_scale.OWNER)
    assert [role.name for role in roles] == ["owner"]
    assert inventory(db, OTHER) == dict.fromkeys(SMALL.counts(), 0)
    for index in (49, 50):
        run = crud.crud_flow_execution.get(
            db, fixture_id("runs", index), account_id=str(ACCOUNT)
        )
        assert run and run.flow_id == fixture_id("flows")
        assert run.start_time == SMALL.time("runs", 49)
        assert not crud.crud_flow_execution.get(db, run.id, account_id=str(OTHER))
    assert SMALL.time("events", 109) < SMALL.clock - timedelta(days=30)
    assert seed(db, SMALL) == SMALL
    changed = replace(
        SMALL, flows=2, runs=3, sessions=5, tools=1, approvals=4, events=9
    )
    assert seed(db, changed) == changed
    for kind, statuses in (
        ("runs", {"SUCCEEDED", "FAILED"}),
        ("approvals", {"pending", "approved", "declined", "expired"}),
    ):
        reader = (
            crud.crud_flow_execution if kind == "runs" else crud.crud_approval_request
        )
        rows = [
            reader.get(db, id=fixture_id(kind, i), account_id=str(ACCOUNT))
            for i in range(getattr(changed, kind))
        ]
        assert {row.status for row in rows if row} == statuses
    approval = crud.crud_approval_request.get(
        db, id=fixture_id("approvals"), account_id=str(ACCOUNT)
    )
    assert approval and approval.execution_id == str(fixture_id("runs"))
    assert approval.runtime_session_id == fixture_id("sessions")
    assert crud.crud_runtime_session.get_account_session(
        db, account_id=str(ACCOUNT), runtime_session_id=str(approval.runtime_session_id)
    )
    assert crud.crud_approval_workflow.get(
        db, approval.approval_workflow_id, str(ACCOUNT)
    )
    tool = crud.crud_mcp_tool.get(db, fixture_id("tools"))
    assert tool and tool.name == approval.tool_name
    assert tool.mcp_server_id == seed_console_scale.SERVER
    assert inventory(db, ACCOUNT) == changed.counts()


def test_refuse_foreign_rows(db_session: Session) -> None:
    """No refresh may delete rows someone else created."""
    seed(db_session, SMALL)
    foreign_id = uuid4()
    crud.crud_flow.create_many(
        db_session,
        rows=[
            dict(
                id=foreign_id,
                account_id=ACCOUNT,
                name="Unrelated",
                prompt_template="Keep",
                agent_config={},
            )
        ],
    )
    with pytest.raises(ValueError, match="non-fixture"):
        seed(db_session, replace(SMALL, runs=5))
    assert inventory(db_session, ACCOUNT)["flows"] == 6
    foreign = crud.crud_flow.get(db_session, id=foreign_id, account_id=ACCOUNT)
    assert foreign and foreign.prompt_template == "Keep"


def test_refuse_other_account(db_session: Session) -> None:
    """Require a dedicated, disposable database."""
    foreign = crud.crud_account.create(
        db_session, obj_in={"organization_name": "Example"}
    )
    with pytest.raises(ValueError, match="non-fixture"):
        seed(db_session, SMALL)
    assert crud.crud_account.get_multi(db_session) == [foreign]


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://db.example.com/console_scale_test",
        "postgresql://localhost/app",
        "postgresql://localhost/console_scale_test?host=db.example.com",
    ],
)
def test_local_only(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Reject alternate hosts and unrelated database names before connecting."""
    monkeypatch.setenv("TESTING", "true")
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(ValueError):
        require_local()


def test_preserve_history(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Budget for setup events and refuse replacement after sealing starts."""
    create = seed_console_scale._accounts

    def audited(db: Session, clock: datetime) -> None:
        """Simulate a setup hook that also writes an audit row."""
        create(db, clock)
        crud.crud_audit_log.create_many(
            db, rows=[dict(account_id=ACCOUNT, action="setup", status="success")]
        )

    monkeypatch.setattr(seed_console_scale, "_accounts", audited)
    seed(db_session, SMALL)
    smaller = replace(SMALL, events=1)
    seed(db_session, smaller)
    events = crud.crud_audit_log.get_by_account(db_session, account_id=ACCOUNT)
    assert [r.action for r in events] == ["setup"]
    event_id = events[0].id
    head = audit_chain.get_state(db_session, account_id=ACCOUNT)
    assert head is not None
    original = head.id, head.last_seq, head.last_hash
    assert seed(db_session, smaller) == smaller
    with pytest.raises(ValueError, match="sealed"):
        seed(db_session, SMALL)
    saved = audit_chain.get_state(db_session, account_id=ACCOUNT, create=False)
    assert saved and (saved.id, saved.last_seq, saved.last_hash) == original
    (event,) = crud.crud_audit_log.get_by_account(db_session, account_id=ACCOUNT)
    assert (event.id, event.action) == (event_id, "setup")
    assert inventory(db_session, ACCOUNT) == smaller.counts()


def test_empty_and_invalid_profiles(db_session: Session) -> None:
    """Zero counts are valid unless they would orphan a run."""
    empty = Profile(0, 0, 0, 0, 0, 0)
    assert seed(db_session, empty) == empty
    with pytest.raises(ValueError, match="require flows"):
        seed(db_session, replace(empty, runs=1))
    with pytest.raises(ValueError, match="Invalid"):
        seed(db_session, replace(empty, events=-1))
    with pytest.raises(ValueError, match="Invalid"):
        seed(db_session, SMALL, batch_size=0)


def test_scale_home_and_no_plan(db_session: Session) -> None:
    """The actual Home read has six team steps only for the scale owner."""
    from preloop.api.endpoints import console_outcomes, console_plan
    from preloop.models.crud import console_outcome

    db = db_session
    seed(db, SMALL)
    user = crud.crud_user.get(db, id=seed_console_scale.OWNER)
    assert user is not None
    assert console_outcomes.read_outcomes(user=user, db=db).landing == "briefing"
    plan = console_plan.read(db, user)
    assert plan["kind"] == "team" and plan["outcomes"] == ["team"]
    assert plan["team"]["progress"]["total"] == len(plan["team"]["steps"]) == 6
    assert not console_outcome.list_outcomes(db, OTHER)
    assert inventory(db, OTHER) == dict.fromkeys(SMALL.counts(), 0)
    assert inventory(db, ACCOUNT) == SMALL.counts()
    seed(db, SMALL)
    (chosen,) = console_outcome.list_outcomes(db, ACCOUNT)
    assert chosen.chosen_at == SMALL.clock.replace(tzinfo=UTC)
    assert chosen.chosen_by_id == user.id
    assert chosen.revision == 1
    console_outcome.remove_all(db, ACCOUNT)
    assert console_outcomes.read_outcomes(user=user, db=db).landing == "briefing"
    fallback = console_plan.read(db, user)
    assert fallback["kind"] == "none"
    assert fallback["team"] is None and not fallback["rails"]
    with pytest.raises(ValueError, match="non-fixture"):
        seed(db, SMALL)


@pytest.mark.parametrize("other", [False, True])
def test_refuse_changed_outcomes(db_session: Session, other: bool) -> None:
    """Do not silently adopt new choices or replace their inventory."""
    from preloop.models.crud import console_outcome

    db = db_session
    seed(db, SMALL)
    user = crud.crud_user.get(db, id=fixture_id("user", int(other)))
    assert user is not None
    console_outcome.merge(db, user, ["approve"])
    with pytest.raises(ValueError, match="non-fixture"):
        seed(db, replace(SMALL, flows=2))
    assert inventory(db, ACCOUNT) == SMALL.counts()


def test_fixture_plan_clock_and_changed_step(db_session: Session) -> None:
    """A changed reference instant preserves step identity without adopting edits."""
    from preloop.models.crud import console_plan

    db = db_session
    seed(db, SMALL)
    later = replace(SMALL, clock=SMALL.clock + timedelta(days=1))
    seed(db, later)
    assert seed(db, later) == later
    assert inventory(db, ACCOUNT) == SMALL.counts()
    steps = console_plan.list_steps(db, ACCOUNT)
    assert len(steps) == 6 and not console_plan.list_steps(db, OTHER)
    assert all(
        step.history[0]["at"] == later.clock.replace(tzinfo=UTC).isoformat()
        for step in steps.values()
    )
    user = crud.crud_user.get(db, id=seed_console_scale.OWNER)
    assert user is not None
    console_plan.skip(db, user, "reports", revision=1, reason="Deferred")
    with pytest.raises(ValueError, match="non-fixture"):
        seed(db, later)

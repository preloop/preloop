"""PostgreSQL account isolation, snapshots and committed invalidation for ABAC."""

from typing import Any

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.access_rule import CRUDAccessRule, AccessRuleConflictError
from preloop.schemas.access_rule import AccessRuleDefinition


@pytest.fixture
def storage(request: pytest.FixtureRequest) -> Any:
    url = make_url(os.environ["DATABASE_URL"])
    if hasattr(request, "param"):
        url = url.set(drivername=f"postgresql+{request.param}")
    engine = create_engine(url)
    ids = []
    with Session(engine) as db, db.begin():
        for _ in range(2):
            account = models.Account(organization_name="Synthetic ABAC tenant")
            db.add(account)
            db.flush()
            account.hierarchy_path = [account.id]
            user = models.User(
                account_id=account.id,
                username=str(uuid4()),
                email=f"{uuid4()}@example.com",
                hashed_password="synthetic",
            )
            db.add(user)
            db.flush()
            ids.append((account.id, user.id))
    try:
        yield CRUDAccessRule(engine), ids
    finally:
        with engine.begin() as conn:
            for model in (models.PolicySnapshot, models.AuditLog):
                conn.execute(
                    delete(model).where(model.account_id.in_([key for key, _ in ids]))
                )
            conn.execute(
                delete(models.Account).where(
                    models.Account.id.in_([key for key, _ in ids])
                )
            )
        engine.dispose()


def definition(**values: Any) -> Any:
    return AccessRuleDefinition(
        name="Synthetic rule", effect="forbid", actions=["tool:call"], **values
    )


def test_crud_account_isolation_versions_snapshot_audit(storage: Any) -> None:
    crud, owners = storage
    account, user = owners[0]
    before = crud.generation(account_id=account)
    rule = crud.write(account_id=account, user_id=user, definition=definition())
    assert rule["version"] == 1
    assert crud.generation(account_id=account) > before
    assert crud.rules(account_id=owners[1][0]) == []
    with pytest.raises(AccessRuleConflictError):
        crud.delete(
            account_id=owners[1][0],
            user_id=owners[1][1],
            rule_id=rule["id"],
            expected_version=1,
        )
    with pytest.raises(AccessRuleConflictError):
        crud.write(
            account_id=account,
            user_id=user,
            rule_id=rule["id"],
            expected_version=99,
            definition=definition(),
        )
    changed = crud.write(
        account_id=account,
        user_id=user,
        rule_id=rule["id"],
        expected_version=1,
        definition=definition(),
    )
    assert changed["version"] == 2
    with crud.session() as db:
        snapshots = db.scalars(
            select(models.PolicySnapshot).where(
                models.PolicySnapshot.account_id == account
            )
        ).all()
        assert len(snapshots) == 2
        assert snapshots[-1].snapshot_data["access_rules"][0]["id"] == str(rule["id"])
        audits = db.scalars(
            select(models.AuditLog).where(models.AuditLog.account_id == account)
        ).all()
        assert len(audits) == 2
    crud.delete(
        account_id=account, user_id=user, rule_id=rule["id"], expected_version=2
    )
    assert crud.rules(account_id=account) == []


def test_bundle_skips_unrelated_child_tags_owned_by_home_account(storage: Any) -> None:
    """A member's home account can own tags for a child outside the bundle."""
    crud, owners = storage
    (account, member), (home, primary) = owners
    child = uuid4()
    with crud.session() as db, db.begin():
        person = db.get(models.Person, db.get(models.User, primary).person_id)
        person.primary_user_id = primary
        db.get(models.User, member).person_id = person.id
        for target, value in [(home, "home"), (child, "child")]:
            db.add(
                models.ResourceTag(
                    account_id=home,
                    resource_type="account",
                    resource_id=target,
                    key="region",
                    value=value,
                )
            )

    bundle = crud.bundle(account_id=account)
    subject = bundle["subjects"][("user", str(member))]
    assert subject["home_account"]["tags"] == {"region": "home"}
    assert subject["account"]["tags"] == {}
    assert str(child) not in bundle["accounts"]


def _agent_with_session_keys(
    engine: Any, account: Any, user: Any, *, other_sessions: int
) -> dict[str, Any]:
    """Create one agent, its own session, unrelated sessions and their keys."""
    now = datetime(2026, 12, 1)
    with Session(engine) as db, db.begin():
        agent = models.ManagedAgent(
            account_id=account,
            agent_kind="coding",
            session_source_type="claude_code",
            session_source_id="synthetic-agent",
            display_name="Synthetic agent",
            lifecycle_updated_at=now,
            last_seen_at=now,
        )
        own = models.RuntimeSession(
            account_id=account,
            session_source_type="claude_code",
            session_source_id="synthetic-agent",
            started_at=now,
        )
        others = [
            models.RuntimeSession(
                account_id=account,
                session_source_type="claude_code",
                session_source_id=f"synthetic-session-{index}",
                started_at=now,
            )
            for index in range(other_sessions)
        ]
        db.add_all([agent, own, *others])
        db.flush()
        contexts = {
            "own_session": {"runtime_session_id": str(own.id), "note": "x" * 600},
            "other_session": {"runtime_session_id": str(others[0].id)},
            "unknown_session": {"runtime_session_id": str(uuid4())},
            "not_a_session": {"runtime_session_id": 7, "managed_agent_id": True},
            "no_context": None,
            "credential": {"runtime_session_id": str(others[1].id)},
        }
        keys = {
            name: models.ApiKey(
                name=name, account_id=account, user_id=user, context_data=context
            )
            for name, context in contexts.items()
        }
        keys["own_session"].is_active = False
        keys["own_session"].expires_at = now
        db.add_all(keys.values())
        db.flush()
        db.add(
            models.ManagedAgentCredential(
                account_id=account,
                managed_agent_id=agent.id,
                api_key_id=keys["credential"].id,
                name="Synthetic credential",
                credential_type="hook",
                status="active",
                last_issued_at=now,
            )
        )
        return {
            "agent": str(agent.id),
            "keys": {name: str(key.id) for name, key in keys.items()},
        }


@contextmanager
def _counted_reads(engine: Any) -> Iterator[dict[str, int]]:
    """Count the session rows and whole key contexts that statements return."""
    reads = {"session_rows": 0, "whole_contexts": 0, "bindings": 0}

    def count(
        conn: Any, cursor: Any, statement: str, params: Any, ctx: Any, many: bool
    ) -> None:
        columns = statement.split("FROM", 1)[0]
        if "AS shared_id" in columns:
            reads["bindings"] += cursor.rowcount
        if "FROM runtime_session" in statement:
            reads["session_rows"] += cursor.rowcount
        if "api_key.context_data" in columns.replace("api_key.context_data ->>", ""):
            reads["whole_contexts"] += cursor.rowcount

    event.listen(engine, "after_cursor_execute", count)
    try:
        yield reads
    finally:
        event.remove(engine, "after_cursor_execute", count)


def test_bundle_names_the_agent_behind_a_session_key(storage: Any) -> None:
    """A key acts as an agent through a credential or the agent's own session."""
    crud, ((account, user), _) = storage
    made = _agent_with_session_keys(crud.engine, account, user, other_sessions=2)
    bundle = crud.bundle(account_id=account)
    keys = made["keys"]
    assert bundle["key_agents"] == {
        keys["credential"]: made["agent"],
        keys["own_session"]: made["agent"],
    }
    # Every key stays a subject of its own, with its owner's memberships.
    owner = bundle["subjects"][("user", str(user))]
    for key in keys.values():
        subject = bundle["subjects"][("api_key", key)]
        assert subject["roles"] == owner["roles"]
        assert subject["home_account"] == owner["home_account"]


def test_bundle_does_not_read_every_session_or_whole_key_contexts(
    storage: Any,
) -> None:
    """A rebuild must not grow with how many sessions the account ever ran."""
    crud, ((account, user), _) = storage
    _agent_with_session_keys(crud.engine, account, user, other_sessions=40)
    with _counted_reads(crud.engine) as reads:
        crud.bundle(account_id=account)
    # Only the agent's own session, not the forty others, and only the three
    # fields a key's context is asked for.
    assert reads == {"session_rows": 1, "whole_contexts": 0, "bindings": 1}


def test_bundle_binds_a_shared_agent_key_without_reading_its_whole_context(
    storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key issued for another account's shared agent still acts as that agent."""
    from preloop.models.crud import resource_share

    crud, ((account, user), (owner, _)) = storage
    now = datetime(2026, 12, 1)
    with Session(crud.engine) as db, db.begin():
        agent = models.ManagedAgent(
            account_id=owner,
            agent_kind="coding",
            session_source_type="claude_code",
            session_source_id="synthetic-shared-agent",
            display_name="Synthetic shared agent",
            lifecycle_updated_at=now,
            last_seen_at=now,
        )
        runtime = models.RuntimeSession(
            account_id=account,
            session_source_type="claude_code",
            session_source_id="synthetic-consumer-session",
            started_at=now,
        )
        db.add_all([agent, runtime])
        db.flush()
        bound = {
            "managed_agent_id": str(agent.id),
            "shared_agent_owner_account_id": str(owner),
            "runtime_session_id": str(runtime.id),
            "note": "x" * 600,
        }
        keys = {
            name: models.ApiKey(
                name=name, account_id=account, user_id=user, context_data=context
            )
            for name, context in {
                "bound": bound,
                "wrong_owner": {**bound, "shared_agent_owner_account_id": str(account)},
            }.items()
        }
        db.add_all(keys.values())
        db.flush()
        agent_id = str(agent.id)
        key_ids = {name: str(key.id) for name, key in keys.items()}
    # Core alone has sharing off; the binding is only honoured with it on.
    assert crud.bundle(account_id=account)["key_agents"] == {}
    monkeypatch.setattr(resource_share, "_selector", lambda *args, **kwargs: False)
    with _counted_reads(crud.engine) as reads:
        bundle = crud.bundle(account_id=account)
    assert bundle["key_agents"] == {key_ids["bound"]: agent_id}
    subject = bundle["subjects"][("agent", agent_id)]
    assert subject["home_account"]["id"] == str(owner)
    assert subject["account"]["id"] == str(account)
    assert reads["whole_contexts"] == 0


def test_mode_generation_replay_and_bundle_secret_boundary(storage: Any) -> None:
    crud, owners = storage
    account, user = owners[0]
    generation = crud.generation(account_id=account)
    crud.set_mode(
        account_id=account,
        user_id=user,
        action="tool:call",
        mode="require_permit",
        expected_generation=generation,
        losing_subjects=[],
    )
    with pytest.raises(AccessRuleConflictError):
        crud.set_mode(
            account_id=account,
            user_id=user,
            action="tool:call",
            mode="require_permit",
            expected_generation=generation,
            losing_subjects=[],
        )
    bundle = crud.bundle(account_id=account)
    assert bundle["modes"]["tool:call"] == "require_permit"
    assert bundle["accounts"][str(account)]["path"] == [str(account)]
    assert "parent" not in bundle["accounts"][str(account)]
    subject = bundle["subjects"][("user", str(user))]
    assert "hashed_password" not in subject
    assert "email" not in subject


@pytest.mark.parametrize("storage", ["psycopg", "psycopg2"], indirect=True)
def test_listener_receives_committed_changes_only(storage: Any) -> None:
    crud, owners = storage
    account, user = owners[0]
    ready, stop, received = threading.Event(), threading.Event(), threading.Event()
    events = []

    def changed(key: Any, generation: Any) -> None:
        events.append((key, generation))
        if key == str(account):
            received.set()

    thread = threading.Thread(
        target=crud.listen, args=(changed, ready, stop), daemon=True
    )
    thread.start()
    try:
        assert ready.wait(5)
        with crud.session() as db:
            row = models.AccessRule(
                account_id=account,
                created_by=user,
                name="Rolled back",
                effect="forbid",
                actions=["tool:call"],
            )
            db.add(row)
            db.flush()
            db.rollback()
        assert not received.wait(0.2)
        crud.write(account_id=account, user_id=user, definition=definition())
        assert received.wait(5)
        assert events[-1][1] == crud.generation(account_id=account)
    finally:
        stop.set()
        thread.join(3)
    assert not thread.is_alive()


def test_parent_rules_are_inherited_readonly_and_parent_mode_is_ceiling(
    storage: Any,
) -> None:
    crud, owners = storage
    parent, user = owners[0]
    child, child_user = owners[1]
    with crud.session() as db, db.begin():
        row = db.get(models.Account, child)
        row.parent_account_id = parent
        row.hierarchy_path = [parent, child]
        row.hierarchy_depth = 1
        row.root_account_id = parent
    rule = crud.write(
        account_id=parent, user_id=user, definition=definition(scope="subaccounts")
    )
    inherited = crud.rules(account_id=child)
    assert inherited[0]["id"] == rule["id"]
    assert inherited[0]["inherited"] and not inherited[0]["editable"]
    assert crud.bundle(account_id=parent)["rules"] == []
    assert crud.bundle(account_id=child)["rules"][0]["account_id"] == str(parent)
    with pytest.raises(AccessRuleConflictError):
        crud.write(
            account_id=child,
            user_id=child_user,
            rule_id=rule["id"],
            expected_version=1,
            definition=definition(),
        )
    generation = crud.generation(account_id=child)
    crud.set_mode(
        account_id=parent,
        user_id=user,
        action="tool:call",
        mode="require_permit",
        expected_generation=crud.generation(account_id=parent),
        losing_subjects=[],
    )
    assert crud.generation(account_id=child) > generation
    with crud.session() as db, db.begin():
        db.get(models.Account, child).meta_data = {
            "access_rule_mode": {"tool:call": "additive"}
        }
    bundle = crud.bundle(account_id=child)
    assert bundle["modes"]["tool:call"] == "require_permit"
    assert bundle["accounts"][str(child)]["path"] == [str(parent), str(child)]
    assert "parent" not in bundle["accounts"][str(child)]
    assert bundle["ancestor_require_permit"] == ["tool:call"]
    assert bundle["account_modes"] == {
        str(parent): {"tool:call": "require_permit"},
        str(child): {"tool:call": "additive"},
    }


def test_moving_rule_invalidates_previous_and_new_owner(storage: Any) -> None:
    crud, owners = storage
    first, user = owners[0]
    second, _ = owners[1]
    rule = crud.write(account_id=first, user_id=user, definition=definition())
    old_generation = crud.generation(account_id=first)
    new_generation = crud.generation(account_id=second)
    with crud.session() as db, db.begin():
        db.get(models.AccessRule, rule["id"]).account_id = second
    assert crud.generation(account_id=first) > old_generation
    assert crud.generation(account_id=second) > new_generation


def test_policy_yaml_roundtrip_and_require_permit_import_guard(storage: Any) -> None:
    from preloop.models.crud.access_rule import (
        apply_policy_section,
        validate_policy_section,
    )
    from preloop.services.policy.loader import export_current_policy

    crud, owners = storage
    account, user = owners[0]
    rule = crud.write(account_id=account, user_id=user, definition=definition())
    with crud.session() as db, db.begin():
        exported = export_current_policy(db, account)
        assert exported.access_rules[0].id == rule["id"]
        apply_policy_section(db, account, user, exported.access_rules, {})
    assert crud.rules(account_id=account)[0]["version"] == 2
    with crud.session() as db:
        with pytest.raises(AccessRuleConflictError, match="preview"):
            validate_policy_section(db, account, [], {"tool:call": "require_permit"})

"""Start: chosen outcomes are an idempotent union that grants nothing."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_outcomes as endpoint
from preloop.models import models
from preloop.models.alembic.versions import console_outcome as outcome_migration
from preloop.models.alembic.versions import console_plan as plan_migration
from preloop.models.crud import console_outcome as outcomes
from preloop.models.crud import crud_user
from preloop.models.crud.agent_note_policy import seed_note_policy
from preloop.models.crud import user_guide_preference as guide
from tests.permission_helpers import grant_permission

URL = "/api/v1/console/outcomes"


def _member(db: Session, account_id: object) -> models.User:
    name = uuid4().hex
    return crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "username": name,
            "email": f"{name}@example.com",
            "is_active": True,
        },
    )


@pytest.fixture
def viewer_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller lacks manage_account."""
    monkeypatch.setattr(endpoint, "has_permission", lambda *_args: False)


def test_new_owner_lands_on_start(client: TestClient) -> None:
    """A new owner with no setup, choice or dismissal is sent to Start."""
    body = client.get(URL).json()
    assert body["landing"] == "start"
    assert body["choices"] == []
    assert body["can_edit"] is True
    assert body["plan"] is False
    assert len(body["revision"]) == 64


def test_existing_account_lands_on_briefing(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Owned setup means an existing account: Briefing, never Start."""
    db_session.add(
        models.MCPServer(
            account_id=test_user.account_id, name="Docs", url="https://example.com"
        )
    )
    db_session.flush()
    assert client.get(URL).json()["landing"] == "briefing"


def test_rules_every_account_starts_with_are_not_setup(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Start opens past the seeded rules, never past one of the account's own."""
    seed_note_policy(db_session, account_id=test_user.account_id)
    assert client.get(URL).json()["landing"] == "start"
    rule = (
        db_session.query(models.ToolAccessRule)
        .filter_by(account_id=test_user.account_id, action="deny")
        .one()
    )
    rule.condition_expression = "args.amount > 100"
    db_session.flush()
    assert client.get(URL).json()["landing"] == "briefing"


def test_seeded_rules_do_not_hide_an_own_rule(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The same rule on another tool was written by the account."""
    seed_note_policy(db_session, account_id=test_user.account_id)
    config = models.ToolConfiguration(
        account_id=test_user.account_id,
        tool_name="create_refund",
        tool_source="mcp",
        is_enabled=True,
    )
    db_session.add(config)
    db_session.flush()
    db_session.add(
        models.ToolAccessRule(
            account_id=test_user.account_id,
            tool_configuration_id=config.id,
            action="deny",
            condition_type="cel",
            condition_expression="true",
            description="Deny notes to runs the sender's human cannot control",
            is_enabled=True,
        )
    )
    db_session.flush()
    assert client.get(URL).json()["landing"] == "briefing"


def test_seeded_rule_without_a_description_is_an_own_rule(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A missing description cannot make an edited rule disappear."""
    seed_note_policy(db_session, account_id=test_user.account_id)
    assert client.get(URL).json()["landing"] == "start"
    rule = (
        db_session.query(models.ToolAccessRule)
        .filter_by(account_id=test_user.account_id)
        .first()
    )
    assert rule is not None
    rule.description = None
    db_session.flush()
    assert client.get(URL).json()["landing"] == "briefing"


def test_older_account_keeps_its_landing(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An account from before the change is not sent back to Start."""
    seed_note_policy(db_session, account_id=test_user.account_id)
    account = db_session.get(models.Account, test_user.account_id)
    assert account is not None
    before = outcomes.SEEDED_RULES_IGNORED_SINCE - timedelta(days=1)
    account.created_at = before.replace(tzinfo=None)
    db_session.flush()
    assert client.get(URL).json()["landing"] == "briefing"


def test_look_around_first_is_per_membership(
    client: TestClient, app: FastAPI, db_session: Session, test_user: models.User
) -> None:
    """Dismissing opens Home for this membership only and keeps Start open."""
    body = client.post(f"{URL}/dismiss").json()
    assert body["landing"] == "briefing"
    assert body["welcome_dismissed"] is True
    peer = _member(db_session, test_user.account_id)
    grant_permission(db_session, peer, "manage_account")
    app.dependency_overrides[get_current_active_user] = lambda: peer
    assert client.get(URL).json()["landing"] == "start"


def test_old_intent_is_kept_and_not_converted(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An old wizard intent counts as a choice but never becomes an outcome."""
    guide.upsert(db_session, user_id=test_user.id, changes={"intent": "flows"})
    body = client.get(URL).json()
    assert body["legacy_intent"] == "flows"
    assert body["landing"] == "briefing"
    assert body["choices"] == []


def test_invited_member_bypasses_start(
    client: TestClient, app: FastAPI, db_session: Session, test_user: models.User
) -> None:
    """Someone who accepted an invitation goes to their personal Home."""
    member = _member(db_session, test_user.account_id)
    db_session.add(
        models.UserInvitation(
            account_id=test_user.account_id,
            email=member.email,
            invited_by=test_user.id,
            token=uuid4().hex,
            status="accepted",
            expires_at=datetime.now(UTC) + timedelta(days=1),
            accepted_by=member.id,
            accepted_at=datetime.now(UTC),
        )
    )
    db_session.flush()
    app.dependency_overrides[get_current_active_user] = lambda: member
    assert client.get(URL).json()["landing"] == "member"


def test_merge_is_idempotent_union(client: TestClient, db_session: Session) -> None:
    """Stale writers both end with the union; a repeat changes nothing."""
    stale = client.get(URL).json()["revision"]
    first = client.put(URL, json={"revision": stale, "choices": ["review"]})
    assert first.status_code == 200, first.text
    second = client.put(URL, json={"revision": stale, "choices": ["approve"]})
    body = second.json()
    assert [c["choice"] for c in body["choices"]] == ["approve", "review"]
    nav = client.get("/api/v1/console/navigation").json()
    assert nav["outcomes"] == ["approve", "review"]
    assert body["plan"] is False  # one person: two short lists, no rollout plan
    again = client.put(URL, json={"choices": ["approve", "review"]}).json()
    assert again["revision"] == body["revision"]


def test_single_outcome_opens_rail_and_team_opens_plan(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """One rail stays a rail; the team card alone opens six steps."""
    assert client.put(URL, json={"choices": ["govern"]}).json()["plan"] is False
    assert db_session.query(models.ConsolePlanStep).count() == 0
    assert client.put(URL, json={"choices": ["team"]}).json()["plan"] is True
    keys = {
        row.step_key
        for row in db_session.query(models.ConsolePlanStep).filter_by(
            account_id=test_user.account_id
        )
    }
    assert keys == set(models.PLAN_STEP_KEYS)


def test_choice_writes_no_setup_or_grant(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Saving a selection creates no server, rule, flow, role or token."""
    tables = (
        models.MCPServer,
        models.ToolAccessRule,
        models.Flow,
        models.OAuthMCPAccessToken,
        models.UserInvitation,
    )
    before = [db_session.query(t).count() for t in tables]
    client.put(URL, json={"choices": ["approve", "review", "govern", "team"]})
    assert [db_session.query(t).count() for t in tables] == before


def test_unknown_choice_and_non_editor(client: TestClient, viewer_only: None) -> None:
    """Only five choices exist and only admins change account setup."""
    assert client.put(URL, json={"choices": ["approve"]}).status_code == 403
    body = client.get(URL).json()
    assert body["can_edit"] is False
    assert body["landing"] == "member"


def test_unknown_choice_rejected(client: TestClient) -> None:
    """Values outside the five cards are refused."""
    assert client.put(URL, json={"choices": ["explore"]}).status_code == 422
    assert client.put(URL, json={"choices": []}).status_code == 422


def test_account_change_isolates_selection(
    client: TestClient,
    app: FastAPI,
    test_viewer_user: models.User,
) -> None:
    """Another account never sees or merges into this selection."""
    client.put(URL, json={"choices": ["review"]})
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    other = client.get(URL).json()
    assert other["choices"] == []


def test_migrations_reverse(db_session: Session) -> None:
    """Both migrations downgrade and upgrade without touching other tables."""
    connection = db_session.connection()
    with Operations.context(MigrationContext.configure(connection)):
        plan_migration.downgrade()
        outcome_migration.downgrade()
        tables = set(inspect(connection).get_table_names())
        assert not {"console_outcome", "console_plan_step"} & tables
        assert "user_guide_preference" in tables
        outcome_migration.upgrade()
        plan_migration.upgrade()
        tables = set(inspect(connection).get_table_names())
        assert {"console_outcome", "console_plan_step"} <= tables

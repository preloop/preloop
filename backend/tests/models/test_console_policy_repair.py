"""Upgrade an existing console without losing preferences or policy reviews."""

from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.alembic.versions import (
    console_policy_repair,
    console_proposal_backfill,
)
from preloop.models.crud import console_preference, policy_proposal


@pytest.mark.parametrize("repair", [console_policy_repair, console_proposal_backfill])
def test_repair_missing_proposals_once(
    db_session: Session, test_user: models.User, repair: ModuleType
) -> None:
    """Restore the skipped table and keep existing rows through repeat upgrades."""
    original_revision = console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True, "revealed": ["flows"]},
    ).revision
    # Isolate the missing table in the current schema. The original account
    # and preference tables stay visible through the rest of the search path.
    db_session.execute(text("CREATE SCHEMA console_repair"))
    db_session.execute(text("SET LOCAL search_path TO console_repair, public"))
    connection = db_session.connection()
    with Operations.context(MigrationContext.configure(connection)):
        repair.upgrade()

    schema = inspect(connection)
    indexes = schema.get_indexes("policy_proposal", schema="console_repair")
    assert {index["name"]: index["column_names"] for index in indexes} == {
        "ix_policy_queue": ["account_id", "status", "expires_at"],
        "ix_policy_author": ["account_id", "author", "created_at"],
    }
    # Apply the subsequent delivery migration before using the current model.
    notices = import_module("preloop.models.alembic.versions.20270319_proposal_notices")
    with Operations.context(MigrationContext.configure(connection)):
        notices.upgrade()
    assert any(
        index["name"] == "ix_policy_notice_due"
        and index["column_names"] == ["notice_at"]
        for index in inspect(connection).get_indexes(
            "policy_proposal", schema="console_repair"
        )
    )
    proposal = policy_proposal.create(
        db_session,
        account_id=test_user.account_id,
        author="example",
        base_digest="a" * 64,
        proposer={"user_id": str(test_user.id)},
        patch={"operations": []},
        review={"summary": {"added": 0}},
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    proposal_id = proposal.id
    with Operations.context(MigrationContext.configure(connection)):
        repair.upgrade()
        repair.downgrade()
        repair.upgrade()

    db_session.expire_all()
    saved = policy_proposal.fetch(db_session, test_user.account_id, proposal_id)
    assert saved is not None and saved.review == {"summary": {"added": 0}}
    assert saved.notice_at is not None and saved.delivery is None
    current = console_preference.get(db_session, test_user)
    assert current.revision == original_revision
    assert current.frame is not None and current.frame.new_console is True
    assert current.account is not None and current.account.revealed == ["flows"]

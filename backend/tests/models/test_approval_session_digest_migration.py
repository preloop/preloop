"""Approval credential attribution across a rolling upgrade."""

from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models import models


def test_pending_requests_from_older_writers(db_session: Session) -> None:
    """Preserve unknown origin before the upgrade and during mixed-version writes."""
    db_session.execute(text("CREATE TEMP TABLE registration_token (id int)"))
    db_session.execute(
        text(
            "CREATE TEMP TABLE approval_request (id int, api_key_id uuid, status text)"
        )
    )
    old_insert = text(
        "INSERT INTO approval_request (id, status) VALUES (:id, 'pending')"
    )
    db_session.execute(old_insert, {"id": 1})
    migration = import_module(
        "preloop.models.alembic.versions.20270111_approval_session_digest"
    )
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration.upgrade()
    db_session.execute(old_insert, {"id": 2})
    assert (
        db_session.scalars(
            text("SELECT requester_session_digest FROM approval_request ORDER BY id")
        ).all()
        == [models.ApprovalRequest.UNKNOWN_LEGACY_REQUESTER] * 2
    )

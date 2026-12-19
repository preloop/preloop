"""Verify preset defaults and preservation on earlier console schemas."""

from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models.alembic.versions import (
    console_proposal_backfill,
    console_set_repair,
)


@pytest.mark.parametrize("repair", [console_set_repair, console_proposal_backfill])
@pytest.mark.parametrize("existing", [None, "approve_changes", "preset"])
def test_repair_skipped_presets(
    db_session: Session, existing: str | None, repair: ModuleType
) -> None:
    """Repair each missing column without resetting any existing choice."""
    db_session.execute(text("CREATE SCHEMA preset_repair"))
    db_session.execute(text("SET LOCAL search_path TO preset_repair, public"))
    db_session.execute(text("CREATE TABLE tool_set (id uuid PRIMARY KEY)"))
    db_session.execute(text("CREATE TABLE tool_set_rule (decision text NOT NULL)"))
    db_session.execute(text("INSERT INTO tool_set VALUES (gen_random_uuid())"))
    db_session.execute(text("INSERT INTO tool_set_rule VALUES ('deny')"))
    if existing == "approve_changes":
        db_session.execute(
            text(
                "ALTER TABLE tool_set ADD approve_changes boolean NOT NULL DEFAULT false"
            )
        )
        db_session.execute(text("UPDATE tool_set SET approve_changes = true"))
    if existing == "preset":
        db_session.execute(text("ALTER TABLE tool_set_rule ADD preset varchar(32)"))
        db_session.execute(text("UPDATE tool_set_rule SET preset = 'read_only'"))

    with Operations.context(MigrationContext.configure(db_session.connection())):
        repair.upgrade()
        repair.downgrade()
        repair.upgrade()

    approved = db_session.execute(
        text("SELECT approve_changes FROM tool_set")
    ).scalar_one()
    assert approved is (existing == "approve_changes")
    rule = db_session.execute(text("SELECT decision, preset FROM tool_set_rule")).one()
    assert rule == ("deny", "read_only" if existing == "preset" else None)

"""Index grouped run reads by cause and by flow, newest first.

Revision ID: work_09
Revises: 20270218_console_merge

The grouped runs view (``GET /runs/groups``) counts and pages runs by
failure cause and by flow inside a start-time window, then reads each
group's members newest first. ``flow_execution`` has no account column: the
account is reached through ``flow``, so the flow-keyed index doubles as the
account scope (the flow ids of one account) and the member page order.

Both indexes are built CONCURRENTLY so the busiest table is never write
locked, and an INVALID leftover from an interrupted build is rebuilt.
"""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "work_09"
down_revision = "20270218_console_merge"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_flow_execution_cause_start_id": (
        "ON flow_execution (failure_category, start_time, id)"
    ),
    "ix_flow_execution_flow_start_id": "ON flow_execution (flow_id, start_time, id)",
}


def upgrade() -> None:
    """Build the grouped-read indexes without blocking writers."""
    with concurrent_index_ddl(op.get_context()):
        for name, definition in INDEXES.items():
            valid = (
                op.get_bind()
                .execute(
                    sa.text(
                        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c "
                        "ON c.oid = i.indexrelid WHERE c.relname = :name "
                        "AND c.relnamespace = to_regnamespace(current_schema())"
                    ),
                    {"name": name},
                )
                .scalar()
            )
            if valid is False:
                op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
            op.execute(
                sa.text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}")
            )


def downgrade() -> None:
    """Drop the grouped-read indexes without blocking writers."""
    with concurrent_index_ddl(op.get_context()):
        for name in INDEXES:
            op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))

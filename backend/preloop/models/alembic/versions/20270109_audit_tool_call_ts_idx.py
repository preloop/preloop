"""Index an account's tool calls by time for the Overview's Fleet activity.

Revision ID: 20270109_audit_tool_call_ts_idx
Revises: 20270108_user_guide_preference

Fleet activity counts tool calls per bucket, split by status and tool. The
only index it could use led on ``(account_id, action, status, timestamp)``,
so with no status predicate a month window read every row of the account's
history for those actions and filtered the time after. This partial
covering index holds only ``tool_call`` rows, keyed by account and time, with
the status and tool name included, so a window is one index range.

Built ``CONCURRENTLY`` so audit writes are not blocked on a large table; an
invalid index left by an interrupted build is dropped and rebuilt.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20270109_audit_tool_call_ts_idx"
down_revision: Union[str, None] = "20270108_user_guide_preference"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ALEMBIC_IDENTIFIERS = (revision, down_revision, branch_labels, depends_on)
assert _ALEMBIC_IDENTIFIERS, "Alembic revision metadata must be defined"

INDEX = "ix_audit_log_tool_call_account_ts"
DEFINITION = (
    "ON audit_log (account_id, timestamp) INCLUDE (status, resource_id) "
    "WHERE action = 'tool_call'"
)


def upgrade() -> None:
    """Build the partial index without blocking writes."""
    with op.get_context().autocommit_block():
        invalid = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT 1 FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE c.relname = :name AND NOT i.indisvalid"
                ),
                {"name": INDEX},
            )
            .scalar()
        )
        if invalid:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} {DEFINITION}")


def downgrade() -> None:
    """Drop the partial index without blocking writes."""
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")

"""Index the Overview band reads: tracker issues and the audit pulse.

Revision ID: 20270107_issue_upd_idx
Revises: 20270107_work_rule

The Overview's Work delivered band reads an account's issues created or
updated in a window, through its trackers. ``issue`` has only single-column
indexes, so that read would walk every issue of each tracker. This index on
``(tracker_id, last_updated_external DESC)`` makes it one short range scan per
tracker.

The Pulse band counts an account's audit rows for a few actions in a time
window. The only ``(account_id, action, ...)`` index puts ``status`` before
``timestamp``, so that read walked every row of the account and action.
``ix_audit_log_account_action_time`` on ``(account_id, action, timestamp)``
serves it as a range scan per action. Ascending, so a read by account and
action without an ORDER BY keeps returning rows in time order.

Created CONCURRENTLY and IF NOT EXISTS, with an invalid leftover
dropped first, as in ``20261031_code_tool_idx``.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision: str = "20270107_issue_upd_idx"
down_revision: Union[str, None] = "20270107_work_rule"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEXES = (
    (
        "ix_issue_tracker_updated_external",
        "ON issue (tracker_id, last_updated_external DESC)",
    ),
    (
        "ix_audit_log_account_action_time",
        'ON audit_log (account_id, action, "timestamp")',
    ),
)


def _build(name: str, definition: str) -> None:
    valid = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c "
                "ON c.oid = i.indexrelid WHERE c.relname = :name"
            ),
            {"name": name},
        )
        .scalar()
    )
    if valid is False:
        op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
    op.execute(sa.text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}"))


def upgrade() -> None:
    """Build without blocking writes; repair an invalid prior attempt."""
    with concurrent_index_ddl(op.get_context()):
        for name, definition in INDEXES:
            _build(name, definition)


def downgrade() -> None:
    """Remove only these indexes."""
    with concurrent_index_ddl(op.get_context()):
        for name, _ in reversed(INDEXES):
            op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))

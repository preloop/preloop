"""Index tracker issues by last external update for Work delivered.

Revision ID: 20270107_issue_upd_idx
Revises: 20270107_work_rule

The Overview's Work delivered band reads an account's issues created or
updated in a window, through its trackers. ``issue`` has only single-column
indexes, so that read would walk every issue of each tracker. This index on
``(tracker_id, last_updated_external DESC)`` makes it one short range scan per
tracker. Created CONCURRENTLY and IF NOT EXISTS, with an invalid leftover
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

INDEX = "ix_issue_tracker_updated_external"
DEFINITION = "ON issue (tracker_id, last_updated_external DESC)"


def upgrade() -> None:
    """Build without blocking writes; repair an invalid prior attempt."""
    with concurrent_index_ddl(op.get_context()):
        valid = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT i.indisvalid FROM pg_index i JOIN pg_class c "
                    "ON c.oid = i.indexrelid WHERE c.relname = :name"
                ),
                {"name": INDEX},
            )
            .scalar()
        )
        if valid is False:
            op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}"))
        op.execute(
            sa.text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} {DEFINITION}")
        )


def downgrade() -> None:
    """Remove only this index."""
    with concurrent_index_ddl(op.get_context()):
        op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}"))

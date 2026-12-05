"""Record why the last runtime session summary attempt produced nothing.

Revision ID: 20270124_session_summary_failure
Revises: 20270123_credit_expiry_index
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270124_session_summary_failure"
down_revision = "20270123_credit_expiry_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable summary failure reason column."""
    op.add_column(
        "runtime_session",
        sa.Column("summary_failure_reason", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    """Drop the summary failure reason column."""
    op.drop_column("runtime_session", "summary_failure_reason")

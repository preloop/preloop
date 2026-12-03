"""Record whether an extension approval covers exact content or any version.

The decision history records the scope of each approval it logs.

Existing rows keep NULL, which reads as a name approval from before Approve
pinned content: their meaning does not change, and the console offers to pin
them.

Revision ID: 20270120_approval_scope
Revises: 20270119_subagent_extensions
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "20270120_approval_scope"
down_revision = "20270119_subagent_extensions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable scope column and its value check."""
    op.add_column(
        "extension_approval", sa.Column("content_scope", sa.String(8), nullable=True)
    )
    op.add_column(
        "extension_decision_event",
        sa.Column("content_scope", sa.String(8), nullable=True),
    )
    op.create_check_constraint(
        "extension_approval_content_scope_check",
        "extension_approval",
        "content_scope IS NULL OR content_scope IN ('exact','any')",
    )


def downgrade() -> None:
    """Drop the scope; every approval reads as a name approval again."""
    op.drop_constraint(
        "extension_approval_content_scope_check", "extension_approval", type_="check"
    )
    op.drop_column("extension_approval", "content_scope")
    op.drop_column("extension_decision_event", "content_scope")

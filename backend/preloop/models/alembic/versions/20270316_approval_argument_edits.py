"""Keep the corrections a person made to a held call before approving it."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270316_argument_edits"
down_revision = "20270311_refused_credential"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add two nullable columns; no existing row changes."""
    op.add_column(
        "approval_request",
        sa.Column(
            "argument_edits",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment="Corrections made to tool_args, oldest first, with both values",
        ),
    )
    op.add_column(
        "approval_request",
        sa.Column(
            "edit_binding",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment="How a corrected call can run; NULL when it cannot be corrected",
        ),
    )


def downgrade() -> None:
    """Remove the corrections and their bindings."""
    op.drop_column("approval_request", "edit_binding")
    op.drop_column("approval_request", "argument_edits")

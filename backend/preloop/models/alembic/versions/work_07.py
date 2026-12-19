"""Keep the redacted facts behind each approval decision with the request."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "work_07"
down_revision = "20270219_invitation_exact_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add a nullable versioned evidence column; existing rows stay unset."""
    op.add_column(
        "approval_request",
        sa.Column(
            "decision_evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment="Versioned, redacted rule snapshot and votes behind the decision",
        ),
    )


def downgrade() -> None:
    """Drop the evidence column."""
    op.drop_column("approval_request", "decision_evidence")

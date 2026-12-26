"""Bind execution receipts to the account transfer policy."""

import sqlalchemy as sa
from alembic import op

revision = "20270312_mcp_code_policy"
down_revision = "20270311_mcp_code_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an optional reason without changing existing receipts."""
    op.add_column("mcp_code_execution", sa.Column("policy_reason", sa.String(32)))
    op.add_column("mcp_code_execution", sa.Column("policy_id", sa.String(64)))
    op.add_column(
        "mcp_code_execution",
        sa.Column(
            "model_withheld", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    """Remove policy metadata and keep the original execution status."""
    op.drop_column("mcp_code_execution", "model_withheld")
    op.drop_column("mcp_code_execution", "policy_id")
    op.drop_column("mcp_code_execution", "policy_reason")

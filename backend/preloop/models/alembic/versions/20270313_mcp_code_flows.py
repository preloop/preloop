"""Keep explicitly saved Code Mode versions encrypted outside flow metadata."""

import sqlalchemy as sa
from alembic import op

revision = "20270313_mcp_code_flows"
down_revision = "20270312_mcp_code_policy"
branch_labels = None
depends_on = None

TABLE = "mcp_code_flow_version"


def upgrade() -> None:
    """Create the version store."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), primary_key=True, index=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "flow_id",
            sa.UUID(),
            sa.ForeignKey("flow.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.UniqueConstraint("flow_id", "version"),
    )


def downgrade() -> None:
    """Drop the version store."""
    op.drop_table(TABLE)

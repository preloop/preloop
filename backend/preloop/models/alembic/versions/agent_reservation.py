"""Track per-request upper bounds and confirmed charges by UTC day."""

import sqlalchemy as sa
from alembic import op

revision = "agent_reservation"
down_revision = "agent_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep cost records across runtime, user and transcript retention."""
    op.create_table(
        "agent_reservation",
        sa.Column("id", sa.Uuid(), primary_key=True, index=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        *(
            sa.Column(name, sa.Uuid(), nullable=False)
            for name in ("owner_user_id", "conversation_id", "execution_id", "flow_id")
        ),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("maximum", sa.Numeric(24, 12), nullable=False),
        sa.Column("measured", sa.Numeric(24, 12)),
        *(
            sa.Column(name, sa.DateTime(), nullable=False, server_default=sa.func.now())
            for name in ("created_at", "updated_at")
        ),
    )
    op.create_index(
        "ix_agent_day", "agent_reservation", ["account_id", "owner_user_id", "day"]
    )


def downgrade() -> None:
    """Remove the private request ledger."""
    op.drop_table("agent_reservation")

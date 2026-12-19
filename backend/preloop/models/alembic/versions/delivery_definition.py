"""Store account delivery rules and preserve the date of an issue closure."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "delivery_definition"
down_revision = "20270220_console_obs_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Leave existing accounts on the implicit default definition."""
    op.create_table(
        "delivery_definition",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("rules", JSONB, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("updated_by", sa.UUID, sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
    )
    op.add_column("issue", sa.Column("closed_at", sa.DateTime))
    op.add_column("issue", sa.Column("closed_observed_at", sa.DateTime))


def downgrade() -> None:
    """Remove only the new account settings and closure fields."""
    op.drop_column("issue", "closed_observed_at")
    op.drop_column("issue", "closed_at")
    op.drop_table("delivery_definition")

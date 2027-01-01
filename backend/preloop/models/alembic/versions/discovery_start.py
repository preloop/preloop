"""Remember first inventories without rewriting existing installations."""

import sqlalchemy as sa
from alembic import op

revision = "discovery_start"
down_revision = "20270324_risk_destination"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep the original receipt time even after observations expire."""
    op.create_table(
        "discovery_start",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workstation_fingerprint", sa.String(128), nullable=False),
        sa.Column("agent_kind", sa.String(64), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "account_id",
            "workstation_fingerprint",
            "agent_kind",
            name="uq_discovery_start",
        ),
    )


def downgrade() -> None:
    """Remove only the inventory start markers."""
    op.drop_table("discovery_start")

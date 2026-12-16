"""Keep every device delivery result as an append-only receipt."""

import sqlalchemy as sa
from alembic import op

revision = "extension_receipt"
down_revision = "action_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the receipt table. Earlier snapshots are not backfilled."""
    op.create_table(
        "extension_receipt",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_kind", sa.String(64), nullable=False),
        sa.Column("workstation_fingerprint", sa.String(128), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column(
            "runner_id",
            sa.Uuid(),
            sa.ForeignKey("flow_runner.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "reported_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
        ),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("policy_revision_hash", sa.String(64)),
        sa.Column("reason", sa.String(500)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "result IN ('delivered','not_delivered','removed')",
            name="ck_extension_receipt_result",
        ),
        sa.CheckConstraint(
            "source IN ('runner','manual')", name="ck_extension_receipt_source"
        ),
    )
    op.create_index("ix_extension_receipt_id", "extension_receipt", ["id"])
    op.create_index(
        "ix_extension_receipt_history",
        "extension_receipt",
        ["account_id", "agent_kind", "observed_at", "id"],
    )
    op.create_index(
        "ix_extension_receipt_device",
        "extension_receipt",
        [
            "account_id",
            "agent_kind",
            "workstation_fingerprint",
            "observed_at",
            "id",
        ],
    )
    op.add_column(
        "extension_policy_delivery",
        sa.Column(
            "receipt_id",
            sa.Uuid(),
            sa.ForeignKey("extension_receipt.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    """Drop the receipts. The latest-delivery snapshot remains."""
    op.drop_column("extension_policy_delivery", "receipt_id")
    op.drop_table("extension_receipt")

"""Record each confirmed Fix and run again plan once per caller request id."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "work_13"
down_revision = "20270220_access_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the caller-scoped repair receipt table."""
    op.create_table(
        "run_repair",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.UUID,
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_id", sa.UUID, nullable=False),
        sa.Column(
            "execution_id",
            sa.UUID,
            sa.ForeignKey("flow_execution.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "flow_id",
            sa.UUID,
            sa.ForeignKey("flow.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plan_digest", sa.String(64), nullable=False),
        sa.Column("revision_before", sa.Integer, nullable=False),
        sa.Column("revision_after", sa.Integer),
        sa.Column(
            "changes",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column(
            "child_execution_id",
            sa.UUID,
            sa.ForeignKey("flow_execution.id", ondelete="SET NULL"),
        ),
        sa.Column("save_audit_id", sa.UUID),
        sa.Column("retry_audit_id", sa.UUID),
        sa.Column("error", sa.Text),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "account_id", "user_id", "request_id", name="uq_run_repair_request"
        ),
    )
    op.create_index("ix_run_repair_account_id", "run_repair", ["account_id"])
    op.create_index("ix_run_repair_execution_id", "run_repair", ["execution_id"])


def downgrade() -> None:
    """Remove repair receipts."""
    op.drop_table("run_repair")

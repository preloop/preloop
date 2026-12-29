"""Store risk checks of extension text."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, UUID

revision = "20270316_ext_risk_check"
down_revision = "20270316_argument_edits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create one new, empty table. No check runs until a person starts one."""
    op.create_table(
        "extension_risk_check",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "content_id",
            UUID(as_uuid=True),
            sa.ForeignKey("extension_content.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("extension_kind", sa.String(16), nullable=False),
        sa.Column("content_hash", sa.String(80), nullable=False),
        sa.Column("baseline_hash", sa.String(80), server_default="", nullable=False),
        sa.Column("check_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), server_default="waiting", nullable=False),
        sa.Column("risk", sa.String(8)),
        sa.Column("coverage", sa.String(8)),
        sa.Column(
            "categories", ARRAY(sa.String(32)), server_default="{}", nullable=False
        ),
        sa.Column("model_name", sa.String(255)),
        sa.Column("ciphertext", sa.LargeBinary()),
        sa.Column("failure_reason", sa.String(64)),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "requested_by",
            UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "account_id",
            "extension_kind",
            "content_hash",
            "baseline_hash",
            "check_version",
            name="uq_extension_risk_check_key",
        ),
        sa.CheckConstraint(
            "status IN ('waiting','running','done','failed')",
            name="ck_extension_risk_check_status",
        ),
        sa.CheckConstraint(
            "risk IS NULL OR risk IN ('none','look','high')",
            name="ck_extension_risk_check_risk",
        ),
        sa.CheckConstraint(
            "coverage IS NULL OR coverage IN ('full','partial','none')",
            name="ck_extension_risk_check_coverage",
        ),
    )
    op.create_index("ix_extension_risk_check_id", "extension_risk_check", ["id"])
    op.create_index(
        "ix_extension_risk_check_content_id", "extension_risk_check", ["content_id"]
    )
    op.create_index(
        "ix_extension_risk_check_open",
        "extension_risk_check",
        ["account_id", "created_at"],
        postgresql_where=sa.text("status IN ('waiting', 'running')"),
    )


def downgrade() -> None:
    """Drop the table with its results."""
    op.drop_table("extension_risk_check")

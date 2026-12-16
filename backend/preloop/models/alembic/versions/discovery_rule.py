"""Add optional discovery routing without changing existing enforcement."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "discovery_rule"
down_revision = "extension_decision_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No policy is created on upgrade."""
    op.create_table(
        "discovery_rule",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "created_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.Uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("agent_kinds", JSONB, nullable=False),
        sa.Column("extension_kinds", JSONB, nullable=False),
        sa.Column("include_backlog", sa.Boolean, nullable=False),
        sa.Column("workflow_id", sa.Uuid),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("updated_by", sa.Uuid, sa.ForeignKey("user.id", ondelete="SET NULL")),
    )
    for name in ("agent_approval", "agent_decision_event"):
        op.add_column(name, sa.Column("exact_version", sa.String(64)))
        op.add_column(
            name, sa.Column("revision", sa.Integer, nullable=False, server_default="1")
        )


def downgrade() -> None:
    """Remove rule settings and release constraints."""
    for name in ("agent_approval", "agent_decision_event"):
        op.drop_column(name, "revision")
        op.drop_column(name, "exact_version")
    op.drop_table("discovery_rule")

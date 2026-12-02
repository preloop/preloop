"""Add agent-type approvals and their decision history.

Existing accounts get no rows, so every discovered agent stays "needs a
decision" until an admin sets a policy: the upgrade disallows nothing.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270116_agent_approval"
down_revision = "20270115_chat_approval_prefs"
branch_labels = None
depends_on = None


def _common() -> list[sa.Column]:
    """Columns every row carries."""
    return [
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_kind", sa.String(64), nullable=False),
    ]


def upgrade() -> None:
    """Create agent_approval and agent_decision_event."""
    op.create_table(
        "agent_approval",
        *_common(),
        sa.Column("approval_state", sa.String(16), nullable=False),
        sa.Column("min_version", sa.String(64), nullable=True),
        sa.Column("blocked_versions", postgresql.JSONB(), nullable=True),
        sa.Column("note", sa.String(512), nullable=True),
        sa.Column(
            "decided_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("account_id", "agent_kind", name="uq_agent_approval"),
        sa.CheckConstraint(
            "approval_state IN ('approved','unapproved','unknown')",
            name="agent_approval_state_check",
        ),
    )
    op.create_index("ix_agent_approval_id", "agent_approval", ["id"])
    op.create_table(
        "agent_decision_event",
        *_common(),
        sa.Column("previous_state", sa.String(16), nullable=True),
        sa.Column("new_state", sa.String(16), nullable=False),
        sa.Column("min_version", sa.String(64), nullable=True),
        sa.Column("blocked_versions", postgresql.JSONB(), nullable=True),
        sa.Column("note", sa.String(512), nullable=True),
        sa.Column(
            "decided_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_agent_decision_event_id", "agent_decision_event", ["id"])
    op.create_index(
        "ix_agent_decision_event_account_created",
        "agent_decision_event",
        ["account_id", "created_at"],
    )


def downgrade() -> None:
    """Drop both tables."""
    op.drop_table("agent_decision_event")
    op.drop_table("agent_approval")

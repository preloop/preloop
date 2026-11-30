"""Add outcome definitions and the events that matched them.

No existing table or column changes; the downgrade drops both tables.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270109_outcomes"
down_revision = "20270108_user_guide_preference"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    """``created_at`` and ``updated_at`` as every ``Base`` model has them."""
    return [
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    """Create ``outcome_definition`` and ``outcome_event``."""
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "outcome_definition",
        sa.Column("id", uuid, primary_key=True),
        *_timestamps(),
        sa.Column(
            "account_id",
            uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            uuid,
            sa.ForeignKey("project.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("unit_label", sa.String(40), nullable=False),
        sa.Column("matcher_type", sa.String(16), nullable=False),
        sa.Column("tool_server_name", sa.String(255), nullable=True),
        sa.Column("tool_name", sa.String(255), nullable=True),
        sa.Column("argument_filters", postgresql.JSONB(), nullable=True),
        sa.Column(
            "flow_id",
            uuid,
            sa.ForeignKey("flow.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("flow_statuses", postgresql.ARRAY(sa.String(16)), nullable=True),
        sa.Column("result_filters", postgresql.JSONB(), nullable=True),
        sa.Column("reported_type", sa.String(64), nullable=True),
        sa.Column("dedupe_key", sa.String(80), nullable=False),
        sa.Column("value_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("value_currency", sa.String(3), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "backfill_status",
            sa.String(16),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("backfill_count", sa.Integer(), nullable=True),
        sa.Column("backfill_completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by_user_id",
            uuid,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.UniqueConstraint("account_id", "name", name="uq_outcome_definition_name"),
        sa.CheckConstraint(
            "matcher_type IN ('tool_call', 'flow_result', 'reported')",
            name="ck_outcome_definition_matcher_type",
        ),
        sa.CheckConstraint(
            "(value_amount IS NULL) = (value_currency IS NULL)",
            name="ck_outcome_definition_value_pair",
        ),
    )
    op.create_index("ix_outcome_definition_id", "outcome_definition", ["id"])
    op.create_index(
        "ix_outcome_definition_account_id", "outcome_definition", ["account_id"]
    )
    op.create_index(
        "uq_outcome_definition_reported_type",
        "outcome_definition",
        ["account_id", "reported_type"],
        unique=True,
        postgresql_where=sa.text("reported_type IS NOT NULL"),
    )

    op.create_table(
        "outcome_event",
        sa.Column("id", uuid, primary_key=True),
        *_timestamps(),
        sa.Column(
            "account_id",
            uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "definition_id",
            uuid,
            sa.ForeignKey("outcome_definition.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_ref", sa.String(80), nullable=False),
        sa.Column("object_key", sa.String(300), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "runtime_session_id",
            uuid,
            sa.ForeignKey("runtime_session.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "flow_execution_id",
            uuid,
            sa.ForeignKey("flow_execution.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "activity_id",
            uuid,
            sa.ForeignKey("runtime_session_activity.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("agent_name", sa.String(255), nullable=True),
        sa.Column(
            "self_reported", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "approval_request_id",
            uuid,
            sa.ForeignKey("approval_request.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "via_backfill", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.UniqueConstraint(
            "definition_id", "source_ref", name="uq_outcome_event_source"
        ),
    )
    op.create_index("ix_outcome_event_id", "outcome_event", ["id"])
    op.create_index(
        "ix_outcome_event_account_occurred",
        "outcome_event",
        ["account_id", sa.text("occurred_at DESC")],
    )
    for name, column in (
        ("ix_outcome_event_runtime_session", "runtime_session_id"),
        ("ix_outcome_event_activity", "activity_id"),
        ("ix_outcome_event_flow_execution", "flow_execution_id"),
    ):
        op.create_index(
            name,
            "outcome_event",
            [column],
            postgresql_where=sa.text(f"{column} IS NOT NULL"),
        )


def downgrade() -> None:
    """Drop both tables (their indexes go with them)."""
    op.drop_table("outcome_event")
    op.drop_table("outcome_definition")

"""Record what a Preloop agent turn did and count a person's daily changes.

Revision ID: 20270308_agent_acts_as_person
Revises: 20270309_activity_feed_idx
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270308_agent_acts_as_person"
down_revision = "20270309_activity_feed_idx"
branch_labels = None
depends_on = None

INDEX = "ix_agent_hold_person_day"


def upgrade() -> None:
    """Add one nullable column and one index. No existing row is rewritten.

    The index is on the journal of changes made through the agent, which
    holds a few rows per person per day.
    """
    op.add_column(
        "flow_conversation_message",
        sa.Column("agent_usage", postgresql.JSONB(), nullable=True),
    )
    op.alter_column("agent_reservation", "execution_id", nullable=True)
    op.create_index(INDEX, "agent_hold", ["account_id", "user_id", "created_at"])


def downgrade() -> None:
    """Drop the additions. Reservations made without a run are removed."""
    op.drop_index(INDEX, table_name="agent_hold")
    op.execute("DELETE FROM agent_reservation WHERE execution_id IS NULL")
    op.alter_column("agent_reservation", "execution_id", nullable=False)
    op.drop_column("flow_conversation_message", "agent_usage")

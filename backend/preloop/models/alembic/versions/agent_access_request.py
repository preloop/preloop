"""Distinguish agent eligibility refusals from refused tool calls."""

import sqlalchemy as sa
from alembic import op

revision = "agent_access_request"
down_revision = "message_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep only one pending review of agent eligibility per membership."""
    op.add_column(
        "access_request",
        sa.Column(
            "agent_access", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_index(
        "uq_pending_agent_access",
        "access_request",
        ["account_id", "requester_id"],
        unique=True,
        postgresql_where=sa.text("agent_access AND state = 'pending'"),
    )


def downgrade() -> None:
    """Keep the original refusal references and request history."""
    op.drop_index("uq_pending_agent_access", table_name="access_request")
    op.drop_column("access_request", "agent_access")

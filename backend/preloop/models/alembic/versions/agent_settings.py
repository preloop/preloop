"""Reserve a private system flow and store its revocable console policy."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "agent_settings"
down_revision = "20270218_console_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Existing flows remain ordinary and accounts start off."""
    op.add_column(
        "flow",
        sa.Column(
            "builtin_agent", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column("flow_conversation", sa.Column("broker_session", sa.Text()))
    op.add_column("flow_conversation_message", sa.Column("agent_intent", JSONB()))
    op.add_column(
        "flow_conversation_message",
        sa.Column("input_source", sa.String(8), nullable=False, server_default="typed"),
    )
    op.create_table(
        "agent_settings",
        sa.Column("id", sa.Uuid(), primary_key=True, index=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "flow_id",
            sa.Uuid(),
            sa.ForeignKey("flow.id", ondelete="RESTRICT"),
            unique=True,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("daily_usd", sa.Numeric(18, 8)),
        sa.Column("tools", JSONB(), nullable=False),
        sa.Column("held", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        *(
            sa.Column(name, sa.DateTime(), nullable=False, server_default=sa.func.now())
            for name in ("created_at", "updated_at")
        ),
    )


def downgrade() -> None:
    """Do not leave a callable system flow or an application session behind."""
    op.drop_table("agent_settings")
    op.execute(
        "UPDATE flow SET is_enabled = false, agent_config = '{}', allowed_mcp_tools = '[]' WHERE builtin_agent"
    )
    op.drop_column("flow_conversation_message", "agent_intent", if_exists=True)
    op.drop_column("flow_conversation_message", "input_source")
    op.drop_column("flow_conversation", "broker_session")
    op.drop_column("flow", "builtin_agent")

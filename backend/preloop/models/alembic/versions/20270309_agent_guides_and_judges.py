"""Store guided steps and public issue titles, and allow server messages.

Revision ID: 20270309_agent_guides
Revises: 20270308_agent_acts_as_person
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270309_agent_guides"
down_revision = "20270308_agent_acts_as_person"
branch_labels = None
depends_on = None

TABLE = "flow_conversation_message"
SOURCE = "ck_flow_conversation_message_input_source"


def _sources(values: str) -> None:
    """Replace the source check without a write lock for the whole scan."""
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {SOURCE}")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT {SOURCE} "
        f"CHECK (input_source IN ({values})) NOT VALID"
    )
    op.execute(f"ALTER TABLE {TABLE} VALIDATE CONSTRAINT {SOURCE}")


def _base() -> list[sa.Column]:
    """Return the columns every table has."""
    return [
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    """Add two small tables and widen one check. No existing row changes."""
    op.create_table(
        "agent_guide_step",
        *_base(),
        *(
            sa.Column(
                name,
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey(target, ondelete="CASCADE"),
                nullable=False,
            )
            for name, target in (
                ("account_id", "account.id"),
                ("user_id", "user.id"),
                ("conversation_id", "flow_conversation.id"),
            )
        ),
        sa.Column("turn", sa.Integer(), nullable=False),
        sa.Column("batch", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("destination", sa.String(60), nullable=False),
        sa.Column("fields", postgresql.JSONB(), nullable=False),
        sa.Column("withheld", postgresql.JSONB(), nullable=False),
        sa.Column("sentence", sa.String(300), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("offered_at", sa.DateTime(timezone=True)),
        sa.Column("done_at", sa.DateTime(timezone=True)),
        sa.Column("done_name", sa.String(80)),
        sa.Column("told_turn", sa.Integer()),
        sa.UniqueConstraint("batch", "position", name="uq_agent_guide_step_position"),
        sa.CheckConstraint(
            "state IN ('waiting', 'open', 'done', 'expired', 'replaced')",
            name="ck_agent_guide_step_state",
        ),
    )
    op.create_index(
        "ix_agent_guide_step_thread",
        "agent_guide_step",
        ["conversation_id", "created_at"],
    )
    op.create_index("ix_agent_guide_step_id", "agent_guide_step", ["id"])
    op.create_table(
        "public_issue_list",
        *_base(),
        sa.Column("repository", sa.String(100), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("issues", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("repository", name="uq_public_issue_list"),
    )
    op.create_index("ix_public_issue_list_id", "public_issue_list", ["id"])
    _sources("'typed', 'voice', 'server'")


def downgrade() -> None:
    """Drop the tables. A server-written message keeps a neutral text."""
    op.execute(
        f"UPDATE {TABLE} SET input_source = 'typed', text = 'Continue.' "
        "WHERE input_source = 'server'"
    )
    _sources("'typed', 'voice'")
    op.drop_table("public_issue_list")
    op.drop_table("agent_guide_step")

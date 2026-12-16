"""Bind hosted runs and version changes independently of event time."""

import sqlalchemy as sa
from alembic import op

revision = "work_16"
down_revision = "20270217_tool_set_rules"
branch_labels = None
depends_on = None

TABLES = ("runtime_session_activity", "flow_conversation_message")


def upgrade() -> None:
    """Backfill only explicit execution links, leaving unbound threads intact."""
    op.create_table(
        "session_binding",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.UUID(),
            sa.ForeignKey("flow_conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "runtime_session_id",
            sa.UUID(),
            sa.ForeignKey("runtime_session.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "execution_id",
            sa.UUID(),
            sa.ForeignKey("flow_execution.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("first_turn", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "account_id", "runtime_session_id", name="uq_session_binding_alias"
        ),
        sa.UniqueConstraint(
            "account_id", "execution_id", name="uq_session_binding_run"
        ),
    )
    op.create_index(
        "ix_session_binding_conversation_id", "session_binding", ["conversation_id"]
    )
    op.execute("""
        INSERT INTO session_binding
            (id, account_id, conversation_id, runtime_session_id, execution_id, first_turn)
        SELECT gen_random_uuid(), c.account_id, c.id, r.id, m.execution_id, min(m.turn)
        FROM flow_conversation c
        JOIN flow_conversation_message m ON m.conversation_id = c.id
        JOIN flow_execution e ON e.id = m.execution_id AND e.flow_id = c.flow_id
        JOIN runtime_session r ON r.account_id = c.account_id
            AND r.session_source_type = 'flow_execution'
            AND r.session_source_id = m.execution_id::text
        GROUP BY c.account_id, c.id, r.id, m.execution_id
    """)
    op.execute("CREATE SEQUENCE session_reader_revision")
    for table in TABLES:
        # A constant default avoids rewriting retained gateway bodies.
        op.add_column(
            table,
            sa.Column(
                "reader_revision", sa.BigInteger(), nullable=False, server_default="0"
            ),
        )
        op.alter_column(
            table,
            "reader_revision",
            server_default=sa.text("nextval('session_reader_revision')"),
        )


def downgrade() -> None:
    """Remove projections without touching source records."""
    for table in TABLES:
        op.drop_column(table, "reader_revision")
    op.execute("DROP SEQUENCE session_reader_revision")
    op.drop_table("session_binding")

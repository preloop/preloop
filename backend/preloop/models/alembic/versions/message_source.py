"""Validate the input source of every admitted conversation turn.

The column itself arrived with the hosted agent settings. This revision only
constrains its values so a stored turn can be audited as typed or dictated
without trusting a client string. The constraint is added NOT VALID and then
validated, so the table is not locked against writes for the whole scan.
"""

from alembic import op

revision = "message_source"
down_revision = "account_delete_scope_fks"
branch_labels = None
depends_on = None

NAME = "ck_flow_conversation_message_input_source"


def upgrade() -> None:
    """Normalize unknown legacy values, then enforce typed or voice."""
    op.execute(
        "UPDATE flow_conversation_message SET input_source = 'typed' "
        "WHERE input_source IS NULL OR input_source NOT IN ('typed', 'voice')"
    )
    op.execute(
        f"ALTER TABLE flow_conversation_message DROP CONSTRAINT IF EXISTS {NAME}"
    )
    op.execute(
        f"ALTER TABLE flow_conversation_message ADD CONSTRAINT {NAME} "
        "CHECK (input_source IN ('typed', 'voice')) NOT VALID"
    )
    op.execute(f"ALTER TABLE flow_conversation_message VALIDATE CONSTRAINT {NAME}")


def downgrade() -> None:
    """Drop only the constraint; the column belongs to an earlier revision."""
    op.execute(
        f"ALTER TABLE flow_conversation_message DROP CONSTRAINT IF EXISTS {NAME}"
    )

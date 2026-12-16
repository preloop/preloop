"""Allow account deletion to defer the invitation and agent references.

Both references protect account-owned objects from standalone deletion. The
account delete transaction explicitly defers these checks until both sides
of each reference have been removed. Any surviving reference still fails.
"""

from alembic import op

revision = "account_delete_scope_fks"
down_revision = "compliance_check"
branch_labels = None
depends_on = None

_FLOW_KEY = "agent_settings_flow_id_fkey"


def upgrade() -> None:
    """Keep NO ACTION on tool sets and replace the nondeferrable flow action."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE user_invitation ALTER CONSTRAINT fk_user_invitation_tool_set "
        "DEFERRABLE INITIALLY IMMEDIATE"
    )
    # PostgreSQL cannot defer RESTRICT, even on a deferrable foreign key.
    op.drop_constraint(_FLOW_KEY, "agent_settings", type_="foreignkey")
    op.create_foreign_key(
        _FLOW_KEY,
        "agent_settings",
        "flow",
        ["flow_id"],
        ["id"],
        deferrable=True,
        initially="IMMEDIATE",
    )


def downgrade() -> None:
    """Restore the original immediate checks without changing the bindings."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE user_invitation ALTER CONSTRAINT fk_user_invitation_tool_set "
        "NOT DEFERRABLE"
    )
    op.drop_constraint(_FLOW_KEY, "agent_settings", type_="foreignkey")
    op.create_foreign_key(
        _FLOW_KEY, "agent_settings", "flow", ["flow_id"], ["id"], ondelete="RESTRICT"
    )

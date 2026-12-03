"""Allow custom subagent definitions in extension inventory, approvals and content.

Claude Code custom agents (``.claude/agents/*.md`` and plugin-provided agents)
are reported as their own extension kind, ``subagent``, so a lead can review and
decide each one.

Revision ID: 20270119_subagent_extensions
Revises: 20270118_slack_app_id
"""

from alembic import op

revision = "20270119_subagent_extensions"
down_revision = "20270118_slack_app_id"
branch_labels = None
depends_on = None

TABLES = ("discovered_extension", "extension_approval")
OLD_KINDS = "'plugin','skill','hook','command','mcp_server'"
CONTENT = "extension_content"
CONTENT_CHECK = "ck_extension_content_kind"
OLD_CONTENT_KINDS = "'plugin','skill','hook','command'"


def upgrade() -> None:
    """Extend the three kind constraints without changing existing rows."""
    for table in TABLES:
        name = f"{table}_extension_kind_check"
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(
            name, table, f"extension_kind IN ({OLD_KINDS},'subagent')"
        )
    op.drop_constraint(CONTENT_CHECK, CONTENT, type_="check")
    op.create_check_constraint(
        CONTENT_CHECK, CONTENT, f"extension_kind IN ({OLD_CONTENT_KINDS},'subagent')"
    )


def downgrade() -> None:
    """Restore the old constraints, refusing while subagent rows remain.

    PostgreSQL rolls back the migration if narrowing would reject existing
    inventory, approvals or content, so those rows and their pins are kept.
    """
    for table in TABLES:
        name = f"{table}_extension_kind_check"
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"extension_kind IN ({OLD_KINDS})")
    op.drop_constraint(CONTENT_CHECK, CONTENT, type_="check")
    op.create_check_constraint(
        CONTENT_CHECK, CONTENT, f"extension_kind IN ({OLD_CONTENT_KINDS})"
    )

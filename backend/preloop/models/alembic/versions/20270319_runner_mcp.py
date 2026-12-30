"""Bind local MCP tools to one runner credential generation."""

import sqlalchemy as sa
from alembic import op

revision = "20270319_runner_mcp"
down_revision = "20270318_run_principal_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Retain server identity after removal, with no route to a host."""
    op.add_column("mcp_server", sa.Column("runner_id", sa.UUID(), nullable=True))
    op.add_column("mcp_server", sa.Column("runner_generation", sa.String(64)))
    op.add_column(
        "mcp_server",
        sa.Column(
            "runner_shared", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_foreign_key(
        "fk_mcp_runner",
        "mcp_server",
        "flow_runner",
        ["runner_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Older schemas allowed arbitrary transport strings. Quarantine those
    # entries (including a downgraded registration) without granting consent.
    op.execute(
        "UPDATE mcp_server SET status = 'disabled', url = '', auth_type = 'none', "
        "connection_mode = 'shared', runner_generation = 'revoked' "
        "WHERE transport = 'runner'"
    )
    op.create_check_constraint(
        "ck_local_mcp",
        "mcp_server",
        "(transport = 'runner' AND url = '' AND auth_type = 'none' AND connection_mode = 'shared' AND runner_generation IS NOT NULL) OR "
        "(transport <> 'runner' AND runner_id IS NULL AND runner_generation IS NULL AND NOT runner_shared)",
    )


def downgrade() -> None:
    """Refuse to leave active routes for older HTTP-only workers."""
    op.execute("UPDATE mcp_server SET status = 'disabled' WHERE transport = 'runner'")
    op.drop_constraint("ck_local_mcp", "mcp_server", type_="check")
    op.drop_constraint("fk_mcp_runner", "mcp_server", type_="foreignkey")
    for field in ("runner_id", "runner_generation", "runner_shared"):
        op.drop_column("mcp_server", field)

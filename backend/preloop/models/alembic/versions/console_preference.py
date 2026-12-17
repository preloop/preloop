"""Store the personal console choice and scoped presentation separately."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270218_console_preference"
down_revision = "20270220_browser_observation"
branch_labels = None
depends_on = None

# Empty accounts and accounts with only free traffic need cheap negative probes.
INDEXES = {
    "ix_console_active_client": (
        "ON oauth_mcp_access_token (account_id, expires_at) WHERE is_revoked IS FALSE"
    ),
    "ix_console_positive_cost": "ON api_usage (account_id) WHERE estimated_cost > 0",
    "ix_console_model_traffic": (
        "ON api_usage (account_id) WHERE action_type = 'model_gateway' AND "
        "(total_tokens IS NOT NULL OR prompt_tokens IS NOT NULL OR "
        "completion_tokens IS NOT NULL OR cache_read_tokens IS NOT NULL OR "
        "cache_creation_tokens IS NOT NULL OR reasoning_tokens IS NOT NULL OR "
        "estimated_cost IS NOT NULL)"
    ),
}


def upgrade() -> None:
    """Build large indexes before beginning the transactional table changes."""
    with concurrent_index_ddl(op.get_context()):
        for name, definition in INDEXES.items():
            valid = op.get_bind().scalar(
                sa.text(
                    "SELECT indisvalid FROM pg_index WHERE indexrelid = "
                    "to_regclass(quote_ident(current_schema()) || '.' || :name)"
                ),
                {"name": name},
            )
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}")

    for table in ("console_preference", "console_account_preference"):
        op.create_table(
            table,
            sa.Column("id", sa.Uuid, primary_key=True, index=True),
            sa.Column(
                "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
            ),
            sa.Column(
                "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
            ),
            sa.Column(
                "person_id",
                sa.Uuid,
                sa.ForeignKey("person.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
        )
    op.create_unique_constraint(
        "uq_console_person", "console_preference", ["person_id"]
    )
    op.add_column("console_preference", sa.Column("new_console", sa.Boolean))
    scoped = "console_account_preference"
    op.add_column(
        scoped,
        sa.Column(
            "account_id",
            sa.Uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    op.create_unique_constraint(
        "uq_console_person_account", scoped, ["person_id", "account_id"]
    )
    op.add_column(
        scoped, sa.Column("revealed", JSONB, nullable=False, server_default="[]")
    )
    op.add_column(
        scoped,
        sa.Column(
            "show_everything", sa.Boolean, nullable=False, server_default="false"
        ),
    )
    op.add_column(
        scoped, sa.Column("sections", JSONB, nullable=False, server_default="{}")
    )
    op.add_column(scoped, sa.Column("home_tab", sa.String(16)))


def downgrade() -> None:
    """Remove only console state and its indexes."""
    with concurrent_index_ddl(op.get_context()):
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.drop_table("console_account_preference")
    op.drop_table("console_preference")

"""Index recorded calls by the server they used and by the member who made them."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270311_audit_identity"
down_revision = "20270310_spawn_continued"
branch_labels = None
depends_on = None

IDENTITY = (
    "COALESCE(details -> 'upstream_identity' ->> 'connection_id', "
    "CASE WHEN details -> 'upstream_identity' ->> 'owner_kind' = 'server' "
    "THEN details -> 'upstream_identity' ->> 'owner_id' END)"
)
INDEXES = {
    "ix_audit_case_identity": (
        f"(account_id, ({IDENTITY}), timestamp DESC, id DESC) "
        f"WHERE ({IDENTITY}) IS NOT NULL"
    ),
    "ix_audit_log_member_call": (
        "(account_id, user_id, timestamp, id) "
        "WHERE action = 'tool_call' AND user_id IS NOT NULL "
        "AND (details ->> 'runtime_session_id') IS NULL "
        "AND (details ->> 'preview') IS NULL "
        "AND COALESCE(NULLIF(details ->> 'runtime_principal_type', ''), "
        "CASE WHEN (details ->> 'managed_agent_id') IS NULL THEN 'user' END) "
        "IN ('user', 'api_key', 'mcp_oauth')"
    ),
}


def upgrade() -> None:
    """Build concurrently and replace only an interrupted build on retry."""
    with concurrent_index_ddl(op.get_context()):
        bind = op.get_bind()
        schema = bind.dialect.identifier_preparer.quote_schema(
            bind.execute(sa.select(sa.func.current_schema())).scalar_one()
        )
        for name, definition in INDEXES.items():
            valid = bind.scalar(
                sa.text(
                    "SELECT indisvalid FROM pg_index "
                    "WHERE indexrelid = to_regclass(:index) "
                    "AND indrelid = to_regclass(:table)"
                ),
                {"index": f"{schema}.{name}", "table": f"{schema}.audit_log"},
            )
            if valid is True:
                continue
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{name}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY {name} ON {schema}.audit_log {definition}"
            )


def downgrade() -> None:
    """Keep the additive indexes usable by either version during rollback."""

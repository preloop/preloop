"""Sparse audit lookups for case records, agents and recent server calls."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270302_case_reads"
down_revision = "20270301_fleet_linked"
branch_labels = None
depends_on = None

EXPRESSIONS = {
    "ix_audit_case_flow_execution_id": "details ->> 'flow_execution_id'",
    "ix_audit_case_runtime_session_id": "details ->> 'runtime_session_id'",
    "ix_audit_case_session_id": "details ->> 'session_id'",
    "ix_audit_case_conversation_id": "details ->> 'conversation_id'",
    "ix_audit_case_runtime_principal_id": "details ->> 'runtime_principal_id'",
    "ix_audit_case_server": "COALESCE(details ->> 'mcp_server_id', details -> 'grant' ->> 'server_id', details ->> 'server_id', details -> 'upstream_identity' ->> 'server_id')",
}


def _schema() -> str:
    """Qualify both table and index even when search_path has a fallback."""
    bind = op.get_bind()
    schema = bind.execute(sa.select(sa.func.current_schema())).scalar_one()
    return bind.dialect.identifier_preparer.quote_schema(schema)


def upgrade() -> None:
    """Build concurrently and replace only an interrupted build on retry."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        for name, expression in EXPRESSIONS.items():
            valid = op.get_bind().scalar(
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
                f"CREATE INDEX CONCURRENTLY {name} ON {schema}.audit_log "
                f"(account_id, ({expression}), timestamp DESC, id DESC) "
                f"WHERE ({expression}) IS NOT NULL"
            )


def downgrade() -> None:
    """Keep the additive index usable by either version during rollback."""

"""Find receipts whose principal names another run than their own."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270318_run_principal_idx"
down_revision = "20270318_tool_placeholder"
branch_labels = None
depends_on = None

INDEX = "ix_api_usage_run_principal"
DEFINITION = (
    '(account_id, lower("left"(runtime_principal_id::text, 36))) '
    "WHERE runtime_session_id IS NOT NULL "
    "AND runtime_principal_type = 'flow_execution' "
    "AND flow_execution_id::text IS DISTINCT FROM "
    'lower("left"(runtime_principal_id::text, 36))'
)


def _schema() -> str:
    """Qualify both table and index even when search_path has a fallback."""
    bind = op.get_bind()
    schema = bind.execute(sa.select(sa.func.current_schema())).scalar_one()
    return bind.dialect.identifier_preparer.quote_schema(schema)


def upgrade() -> None:
    """Build concurrently and replace only an interrupted build on retry."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        valid = op.get_bind().scalar(
            sa.text(
                "SELECT indisvalid FROM pg_index "
                "WHERE indexrelid = to_regclass(:index) "
                "AND indrelid = to_regclass(:table)"
            ),
            {"index": f"{schema}.{INDEX}", "table": f"{schema}.api_usage"},
        )
        if valid is True:
            return
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {INDEX} ON {schema}.api_usage {DEFINITION}"
        )


def downgrade() -> None:
    """Keep the additive index usable by either version during rollback."""

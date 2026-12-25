"""Cover direct Fleet principal totals without indexing receipt metadata."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270227_fleet_principal"
down_revision = "20270226_activity_visibility"
branch_labels = None
depends_on = None

INDEX = "ix_api_usage_fleet_principal"
DEFINITION = (
    "(account_id, timestamp) INCLUDE (runtime_principal_type, runtime_principal_id, "
    "prompt_tokens, completion_tokens, cache_read_tokens, cache_creation_tokens, "
    "estimated_cost, currency, cost_source, id) "
    "WHERE action_type = 'model_gateway' AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "(meta_data ->> 'purpose') <> 'replay_validation') AND "
    "runtime_principal_id IS NOT NULL AND flow_id IS NULL "
    "AND flow_execution_id IS NULL"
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

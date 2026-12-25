"""Cover the scoped customer gateway aggregate by flow."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270222_console_flow_index"
down_revision = "20270221_console_sign_in_repair"
branch_labels = None
depends_on = None

INDEX = "ix_api_usage_customer_flow_totals"
# Snapshot the customer predicate, including rows without a purpose.
DEFINITION = (
    "(account_id, timestamp) INCLUDE (id, flow_id, prompt_tokens, "
    "completion_tokens, total_tokens, estimated_cost, cache_read_tokens, "
    "cache_creation_tokens, flow_execution_id, runtime_session_id, "
    "runtime_principal_type, runtime_principal_id) "
    "WHERE action_type = 'model_gateway' AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "(meta_data ->> 'purpose') <> 'replay_validation') AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "left(meta_data ->> 'purpose', 11) <> 'governance_')"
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
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} "
            f"ON {schema}.api_usage {DEFINITION}"
        )


def downgrade() -> None:
    """Remove only the dedicated flow index in the active schema."""
    with concurrent_index_ddl(op.get_context()):
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_schema()}.{INDEX}")

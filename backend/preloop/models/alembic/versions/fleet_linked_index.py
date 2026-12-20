"""Cover Fleet flow, pull request and issue reads on linked receipts only."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270301_fleet_linked"
down_revision = "20270228_inbox_sparse"
branch_labels = None
depends_on = None

INDEX = "ix_api_usage_fleet_linked"
DEFINITION = (
    "(account_id, timestamp) INCLUDE (runtime_principal_type, runtime_principal_id, "
    "flow_id, flow_execution_id, runtime_session_id, api_key_id, ai_model_id, "
    "user_id, prompt_tokens, completion_tokens, cache_read_tokens, "
    "cache_creation_tokens, "
    "estimated_cost, currency, cost_source, id) "
    "WHERE (flow_id IS NOT NULL OR flow_execution_id IS NOT NULL) AND "
    "action_type = 'model_gateway' AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "(meta_data ->> 'purpose') <> 'replay_validation')"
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

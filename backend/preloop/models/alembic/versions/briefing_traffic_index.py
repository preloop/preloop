"""Cover the scoped customer gateway traffic and pricing aggregates."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270224_briefing_traffic"
down_revision = "20270223_console_zero_forward"
branch_labels = None
depends_on = None

INDEX = "ix_api_usage_briefing_traffic"
# Snapshot the customer predicate, including rows without a purpose.
DEFINITION = (
    "(account_id, timestamp) INCLUDE (status_code, prompt_tokens, "
    "completion_tokens, total_tokens, estimated_cost, cache_read_tokens, "
    "cache_creation_tokens, cost_source, currency, reasoning_tokens) "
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
            f"CREATE INDEX CONCURRENTLY {INDEX} ON {schema}.api_usage {DEFINITION}"
        )


def downgrade() -> None:
    """Keep the additive index usable by either version during rollback."""

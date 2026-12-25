"""Limit Inbox price and delivery checks to exceptional rows."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270228_inbox_sparse"
down_revision = "20270227_fleet_principal"
branch_labels = None
depends_on = None

INDEXES = (
    (
        "api_usage",
        "ix_api_usage_customer_price_gap",
        "(account_id, timestamp) INCLUDE (id, ai_model_id, model_alias, provider_name) "
        # Reject priced traffic before reading large metadata payloads.
        "WHERE estimated_cost IS NULL AND total_tokens > 0 AND "
        "cost_source IS DISTINCT FROM 'subscription' AND "
        "action_type = 'model_gateway' AND "
        "((meta_data ->> 'purpose') IS NULL OR "
        "(meta_data ->> 'purpose') <> 'replay_validation') AND "
        "((meta_data ->> 'purpose') IS NULL OR "
        "left(meta_data ->> 'purpose', 11) <> 'governance_')",
    ),
    (
        "api_usage",
        "ix_api_usage_model_failures",
        "(account_id, timestamp) INCLUDE (id, ai_model_id, model_alias, provider_name, "
        "status_code, error_class) WHERE status_code >= 400",
    ),
    (
        "approval_request",
        "ix_approval_request_native_warning",
        "(account_id, id) WHERE "
        "(tool_args ->> '_preloop_native_delivery_warning') IS NOT NULL",
    ),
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
        for table, index, definition in INDEXES:
            valid = op.get_bind().scalar(
                sa.text(
                    "SELECT indisvalid FROM pg_index "
                    "WHERE indexrelid = to_regclass(:index) "
                    "AND indrelid = to_regclass(:table)"
                ),
                {"index": f"{schema}.{index}", "table": f"{schema}.{table}"},
            )
            if valid is True:
                continue
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{index}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY {index} ON {schema}.{table} {definition}"
            )


def downgrade() -> None:
    """Keep both additive indexes available during rollback."""

"""Cover HTTP status in the zero-price count without changing usage records."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270223_zero_status"
down_revision = "20270222_agent_key_header"
branch_labels = None
depends_on = None

OLD = "ix_api_usage_customer_zero_priced"
NEW = "ix_api_usage_customer_zero_status"
# Snapshot rather than importing mutable runtime vocabulary.
PREDICATE = (
    "action_type = 'model_gateway' AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "(meta_data ->> 'purpose') <> 'replay_validation') AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "left(meta_data ->> 'purpose', 11) <> 'governance_') AND "
    "estimated_cost = 0 AND total_tokens > 0 AND "
    "cost_source IS DISTINCT FROM 'subscription'"
)


def _replace_index(target: str, previous: str, columns: str) -> None:
    """Finish the replacement before dropping the current covering index."""
    with concurrent_index_ddl(op.get_context()):
        valid = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT i.indisvalid FROM pg_index i JOIN pg_class c "
                    "ON c.oid = i.indexrelid WHERE c.relname = :name "
                    "AND c.relnamespace = to_regnamespace(current_schema())"
                ),
                {"name": target},
            )
            .scalar()
        )
        if valid is False:
            op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {target}"))
        op.execute(
            sa.text(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {target} "
                f"ON api_usage (account_id, timestamp) INCLUDE ({columns}) WHERE {PREDICATE}"
            )
        )
        op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {previous}"))


def upgrade() -> None:
    """Cover client cancellations in pricing alerts."""
    _replace_index(NEW, OLD, "ai_model_id, model_alias, provider_name, status_code")


def downgrade() -> None:
    """Restore the previous covering index."""
    _replace_index(OLD, NEW, "ai_model_id, model_alias, provider_name")

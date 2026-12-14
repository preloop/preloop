"""Index requests priced at $0 outside a subscription, per model.

Revision ID: 20270217_zero_priced_idx
Revises: 20270218_member_connections

The per-model usage breakdown reports how many requests of each model were
priced at exactly zero, leaving out subscription traffic, which is recorded
at $0 on purpose. It used to count every subscription zero of the window and
subtract them. ``ix_api_usage_gateway_subscription`` does not cover that
read, so each row was fetched from the heap and its ``meta_data`` parsed. On
an account that routes most of its traffic through subscriptions the count
took seconds, and Attention, the Overview strip and the Usage card all waited
on it.

This index carries only the rows the count wants (zero-priced, not from a
subscription) with the model identity included, so the read is an index-only
scan of a small subset of the window.

Created CONCURRENTLY and IF NOT EXISTS, with an invalid leftover dropped
first, as in ``20261203_session_keys_idx``.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision: str = "20270217_zero_priced_idx"
down_revision: Union[str, None] = "20270218_member_connections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "ix_api_usage_customer_zero_priced"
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
DEFINITION = (
    "ON api_usage (account_id, timestamp) "
    f"INCLUDE (ai_model_id, model_alias, provider_name) WHERE {PREDICATE}"
)


def upgrade() -> None:
    """Build without blocking writes; repair an invalid prior attempt."""
    with concurrent_index_ddl(op.get_context()):
        valid = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT i.indisvalid FROM pg_index i JOIN pg_class c "
                    "ON c.oid = i.indexrelid WHERE c.relname = :name "
                    "AND c.relnamespace = to_regnamespace(current_schema())"
                ),
                {"name": INDEX},
            )
            .scalar()
        )
        if valid is False:
            op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}"))
        op.execute(
            sa.text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} {DEFINITION}")
        )


def downgrade() -> None:
    """Remove only the zero-priced index."""
    with concurrent_index_ddl(op.get_context()):
        op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}"))

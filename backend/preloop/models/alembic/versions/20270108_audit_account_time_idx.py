"""Index audit rows by account and time for the Overview histograms.

Revision ID: 20270108_audit_account_time_idx
Revises: 20270107_ext_policy_delivery

The Overview histograms count an account's audit rows per time bucket. Without a
composite index the planner picks either the account index (every row the
account ever wrote) or the timestamp index (every account in the window).
``(account_id, timestamp)`` bounds both, and ``INCLUDE (action, status)``
lets the counts read the index alone.
"""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270108_audit_account_time_idx"
down_revision = "20270107_ext_policy_delivery"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_audit_log_account_timestamp"
INDEX_DEFINITION = "ON audit_log (account_id, timestamp) INCLUDE (action, status)"


def upgrade() -> None:
    """Build the index without blocking audit inserts; rebuild an invalid one."""
    with concurrent_index_ddl(op.get_context()):
        invalid = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :name "
                    "AND n.nspname = current_schema() AND NOT i.indisvalid"
                ),
                {"name": INDEX_NAME},
            )
            .scalar()
        )
        if invalid:
            op.execute(f"DROP INDEX CONCURRENTLY {INDEX_NAME}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME} {INDEX_DEFINITION}"
        )


def downgrade() -> None:
    """Remove only this index."""
    with concurrent_index_ddl(op.get_context()):
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")

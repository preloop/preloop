"""Index session activity and the managed-agent enrollment read paths.

Revision ID: 20270118_permission_pool_idx
Revises: 20270117_approval_timeout
"""

from alembic import op
from sqlalchemy import text

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270118_permission_pool_idx"
down_revision = "20270117_approval_timeout"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_rsa_account_session_ts": (
        "ON runtime_session_activity (account_id, runtime_session_id, timestamp DESC)"
    ),
    "ix_api_key_managed_agent_binding": (
        "ON api_key (account_id, (context_data ->> 'managed_agent_id')) "
        "WHERE (context_data ->> 'managed_agent_id') IS NOT NULL"
    ),
    "ix_managed_agent_enrollment_latest": (
        "ON managed_agent_enrollment "
        "(account_id, managed_agent_id, enrollment_type, created_at DESC, id DESC)"
    ),
}


def upgrade() -> None:
    """Build the indexes without blocking writes and repair interrupted builds."""
    with concurrent_index_ddl(op.get_context()):
        for name, definition in INDEXES.items():
            valid = (
                op.get_bind()
                .execute(
                    text(
                        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"
                    ),
                    {"name": name},
                )
                .scalar()
            )
            if valid is False:
                op.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
            op.execute(
                text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}")
            )


def downgrade() -> None:
    """Remove the indexes without blocking writes."""
    with concurrent_index_ddl(op.get_context()):
        for name in INDEXES:
            op.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))

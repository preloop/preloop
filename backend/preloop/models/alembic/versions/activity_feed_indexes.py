"""Find one agent's events, and an account's errors, for Home's activity feed.

Both are a small part of an account's audit log. Without these indexes the
first read every event of the period, and the second every failure ever
recorded for any account.
"""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270309_activity_feed_idx"
down_revision = "20270308_provider_prices"
branch_labels = None
depends_on = None

# Snapshots of the expressions the model maps at this revision.
_AGENT = (
    "COALESCE(details ->> 'managed_agent_id', acting_agent_id, "
    "CASE WHEN (details ->> 'runtime_principal_type') = 'managed_agent' "
    "THEN details ->> 'runtime_principal_id' END, "
    "CASE WHEN action IN ('query', 'read') "
    "THEN details ->> 'actor_managed_agent_id' END)"
)
INDEXES = {
    "ix_audit_log_activity_agent": (
        f'(account_id, ({_AGENT}), "timestamp") WHERE ({_AGENT}) IS NOT NULL'
    ),
    "ix_audit_log_activity_errors": (
        '(account_id, "timestamp") WHERE status IN ('
        "'failed', 'upstream_error', 'declined', 'expired', 'failure', 'error', "
        "'denied', 'blocked', 'FAILED', 'TIMEOUT', 'TIMED_OUT', 'budget_denied', "
        "'refused')"
    ),
}


def _schema() -> str:
    """Qualify both table and index even when search_path has a fallback."""
    bind = op.get_bind()
    schema = bind.execute(sa.select(sa.func.current_schema())).scalar_one()
    return str(bind.dialect.identifier_preparer.quote_schema(schema))


def upgrade() -> None:
    """Build without blocking writes. Replace only an interrupted build."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        for name, definition in INDEXES.items():
            valid = op.get_bind().scalar(
                sa.text(
                    "SELECT indisvalid FROM pg_index "
                    "WHERE indexrelid = to_regclass(:index) "
                    "AND indrelid = to_regclass(:table)"
                ),
                {"index": f"{schema}.{name}", "table": f"{schema}.audit_log"},
            )
            if valid is True:
                continue
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{name}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY {name} ON {schema}.audit_log {definition}"
            )


def downgrade() -> None:
    """Keep the additive indexes usable by either version during rollback."""

"""Bound the included allowance window by account and time."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270321_hosted_window"
down_revision = "20270319_notification_delivery"
branch_labels = None
depends_on = None

INDEX = "ix_hosted_spend_account_created"
DEFINITION = "(account_id, created_at)"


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
            {
                "index": f"{schema}.{INDEX}",
                "table": f"{schema}.hosted_spend_reservation",
            },
        )
        if valid is True:
            return
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {INDEX} ON {schema}.hosted_spend_reservation {DEFINITION}"
        )


def downgrade() -> None:
    """Keep the additive index usable by either version during rollback."""

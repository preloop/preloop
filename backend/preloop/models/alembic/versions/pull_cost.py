"""Store pricing coverage alongside completed runs."""

import sqlalchemy as sa
from alembic import op
from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270303_pull_cost"
down_revision = "20270301_fleet_linked"
branch_labels = None
depends_on = None

TABLE = "issue_cost_execution"
INDEX = "ix_issue_cost_execution_account_start"
COLUMNS = {
    "request_count": sa.Integer(),
    "unpriced_requests": sa.Integer(),
    "subscription_requests": sa.Integer(),
    "api_equivalent_cost": sa.Numeric(),
    "is_review": sa.Boolean(),
}


def upgrade() -> None:
    """Add nullable columns without a rewrite, then build outside the transaction."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    inspector = sa.inspect(bind)
    if not inspector.has_table(TABLE, schema=schema):
        return
    existing = {c["name"] for c in inspector.get_columns(TABLE, schema=schema)}
    for name, kind in COLUMNS.items():
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True), schema=schema)
    quoted = bind.dialect.identifier_preparer.quote_schema(schema)
    with concurrent_index_ddl(op.get_context()):
        indexes = bind.execute(
            sa.text("""
            SELECT i.relname, x.indisvalid, pg_get_indexdef(i.oid,1,true),
                   pg_get_indexdef(i.oid,2,true)
            FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
            WHERE x.indrelid=to_regclass(:table) AND x.indpred IS NULL
            AND x.indnkeyatts >= 2
        """),
            dict(table=f"{quoted}.{TABLE}"),
        )
        for name, valid, first, second in indexes:
            if (first, second) == ("account_id", "start_time"):
                if valid:
                    return
                if name == INDEX:
                    op.execute(f"DROP INDEX CONCURRENTLY {quoted}.{INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {INDEX} ON {quoted}.{TABLE} (account_id,start_time)"
        )


def downgrade() -> None:
    """Remove only this revision's index and columns."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    quoted = bind.dialect.identifier_preparer.quote_schema(schema)
    with concurrent_index_ddl(op.get_context()):
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {quoted}.{INDEX}")
    for name in COLUMNS:
        op.execute(
            f"ALTER TABLE IF EXISTS {quoted}.{TABLE} DROP COLUMN IF EXISTS {name}"
        )

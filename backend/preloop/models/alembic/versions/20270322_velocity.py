"""Opt-in person grouping and scoped backlog lookups."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270322_velocity"
down_revision = "20270321_run_reference_idx"
branch_labels = None
depends_on = None


def _schema() -> str:
    """Quote the active schema even when search_path has a fallback."""
    bind = op.get_bind()
    schema = bind.execute(sa.select(sa.func.current_schema())).scalar_one()
    return bind.dialect.identifier_preparer.quote_schema(schema)


def upgrade() -> None:
    """Build the time index without blocking issue sync."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        valid = op.get_bind().scalar(
            sa.text(
                "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:index) AND indrelid = to_regclass(:table)"
            ),
            {"index": f"{schema}.ix_issue_project_closed", "table": f"{schema}.issue"},
        )
        if valid is False:
            op.execute(
                f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.ix_issue_project_closed"
            )
        if not valid:
            op.execute(
                f"CREATE INDEX CONCURRENTLY ix_issue_project_closed ON {schema}.issue (project_id, closed_at)"
            )
    op.add_column(
        "account",
        sa.Column(
            "velocity_by_person",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    """Remove the optional grouping and index."""
    with concurrent_index_ddl(op.get_context()):
        op.execute(
            f"DROP INDEX CONCURRENTLY IF EXISTS {_schema()}.ix_issue_project_closed"
        )
    op.drop_column("account", "velocity_by_person")

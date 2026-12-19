"""Isolate active analysis and saved results by reader and selection."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "work_08"
down_revision = "briefing_snapshot"
branch_labels = None
depends_on = None


def _index(*columns: str) -> None:
    """Converge duplicate submissions across API processes."""
    op.create_index(
        "uq_optimization_job_active",
        "optimization_job",
        ["account_id", "runtime_session_id", *columns],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )


def upgrade() -> None:
    """Keep legacy jobs in the original per-session namespace."""
    for name in ("viewer_key", "scope_key"):
        op.add_column(
            "optimization_job",
            sa.Column(name, sa.String(64), nullable=False, server_default=""),
        )
    op.add_column("optimization_job", sa.Column("selection", JSONB))
    op.add_column(
        "optimization_job",
        sa.Column(
            "verification_revision", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.drop_index("uq_optimization_job_active", table_name="optimization_job")
    _index("viewer_key", "scope_key")


def downgrade() -> None:
    """Restore the old index after the workers have drained."""
    op.drop_index("uq_optimization_job_active", table_name="optimization_job")
    _index()
    for name in ("verification_revision", "selection", "scope_key", "viewer_key"):
        op.drop_column("optimization_job", name)

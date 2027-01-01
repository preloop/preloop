"""Store a single encrypted wake subscription on the approval it follows."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270323_approval_wake"
down_revision = "20270323_runner_settings"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_approval_wake_account", "account_id", "wake_next_at IS NOT NULL"),
    (
        "ix_approval_wake_due",
        "wake_next_at",
        "wake_next_at IS NOT NULL AND status <> 'pending'",
    ),
)


def upgrade() -> None:
    """Index only outstanding subscriptions, including after interrupted builds."""
    op.add_column(
        "approval_workflow",
        sa.Column(
            "agent_webhooks", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        if_not_exists=True,
    )
    for name, kind in (
        ("wake_state", sa.String(16)),
        ("wake_url_encrypted", sa.Text()),
        ("wake_attempts", sa.Integer()),
        ("wake_next_at", sa.DateTime()),
    ):
        op.add_column("approval_request", sa.Column(name, kind), if_not_exists=True)
    with concurrent_index_ddl(op.get_context()):
        bind = op.get_bind()
        schema = bind.dialect.identifier_preparer.quote_schema(
            bind.scalar(sa.select(sa.func.current_schema()))
        )
        for name, column, predicate in INDEXES:
            valid = bind.scalar(
                sa.text(
                    "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:idx)"
                ),
                {"idx": f"{schema}.{name}"},
            )
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{name}")
            if not valid:
                op.execute(
                    f"CREATE INDEX CONCURRENTLY {name} ON {schema}.approval_request "
                    f"({column}) WHERE {predicate}"
                )


def downgrade() -> None:
    """Drop the subscription and its dependent indexes."""
    for column in ("wake_state", "wake_url_encrypted", "wake_attempts", "wake_next_at"):
        op.drop_column("approval_request", column)
    op.drop_column("approval_workflow", "agent_webhooks")

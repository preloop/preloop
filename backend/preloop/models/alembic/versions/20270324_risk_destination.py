"""Remember the confirmed model for queued extension checks."""

import sqlalchemy as sa
from alembic import op

revision = "20270324_risk_destination"
down_revision = "20270323_runner_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Existing and automatic jobs continue to follow account settings."""
    op.add_column("extension_risk_check", sa.Column("destination", sa.String(64)))


def downgrade() -> None:
    """Stop pinned jobs before removing the destination."""
    op.execute(
        "UPDATE extension_risk_check SET status='failed', failure_reason='interrupted' "
        "WHERE status IN ('waiting','running') AND destination IS NOT NULL"
    )
    op.drop_column("extension_risk_check", "destination")

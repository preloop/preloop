"""Keep a safe OAuth failure code on the affected grant."""

import sqlalchemy as sa
from alembic import op

revision = "20270221_sign_in_error"
down_revision = "20270220_browser_observation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an optional diagnostic without changing existing grants."""
    op.add_column(
        "upstream_connection",
        sa.Column("sign_in_error", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    """Remove only the sign-in diagnostic."""
    op.drop_column("upstream_connection", "sign_in_error")

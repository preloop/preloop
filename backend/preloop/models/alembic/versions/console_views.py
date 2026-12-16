"""Add membership-scoped Home choices to the account preference."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "console_views"
down_revision = "20270219_console_plan"
branch_labels = None
depends_on = None

TABLE = "console_account_preference"


def upgrade() -> None:
    """Preserve old preferences and leave the unit unset on upgrade."""
    op.add_column(TABLE, sa.Column("views", JSONB, nullable=False, server_default="{}"))


def downgrade() -> None:
    """Leave frame, reveals and disclosure choices intact."""
    op.drop_column(TABLE, "views")

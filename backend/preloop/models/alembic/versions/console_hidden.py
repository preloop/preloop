"""Add the entries a person moved to More to the account preference."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270302_console_hidden"
down_revision = "20270301_fleet_linked"
branch_labels = None
depends_on = None

TABLE = "console_account_preference"


def upgrade() -> None:
    """A constant default is stored in the catalogue: no table rewrite."""
    op.add_column(
        TABLE, sa.Column("hidden", JSONB, nullable=False, server_default="[]")
    )


def downgrade() -> None:
    """Leave every other presentation choice intact."""
    op.drop_column(TABLE, "hidden")

"""Seal concrete write plans and support the awaiting_approval state."""

import sqlalchemy as sa
from alembic import op

revision = "20270311_mcp_code_reviews"
down_revision = "20270310_mcp_code_execution"
branch_labels = None
depends_on = None

TABLE = "mcp_code_execution"


def upgrade() -> None:
    """Add encrypted review history to the locked execution row."""
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("state", existing_type=sa.String(16), type_=sa.String(24))
        batch.add_column(sa.Column("reviews", sa.Text()))


def downgrade() -> None:
    """Seal outstanding holds before reverting the state width."""
    op.execute(
        "UPDATE mcp_code_execution SET state='expired', error='expired', finished_at=CURRENT_TIMESTAMP WHERE state='awaiting_approval'"
    )
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("reviews")
        batch.alter_column("state", existing_type=sa.String(24), type_=sa.String(16))

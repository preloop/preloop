"""Record when the content of an installed extension changed."""

import sqlalchemy as sa
from alembic import op

revision = "20270314_ext_changed_at"
down_revision = "20270311_refused_credential"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the date. Earlier changes were not recorded, so they stay unknown."""
    op.add_column(
        "discovered_extension",
        sa.Column("content_changed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Remove the date."""
    op.drop_column("discovered_extension", "content_changed_at")

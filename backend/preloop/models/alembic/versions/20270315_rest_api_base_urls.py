"""Remember which servers the document of a REST API names."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270315_rest_api_base_urls"
down_revision = "20270311_mcp_code_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add one nullable column. Null means the servers were not read yet."""
    op.add_column(
        "rest_api_service",
        sa.Column("spec_base_urls", postgresql.JSONB(none_as_null=True)),
    )


def downgrade() -> None:
    """Forget the servers. A refresh reads them again."""
    op.drop_column("rest_api_service", "spec_base_urls")

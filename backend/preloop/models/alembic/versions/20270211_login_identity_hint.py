"""Stage versioned device labels until the stored login's identity resolves."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270211_login_identity_hint"
down_revision = "20270210_sub_agent_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep pending hints on the login so deleting a credential deletes its hint."""
    op.add_column("provider_subscription_login", sa.Column("pending_hint", JSONB()))


def downgrade() -> None:
    """Drop staged hints and preserve the existing seats and credentials."""
    op.drop_column("provider_subscription_login", "pending_hint")

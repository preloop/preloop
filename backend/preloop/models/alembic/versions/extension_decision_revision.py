"""Version decisions and retain the original result of a reviewed request."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "extension_decision_revision"
down_revision = "extension_load_link"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Existing decisions begin at revision one. Old events have no receipt."""
    op.add_column(
        "extension_approval",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
    )
    for column in (
        sa.Column("revision", sa.Integer()),
        sa.Column("request_key", sa.Uuid()),
        sa.Column("request_digest", sa.String(64)),
        sa.Column("receipt", JSONB()),
    ):
        op.add_column("extension_decision_event", column)
    op.create_index(
        "ix_extension_decision_request",
        "extension_decision_event",
        ["account_id", "decided_by_user_id", "request_key"],
        unique=True,
        postgresql_where=sa.text("request_key IS NOT NULL"),
    )


def downgrade() -> None:
    """Retain the original state and pin history."""
    op.drop_index(
        "ix_extension_decision_request", table_name="extension_decision_event"
    )
    for name in ("revision", "request_key", "request_digest", "receipt"):
        op.drop_column("extension_decision_event", name)
    op.drop_column("extension_approval", "revision")

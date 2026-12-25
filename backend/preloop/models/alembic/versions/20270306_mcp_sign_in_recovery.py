"""Recover MCP sign-ins whose registered client the provider has forgotten."""

import sqlalchemy as sa
from alembic import op

revision = "20270306_mcp_sign_in_recovery"
down_revision = "20270219_signed_delivery"
branch_labels = None
depends_on = None

_SERVER = "upstream_mcp_oauth_connection"
_CALLER = "upstream_connection"


def upgrade() -> None:
    """Add columns only. Existing grants and clients are unchanged."""
    op.add_column(_CALLER, sa.Column("attempt_id", sa.Uuid()))
    op.add_column(
        _CALLER,
        sa.Column("expired_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    for column in (
        sa.Column("attempt_id", sa.Uuid()),
        sa.Column("sign_in_error", sa.String(64)),
        sa.Column("client_origin", sa.String(16)),
        sa.Column("client_digest", sa.String(64)),
        sa.Column("rejected_client_digest", sa.String(64)),
        sa.Column("replaced_client_digest", sa.String(64)),
        sa.Column("replacement_encrypted", sa.Text()),
        sa.Column("registration_until", sa.DateTime(timezone=True)),
    ):
        op.add_column(_SERVER, column)


def downgrade() -> None:
    """Drop the columns. Grants stay; replacement clients are registered again."""
    for name in (
        "registration_until",
        "replacement_encrypted",
        "replaced_client_digest",
        "rejected_client_digest",
        "client_digest",
        "client_origin",
        "sign_in_error",
        "attempt_id",
    ):
        op.drop_column(_SERVER, name)
    op.drop_column(_CALLER, "expired_attempts")
    op.drop_column(_CALLER, "attempt_id")

"""Persist scoped placeholders and identify rotating OAuth grants."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270318_tool_placeholder"
down_revision = "20270317_connection_note"
branch_labels = None
depends_on = None

_TABLE = "tool_placeholder"
_TOKENS = ("oauth_mcp_access_token", "oauth_mcp_refresh_token")


def upgrade() -> None:
    """Add nullable family identifiers for mixed-version writers."""
    for table in _TOKENS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS family_id uuid")
    # The token tables are live. Rebuild only these new partial indexes on
    # retry, including an invalid one left by an interrupted concurrent build.
    with concurrent_index_ddl(op.get_context()):
        for table in _TOKENS:
            index = f"ix_{table}_family"
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY {index} ON {table} (family_id) "
                "WHERE family_id IS NOT NULL AND is_revoked IS FALSE"
            )

    op.create_table(
        _TABLE,
        sa.Column("id", UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", UUID(), sa.ForeignKey("user.id", ondelete="CASCADE")),
        sa.Column(
            "api_key_id", UUID(), sa.ForeignKey("api_key.id", ondelete="CASCADE")
        ),
        sa.Column("family_id", UUID()),
        sa.Column("scope", sa.LargeBinary(), nullable=False),
        sa.Column("token", sa.String(), unique=True, nullable=False),
        sa.Column("fingerprint", sa.LargeBinary(), unique=True),
        sa.Column("ciphertext", sa.String(), nullable=False),
        sa.Column("grants", JSONB(), nullable=False),
        sa.Column("holds", JSONB(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("retain_until", sa.Float(), nullable=False),
    )
    for column in ("id", "user_id", "api_key_id", "family_id", "retain_until"):
        op.create_index(f"ix_tool_placeholder_{column}", _TABLE, [column])
    op.create_index(
        "ix_placeholder_account_expiry", _TABLE, ["account_id", "retain_until"]
    )
    op.create_index("ix_placeholder_scope_expiry", _TABLE, ["scope", "retain_until"])
    # These invalidations must also run for bulk updates and older writers.
    op.execute("""
        CREATE FUNCTION purge_credential_placeholders() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_TABLE_NAME = 'api_key' THEN
                DELETE FROM tool_placeholder WHERE api_key_id = OLD.id;
            ELSE
                DELETE FROM tool_placeholder WHERE family_id = COALESCE(OLD.family_id, OLD.id);
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER placeholder_key_revocation AFTER UPDATE OF is_active,key_hash ON api_key
        FOR EACH ROW WHEN (NOT NEW.is_active OR NEW.key_hash IS DISTINCT FROM OLD.key_hash)
        EXECUTE FUNCTION purge_credential_placeholders()
    """)
    op.execute("""
        CREATE TRIGGER placeholder_grant_revocation AFTER UPDATE OF is_revoked ON oauth_mcp_access_token
        FOR EACH ROW WHEN (NEW.is_revoked AND NOT OLD.is_revoked)
        EXECUTE FUNCTION purge_credential_placeholders()
    """)


def downgrade() -> None:
    """Discard ephemeral mappings before removing their authorization links."""
    with concurrent_index_ddl(op.get_context()):
        for table in _TOKENS:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS ix_{table}_family")
    op.execute("DROP TRIGGER placeholder_key_revocation ON api_key")
    op.execute("DROP TRIGGER placeholder_grant_revocation ON oauth_mcp_access_token")
    op.execute("DROP FUNCTION purge_credential_placeholders()")
    op.drop_table(_TABLE)
    for table in _TOKENS:
        op.drop_column(table, "family_id")

"""Store directory sync settings, member states and custom owner notices.

Revision ID: 20270306_sso_directory
Revises: 20270306_mcp_sign_in_recovery
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270306_sso_directory"
down_revision = "20270306_mcp_sign_in_recovery"
branch_labels = None
depends_on = None

GRANTS = "sso_provisioning_grant"
SOURCE_CHECK = "ck_sso_grant_source"


def common_columns() -> list[sa.Column]:
    """Match the shared model base's identity and UTC timestamps."""
    return [
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
    ]


def connection_column() -> sa.Column:
    """The connection that gives a row its account."""
    return sa.Column(
        "connection_id",
        sa.UUID(),
        sa.ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    """Add the tables, the ledger source and the notice text columns."""
    op.create_table(
        "sso_directory_sync",
        *common_columns(),
        connection_column(),
        sa.Column("provider", sa.String(16), server_default="google", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("mode", sa.String(16), server_default="preview", nullable=False),
        sa.Column("customer_id", sa.String(64), nullable=True),
        sa.Column(
            "credential_ref_id",
            sa.UUID(),
            sa.ForeignKey("secret_reference.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("service_account_email", sa.String(320), nullable=True),
        sa.Column("service_account_key_id", sa.String(128), nullable=True),
        sa.Column("delegated_subject", sa.String(320), nullable=True),
        sa.Column(
            "interval_seconds", sa.Integer(), server_default="900", nullable=False
        ),
        sa.Column(
            "stale_after_seconds", sa.Integer(), server_default="86400", nullable=False
        ),
        sa.Column(
            "require_mapped_group",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("next_run_at", sa.DateTime(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(), nullable=True),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "last_result",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("hold_reason", sa.String(64), nullable=True),
        sa.Column("stale_applied_at", sa.DateTime(), nullable=True),
        sa.Column("preview", postgresql.JSONB(), nullable=True),
        sa.Column("preview_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("connection_id", name="uq_sso_directory_sync_connection"),
        sa.CheckConstraint("provider IN ('google')", name="ck_sso_directory_provider"),
        sa.CheckConstraint(
            "mode IN ('preview', 'enforce')", name="ck_sso_directory_mode"
        ),
        sa.CheckConstraint(
            "interval_seconds BETWEEN 300 AND 3600", name="ck_sso_directory_interval"
        ),
        sa.CheckConstraint(
            "stale_after_seconds BETWEEN 3600 AND 259200",
            name="ck_sso_directory_stale_after",
        ),
    )
    for column in ("id", "next_run_at"):
        op.create_index(
            f"ix_sso_directory_sync_{column}", "sso_directory_sync", [column]
        )
    op.create_table(
        "sso_directory_member",
        *common_columns(),
        connection_column(),
        sa.Column(
            "user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("state_changed_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("offboarded_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint(
            "connection_id", "user_id", name="uq_sso_directory_member_user"
        ),
        sa.CheckConstraint(
            "state IN ('active', 'suspended', 'archived', 'deleted', 'unmatched')",
            name="ck_sso_directory_member_state",
        ),
    )
    for column in ("id", "user_id"):
        op.create_index(
            f"ix_sso_directory_member_{column}", "sso_directory_member", [column]
        )
    op.drop_constraint(SOURCE_CHECK, GRANTS, type_="check")
    op.create_check_constraint(
        SOURCE_CHECK, GRANTS, "source IN ('oidc', 'saml', 'scim', 'directory')"
    )
    op.add_column(
        "sso_break_glass_notice", sa.Column("subject", sa.String(255), nullable=True)
    )
    op.add_column(
        "sso_break_glass_notice", sa.Column("body_text", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    """Withdraw what only the directory granted, then drop the storage.

    Deleting just the ledger rows would leave their roles and teams in place
    with nothing left to remove them. Undelivered notices with their own text
    are dropped because the older sender would mail them as break-glass alerts.
    """
    for table, column in (
        ("user_role", "user_role_id"),
        ("team_membership", "team_membership_id"),
    ):
        op.execute(
            f"""
            DELETE FROM {table} AS target
            USING {GRANTS} AS claim
            WHERE claim.{column} = target.id
              AND claim.source = 'directory'
              AND NOT target.manually_granted
              AND NOT EXISTS (
                SELECT 1 FROM {GRANTS} AS other
                WHERE other.{column} = target.id AND other.source <> 'directory'
              )
            """
        )
    op.execute(f"DELETE FROM {GRANTS} WHERE source = 'directory'")
    op.drop_constraint(SOURCE_CHECK, GRANTS, type_="check")
    op.create_check_constraint(
        SOURCE_CHECK, GRANTS, "source IN ('oidc', 'saml', 'scim')"
    )
    op.execute(
        "DELETE FROM sso_break_glass_notice "
        "WHERE subject IS NOT NULL AND delivered_at IS NULL"
    )
    op.drop_column("sso_break_glass_notice", "body_text")
    op.drop_column("sso_break_glass_notice", "subject")
    op.drop_table("sso_directory_member")
    op.drop_table("sso_directory_sync")

"""Claude organization devices, org enrollment switch and device cap.

Revision ID: 20270126_claude_org_device
Revises: 20270125_human_items

Rollback: the downgrade deactivates every org enrollment key
(``enrollment:org_device``) and device token (``claude_org:device``) before
dropping the table, so no credential outlives the routes that accept it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270126_claude_org_device"
down_revision = "20270125_human_items"
branch_labels = None
depends_on = None

_IDENTITY = "identity_state IN ('claimed','verified','rejected')"
_VIA = "verified_via IS NULL OR verified_via IN ('gateway','admin')"
_BOOTSTRAP = (
    "bootstrap_state IN ('none','offered','running','enrolled','failed',"
    "'skipped','opted_out','offboarding','offboarded')"
)


def upgrade() -> None:
    """Add the connection columns and the device table."""
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "discovery_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column("max_devices", sa.Integer(), nullable=False, server_default="1000"),
    )
    uuid = postgresql.UUID(as_uuid=True)
    tz = sa.DateTime(timezone=True)
    op.create_table(
        "claude_org_device",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "account_id",
            uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            uuid,
            sa.ForeignKey("claude_org_connection.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plugin_device_ref", sa.String(64), nullable=False),
        sa.Column("user_ref", sa.String(64), nullable=False),
        sa.Column("workstation_fingerprint", sa.String(128), nullable=True),
        sa.Column("seat_email", sa.String(320), nullable=True),
        sa.Column(
            "member_user_id",
            uuid,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "identity_state",
            sa.String(16),
            nullable=False,
            server_default="claimed",
        ),
        sa.Column("verified_via", sa.String(16), nullable=True),
        sa.Column("verified_at", tz, nullable=True),
        sa.Column(
            "api_key_id",
            uuid,
            sa.ForeignKey("api_key.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "runner_id",
            uuid,
            sa.ForeignKey("flow_runner.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "bootstrap_state", sa.String(24), nullable=False, server_default="none"
        ),
        sa.Column("bootstrap_reason", sa.String(64), nullable=True),
        sa.Column("os", sa.String(16), nullable=True),
        sa.Column("arch", sa.String(16), nullable=True),
        sa.Column("plugin_version", sa.String(32), nullable=True),
        sa.Column("cli_version", sa.String(64), nullable=True),
        sa.Column("policy_revision", sa.String(80), nullable=True),
        sa.Column("last_session_id", sa.String(64), nullable=True),
        sa.Column("offboard_requested_at", tz, nullable=True),
        sa.Column("first_seen_at", tz, nullable=False),
        sa.Column("last_seen_at", tz, nullable=False),
        sa.Column("last_report_at", tz, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "connection_id",
            "plugin_device_ref",
            "user_ref",
            name="uq_claude_org_device",
        ),
        sa.CheckConstraint(_IDENTITY, name="ck_claude_org_device_identity_state"),
        sa.CheckConstraint(_VIA, name="ck_claude_org_device_verified_via"),
        sa.CheckConstraint(_BOOTSTRAP, name="ck_claude_org_device_bootstrap_state"),
    )
    op.create_index("ix_claude_org_device_id", "claude_org_device", ["id"])
    op.create_index(
        "ix_claude_org_device_fingerprint",
        "claude_org_device",
        ["account_id", "workstation_fingerprint"],
    )
    op.create_index(
        "ix_claude_org_device_email",
        "claude_org_device",
        ["connection_id", sa.text("lower(seat_email)")],
    )
    op.create_index(
        "ix_claude_org_device_session",
        "claude_org_device",
        ["connection_id", "last_session_id"],
    )
    op.create_index(
        "ix_claude_org_device_api_key",
        "claude_org_device",
        ["api_key_id"],
        unique=True,
        postgresql_where=sa.text("api_key_id IS NOT NULL"),
    )


def downgrade() -> None:
    """Retire the credentials, then drop the table and the columns."""
    op.execute(
        "UPDATE api_key SET is_active = false "
        "WHERE scopes::jsonb ?| array['enrollment:org_device','claude_org:device']"
    )
    op.drop_table("claude_org_device")
    op.drop_column("claude_org_connection", "max_devices")
    op.drop_column("claude_org_connection", "discovery_enabled")

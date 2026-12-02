"""Add discovery_device: reported machine details and an admin label.

Discovery reports now carry a ``device`` block (hostname, OS user, OS
version, hardware model, serial number). The latest values are kept per
fingerprint, with an optional admin label. No rows exist after the upgrade.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270118_discovery_device"
down_revision = "20270118_permission_pool_idx"
branch_labels = None
depends_on = None


def _user_fk(name: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )


def upgrade() -> None:
    """Create discovery_device."""
    op.create_table(
        "discovery_device",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workstation_fingerprint", sa.String(128), nullable=False),
        sa.Column("label", sa.String(80), nullable=True),
        _user_fk("label_updated_by_user_id"),
        sa.Column("hostname", sa.String(255), nullable=True),
        sa.Column("os_user", sa.String(128), nullable=True),
        sa.Column("os_version", sa.String(64), nullable=True),
        sa.Column("hardware_model", sa.String(128), nullable=True),
        sa.Column("serial_number", sa.String(128), nullable=True),
        sa.Column("cli_version", sa.String(64), nullable=True),
        _user_fk("reported_by_user_id"),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "account_id", "workstation_fingerprint", name="uq_discovery_device"
        ),
    )
    op.create_index("ix_discovery_device_id", "discovery_device", ["id"])


def downgrade() -> None:
    """Drop discovery_device."""
    op.drop_index("ix_discovery_device_id", table_name="discovery_device")
    op.drop_table("discovery_device")

"""Extension load evidence from Claude Code telemetry (issue #2869).

Revision ID: 20270129_extension_load_evidence
Revises: 20270128_claude_seat_ownership

``extension_load_evidence`` keeps one row per (seat, extension) that Claude
Code's own telemetry says a session loaded. ``claude_org_connection`` gains
the telemetry section's tool details switch and the sealed ingest key the
section carries. One new table with no inbound foreign keys, so a downgrade
only drops it and the two columns.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "20270129_extension_load_evidence"
down_revision = "20270128_claude_seat_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the evidence table and the connection's telemetry columns."""
    op.create_table(
        "extension_load_evidence",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("claude_org_connection.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("seat_email", sa.String(320), nullable=True),
        sa.Column(
            "agent_kind",
            sa.String(64),
            nullable=False,
            server_default="claude_code",
        ),
        sa.Column("extension_kind", sa.String(16), nullable=False),
        sa.Column("extension_id", sa.String(128), nullable=False),
        sa.Column("version", sa.String(64), nullable=True),
        sa.Column("scope", sa.String(16), nullable=True),
        sa.Column("first_loaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_loaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("session_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("last_session_id", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "extension_kind IN ('plugin','skill','hook','mcp_server')",
            name="ck_extension_load_evidence_kind",
        ),
        sa.UniqueConstraint(
            "account_id",
            "connection_id",
            "seat_email",
            "agent_kind",
            "extension_kind",
            "extension_id",
            name="uq_extension_load_evidence",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index("ix_extension_load_evidence_id", "extension_load_evidence", ["id"])
    op.create_index(
        "ix_extension_load_evidence_account_id",
        "extension_load_evidence",
        ["account_id"],
    )
    op.create_index(
        "ix_extension_load_evidence_last_loaded_at",
        "extension_load_evidence",
        ["last_loaded_at"],
    )
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "telemetry_tool_details",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column("telemetry_key_sealed", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    """Drop the evidence table and the telemetry columns."""
    op.drop_column("claude_org_connection", "telemetry_key_sealed")
    op.drop_column("claude_org_connection", "telemetry_tool_details")
    op.drop_index(
        "ix_extension_load_evidence_last_loaded_at",
        table_name="extension_load_evidence",
    )
    op.drop_index(
        "ix_extension_load_evidence_account_id", table_name="extension_load_evidence"
    )
    op.drop_index("ix_extension_load_evidence_id", table_name="extension_load_evidence")
    op.drop_table("extension_load_evidence")

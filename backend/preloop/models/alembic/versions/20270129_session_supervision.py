"""Record supervised process invocations and worker outcomes."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20270129_session_supervision"
down_revision = "20270128_claude_seat_ownership"
branch_labels = None
depends_on = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    """Create supervision tables and an indexed lineage root."""
    op.add_column(
        "runtime_session",
        sa.Column(
            "root_session_id",
            sa.Uuid(),
            sa.ForeignKey("runtime_session.id", ondelete="SET NULL"),
        ),
    )
    op.create_index(
        "ix_runtime_session_root_session_id", "runtime_session", ["root_session_id"]
    )
    op.create_table(
        "session_spawn",
        *_base_columns(),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "parent_session_id",
            sa.Uuid(),
            sa.ForeignKey("runtime_session.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "runtime_session_id",
            sa.Uuid(),
            sa.ForeignKey("runtime_session.id", ondelete="CASCADE"),
        ),
        sa.Column(
            "supervisor_key_id",
            sa.Uuid(),
            sa.ForeignKey("api_key.id", ondelete="SET NULL"),
        ),
        sa.Column("ticket_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("ticket_expires_at", sa.DateTime(), nullable=False),
        sa.Column("supervisor_handoff_hash", sa.String(64), unique=True),
        sa.Column("alias", sa.String(64), nullable=False),
        sa.Column("task", sa.String(255)),
        sa.Column("harness", sa.String(64)),
        sa.Column("model", sa.String(255)),
        sa.Column("host", sa.String(255)),
        sa.Column("pid", sa.Integer()),
        sa.Column("process_group", sa.Integer()),
        sa.Column("claimed_at", sa.DateTime()),
        sa.Column("last_heartbeat_at", sa.DateTime()),
        sa.Column("exited_at", sa.DateTime()),
        sa.Column("finalized_at", sa.DateTime()),
        sa.Column("owner_alert_state", sa.String(32)),
        sa.Column("owner_alert_due_at", sa.DateTime()),
        sa.Column("owner_alert_pending_state", sa.String(32)),
        sa.Column(
            "owner_alert_attempts", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("exit_code", sa.Integer()),
        sa.Column("exit_signal", sa.Integer()),
        sa.Column("stop_requested_at", sa.DateTime()),
        sa.Column("stop_reason", sa.Text()),
        sa.Column("parent_note_id", sa.String(36)),
    )
    op.create_table(
        "session_outcome",
        *_base_columns(),
        sa.Column(
            "spawn_id",
            sa.Uuid(),
            sa.ForeignKey("session_spawn.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("declared_by", sa.String(16), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("summary", sa.Text()),
        sa.Column("question", sa.Text()),
        sa.Column("pull_requests", JSONB(), nullable=False),
    )
    for table, columns in (
        (
            "session_spawn",
            ("id", "account_id", "parent_session_id", "runtime_session_id"),
        ),
        ("session_outcome", ("id", "spawn_id")),
    ):
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    """Remove process supervision data."""
    op.drop_table("session_outcome")
    op.drop_table("session_spawn")
    op.drop_index("ix_runtime_session_root_session_id", table_name="runtime_session")
    op.drop_column("runtime_session", "root_session_id")

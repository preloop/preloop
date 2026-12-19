"""Keep access decisions, their Inbox outbox and a protected empty ceiling."""

import sqlalchemy as sa
from alembic import op

revision = "20270220_access_request"
down_revision = "20270219_console_plan"
branch_labels = None
depends_on = None


def _common() -> list[sa.Column]:
    """The identifiers and UTC timestamps shared by new rows."""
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
    """Add access history without inferring intent from existing empty sets."""
    op.add_column(
        "tool_set",
        sa.Column(
            "protected_empty", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_table(
        "access_request",
        *_common(),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "requester_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid()),
        sa.Column("tool_name", sa.String(255), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("decided_by", sa.Uuid()),
        sa.Column("decision_reason", sa.String(500)),
    )
    op.create_index(
        "uq_access_request_pending",
        "access_request",
        ["account_id", "requester_id", "case_id"],
        unique=True,
        postgresql_where=sa.text("state = 'pending'"),
    )
    op.create_index(
        "ix_access_request_queue",
        "access_request",
        ["account_id", "state", "created_at", "id"],
    )
    op.create_table(
        "access_notice",
        *_common(),
        sa.Column(
            "request_id",
            sa.Uuid(),
            sa.ForeignKey("access_request.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.UniqueConstraint("request_id", "revision"),
    )


def downgrade() -> None:
    """Drop delivery events before their parent requests."""
    op.drop_table("access_notice")
    op.drop_table("access_request")
    op.drop_column("tool_set", "protected_empty")

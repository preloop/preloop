"""Count what still uses a stopped credential."""

import sqlalchemy as sa
from alembic import op

revision = "20270311_refused_credential"
down_revision = "20270310_spawn_continued"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add one counter row for each stopped key."""
    op.create_table(
        "refused_credential",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("api_key_id", sa.UUID(), nullable=False),
        sa.Column("key_name", sa.String(length=100), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("managed_agent_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.String(length=64), nullable=True),
        sa.Column("refused_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("first_refused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash"),
    )
    op.create_index(
        "ix_refused_credential_agent",
        "refused_credential",
        ["account_id", "managed_agent_id"],
    )
    op.create_index("ix_refused_credential_user_id", "refused_credential", ["user_id"])


def downgrade() -> None:
    """Remove the counters."""
    op.drop_table("refused_credential")

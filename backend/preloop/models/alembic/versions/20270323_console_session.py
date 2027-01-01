"""Add console_session so a used console refresh token can be refused.

The first refresh of a sign-in writes its row, including for refresh tokens
issued before this revision. Nothing is backfilled.

Revision ID: 20270323_console_session
Revises: 20270323_runner_settings
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "20270323_console_session"
down_revision: Union[str, None] = "20270323_runner_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ALEMBIC_IDENTIFIERS = (revision, down_revision, branch_labels, depends_on)
assert _ALEMBIC_IDENTIFIERS, "Alembic revision metadata must be defined"


def upgrade() -> None:
    """Create the console_session table."""
    op.create_table(
        "console_session",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("refresh_jti", sa.String(64), nullable=False),
        sa.Column("previous_jti", sa.String(64), nullable=True),
        sa.Column("replacement_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_console_session_id", "console_session", ["id"])
    op.create_index("ix_console_session_user_id", "console_session", ["user_id"])


def downgrade() -> None:
    """Drop the console_session table."""
    op.drop_index("ix_console_session_user_id", table_name="console_session")
    op.drop_index("ix_console_session_id", table_name="console_session")
    op.drop_table("console_session")

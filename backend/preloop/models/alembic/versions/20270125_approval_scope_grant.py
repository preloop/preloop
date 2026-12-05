"""Remembered approval decisions (approve once, for the session, or always).

Revision ID: 20270125_approval_scope_grant
Revises: 20270125_talk_turn_push
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270125_approval_scope_grant"
down_revision = "20270125_talk_turn_push"
branch_labels = None
depends_on = None
_ALEMBIC_IDENTIFIERS = (revision, down_revision, branch_labels, depends_on)
assert _ALEMBIC_IDENTIFIERS, "Alembic revision metadata must be defined"


def upgrade() -> None:
    op.add_column(
        "approval_request",
        sa.Column(
            "approval_scope",
            sa.String(16),
            nullable=True,
            comment=(
                "Scope of a human approval: once, session or always. NULL for "
                "requests decided before scopes existed or not approved by a human"
            ),
        ),
    )
    op.create_table(
        "approval_scope_grant",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "managed_agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("managed_agent.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "runtime_session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runtime_session.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("tool_name", sa.String(255), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "source_approval_request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("approval_request.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_approval_scope_grant_id", "approval_scope_grant", ["id"])
    op.create_index(
        "ix_approval_scope_grant_lookup",
        "approval_scope_grant",
        ["account_id", "managed_agent_id", "tool_name"],
    )


def downgrade() -> None:
    op.drop_index("ix_approval_scope_grant_lookup", "approval_scope_grant")
    op.drop_index("ix_approval_scope_grant_id", "approval_scope_grant")
    op.drop_table("approval_scope_grant")
    op.drop_column("approval_request", "approval_scope")

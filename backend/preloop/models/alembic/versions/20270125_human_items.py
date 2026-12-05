"""Human items ("Needs you"): kind, urgency, due date and delivery state.

Nullable columns on ``approval_request`` so an ``ask_user`` question filed by
an account with ``human_items_enabled`` can carry a kind, an urgency, a due
date, the repository it came from and how and when it was answered and picked
up. Approvals and every existing row keep NULL. ``agent_control_command``
gains ``repo_key`` and the ``answer`` kind, so an item's answer can be
offered to the sessions of one repository.

Revision ID: 20270125_human_items
Revises: 20270124_local_model_keep_warm
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270125_human_items"
down_revision = "20270124_local_model_keep_warm"
branch_labels = None
depends_on = None

_APPROVAL_COLUMNS = (
    sa.Column("item_kind", sa.String(16), nullable=True),
    sa.Column("urgency", sa.String(16), nullable=True),
    sa.Column("due_at", sa.DateTime(), nullable=True),
    sa.Column("repo_key", sa.String(512), nullable=True),
    sa.Column("last_polled_at", sa.DateTime(), nullable=True),
    sa.Column("answered_via", sa.String(16), nullable=True),
    sa.Column("dialog_shown", sa.Boolean(), nullable=True),
    sa.Column("picked_up_at", sa.DateTime(), nullable=True),
    sa.Column("defaulted_at", sa.DateTime(), nullable=True),
    sa.Column("terminal_token_hash", sa.String(64), nullable=True),
    sa.Column("held_at", sa.DateTime(), nullable=True),
    sa.Column("delivery_stale_at", sa.DateTime(), nullable=True),
)


def upgrade() -> None:
    """Add the columns and the list index."""
    for column in _APPROVAL_COLUMNS:
        op.add_column("approval_request", column.copy())
    op.create_index(
        "ix_approval_request_human_items",
        "approval_request",
        ["account_id", "status", "item_kind", "due_at"],
        postgresql_where=sa.text("item_kind IS NOT NULL"),
    )
    op.add_column(
        "agent_control_command",
        sa.Column("repo_key", sa.String(512), nullable=True),
    )
    # Answer rows are kind 'answer'; every note and command query filters
    # by kind, so they never reach those paths.
    op.drop_constraint(
        "ck_agent_control_command_kind", "agent_control_command", type_="check"
    )
    op.create_check_constraint(
        "ck_agent_control_command_kind",
        "agent_control_command",
        "kind IN ('command', 'note', 'answer')",
    )


def downgrade() -> None:
    """Drop what upgrade added."""
    op.execute("DELETE FROM agent_control_command WHERE kind = 'answer'")
    op.drop_constraint(
        "ck_agent_control_command_kind", "agent_control_command", type_="check"
    )
    op.create_check_constraint(
        "ck_agent_control_command_kind",
        "agent_control_command",
        "kind IN ('command', 'note')",
    )
    op.drop_column("agent_control_command", "repo_key")
    op.drop_index("ix_approval_request_human_items", table_name="approval_request")
    for column in reversed(_APPROVAL_COLUMNS):
        op.drop_column("approval_request", column.name)

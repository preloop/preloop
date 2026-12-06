"""Preference for the Talk turn-finished push.

Revision ID: 20270125_talk_turn_push
Revises: 20270124_local_model_keep_warm
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "20270125_talk_turn_push"
down_revision = "20270124_local_model_keep_warm"
branch_labels = None
depends_on = None
_ALEMBIC_IDENTIFIERS = (revision, down_revision, branch_labels, depends_on)
assert _ALEMBIC_IDENTIFIERS, "Alembic revision metadata must be defined"


def upgrade() -> None:
    op.add_column(
        "notification_preferences",
        sa.Column(
            "notify_talk_turn_finished",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
            comment="Push when a turn sent from a remote Talk client finishes",
        ),
    )


def downgrade() -> None:
    op.drop_column("notification_preferences", "notify_talk_turn_finished")

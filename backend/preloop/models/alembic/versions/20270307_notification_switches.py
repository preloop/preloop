"""One notification switch per kind of push.

Existing rows keep what the person chose for the single switch these replace:
each ``notify_*`` column starts from ``notify_when_needed``.

Revision ID: 20270307_notification_switches
Revises: 20270306_mcp_sign_in_recovery
Create Date: 2026-12-25
"""

import sqlalchemy as sa
from alembic import op

revision = "20270307_notification_switches"
down_revision = "20270306_mcp_sign_in_recovery"
branch_labels = None
depends_on = None
_ALEMBIC_IDENTIFIERS = (revision, down_revision, branch_labels, depends_on)
assert _ALEMBIC_IDENTIFIERS, "Alembic revision metadata must be defined"

_TABLE = "notification_preferences"
_SWITCHES = {
    "notify_worker_questions": "Push when a supervised worker has a question",
    "notify_worker_failures": "Push when a supervised worker fails or ends without a report",
    "notify_flow_failures": "Push when a flow keeps failing",
    "notify_budgets": "Push when a budget reaches a warning or its limit",
    "notify_reports": "Push when a delivery report is ready",
}


def upgrade() -> None:
    """Add the columns and copy the existing choice."""
    for name, comment in {
        **_SWITCHES,
        "show_worker_text": "Show worker names and questions in the push text",
    }.items():
        op.add_column(
            _TABLE,
            sa.Column(
                name,
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
                comment=comment,
            ),
        )
    table = sa.table(
        _TABLE,
        sa.column("notify_when_needed", sa.Boolean()),
        *(sa.column(name, sa.Boolean()) for name in _SWITCHES),
    )
    # The columns start true, so only people who had switched off change.
    op.execute(
        table.update()
        .where(table.c.notify_when_needed.is_(sa.false()))
        .values({name: sa.false() for name in _SWITCHES})
    )


def downgrade() -> None:
    """Drop the columns; ``notify_when_needed`` was never changed."""
    for name in ("show_worker_text", *reversed(_SWITCHES)):
        op.drop_column(_TABLE, name)

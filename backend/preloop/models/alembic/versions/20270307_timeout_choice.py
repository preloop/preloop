"""Tell a chosen timeout decision from the column's default.

``timeout_decision`` reads ``decline`` for a route nobody ever looked at and for
a route whose owner chose to decline. Only the second one is a decision. The
backfill reads the audit log, which has named the value on every save since the
setting exists.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270307_timeout_choice"
down_revision = "20270307_notification_switches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the marker and set it where a person made the choice."""
    op.add_column(
        "approval_workflow",
        sa.Column(
            "timeout_decision_set",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.execute(
        """
        UPDATE approval_workflow AS route
        SET timeout_decision_set = true
        WHERE route.timeout_decision <> 'decline'
           OR EXISTS (
                SELECT 1 FROM audit_log AS saved
                WHERE saved.resource_id = 'approval_workflow'
                  AND saved.action = 'configuration_change'
                  AND saved.account_id = route.account_id
                  AND saved.details -> 'new_value' ->> 'id' = route.id::text
                  AND saved.details -> 'new_value' ->> 'timeout_decision' IS NOT NULL
           )
           OR EXISTS (
                SELECT 1 FROM audit_log AS applied
                WHERE applied.resource_id = 'policy'
                  AND applied.action = 'configuration_change'
                  AND applied.account_id = route.account_id
                  AND applied.details -> 'new_value' -> 'objects'
                      -> 'timeout_decisions' ->> route.name IS NOT NULL
           )
        """
    )


def downgrade() -> None:
    """Drop the marker."""
    op.drop_column("approval_workflow", "timeout_decision_set")

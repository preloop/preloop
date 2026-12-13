"""Record why a subscription login lookup failed and retry unresolved logins.

Every unresolved login is made due again with a fresh failure budget, including
the ones that stopped at the seven-attempt limit, so the corrected lookup runs
on them after deploy without a manual step.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270217_login_identity_reason"
down_revision = "20270216_tool_sets"
branch_labels = None
depends_on = None

#: Make every unresolved login due again with a fresh failure budget.
REQUEUE_UNRESOLVED = (
    "UPDATE provider_subscription_login "
    "SET identity_failures = 0, identity_checked_at = NULL "
    "WHERE identity_status <> 'resolved'"
)


def upgrade() -> None:
    """Add the bounded reason code and requeue every unresolved login."""
    op.add_column(
        "provider_subscription_login",
        sa.Column("identity_failure_reason", sa.String(32), nullable=True),
    )
    op.execute(REQUEUE_UNRESOLVED)


def downgrade() -> None:
    """Drop the reason code; the requeue needs no reversal."""
    op.drop_column("provider_subscription_login", "identity_failure_reason")

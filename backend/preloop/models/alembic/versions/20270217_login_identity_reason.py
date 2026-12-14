"""Record why a subscription login lookup failed and retry unresolved logins.

Every unresolved login is made due again with a fresh failure budget, including
the ones that stopped at the seven-attempt limit, so the corrected lookup runs
on them after deploy without a manual step. Resolved Claude logins whose
subscription has no provider plan are queued once to re-read it, and detected
organization plans lose the single owner they were given.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270217_login_identity_reason"
down_revision = "20270218_notice_hit_classifier"
branch_labels = None
depends_on = None

#: Make every unresolved login due again with a fresh failure budget.
REQUEUE_UNRESOLVED = (
    "UPDATE provider_subscription_login "
    "SET identity_failures = 0, identity_checked_at = NULL "
    "WHERE identity_status <> 'resolved'"
)

#: Queue resolved Claude logins without a provider plan for one plan re-read.
RELABEL_RESOLVED = (
    "UPDATE provider_subscription_login AS login "
    "SET identity_checked_at = NULL "
    "FROM provider_subscription_seat AS seat "
    "JOIN provider_subscription AS sub ON sub.id = seat.subscription_id "
    "WHERE seat.id = login.seat_id "
    "AND login.identity_status = 'resolved' "
    "AND sub.provider = 'anthropic' "
    "AND sub.origin = 'detected' "
    "AND sub.plan_source IN ('unknown', 'device')"
)

#: Detected organization plans belong to no single member.
CLEAR_SHARED_OWNERS = (
    "UPDATE provider_subscription SET owner_user_id = NULL "
    "WHERE origin = 'detected' "
    "AND plan_source IN ('provider', 'device') "
    "AND (plan_key IN ('claude_team', 'chatgpt_business') "
    "OR lower(btrim(plan_label)) = 'enterprise')"
)


def upgrade() -> None:
    """Add the bounded reason code and requeue every unresolved login."""
    op.add_column(
        "provider_subscription_login",
        sa.Column("identity_failure_reason", sa.String(32), nullable=True),
    )
    op.execute(REQUEUE_UNRESOLVED)
    op.execute(RELABEL_RESOLVED)
    op.execute(CLEAR_SHARED_OWNERS)


def downgrade() -> None:
    """Drop the reason code; the requeue and owner change need no reversal."""
    op.drop_column("provider_subscription_login", "identity_failure_reason")

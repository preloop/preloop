"""Preserve each verified login identity and mark models repointed by a merge."""

import sqlalchemy as sa
from alembic import op

revision = "20270212_login_merge_identity"
down_revision = "20270211_login_identity_hint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Copy the identity assigned during prior successful provider lookups."""
    op.add_column(
        "provider_subscription_login",
        sa.Column("resolved_subscription_ref", sa.String(128)),
    )
    op.add_column(
        "provider_subscription_login", sa.Column("resolved_member_ref", sa.String(128))
    )
    op.add_column("ai_model", sa.Column("merged_login_id", sa.Uuid()))
    op.execute("""
        UPDATE provider_subscription_login l
        SET resolved_subscription_ref=p.external_ref, resolved_member_ref=s.external_account_ref
        FROM provider_subscription_seat s
        JOIN provider_subscription p ON p.id=s.subscription_id
        WHERE l.seat_id=s.id AND l.account_id=s.account_id AND p.account_id=s.account_id
          AND l.identity_status='resolved' AND s.identity_source IN ('provider_profile','token_claims')
    """)


def downgrade() -> None:
    """Drop the markers while preserving the operator's completed merges."""
    op.drop_column("ai_model", "merged_login_id")
    op.drop_column("provider_subscription_login", "resolved_member_ref")
    op.drop_column("provider_subscription_login", "resolved_subscription_ref")

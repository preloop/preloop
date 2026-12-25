"""Constrain manually entered fees, billing dates and seat addresses."""

import sqlalchemy as sa
from alembic import op

revision = "20270308_provider_prices"
down_revision = "20270307_session_summary_setting"
branch_labels = None
depends_on = None

_CHECKS = (
    ("provider_subscription", "ck_provider_price_nonnegative", "price_amount >= 0"),
    ("provider_subscription", "ck_provider_purchased_positive", "seats_purchased >= 1"),
    ("provider_subscription", "ck_provider_dates", "ended_on >= started_on"),
    ("provider_subscription_seat", "ck_provider_seat_nonnegative", "price_amount >= 0"),
)


def upgrade() -> None:
    """Keep concurrent manual writes consistent with the HTTP validators."""
    for table, name, condition in _CHECKS:
        op.create_check_constraint(name, table, condition)
    op.create_index(
        "uq_provider_manual_email",
        "provider_subscription_seat",
        ["subscription_id", sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("identity_source = 'manual'"),
    )


def downgrade() -> None:
    """Restore the prior schema while preserving every subscription and login."""
    op.drop_index("uq_provider_manual_email", table_name="provider_subscription_seat")
    for table, name, _ in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")

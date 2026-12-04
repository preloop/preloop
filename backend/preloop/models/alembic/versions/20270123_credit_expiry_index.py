"""Index the prepaid credit expiry sweep and the account history.

The daily expiry sweep asks for granted lots with credit left whose
``expires_at`` has passed, soonest first. A partial index on
``(expires_at, id)`` limited to those lots answers it without scanning or
sorting the whole purchase table. The account history reads one account's
ledger newest first, a page at a time, from ``(account_id, created_at, id)``.

Revision ID: 20270123_credit_expiry_index
Revises: 20270122_classifier_verdict
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270123_credit_expiry_index"
down_revision = "20270122_classifier_verdict"
branch_labels = None
depends_on = None

_INDEX = "ix_hosted_credit_purchase_due"
_HISTORY = "ix_hosted_credit_ledger_history"


def upgrade() -> None:
    """Create the expiry sweep and history indexes."""
    op.create_index(
        _INDEX,
        "hosted_credit_purchase",
        ["expires_at", "id"],
        postgresql_where=sa.text(
            "status = 'granted' AND remaining_usd > 0 AND expires_at IS NOT NULL"
        ),
    )
    op.create_index(
        _HISTORY, "hosted_credit_ledger", ["account_id", "created_at", "id"]
    )


def downgrade() -> None:
    """Drop the expiry sweep and history indexes."""
    op.drop_index(_HISTORY, table_name="hosted_credit_ledger")
    op.drop_index(_INDEX, table_name="hosted_credit_purchase")

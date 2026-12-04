"""Index the prepaid credit expiry sweep.

The daily expiry sweep asks for granted lots with credit left whose
``expires_at`` has passed, soonest first. A partial index on
``(expires_at, id)`` limited to those lots answers it without scanning or
sorting the whole purchase table.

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


def upgrade() -> None:
    """Create the partial index the expiry sweep reads."""
    op.create_index(
        _INDEX,
        "hosted_credit_purchase",
        ["expires_at", "id"],
        postgresql_where=sa.text(
            "status = 'granted' AND remaining_usd > 0 AND expires_at IS NOT NULL"
        ),
    )


def downgrade() -> None:
    """Drop the expiry sweep index."""
    op.drop_index(_INDEX, table_name="hosted_credit_purchase")

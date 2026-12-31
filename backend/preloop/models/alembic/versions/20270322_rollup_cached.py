"""Count cached input tokens in the activity rollups.

Revision ID: 20270322_rollup_cached
Revises: 20270321_run_reference_idx

``activity_rollup`` already holds requests, input and output tokens. This adds
cache-read tokens, so a monthly total needs no read of ``api_usage``. The column
is nullable without a default: buckets written before it exist stay NULL, which
readers treat as unknown and never as zero. Adding it only changes the catalog.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20270322_rollup_cached"
down_revision: Union[str, None] = "20270321_run_reference_idx"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the nullable counter."""
    op.add_column(
        "activity_rollup", sa.Column("cached_tokens", sa.BigInteger(), nullable=True)
    )


def downgrade() -> None:
    """Drop the counter."""
    op.drop_column("activity_rollup", "cached_tokens")

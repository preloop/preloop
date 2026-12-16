"""Restore policy proposals on databases that already had console preferences.

The original preference revision followed tool set rules directly. A database
at that revision skips its new parent when upgrading, so it needs the same
policy table and indexes that the parent creates on a fresh install.
"""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "20270218_console_policy_repair"
down_revision = "20270218_console_preference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run the original DDL only if the active schema missed the policy table."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    if not sa.inspect(bind).has_table("policy_proposal", schema=schema):
        proposals = import_module(
            "preloop.models.alembic.versions.20270218_policy_proposals"
        )
        proposals.upgrade()


def downgrade() -> None:
    """Keep proposals until the owning policy revision is downgraded."""

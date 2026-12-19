"""Restore browser observations on databases that already had the console chain.

The console preference revision now follows the browser observation revision.
A database already at the console set repair skips its new ancestor when
upgrading, so it needs the same table and indexes that the ancestor creates on
a fresh install.
"""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "20270220_console_obs_repair"
down_revision = "20270219_console_set_repair"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run the original DDL only if the active schema missed the table."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    if not sa.inspect(bind).has_table("browser_observation", schema=schema):
        observation = import_module(
            "preloop.models.alembic.versions.20270220_browser_observation"
        )
        observation.upgrade()


def downgrade() -> None:
    """Keep observations until the owning revision is downgraded."""

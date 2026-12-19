"""Restore browser observations on databases already past the agent access tip.

The agent holds revision now follows the console observation repair. A
database that had already reached ``agent_access`` skips both the browser
observation revision and that repair when upgrading, so it needs the same
table and indexes that a fresh install creates.
"""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "20270220_console_obs_forward"
down_revision = "agent_access"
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

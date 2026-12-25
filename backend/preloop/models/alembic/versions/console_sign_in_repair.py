"""Restore the grant diagnostic for databases past the new console ancestor."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "20270221_console_sign_in_repair"
down_revision = "20270220_console_obs_repair"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the original migration only if the active schema skipped it."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    columns = sa.inspect(bind).get_columns("upstream_connection", schema=schema)
    if not any(column["name"] == "sign_in_error" for column in columns):
        sign_in = import_module(
            "preloop.models.alembic.versions.20270221_sign_in_error"
        )
        sign_in.upgrade()


def downgrade() -> None:
    """Leave the column and its data for the owning revision to remove."""

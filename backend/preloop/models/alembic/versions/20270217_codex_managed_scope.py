"""Record Codex managed extension scope and policy load state.

Revision ID: 20270217_codex_managed_scope
Revises: 20270218_notice_hit_classifier
"""

import sqlalchemy as sa
from alembic import op

revision = "20270217_codex_managed_scope"
down_revision = "20270218_notice_hit_classifier"
branch_labels = None
depends_on = None

TABLE = "discovered_extension"
SCOPE_CHECK = "discovered_extension_scope_check"
LOAD_STATE_CHECK = "discovered_extension_load_state_check"


def upgrade() -> None:
    """Add managed scope and persist the reported policy load state."""
    op.drop_constraint(SCOPE_CHECK, TABLE, type_="check")
    op.create_check_constraint(
        SCOPE_CHECK, TABLE, "scope IN ('user','project','managed')"
    )
    op.add_column(TABLE, sa.Column("load_state", sa.String(32), nullable=True))
    op.create_check_constraint(
        LOAD_STATE_CHECK,
        TABLE,
        "load_state IS NULL OR load_state = 'installed_but_not_loaded'",
    )


def downgrade() -> None:
    """Remove managed rows and restore the previous inventory schema."""
    extensions = sa.table(TABLE, sa.column("scope", sa.String()))
    op.execute(extensions.delete().where(extensions.c.scope == "managed"))
    op.drop_constraint(LOAD_STATE_CHECK, TABLE, type_="check")
    op.drop_column(TABLE, "load_state")
    op.drop_constraint(SCOPE_CHECK, TABLE, type_="check")
    op.create_check_constraint(SCOPE_CHECK, TABLE, "scope IN ('user','project')")

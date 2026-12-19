"""Keep the existing console stamp at the end of the linear upgrade path.

Databases at this revision already have preferences, holds and session bindings.
Retaining the stamp lets them upgrade without replaying those changes.
"""

revision = "20270218_console_merge"
down_revision = "work_16"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Record the same schema version for newly upgraded databases."""


def downgrade() -> None:
    """Return to the session binding revision without changing the schema."""

"""Store the change approval default and conditional tool set presets."""

import sqlalchemy as sa
from alembic import op

revision = "20270219_set_presets"
down_revision = "20270218_policy_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing decisions for sets without a preset."""
    op.add_column(
        "tool_set",
        sa.Column(
            "approve_changes", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    op.add_column("tool_set_rule", sa.Column("preset", sa.String(32), nullable=True))


def downgrade() -> None:
    """Retain the unconditional approval fallback for individual rules."""
    op.drop_column("tool_set_rule", "preset")
    op.drop_column("tool_set", "approve_changes")

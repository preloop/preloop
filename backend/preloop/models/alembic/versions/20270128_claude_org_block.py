"""Claude organization composed block: sections, copied revision, sealed key.

Revision ID: 20270128_claude_org_block
Revises: 20270127_runner_org_source

``block_sections`` holds the sections the admin chose for the one pasted
block, ``block_copied_revision`` the revision of the block they last copied,
and ``enrollment_key_sealed`` the current org enrollment key sealed with the
server's encryption key, so the console can put it into the block again.
The key is readable by every seat once pasted; sealing keeps it out of
database dumps.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270128_claude_org_block"
down_revision = "20270127_runner_org_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the composed block columns."""
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "block_sections",
            JSONB(),
            nullable=False,
            server_default=sa.text("'[\"tools\"]'::jsonb"),
        ),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column("block_copied_revision", sa.String(80), nullable=True),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column("enrollment_key_sealed", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    """Drop the composed block columns."""
    op.drop_column("claude_org_connection", "enrollment_key_sealed")
    op.drop_column("claude_org_connection", "block_copied_revision")
    op.drop_column("claude_org_connection", "block_sections")

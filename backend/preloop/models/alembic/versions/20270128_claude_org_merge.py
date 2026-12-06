"""Converge the Claude organization policy and runner-source migrations.

Revision ID: 20270128_claude_org_merge
Revises: 20270127_claude_org_policy, 20270127_runner_org_source

Both parents add columns that depend on ``claude_org_device`` and were
written in parallel (issues #2865 and #2866); this revision joins them
without rewriting either.
"""

revision = "20270128_claude_org_merge"
down_revision = ("20270127_claude_org_policy", "20270127_runner_org_source")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep both parent migrations as they are."""
    pass


def downgrade() -> None:
    """Leave schema rollbacks to the parent migrations."""
    pass

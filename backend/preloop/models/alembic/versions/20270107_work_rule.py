"""Add work_rule: what the Overview counts as delivered work.

Revision ID: 20270107_work_rule
Revises: 20270106_subscription_quota

Seeds the built-in rules for four kinds of work: pull or merge requests
opened, pull or merge requests merged, issues created or updated, and
generated session artifacts. Each kind reads one or more sources, one rule
per source. Account rules (none yet; there is no editor) override a built-in
with the same key.
"""

import json
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270107_work_rule"
down_revision = "20270106_subscription_quota"
branch_labels = None
depends_on = None

#: (key, kind, source, match, label). Mirrors ``BUILTIN_WORK_RULES`` in
#: ``preloop.models.crud.overview_bands``; a test keeps them equal.
BUILTINS = (
    (
        "builtin.pull_request_opened.tool_call",
        "pull_request_opened",
        "tool_call",
        {"work_ref": {"kind": "pull_request", "actions": ["opened"]}},
        "PRs opened",
    ),
    (
        "builtin.pull_request_opened.forge",
        "pull_request_opened",
        "forge",
        {"event": "opened"},
        "PRs opened",
    ),
    (
        "builtin.pull_request_merged.tool_call",
        "pull_request_merged",
        "tool_call",
        {"work_ref": {"kind": "pull_request", "actions": ["merged"]}},
        "PRs merged",
    ),
    (
        "builtin.pull_request_merged.forge",
        "pull_request_merged",
        "forge",
        {"event": "merged"},
        "PRs merged",
    ),
    (
        "builtin.issue.tool_call",
        "issue",
        "tool_call",
        {"work_ref": {"kind": "issue", "actions": ["issue_opened", "issue_updated"]}},
        "Issues",
    ),
    (
        "builtin.issue.tracker",
        "issue",
        "tracker",
        {"events": ["created", "updated"]},
        "Issues",
    ),
    (
        "builtin.artifact.session_artifact",
        "artifact",
        "session_artifact",
        {"kinds": []},
        "Artifacts",
    ),
)


def upgrade() -> None:
    """Create ``work_rule`` and seed the built-in rules."""
    table = op.create_table(
        "work_rule",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("match", postgresql.JSONB(), nullable=False),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column(
            "builtin", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("account_id", "key", name="uq_work_rule_account_key"),
    )
    op.create_index("ix_work_rule_id", "work_rule", ["id"])
    op.create_index("ix_work_rule_account_id", "work_rule", ["account_id"])
    op.create_index(
        "uq_work_rule_builtin_key",
        "work_rule",
        ["key"],
        unique=True,
        postgresql_where=sa.text("account_id IS NULL"),
    )
    op.bulk_insert(
        table,
        [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_URL, f"preloop:{key}"),
                "account_id": None,
                "key": key,
                "kind": kind,
                "source": source,
                "match": json.loads(json.dumps(match)),
                "label": label,
                "enabled": True,
                "builtin": True,
            }
            for key, kind, source, match, label in BUILTINS
        ],
    )


def downgrade() -> None:
    """Drop ``work_rule``."""
    op.drop_table("work_rule")

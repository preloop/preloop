"""Store operator review grants and human proposal decisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270123_flow_review"
down_revision = "20270123_credit_expiry_index"
branch_labels = None
depends_on = None

TABLE = "flow_change_proposal"


def upgrade() -> None:
    """Preserve historical documents as read-only, unverified proposals."""
    op.add_column("flow", sa.Column("review_grant", postgresql.JSONB()))
    op.alter_column(TABLE, "project_id", nullable=True)
    op.create_index(
        "ix_flow_change_proposal_queue", TABLE, ["account_id", "created_at", "id"]
    )
    for name in ("proposer_flow_id", "proposer_execution_id", "decided_by"):
        op.add_column(TABLE, sa.Column(name, sa.Uuid()))
    for name in ("proposer_flow_id", "proposer_execution_id"):
        op.create_index(f"ix_{TABLE}_{name}", TABLE, [name])
    op.add_column(TABLE, sa.Column("note", sa.Text()))
    op.add_column(TABLE, sa.Column("decided_at", sa.DateTime(timezone=True)))
    op.add_column(TABLE, sa.Column("applied_revision", sa.Integer()))
    op.add_column(
        TABLE,
        sa.Column("status", sa.String(16), nullable=False, server_default="stale"),
    )
    op.alter_column(TABLE, "status", server_default="pending")
    op.execute("""UPDATE flow_change_proposal p
                  SET proposer_flow_id = e.flow_id, proposer_execution_id = e.id
                  FROM flow_execution e JOIN flow f ON f.id = e.flow_id
                  WHERE p.document::jsonb->>'proposer_execution_id' = e.id::text
                    AND f.account_id = p.account_id""")


def downgrade() -> None:
    """Require projectless reviews to be archived before restoring NOT NULL."""
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM flow_change_proposal WHERE project_id IS NULL)"
        )
    ):
        raise RuntimeError(
            "Archive and remove projectless flow change proposals before downgrading."
        )
    op.drop_index("ix_flow_change_proposal_queue", table_name=TABLE)
    op.alter_column(TABLE, "project_id", nullable=False)
    for name in (
        "proposer_execution_id",
        "proposer_flow_id",
        "decided_by",
        "note",
        "decided_at",
        "applied_revision",
        "status",
    ):
        op.drop_column(TABLE, name)
    op.drop_column("flow", "review_grant")

"""Record the session credential that requested an approval."""

import sqlalchemy as sa
from alembic import op

revision = "20270111_approval_session_digest"
down_revision = "20270110_audit_tool_call_ts_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add a nullable identifier for approvals requested by a session."""
    op.add_column(
        "registration_token",
        sa.Column(
            "grants_decision_scope",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "approval_request",
        sa.Column(
            "requester_session_digest",
            sa.String(64),
            server_default="unknown-before-upgrade",
        ),
    )


def downgrade() -> None:
    """Remove the requester session identifier."""
    op.drop_column("approval_request", "requester_session_digest")
    op.drop_column("registration_token", "grants_decision_scope")

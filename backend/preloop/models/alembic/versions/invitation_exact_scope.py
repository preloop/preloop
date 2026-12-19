"""Store the reviewed tool set, approver workflow and scope digest on invites.

Existing rows keep NULL in all three columns, which means "legacy unset": they
are accepted exactly as before.

``tool_set_id`` uses NO ACTION, checked at the end of the statement: a set
cannot be deleted while an invitation still references it, yet deleting the
whole account still cascades through both tables. Acceptance, cancellation and
expiry clear the reference so finished invitations never block a deletion.

``workflow_id`` uses SET NULL. A deleted workflow changes the recomputed scope
digest, so acceptance of that invitation fails as stale instead of silently
dropping the approver membership.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270219_invitation_exact_scope"
down_revision = "20270219_reader_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the three nullable columns and their foreign keys."""
    op.add_column(
        "user_invitation",
        sa.Column(
            "tool_set_id",
            sa.UUID(),
            sa.ForeignKey("tool_set.id", name="fk_user_invitation_tool_set"),
            nullable=True,
            comment="Reviewed tool set applied at acceptance",
        ),
    )
    op.add_column(
        "user_invitation",
        sa.Column(
            "workflow_id",
            sa.UUID(),
            sa.ForeignKey(
                "approval_workflow.id",
                name="fk_user_invitation_workflow",
                ondelete="SET NULL",
            ),
            nullable=True,
            comment="Approval workflow the invitee joins as approver",
        ),
    )
    op.add_column(
        "user_invitation",
        sa.Column(
            "scope_digest",
            sa.String(64),
            nullable=True,
            comment="sha256 of the reviewed scope; NULL for legacy invitations",
        ),
    )
    # During a rolling upgrade, an earlier writer does not know how to
    # transfer a reviewed set. Its acceptance must roll back with the insert.
    # Older invitations have no digest and keep their original write path.
    op.create_check_constraint(
        "ck_invitation_reviewed_acceptance",
        "user_invitation",
        "scope_digest IS NULL OR status <> 'accepted' OR tool_set_id IS NULL",
        postgresql_not_valid=True,
    )
    op.create_index(
        "ix_user_invitation_tool_set_id", "user_invitation", ["tool_set_id"]
    )
    op.create_index(
        "ix_user_invitation_workflow_id", "user_invitation", ["workflow_id"]
    )


def downgrade() -> None:
    """Drop the exact-scope columns."""
    op.drop_constraint(
        "ck_invitation_reviewed_acceptance", "user_invitation", type_="check"
    )
    op.drop_index("ix_user_invitation_workflow_id", table_name="user_invitation")
    op.drop_index("ix_user_invitation_tool_set_id", table_name="user_invitation")
    op.drop_column("user_invitation", "scope_digest")
    op.drop_column("user_invitation", "workflow_id")
    op.drop_column("user_invitation", "tool_set_id")

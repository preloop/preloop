"""Attribute Claude org inventory and invitations to observed seats."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "20270128_claude_seat_ownership"
down_revision = "20270127_runner_org_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add opt-in settings, provenance and ownership for existing reports."""
    for name in ("auto_invite", "invite_claimed"):
        op.add_column(
            "claude_org_connection",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    op.add_column(
        "claude_org_connection", sa.Column("seat_invitation_domains", JSONB())
    )
    op.add_column(
        "claude_org_connection", sa.Column("seat_invitation_role_id", sa.Uuid())
    )
    for table, field, target in (
        ("claude_org_connection", "seat_inviter_id", "user.id"),
        ("user_invitation", "claude_org_connection_id", "claude_org_connection.id"),
        ("discovery_observation", "owner_user_id", "user.id"),
        ("discovery_device", "reported_by_org_device_id", "claude_org_device.id"),
    ):
        op.add_column(
            table,
            sa.Column(field, sa.Uuid(), sa.ForeignKey(target, ondelete="SET NULL")),
        )
    op.create_index(
        "ix_user_invitation_claude_org_connection_id",
        "user_invitation",
        ["claude_org_connection_id"],
    )
    op.add_column("discovery_observation", sa.Column("seat_email", sa.String(320)))
    op.execute("""
        UPDATE claude_org_device d SET member_user_id = (
            SELECT u.id FROM "user" u WHERE u.account_id = d.account_id
              AND lower(u.email) = lower(d.seat_email) AND u.is_active
            ORDER BY (u.membership_kind = 'direct') DESC, u.id LIMIT 1
        ) WHERE d.seat_email IS NOT NULL AND d.identity_state <> 'rejected'
          AND d.member_user_id IS NULL
    """)
    # C3 wrote the workstation and observation in one transaction. A later
    # CLI report or operator edit has a different xmin and keeps its provenance.
    op.execute("""
        UPDATE discovery_device w SET reported_by_org_device_id = d.id,
            reported_by_user_id = d.member_user_id
        FROM claude_org_device d JOIN discovery_observation o
          ON o.source_ref = d.id AND o.account_id = d.account_id
        WHERE w.account_id = o.account_id
          AND w.workstation_fingerprint = o.workstation_fingerprint
          AND d.identity_state <> 'rejected' AND d.last_report_at = o.ended_at
          AND w.xmin = o.xmin
    """)
    op.execute("""
        UPDATE discovery_observation o
        SET owner_user_id = d.member_user_id, seat_email = lower(d.seat_email)
        FROM claude_org_device d
        WHERE o.source_ref = d.id AND o.account_id = d.account_id
          AND d.identity_state <> 'rejected'
    """)
    # Only plugin-reported candidates participate. Keep independently enrolled
    # agents and skip ambiguous reports from different connections.
    op.execute("""
        CREATE TEMP TABLE claude_seat_candidate_backfill ON COMMIT DROP AS
        SELECT c.id AS candidate_id, c.account_id, min(d.id::text) AS device_id,
               max(c.last_seen_at) AS seen_at
        FROM discovered_agent_candidate c
        JOIN discovery_observation o ON o.account_id = c.account_id
            AND o.workstation_fingerprint = c.workstation_fingerprint
        JOIN claude_org_device d ON d.id = o.source_ref AND d.account_id = c.account_id
            AND d.user_ref = c.config_path_hash AND d.identity_state <> 'rejected'
        WHERE c.managed_agent_id IS NULL AND c.agent_kind = 'claude_code'
        GROUP BY c.id, c.account_id HAVING count(DISTINCT d.id) = 1
    """)
    op.execute("""
        INSERT INTO managed_agent (id, account_id, owner_user_id, agent_kind,
            session_source_type, session_source_id, display_name, enrolled_via,
            managed_mcp_servers, tags, lifecycle_state, lifecycle_updated_at, last_seen_at)
        SELECT gen_random_uuid(), d.account_id, d.member_user_id, 'claude_code',
            'claude_org_device', d.id::text, 'Claude Code', 'external_runtime',
            '[]'::jsonb, '{}'::jsonb, 'active', max(c.seen_at), max(c.seen_at)
        FROM claude_seat_candidate_backfill c JOIN claude_org_device d
            ON d.id = c.device_id::uuid
        GROUP BY d.id
        ON CONFLICT ON CONSTRAINT uq_managed_agent_account_source DO NOTHING
    """)
    op.execute("""
        UPDATE discovered_agent_candidate c SET managed_agent_id = a.id
        FROM claude_seat_candidate_backfill b JOIN managed_agent a
          ON a.account_id = b.account_id AND a.session_source_id = b.device_id
          AND a.session_source_type = 'claude_org_device'
        WHERE c.id = b.candidate_id
    """)
    op.execute("DROP TABLE claude_seat_candidate_backfill")


def downgrade() -> None:
    """Remove seat ownership metadata and retain ordinary invitations."""
    op.drop_index(
        "ix_user_invitation_claude_org_connection_id", table_name="user_invitation"
    )
    for table, field in (
        ("discovery_device", "reported_by_org_device_id"),
        ("discovery_observation", "seat_email"),
        ("discovery_observation", "owner_user_id"),
        ("user_invitation", "claude_org_connection_id"),
        ("claude_org_connection", "seat_inviter_id"),
        ("claude_org_connection", "seat_invitation_role_id"),
        ("claude_org_connection", "seat_invitation_domains"),
        ("claude_org_connection", "invite_claimed"),
        ("claude_org_connection", "auto_invite"),
    ):
        op.drop_column(table, field)

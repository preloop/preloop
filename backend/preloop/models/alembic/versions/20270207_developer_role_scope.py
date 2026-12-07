"""Own-agent management, other people's work visibility and its switch.

Revision ID: 20270207_developer_scope
Revises: 20270129_session_supervision

``manage_own_agents`` now gates the per-agent endpoints, so every role that
already holds ``manage_agents`` (custom roles included) receives it here and
keeps exactly the access it had. ``view_others_work`` is granted to the
system owner, admin and analyst roles; it only matters once an account turns
``members_view_others_work`` off, and that switch starts on for every
account, so nobody loses visibility on upgrade.
"""

from alembic import op
import sqlalchemy as sa

revision = "20270207_developer_scope"
down_revision = "20270129_session_supervision"
branch_labels = None
depends_on = None

PERMISSIONS = (
    (
        "manage_own_agents",
        "agents",
        "Onboard agents and manage the agents and devices you own",
    ),
    (
        "view_others_work",
        "sessions",
        "View other members' sessions and flow executions even when the "
        "account keeps them private",
    ),
)


def upgrade() -> None:
    """Add the switch, the two permissions and the grants that keep access."""
    op.add_column(
        "account",
        sa.Column(
            "members_view_others_work",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    for name, category, description in PERMISSIONS:
        op.execute(
            sa.text(
                """
                INSERT INTO permission
                    (id, name, description, category, is_active, created_at, updated_at)
                VALUES
                    (gen_random_uuid(), :name, :description, :category, true,
                     now(), now())
                ON CONFLICT (name) DO NOTHING
                """
            ).bindparams(name=name, description=description, category=category)
        )
    op.execute(
        sa.text(
            """
            INSERT INTO role_permission
                (id, role_id, permission_id, granted_at, created_at, updated_at)
            SELECT gen_random_uuid(), rp.role_id, own.id, now(), now(), now()
            FROM role_permission AS rp
            JOIN permission AS any_agent
                ON any_agent.id = rp.permission_id
                AND any_agent.name = 'manage_agents'
            JOIN permission AS own ON own.name = 'manage_own_agents'
            ON CONFLICT (role_id, permission_id) DO NOTHING
            """
        )
    )
    op.execute(
        sa.text(
            """
            INSERT INTO role_permission
                (id, role_id, permission_id, granted_at, created_at, updated_at)
            SELECT gen_random_uuid(), r.id, p.id, now(), now(), now()
            FROM role AS r
            JOIN permission AS p ON p.name = 'view_others_work'
            WHERE r.is_system_role = true AND r.account_id IS NULL
                AND r.name IN ('owner', 'admin', 'analyst')
            ON CONFLICT (role_id, permission_id) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    """Remove the permissions, their grants and the switch."""
    for name, _, _ in PERMISSIONS:
        op.execute(
            sa.text("DELETE FROM permission WHERE name = :name").bindparams(name=name)
        )
    op.drop_column("account", "members_view_others_work")

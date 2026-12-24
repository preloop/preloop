"""Rename untouched approval defaults and the permission behind existing grants."""

import sqlalchemy as sa
from alembic import op

revision = "20270305_approval_routes"
down_revision = "20270304_builtin_prefix"
branch_labels = None
depends_on = None

_SEED = "Default Approval Workflow"
_ROUTE = "Default Approval Route"
_DESCRIPTION = (
    "Default workflow for tool approval requests. "
    "Approval requests will be shown in the Preloop UI."
)
_ROUTE_DESCRIPTION = _DESCRIPTION.replace("workflow", "route")
_OLD = "manage_approval_workflows"
_NEW = "manage_approval_routes"


def _rename(
    name: str, target: str, description: str, replacement: str, old: str, new: str
) -> None:
    """Leave customized rows and occupied names alone. Preserve permission IDs."""
    op.execute(
        sa.text("""
        UPDATE approval_workflow AS seed
        SET name = :target, description = :replacement
        WHERE seed.is_default AND seed.name = :name AND seed.description = :description
          AND NOT EXISTS (
            SELECT 1 FROM approval_workflow AS other
             WHERE other.account_id = seed.account_id AND other.name = :target
          )
    """).bindparams(
            name=name, target=target, description=description, replacement=replacement
        )
    )

    # Mixed-version installations may already have both permission rows.
    for sql in (
        """DELETE FROM role_permission AS grant_row
           USING permission AS src, permission AS dst
           WHERE src.name = :old AND dst.name = :new
             AND grant_row.permission_id = src.id
             AND EXISTS (SELECT 1 FROM role_permission AS other
                          WHERE other.permission_id = dst.id
                            AND other.role_id = grant_row.role_id)""",
        """UPDATE role_permission AS grant_row SET permission_id = dst.id
           FROM permission AS src, permission AS dst
           WHERE src.name = :old AND dst.name = :new
             AND grant_row.permission_id = src.id""",
        """DELETE FROM permission WHERE name = :old
           AND EXISTS (SELECT 1 FROM permission WHERE name = :new)""",
        "UPDATE permission SET name = :new WHERE name = :old",
    ):
        op.execute(sa.text(sql).bindparams(old=old, new=new))


def upgrade() -> None:
    """Adopt route terminology for seeded records."""
    _rename(_SEED, _ROUTE, _DESCRIPTION, _ROUTE_DESCRIPTION, _OLD, _NEW)


def downgrade() -> None:
    """Restore the former defaults and permission for older binaries."""
    _rename(_ROUTE, _SEED, _ROUTE_DESCRIPTION, _DESCRIPTION, _NEW, _OLD)

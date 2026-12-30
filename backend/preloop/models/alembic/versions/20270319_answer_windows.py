"""Let untouched five-minute routes inherit account answer windows."""

from alembic import op

revision = "20270319_answer_windows"
down_revision = "20270318_run_principal_idx"
branch_labels = None
depends_on = None

# Both lookups use account and time. A first matching edit is sufficient.
_UNTOUCHED = """
    SELECT 1 FROM audit_log AS saved
    WHERE saved.account_id = route.account_id
      AND saved.timestamp >= route.created_at - interval '1 day'
      AND saved.timestamp <= (statement_timestamp() AT TIME ZONE 'UTC') + interval '1 day'
      AND saved.action = 'configuration_change'
      AND saved.status = 'success'
      AND saved.details ->> 'migration' IS NULL
      AND (
        (saved.resource_id IN ('approval_workflow', 'approval_route')
         AND coalesce(saved.details #>> '{new_value,id}',
                      saved.details #>> '{old_value,id}') = route.id::text
         AND (saved.details -> 'new_value' ? 'timeout_seconds'
              OR saved.details -> 'old_value' ? 'timeout_seconds')
         AND (NOT (saved.details ? 'old_value')
              OR saved.details #> '{old_value,timeout_seconds}' IS DISTINCT FROM
                 saved.details #> '{new_value,timeout_seconds}'))
        OR (saved.resource_id = 'policy'
            AND (saved.details #> '{new_value,objects,timeouts}' ? route.name
                 OR saved.details #> '{new_value,objects,timeout_seconds}' ? route.name))
      )
    ORDER BY saved.timestamp DESC, saved.id DESC LIMIT 1
"""

# The timestamp ties a downgrade to exactly the version written by upgrade.
# A later edit (including clearing a chosen override) belongs to its editor.
_MIGRATED = """
    SELECT 1 FROM audit_log AS saved
    WHERE saved.account_id = route.account_id
      AND saved.timestamp = route.updated_at
      AND saved.action = 'configuration_change'
      AND saved.resource_id = 'approval_workflow'
      AND saved.details ->> 'migration' = '20270319_answer_windows'
      AND saved.details ->> 'action' = 'inherit'
      AND saved.details #>> '{new_value,id}' = route.id::text
    ORDER BY saved.timestamp DESC, saved.id DESC LIMIT 1
"""


def _move(*, restore: bool) -> None:
    """Update only matching rows and append an audit event for each change."""
    condition = (
        f"route.timeout_seconds IS NULL AND EXISTS ({_MIGRATED})"
        if restore
        else f"route.timeout_seconds = 300 AND NOT EXISTS ({_UNTOUCHED})"
    )
    before, after = ("NULL::int", "300") if restore else ("300", "NULL::int")
    action = "restore" if restore else "inherit"
    op.execute(
        f"""
        WITH changed AS (
            UPDATE approval_workflow AS route
            SET timeout_seconds = {after}, updated_at = statement_timestamp() AT TIME ZONE 'UTC'
            WHERE {condition}
            RETURNING id, account_id, updated_at
        )
        INSERT INTO audit_log
            (id, account_id, action, resource_type, resource_id, status,
             timestamp, created_at, updated_at, details)
        SELECT gen_random_uuid(), account_id, 'configuration_change', 'configuration',
               'approval_workflow', 'success', updated_at, updated_at, updated_at,
               jsonb_build_object(
                   'migration', '20270319_answer_windows', 'action', '{action}',
                   'config_type', 'approval_workflow',
                   'old_value', jsonb_build_object('id', id, 'timeout_seconds', {before}),
                   'new_value', jsonb_build_object('id', id, 'timeout_seconds', {after})
               )
        FROM changed
        """
    )


def upgrade() -> None:
    """Move generated routes to inheritance without altering open requests."""
    _move(restore=False)


def downgrade() -> None:
    """Restore only migrated routes that still carry the migration timestamp."""
    _move(restore=True)

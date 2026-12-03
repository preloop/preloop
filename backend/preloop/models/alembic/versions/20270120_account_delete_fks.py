"""Let deleting an account remove everything the account owns.

Deleting a subaccount, or purging an account, deletes the ``account`` row and
relies on foreign keys to remove the rest. Some keys stopped that:

* account-scoped tables whose ``account_id`` key had no ``ON DELETE`` action,
  and a few child tables under them (flow executions under a flow, tools
  under an MCP server, monthly usage under a subscription);
* nullable references with no action (``policy_snapshot.created_by_user_id``
  and three model or issue references), which now become ``SET NULL``;
* keys that protect a row from being deleted while another row still points
  at it (``RESTRICT``, or ``NO ACTION`` inside one account's own data). Inside
  one cascading delete, Postgres checks them when the parent row goes, before
  the cascade reaches the rows that point at it. They become
  ``NO ACTION DEFERRABLE INITIALLY IMMEDIATE``: deleting one flow, project or
  CI identity that is still referenced fails as before, and an account delete
  defers them to commit (see ``preloop.models.models.account``), by which
  point both sides are gone.

The CI subscription trigger also refused the ``SET NULL`` that deleting the
creating user applies to ``webhook_endpoint.created_by_user_id``. It now
allows that one change once the user row no longer exists.

Revision ID: 20270120_account_delete_fks
Revises: 20270119_subagent_extensions
"""

from __future__ import annotations

from typing import NamedTuple, Optional

from alembic import op

revision = "20270120_account_delete_fks"
down_revision = "20270119_subagent_extensions"
branch_labels = None
depends_on = None


class _Key(NamedTuple):
    name: str
    table: str
    columns: tuple[str, ...]
    referred: str
    referred_columns: tuple[str, ...]
    old: Optional[str]
    new: Optional[str]
    deferrable: bool = False


_ACCOUNT = ("account", ("id",))

_KEYS: tuple[_Key, ...] = (
    # Account-scoped tables that never cascaded with their account.
    _Key("ai_model_account_id_fkey", "ai_model", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("billing_operation_account_id_fkey", "billing_operation", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("client_version_logs_account_id_fkey", "client_version_logs", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("flow_account_id_fkey", "flow", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("mcp_server_account_id_fkey", "mcp_server", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("plan_account_id_fkey", "plan", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("policy_snapshot_account_id_fkey", "policy_snapshot", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    _Key("subscription_account_id_fkey", "subscription", ("account_id",), *_ACCOUNT, None, "CASCADE"),
    # Rows owned through one of those tables.
    _Key("flow_execution_flow_id_fkey", "flow_execution", ("flow_id",), "flow", ("id",), None, "CASCADE"),
    _Key("mcp_tool_mcp_server_id_fkey", "mcp_tool", ("mcp_server_id",), "mcp_server", ("id",), None, "CASCADE"),
    _Key("monthly_usage_subscription_id_fkey", "monthly_usage", ("subscription_id",), "subscription", ("id",), None, "CASCADE"),
    _Key("issue_duplicate_issue1_id_fkey", "issue_duplicate", ("issue1_id",), "issue", ("id",), None, "CASCADE"),
    _Key("issue_duplicate_issue2_id_fkey", "issue_duplicate", ("issue2_id",), "issue", ("id",), None, "CASCADE"),
    # Optional references.
    _Key("policy_snapshot_created_by_user_id_fkey", "policy_snapshot", ("created_by_user_id",), "user", ("id",), None, "SET NULL"),
    _Key("issue_duplicate_resulting_issue1_id_fkey", "issue_duplicate", ("resulting_issue1_id",), "issue", ("id",), None, "SET NULL"),
    _Key("issue_duplicate_resulting_issue2_id_fkey", "issue_duplicate", ("resulting_issue2_id",), "issue", ("id",), None, "SET NULL"),
    _Key("issue_set_ai_model_id_fkey", "issue_set", ("ai_model_id",), "ai_model", ("id",), None, "SET NULL"),
    # Protective keys: still refuse a lone delete, checked at commit when the
    # whole account goes.
    _Key("ci_principal_project_id_fkey", "ci_principal", ("project_id",), "project", ("id",), "RESTRICT", None, True),
    _Key("ci_principal_flow_id_fkey", "ci_principal", ("flow_id",), "flow", ("id",), "RESTRICT", None, True),
    _Key("fk_api_key_ci_principal", "api_key", ("ci_principal_id",), "ci_principal", ("id",), "RESTRICT", None, True),
    _Key("fk_flow_execution_ci_principal", "flow_execution", ("ci_principal_id",), "ci_principal", ("id",), "RESTRICT", None, True),
    _Key("fk_webhook_endpoint_ci_principal", "webhook_endpoint", ("ci_principal_id",), "ci_principal", ("id",), "RESTRICT", None, True),
    _Key("security_maintenance_release_approval_workflow_id_fkey", "security_maintenance_release", ("approval_workflow_id",), "approval_workflow", ("id",), "RESTRICT", None, True),
    _Key("security_maintenance_release_audit_flow_id_fkey", "security_maintenance_release", ("audit_flow_id",), "flow", ("id",), "RESTRICT", None, True),
    _Key("security_maintenance_release_implementation_flow_id_fkey", "security_maintenance_release", ("implementation_flow_id",), "flow", ("id",), "RESTRICT", None, True),
    _Key("security_maintenance_release_recheck_flow_id_fkey", "security_maintenance_release", ("recheck_flow_id",), "flow", ("id",), "RESTRICT", None, True),
    _Key("security_maintenance_baseline_audit_execution_id_fkey", "security_maintenance_baseline", ("audit_execution_id",), "flow_execution", ("id",), "RESTRICT", None, True),
    _Key("flow_ai_model_id_fkey", "flow", ("ai_model_id",), "ai_model", ("id",), None, None, True),
    _Key("issue_duplicate_ai_model_id_fkey", "issue_duplicate", ("ai_model_id",), "ai_model", ("id",), None, None, True),
    _Key("flow_execution_retry_of_execution_id_fkey", "flow_execution", ("retry_of_execution_id",), "flow_execution", ("id",), None, None, True),
    _Key("fk_flow_execution_resume_execution_id", "flow_execution", ("resume_execution_id",), "flow_execution", ("id",), None, None, True),
    _Key("fk_oauth_transaction_grant_tenant", "oauth_connection_transaction", ("pending_grant_id", "account_id"), "oauth_token", ("id", "account_id"), None, None, True),
    _Key("subscription_plan_id_fkey", "subscription", ("plan_id",), "plan", ("id",), None, None, True),
)  # fmt: skip

_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION protect_ci_subscription_binding() RETURNS trigger AS $$
BEGIN
    IF NEW.ci_principal_id IS DISTINCT FROM OLD.ci_principal_id
        OR NEW.ci_subscription_binding IS DISTINCT FROM OLD.ci_subscription_binding
        OR (NEW.initiating_ci_key_id IS NOT NULL
            AND NEW.initiating_ci_key_id IS DISTINCT FROM OLD.initiating_ci_key_id)
        OR (OLD.initiating_ci_key_id IS NOT NULL
            AND NEW.initiating_ci_key_id IS NULL
            AND NEW.ci_principal_id IS NULL
            AND NEW.ci_subscription_binding IS NULL)
        OR ((OLD.ci_principal_id IS NOT NULL OR OLD.initiating_ci_key_id IS NOT NULL
            OR OLD.ci_subscription_binding IS NOT NULL) AND (
            NEW.account_id IS DISTINCT FROM OLD.account_id
            OR NEW.event_types IS DISTINCT FROM OLD.event_types
            OR NEW.source IS DISTINCT FROM OLD.source
            OR NEW.approval_workflow_id IS DISTINCT FROM OLD.approval_workflow_id
            OR (NEW.created_by_user_id IS DISTINCT FROM OLD.created_by_user_id
                %s)))
    THEN RAISE EXCEPTION 'CI subscription attribution is immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# The ON DELETE SET NULL of a deleted creator is the one allowed change.
_CREATOR_GONE = """AND NOT (NEW.created_by_user_id IS NULL AND NOT EXISTS (
                    SELECT 1 FROM "user" WHERE id = OLD.created_by_user_id))"""


def _replace(key: _Key, ondelete: Optional[str], deferrable: bool) -> None:
    op.drop_constraint(key.name, key.table, type_="foreignkey")
    op.create_foreign_key(
        key.name,
        key.table,
        key.referred,
        list(key.columns),
        list(key.referred_columns),
        ondelete=ondelete,
        deferrable=True if deferrable else None,
        initially="IMMEDIATE" if deferrable else None,
    )


def upgrade() -> None:
    """Make every key an account delete crosses cascade, null or defer.

    Each key is dropped and re-added, which takes ACCESS EXCLUSIVE on its
    table and re-validates it with one scan. A busy table fails the upgrade
    after the lock timeout instead of queueing writes behind it; rerun it.
    """
    op.execute("SET LOCAL lock_timeout = '5s'")
    for key in _KEYS:
        _replace(key, key.new, key.deferrable)
    op.execute(_TRIGGER_FUNCTION % _CREATOR_GONE)


def downgrade() -> None:
    """Restore the previous actions and the stricter trigger."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_TRIGGER_FUNCTION % "")
    for key in _KEYS:
        _replace(key, key.old, False)

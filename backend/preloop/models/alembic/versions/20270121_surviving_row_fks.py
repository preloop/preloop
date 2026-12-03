"""Defer the keys of rows that outlive an account delete.

Usage records, events and people stay when an account is deleted: their keys
into the account's data are ``ON DELETE SET NULL``. When one delete nulls two
columns of the same row (the usage row's account and its API key, say),
Postgres re-checks every key of a row the transaction already updated, and
the second ``SET NULL`` fails on the first column's parent, which the delete
already removed. Deleting a subaccount whose agents had used the gateway
answered 409 ``fk_api_usage_api_key_id_api_key`` for this reason.

The keys stay ``SET NULL`` and become ``DEFERRABLE INITIALLY IMMEDIATE``. An
account delete defers them to commit (see ``preloop.models.models.account``),
when every column is null; any other statement checks them as before.

Revision ID: 20270121_surviving_row_fks
Revises: 20270120_account_delete_fks
"""

from __future__ import annotations

from alembic import op

revision = "20270121_surviving_row_fks"
down_revision = "20270120_account_delete_fks"
branch_labels = None
depends_on = None

# (constraint, table)
_KEYS: tuple[tuple[str, str], ...] = (
    ("api_usage_user_id_fkey", "api_usage"),
    ("fk_api_usage_account_id_account", "api_usage"),
    ("fk_api_usage_api_key_id_api_key", "api_usage"),
    ("fk_api_usage_ai_model_id_ai_model", "api_usage"),
    ("fk_api_usage_flow_id_flow", "api_usage"),
    ("fk_api_usage_flow_execution_id_flow_execution", "api_usage"),
    ("fk_api_usage_runtime_session_id_runtime_session", "api_usage"),
    ("event_account_id_fkey", "event"),
    ("event_user_id_fkey", "event"),
    ("fk_person_primary_user", "person"),
    ("fk_person_last_active_user", "person"),
)


def _alter(mode: str) -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, table in _KEYS:
        op.execute(f'ALTER TABLE "{table}" ALTER CONSTRAINT "{name}" {mode}')


def upgrade() -> None:
    """Make the keys deferrable, keeping ``ON DELETE SET NULL``.

    ``ALTER CONSTRAINT`` changes the catalog only: no key is dropped and no
    table is scanned, so the large usage table is locked only briefly. A busy
    table fails the upgrade after the lock timeout instead of queueing writes
    behind it; rerun it.
    """
    _alter("DEFERRABLE INITIALLY IMMEDIATE")


def downgrade() -> None:
    """Make the keys immediate again."""
    _alter("NOT DEFERRABLE")

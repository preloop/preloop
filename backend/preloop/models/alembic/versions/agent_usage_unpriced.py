"""Count unpriced requests in the stored agent usage totals.

Revision ID: agent_usage_unpriced
Revises: price_gap_dismissal

``agent_usage_total.estimated_cost`` sums a NULL price as zero, so an agent
whose requests have no resolved price reads as free. The counters gain a
nullable ``unpriced_requests`` (a NULL cost on a call with tokens that
subscription did not cover, the rule of ``unpriced_execution_condition``) and
the four functions from ``20261109_agent_usage_totals`` maintain it. The
statement triggers keep the per-call planning of ``20261112_agent_usage_replan``.

Existing counters keep every total. Their new column starts NULL, which
readers treat as "coverage not checked" (never as zero); NULL plus a delta
stays NULL, so a trigger cannot turn an unknown into a wrong count. Scopes
created from here on count exactly. The registered ``agents_unpriced``
backfill (``preloop.models.crud.agent_usage_unpriced``) fills the NULL rows
after the deploy in bounded, resumable batches; its registry row also tells
readers that the column exists. This revision scans no usage rows. Prices and
usage rows are not changed.
"""

import importlib

from alembic import op

revision = "agent_usage_unpriced"
down_revision = "price_gap_dismissal"
branch_labels = None
depends_on = None

#: SQL form of ``unpriced_execution_condition`` for a usage row ``u``.
UNPRICED = (
    "u.estimated_cost IS NULL AND COALESCE(u.cost_source,'') <> 'subscription' "
    "AND u.total_tokens > 0"
)

TRACK_FUNCTIONS = (
    "agent_usage_track_insert",
    "agent_usage_track_delete",
    "agent_usage_track_update",
)

#: (old, new, occurrences in the 20261109 DDL)
REPLACEMENTS = (
    # Column lists of the inserts (apply, track_insert, track_update).
    (
        "sub_equivalent,last_request_at",
        "sub_equivalent,unpriced_requests,last_request_at",
        3,
    ),
    # One-row insert values in agent_usage_apply.
    (
        "ELSE 0 END,u.timestamp,u.id,u.model_alias,u.provider_name)",
        f"ELSE 0 END,CASE WHEN {UNPRICED} THEN 1 ELSE 0 END,"
        "u.timestamp,u.id,u.model_alias,u.provider_name)",
        1,
    ),
    # Batch insert values in the insert and update triggers.
    (
        "ELSE 0 END),\n       max(u.timestamp),",
        f"ELSE 0 END),\n       SUM(CASE WHEN {UNPRICED} THEN 1 ELSE 0 END),\n"
        "       max(u.timestamp),",
        2,
    ),
    (
        "sub_equivalent=agent_usage_total.sub_equivalent+excluded.sub_equivalent,",
        "sub_equivalent=agent_usage_total.sub_equivalent+excluded.sub_equivalent,\n"
        "       unpriced_requests=agent_usage_total.unpriced_requests"
        "+excluded.unpriced_requests,",
        3,
    ),
    # Removal of one row in agent_usage_apply.
    (
        "ELSE 0 END)\n  WHERE account_id=u.account_id",
        f"ELSE 0 END),\n       unpriced_requests=unpriced_requests-"
        f"(CASE WHEN {UNPRICED} THEN 1 ELSE 0 END)\n  WHERE account_id=u.account_id",
        1,
    ),
    # Removed batches in the delete and update triggers.
    (
        "ELSE 0 END) AS sub_equivalent\n",
        "ELSE 0 END) AS sub_equivalent,\n"
        f"       SUM(CASE WHEN {UNPRICED} THEN 1 ELSE 0 END) AS unpriced_requests\n",
        2,
    ),
    (
        " sub_equivalent=t.sub_equivalent-r.sub_equivalent\n",
        " sub_equivalent=t.sub_equivalent-r.sub_equivalent,\n"
        " unpriced_requests=t.unpriced_requests-r.unpriced_requests\n",
        2,
    ),
)


def _module(name: str):  # type: ignore[no-untyped-def]
    """Import a sibling revision module by file name."""
    return importlib.import_module(f"preloop.models.alembic.versions.{name}")


def _counting_ddl() -> str:
    """Return the 20261109 DDL with ``unpriced_requests`` maintained."""
    ddl: str = _module("20261109_agent_usage_totals").DDL
    for old, new, expected in REPLACEMENTS:
        found = ddl.count(old)
        if found != expected:
            raise RuntimeError(
                f"expected {expected} of {old!r} in the totals DDL, found {found}"
            )
        ddl = ddl.replace(old, new)
    return ddl


def _function(ddl: str, signature: str) -> str:
    """Return one ``CREATE OR REPLACE FUNCTION`` statement from ``ddl``."""
    start = ddl.index(f"CREATE OR REPLACE FUNCTION {signature}")
    end = ddl.index("\nEND $$;", start) + len("\nEND $$;")
    return ddl[start:end]


def _install(ddl: str) -> None:
    """Install the apply function and the replanned trigger functions."""
    replan = _module("20261112_agent_usage_replan")
    op.execute(_function(ddl, "agent_usage_apply("))
    for name in TRACK_FUNCTIONS:
        op.execute(replan._replanned(_function(ddl, f"{name}()")))


def upgrade() -> None:
    """Add the nullable counter, maintain it, and register its fill."""
    # No default: a metadata-only change, and existing scopes read as unknown.
    op.execute(
        "ALTER TABLE agent_usage_total "
        "ADD COLUMN IF NOT EXISTS unpriced_requests bigint"
    )
    _install(_counting_ddl())
    op.execute(
        "INSERT INTO agent_usage_backfill(name) VALUES ('agents_unpriced') "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    """Restore the previous functions and drop the counter and its fill."""
    _install(_module("20261109_agent_usage_totals").DDL)
    op.execute("DELETE FROM agent_usage_backfill WHERE name='agents_unpriced'")
    op.execute("ALTER TABLE agent_usage_total DROP COLUMN IF EXISTS unpriced_requests")

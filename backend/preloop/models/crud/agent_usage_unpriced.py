"""Unpriced request counts on stored agent usage totals.

Revision ``agent_usage_unpriced`` added a nullable
``agent_usage_total.unpriced_requests``: NULL means "not counted", which
readers show as unknown price coverage, never as zero. Triggers keep NULL
(NULL plus a delta is NULL) and count new scopes exactly. This module fills
the NULL rows after the deploy and tells readers whether the column exists.
"""

from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from preloop.models import models

from .api_usage import unpriced_execution_condition

#: Registry row the migration inserts and the fill completes.
REGISTRY_NAME = "agents_unpriced"

#: Stored totals visited per batch, walked in primary-key order.
FILL_BATCH = 200


def unpriced_counter_available(db: Session) -> bool:
    """Whether this database has ``agent_usage_total.unpriced_requests``.

    New code can start before the revision runs. The registry row is written
    by the same revision, so its presence is a cheap primary-key check.

    Args:
        db: Active database session.

    Returns:
        True when the column exists and may be selected.
    """
    return db.get(models.AgentUsageBackfill, REGISTRY_NAME) is not None


def _scope_count(total: Any) -> Optional[Any]:
    """Return a correlated unpriced count for one stored scope, or None.

    Each scope shape uses equality or ``IS NULL`` predicates, which an index
    on the usage columns can serve. Scopes with neither a session nor a full
    principal are not read by any agent view; they stay uncounted (unknown)
    rather than holding a long count over the account's anonymous traffic.
    """
    usage = models.ApiUsage
    counted = models.AgentUsageCounted
    base = (
        select(func.count())
        .select_from(usage)
        .join(counted, counted.id == usage.id)
        .where(
            usage.account_id == total.account_id,
            usage.action_type == "model_gateway",
            unpriced_execution_condition(),
        )
    )
    if total.session_id is not None:
        principal = [
            usage.runtime_principal_type == total.principal_type
            if total.principal_type is not None
            else usage.runtime_principal_type.is_(None),
            usage.runtime_principal_id == total.principal_id
            if total.principal_id is not None
            else usage.runtime_principal_id.is_(None),
        ]
        return base.where(usage.runtime_session_id == total.session_id, *principal)
    if total.principal_type is not None and total.principal_id is not None:
        return base.where(
            usage.runtime_session_id.is_(None),
            usage.runtime_principal_type == total.principal_type,
            usage.runtime_principal_id == total.principal_id,
        )
    return None


def fill_unpriced_counts(db: Session, *, batch: int = FILL_BATCH) -> bool:
    """Count unpriced requests for the next batch of stored totals.

    The batch locks its total rows first and counts in a later statement, so
    the count's snapshot includes every writer that held those rows, and a
    writer that comes after waits and adds its delta to the filled value.
    Only usage rows the totals already counted are counted. The cursor is the
    last visited total id, so batches stay bounded however many totals were
    already filled; the caller commits after each batch.

    Args:
        db: Database session.
        batch: Totals visited per call.

    Returns:
        True once every stored total has been visited.
    """
    state = db.get(models.AgentUsageBackfill, REGISTRY_NAME, with_for_update=True)
    if state is None or state.ready:
        return True
    total = models.AgentUsageTotal
    query = select(
        total.id,
        total.account_id,
        total.principal_type,
        total.principal_id,
        total.session_id,
        total.unpriced_requests,
    ).order_by(total.id)
    if state.last_usage_id is not None:
        query = query.where(total.id > state.last_usage_id)
    rows = db.execute(query.limit(batch).with_for_update()).all()
    if not rows:
        state.ready = True
        db.flush()
        return True
    for row in rows:
        if row.unpriced_requests is not None:
            continue
        count = _scope_count(row)
        if count is None:
            continue
        db.execute(
            update(total)
            .where(and_(total.id == row.id, total.unpriced_requests.is_(None)))
            .values(unpriced_requests=count.scalar_subquery())
        )
    last: UUID = rows[-1].id
    state.last_usage_id = last
    db.flush()
    return False

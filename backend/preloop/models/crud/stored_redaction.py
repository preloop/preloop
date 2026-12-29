"""Batch reads and locks for the stored-row redaction (#2133).

Every reader is keyset paginated on ``(timestamp column, id)`` so a pass can
stop after any batch and a later pass can continue from the cursor it
returned. Rows are taken ``FOR UPDATE`` so a concurrent writer cannot change
one between the read and the rewrite.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional, Sequence, Tuple
from uuid import UUID, uuid5

from sqlalchemy import or_, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.gateway_call_body import crud_gateway_call_body
from preloop.models.crud.legal_hold import execution_in_account
from preloop.services.gateway_call_body import context_sha256

#: ``(timestamp, id)`` of the last row a batch handled.
Cursor = Optional[Tuple[datetime, Any]]


def _window(
    stmt: Any, column: Any, since: Optional[datetime], until: Optional[datetime]
) -> Any:
    if since is not None:
        stmt = stmt.where(column >= since)
    if until is not None:
        stmt = stmt.where(column < until)
    return stmt


def _after(stmt: Any, column: Any, id_column: Any, cursor: Cursor) -> Any:
    if cursor is None:
        return stmt
    return stmt.where(tuple_(column, id_column) > tuple_(cursor[0], cursor[1]))


def audit_rows_batch(
    db: Session,
    *,
    account_id: Any,
    cursor: Cursor,
    since: Optional[datetime],
    until: Optional[datetime],
    limit: int,
    exclude_actions: Sequence[str] = (),
) -> list[models.AuditLog]:
    """Audit rows that store tool content (``tool_args`` or ``result_preview``).

    Read with ``populate_existing`` for the same reason the sealer does: the
    hash of a rewritten row must be taken over what the database holds.
    """
    table = models.AuditLog
    stmt = select(table).where(
        table.account_id == account_id,
        or_(
            table.details.has_key("tool_args"),  # type: ignore[attr-defined]
            table.details.has_key("result_preview"),  # type: ignore[attr-defined]
            table.details.has_key("argument_edits"),  # type: ignore[attr-defined]
            table.details.has_key("argument_edit"),  # type: ignore[attr-defined]
        ),
    )
    if exclude_actions:
        stmt = stmt.where(table.action.not_in(list(exclude_actions)))
    stmt = _window(stmt, table.timestamp, since, until)
    stmt = _after(stmt, table.timestamp, table.id, cursor)
    stmt = (
        stmt.order_by(table.timestamp, table.id)
        .limit(max(1, int(limit)))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(db.execute(stmt).scalars().all())


def approval_rows_batch(
    db: Session,
    *,
    account_id: Any,
    cursor: Cursor,
    since: Optional[datetime],
    until: Optional[datetime],
    limit: int,
) -> list[models.ApprovalRequest]:
    """Approval requests in the window, oldest first."""
    table = models.ApprovalRequest
    stmt = select(table).where(table.account_id == account_id)
    stmt = _window(stmt, table.requested_at, since, until)
    stmt = _after(stmt, table.requested_at, table.id, cursor)
    stmt = (
        stmt.order_by(table.requested_at, table.id)
        .limit(max(1, int(limit)))
        .with_for_update()
    )
    return list(db.execute(stmt).scalars().all())


def activity_rows_batch(
    db: Session,
    *,
    account_id: Any,
    cursor: Cursor,
    since: Optional[datetime],
    until: Optional[datetime],
    limit: int,
) -> list[models.RuntimeSessionActivity]:
    """Runtime session timeline rows that carry a summary or metadata."""
    table = models.RuntimeSessionActivity
    stmt = select(table).where(
        table.account_id == account_id,
        or_(table.summary.is_not(None), table.metadata_.is_not(None)),
    )
    stmt = _window(stmt, table.timestamp, since, until)
    stmt = _after(stmt, table.timestamp, table.id, cursor)
    stmt = (
        stmt.order_by(table.timestamp, table.id)
        .limit(max(1, int(limit)))
        .with_for_update()
    )
    return list(db.execute(stmt).scalars().all())


def body_id(row: models.RuntimeSessionActivity) -> Any:
    """Id of the ``gateway_call_body`` row an activity row points at, if any."""
    ref = (row.metadata_ or {}).get("body_ref")
    return UUID(ref["api_usage_id"]) if ref else None


def call_bodies(
    db: Session, rows: Sequence[models.RuntimeSessionActivity]
) -> list[models.GatewayCallBody]:
    """Content of the model calls among ``rows``, locked."""
    ids = [value for value in map(body_id, rows) if value is not None]
    if not ids:
        return []
    table = models.GatewayCallBody
    return list(
        db.execute(
            select(table).where(table.id.in_(ids)).order_by(table.id).with_for_update()
        ).scalars()
    )


def request_contexts(
    db: Session, *, account_id: Any, bodies: Sequence[models.GatewayCallBody]
) -> list[tuple[models.GatewayRequestContext, bool]]:
    """Shared context of ``bodies``, locked, and whether a held call uses it.

    A session counts as held here when any of its activity belongs to a held
    execution. Too many held ones cost a copy, too few would change evidence.
    """
    ids = {
        value
        for body in bodies
        for value in (body.tools_context_id, body.system_context_id)
        if value is not None
    }
    if not ids:
        return []
    table, body = models.GatewayRequestContext, models.GatewayCallBody
    activity, execution = models.RuntimeSessionActivity, models.FlowExecution
    held = or_(
        crud_gateway_call_body.held_filter(account_id),
        body.runtime_session_id.in_(
            select(activity.runtime_session_id).where(
                activity.flow_execution_id.in_(
                    select(execution.id).where(
                        execution_in_account(account_id),
                        execution.legal_hold.is_(True),
                    )
                )
            )
        ),
    )
    contexts = db.execute(
        select(table).where(table.id.in_(ids)).order_by(table.id).with_for_update()
    ).scalars()
    return [
        (
            context,
            any(
                db.execute(
                    select(body.id).where(column == context.id, held).limit(1)
                ).first()
                for column in (body.tools_context_id, body.system_context_id)
            ),
        )
        for context in contexts.all()
    ]


def move_to_copy(
    db: Session,
    context: models.GatewayRequestContext,
    value: dict[str, Any],
    bodies: Sequence[models.GatewayCallBody],
) -> None:
    """Point ``bodies`` at a copy of ``context`` that has ``value`` instead.

    For context that a held call uses too: that call keeps the original. The
    id of the copy follows from both, so later batches find it again.

    Args:
        db: Database session. Flushed. The caller commits.
        context: The original, locked by the caller.
        value: The rewritten content.
        bodies: Calls to move, locked. Others are not touched.
    """
    table = models.GatewayRequestContext
    copy_id = uuid5(context.id, context_sha256(value))
    if db.get(table, copy_id, with_for_update=True) is None:
        db.add(
            table(
                id=copy_id,
                account_id=context.account_id,
                # Like any rewritten context: no later call may be given it.
                sha256=None,
                kind=context.kind,
                body=value,
                first_seen=context.first_seen,
                last_seen=context.last_seen,
            )
        )
        db.flush()
    for body in bodies:
        if body.tools_context_id == context.id:
            body.tools_context_id = copy_id
        if body.system_context_id == context.id:
            body.system_context_id = copy_id
    db.flush()


def search_documents_batch(
    db: Session,
    *,
    account_id: Any,
    cursor: Cursor,
    since: Optional[datetime],
    until: Optional[datetime],
    limit: int,
) -> list[models.SessionSearchDocument]:
    """Session search index chunks with content, oldest first."""
    table = models.SessionSearchDocument
    stmt = select(table).where(table.account_id == account_id, table.content != "")
    stmt = _window(stmt, table.occurred_at, since, until)
    stmt = _after(stmt, table.occurred_at, table.id, cursor)
    stmt = (
        stmt.order_by(table.occurred_at, table.id)
        .limit(max(1, int(limit)))
        .with_for_update()
    )
    return list(db.execute(stmt).scalars().all())


def held_ids(db: Session, *, account_id: Any) -> dict[str, set[str]]:
    """Ids under legal hold: runtime sessions, executions and approvals."""
    sessions = db.execute(
        select(models.RuntimeSession.id).where(
            models.RuntimeSession.account_id == account_id,
            models.RuntimeSession.legal_hold.is_(True),
        )
    ).scalars()
    executions: Any = db.execute(
        select(models.FlowExecution.id).where(
            execution_in_account(account_id),
            models.FlowExecution.legal_hold.is_(True),
        )
    ).scalars()
    approvals = db.execute(
        select(models.ApprovalRequest.id).where(
            models.ApprovalRequest.account_id == account_id,
            models.ApprovalRequest.legal_hold.is_(True),
        )
    ).scalars()
    return {
        "runtime_session": {str(value) for value in sessions},
        "execution": {str(value) for value in executions},
        "approval": {str(value) for value in approvals},
    }

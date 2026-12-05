"""CRUD for human items ("Needs you") on ``approval_request``.

A human item is an ``ask_user`` approval row with ``item_kind`` set. The rules
live in ``preloop.services.human_items``; this module only reads and writes
rows. Answer rows are ``agent_control_command`` rows of kind ``answer``,
which every note and command query already filters out by kind.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional, Sequence
from uuid import UUID

from sqlalchemy import String, and_, cast, exists, func, or_, select, update
from sqlalchemy.orm import Session

from preloop.models.models.agent_control_command import AgentControlCommand
from preloop.models.models.api_key import ApiKey
from preloop.models.models.approval_request import ApprovalRequest

#: ``agent_control_command.kind`` of an answer row.
ANSWER_KIND = "answer"
#: Minimum spacing of ``last_polled_at`` writes for one item.
POLL_STAMP_INTERVAL = timedelta(seconds=15)

_OPEN = ("pending",)
_ANSWERED = ("approved", "declined")


def _aware(value: datetime) -> datetime:
    """``agent_control_command`` stores timestamptz; never hand it naive UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def answer_command_id(request_id: Any) -> str:
    """The ``command_id`` of the answer row for one item."""
    return f"answer:{request_id}"


def get_item(
    db: Session, *, request_id: Any, account_id: Any
) -> Optional[ApprovalRequest]:
    """One item of an account, or None (also for plain approvals)."""
    return (
        db.query(ApprovalRequest)
        .filter(
            ApprovalRequest.id == request_id,
            ApprovalRequest.account_id == account_id,
            ApprovalRequest.item_kind.isnot(None),
        )
        .one_or_none()
    )


def item_user_id(db: Session, row: ApprovalRequest) -> Optional[UUID]:
    """The user an item belongs to: the owner of the credential that filed it."""
    if row.api_key_id is None:
        return None
    return db.execute(
        select(ApiKey.user_id).where(ApiKey.id == row.api_key_id)
    ).scalar_one_or_none()


def set_item_fields(db: Session, *, request_id: Any, **fields: Any) -> None:
    """Write item columns on one row and commit."""
    if not fields:
        return
    db.execute(
        update(ApprovalRequest).where(ApprovalRequest.id == request_id).values(**fields)
    )
    db.commit()


def stamp_polled(db: Session, *, request_id: Any, now: datetime) -> bool:
    """Record a waiter's read, at most once per 15 s per item.

    A single conditional UPDATE, so concurrent readers cannot write twice in
    one interval. Returns True when this call wrote.
    """
    result = db.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.id == request_id,
            ApprovalRequest.item_kind.isnot(None),
            or_(
                ApprovalRequest.last_polled_at.is_(None),
                ApprovalRequest.last_polled_at <= now - POLL_STAMP_INTERVAL,
            ),
        )
        .values(last_polled_at=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return bool(getattr(result, "rowcount", 0))


def mark_picked_up(
    db: Session, *, row: ApprovalRequest, now: datetime
) -> ApprovalRequest:
    """Set ``picked_up_at`` once; later calls keep the first time."""
    if row.picked_up_at is None:
        row.picked_up_at = now
        db.execute(
            update(AgentControlCommand)
            .where(
                AgentControlCommand.account_id == row.account_id,
                AgentControlCommand.kind == ANSWER_KIND,
                AgentControlCommand.command_id == answer_command_id(row.id),
            )
            .values(status="acked", acked_at=_aware(now))
        )
        db.commit()
        db.refresh(row)
    return row


def _user_items(account_id: Any, user_id: Any) -> Any:
    return (
        select(ApprovalRequest)
        .join(ApiKey, ApiKey.id == ApprovalRequest.api_key_id)
        .where(
            ApprovalRequest.account_id == account_id,
            ApprovalRequest.item_kind.isnot(None),
            ApiKey.user_id == user_id,
        )
    )


def list_for_user(
    db: Session,
    *,
    account_id: Any,
    user_id: Any,
    status: Optional[str] = None,
    repo_key: Optional[str] = None,
    limit: int = 200,
) -> Sequence[ApprovalRequest]:
    """Open items and answered items nobody picked up, for one user.

    Args:
        db: Database session.
        account_id: The caller's account.
        user_id: The credential's user.
        status: ``open`` or ``answered`` to narrow the list.
        repo_key: Only items filed from this repository.
        limit: Row cap.

    Returns:
        Rows, soonest due first, then oldest.
    """
    open_clause: Any = ApprovalRequest.status.in_(_OPEN)
    answered_clause = and_(
        ApprovalRequest.status.in_(_ANSWERED),
        ApprovalRequest.picked_up_at.is_(None),
        ApprovalRequest.delivery_stale_at.is_(None),
    )
    if status == "open":
        clause: Any = open_clause
    elif status == "answered":
        clause = answered_clause
    else:
        clause = or_(open_clause, answered_clause)
    query = _user_items(account_id, user_id).where(clause)
    if repo_key:
        query = query.where(ApprovalRequest.repo_key == repo_key)
    query = query.order_by(
        ApprovalRequest.due_at.asc().nulls_last(), ApprovalRequest.requested_at
    ).limit(limit)
    return list(db.execute(query).scalars())


def count_open_for_session(db: Session, *, runtime_session_id: Any) -> int:
    """Open items one session has filed (a future per-session cap reads this)."""
    return int(
        db.execute(
            select(func.count())
            .select_from(ApprovalRequest)
            .where(
                ApprovalRequest.runtime_session_id == runtime_session_id,
                ApprovalRequest.item_kind.isnot(None),
                ApprovalRequest.status == "pending",
            )
        ).scalar_one()
    )


def due_for_user(
    db: Session, *, account_id: Any, user_id: Any, now: datetime
) -> Sequence[ApprovalRequest]:
    """The user's open items whose due date has passed."""
    query = _user_items(account_id, user_id).where(
        ApprovalRequest.status == "pending",
        ApprovalRequest.due_at.isnot(None),
        ApprovalRequest.due_at <= now,
    )
    return list(db.execute(query).scalars())


def upsert_answer_row(
    db: Session,
    *,
    row: ApprovalRequest,
    user_id: Optional[UUID],
    text: str,
    now: datetime,
    ttl: timedelta,
) -> AgentControlCommand:
    """Create or refresh the answer row for an answered item.

    One row per item; a correction rewrites it and makes it pending again.
    """
    command_id = answer_command_id(row.id)
    answer = (
        db.query(AgentControlCommand)
        .filter(
            AgentControlCommand.account_id == row.account_id,
            AgentControlCommand.command_id == command_id,
        )
        .one_or_none()
    )
    envelope = {
        "kind": "message",
        "role": "user",
        "messageId": command_id,
        "parts": [{"kind": "text", "text": text}],
        "metadata": {
            "preloop.ai/kind": "human_item_answer",
            "preloop.ai/approvalRequestId": str(row.id),
            "preloop.ai/userId": str(user_id) if user_id else None,
            "preloop.ai/repoKey": row.repo_key,
        },
    }
    if answer is None:
        answer = AgentControlCommand(
            account_id=row.account_id,
            command_id=command_id,
            kind=ANSWER_KIND,
            source="human_item",
        )
        db.add(answer)
    answer.envelope = envelope
    answer.body = text
    answer.status = "pending"
    answer.repo_key = row.repo_key
    answer.acked_at = None
    answer.expired_at = None
    answer.expires_at = _aware(now + ttl)
    db.commit()
    db.refresh(answer)
    return answer


def pending_answers(
    db: Session,
    *,
    account_id: Any,
    user_id: Any,
    repo_key: Optional[str],
    now: datetime,
    window: timedelta,
) -> list[tuple[ApprovalRequest, AgentControlCommand]]:
    """Answered items still to be picked up, with their answer rows.

    Every session of the user in the repository is offered them, whatever
    the answer row's own claim status, until ``picked_up_at`` is set. Rows
    answered more than ``window`` ago are flagged stale and stop.
    """
    query = (
        select(ApprovalRequest, AgentControlCommand)
        .join(ApiKey, ApiKey.id == ApprovalRequest.api_key_id)
        .join(
            AgentControlCommand,
            and_(
                AgentControlCommand.account_id == ApprovalRequest.account_id,
                AgentControlCommand.kind == ANSWER_KIND,
                AgentControlCommand.command_id
                == func.concat("answer:", cast(ApprovalRequest.id, String)),
            ),
        )
        .where(
            ApprovalRequest.account_id == account_id,
            ApprovalRequest.item_kind.isnot(None),
            ApprovalRequest.status.in_(_ANSWERED),
            ApprovalRequest.picked_up_at.is_(None),
            ApprovalRequest.delivery_stale_at.is_(None),
            ApiKey.user_id == user_id,
        )
        .order_by(ApprovalRequest.resolved_at)
    )
    # An item filed without a repository (an MCP call has none) is offered to
    # every session of the user; one with a repository only inside it.
    if repo_key is None:
        query = query.where(ApprovalRequest.repo_key.is_(None))
    else:
        query = query.where(
            or_(
                ApprovalRequest.repo_key == repo_key,
                ApprovalRequest.repo_key.is_(None),
            )
        )
    fresh: list[tuple[ApprovalRequest, AgentControlCommand]] = []
    stale: list[tuple[ApprovalRequest, AgentControlCommand]] = []
    for item, answer in db.execute(query).all():
        answered_at = item.resolved_at or item.requested_at
        (stale if answered_at <= now - window else fresh).append((item, answer))
    if stale:
        _mark_stale(db, stale, now)
    return fresh


def _mark_stale(
    db: Session,
    rows: Iterable[tuple[ApprovalRequest, AgentControlCommand]],
    now: datetime,
) -> None:
    for item, answer in rows:
        item.delivery_stale_at = now
        answer.status = "expired"
        answer.expired_at = _aware(now)
    db.commit()


def has_answer_row(db: Session, *, row: ApprovalRequest) -> bool:
    """True when an answer row exists for this item."""
    return bool(
        db.execute(
            select(
                exists().where(
                    AgentControlCommand.account_id == row.account_id,
                    AgentControlCommand.command_id == answer_command_id(row.id),
                )
            )
        ).scalar()
    )

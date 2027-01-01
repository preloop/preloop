"""Approval rows double as the wake outbox, including for late registrations."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from preloop.models import models
from preloop.models.crud.approval_workflow import MEMBER_RULE

Request = models.ApprovalRequest
MAX_ACTIVE = 50
MAX_ATTEMPTS = 4


@dataclass(frozen=True)
class Attempt:
    """One leased POST. The attempt number fences stale workers."""

    request_id: UUID
    number: int
    encrypted: str = field(repr=False)


def _account_allows(meta: dict[str, Any] | None) -> bool:
    """Apply the same account veto as managed session wake."""
    from preloop.services.subject_governance import get_account_governance_defaults

    return get_account_governance_defaults(meta).get("wake_after_approval") is not False


async def _original_allows(
    db: AsyncSession, account_id: UUID, workflow_type: str, marker: object
) -> bool:
    """Check the live source route behind a shared member destination."""
    if marker is None and workflow_type != MEMBER_RULE:
        return True
    if not isinstance(marker, dict):
        return False
    try:
        workflow_id = UUID(str(marker.get("workflow_id")))
    except ValueError:
        return False
    route = models.ApprovalWorkflow
    source = await db.scalar(
        select(route).where(
            route.id == workflow_id,
            route.account_id == account_id,
            route.workflow_type != MEMBER_RULE,
        )
    )
    return source is not None and source.wake_after_approval


async def allowed(db: AsyncSession, row: Request) -> bool:
    """Check both switches and the active cap under the replay account lock."""
    meta = await db.scalar(
        select(models.Account.meta_data).where(models.Account.id == row.account_id)
    )
    if not row.approval_workflow.wake_after_approval:
        return False
    if not _account_allows(meta):
        return False
    if not await _original_allows(
        db,
        row.account_id,
        row.approval_workflow.workflow_type,
        (row.rule_context or {}).get("member_decision"),
    ):
        return False
    full = await db.scalar(
        select(Request.id)
        .where(Request.account_id == row.account_id, Request.wake_next_at.is_not(None))
        .limit(1)
        .offset(MAX_ACTIVE - 1)
    )
    return full is None


async def register(db: AsyncSession, row: Request, encrypted: str) -> None:
    """Commit a subscription while holding the same lock as the decision."""
    row.wake_state = "registered"
    row.wake_url_encrypted = encrypted
    row.wake_attempts = 0
    row.wake_next_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()


async def claim(db: AsyncSession, limit: int) -> list[Attempt]:
    """Lease due rows and discard disabled or exhausted subscriptions."""
    now = datetime.now(UTC).replace(tzinfo=None)
    route = models.ApprovalWorkflow
    account = models.Account
    rows = await db.execute(
        select(
            Request.id,
            Request.wake_url_encrypted,
            Request.wake_attempts,
            route.workflow_config,
            account.meta_data,
            Request.account_id,
            route.workflow_type,
            Request.rule_context["member_decision"],
        )
        .join(route, route.id == Request.approval_workflow_id)
        .join(account, account.id == Request.account_id)
        .where(
            Request.wake_next_at <= now, text("approval_request.status <> 'pending'")
        )
        .order_by(Request.wake_next_at)
        .limit(limit)
        .with_for_update(of=Request, skip_locked=True)
    )
    attempts = []
    for key, encrypted, count, config, meta, account_id, kind, marker in rows:
        stmt = update(Request).where(Request.id == key)
        if (
            (config or {}).get("wake_after_approval") is False
            or not _account_allows(meta)
            or count >= MAX_ATTEMPTS
            or not await _original_allows(db, account_id, kind, marker)
        ):
            await db.execute(
                stmt.values(
                    wake_url_encrypted=None, wake_next_at=None, wake_state="failed"
                )
            )
            continue
        await db.execute(
            stmt.values(
                wake_attempts=count + 1,
                wake_next_at=now + timedelta(seconds=60),
                wake_state="sending",
            )
        )
        attempts.append(Attempt(key, count + 1, encrypted))
    await db.commit()
    return attempts


async def finish(db: AsyncSession, attempt: Attempt, delivered: bool) -> None:
    """Erase the URL on completion or schedule a bounded retry."""
    stmt = update(Request).where(
        Request.id == attempt.request_id,
        Request.wake_attempts == attempt.number,
        Request.wake_state == "sending",
    )
    if delivered or attempt.number >= MAX_ATTEMPTS:
        stmt = stmt.values(
            wake_state="delivered" if delivered else "failed",
            wake_url_encrypted=None,
            wake_next_at=None,
        )
    else:
        now = datetime.now(UTC).replace(tzinfo=None)
        stmt = stmt.values(
            wake_state="retrying",
            wake_next_at=now + timedelta(seconds=10**attempt.number),
        )
    await db.execute(stmt)
    await db.commit()

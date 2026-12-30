"""Account-scoped review queue and transactional policy decisions."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_audit_log, crud_user_role

Proposal = models.PolicyProposal


def audit(
    db: Session, row: models.PolicyProposal, event: str, actor: UUID | None = None
) -> None:
    """Record both principals without copying policy bodies into the log."""
    crud_audit_log.log_action(
        db,
        account_id=row.account_id,
        user_id=actor or UUID(row.proposer["user_id"]),
        action=f"policy_proposal_{event}",
        resource_type="policy_proposal",
        resource_id=str(row.id),
        status="failure"
        if event in {"apply_failed", "conflict", "denied"}
        else "success",
        details={
            "proposer": row.proposer,
            "decided_by": str(row.decided_by) if row.decided_by else None,
            "summary": row.review["summary"],
            "reason": row.review.get("reason"),
            "base": row.base_digest,
        },
        commit=False,
    )


def record_attempt(db: Session, account: UUID, actor: UUID, pid: UUID) -> None:
    """Audit blocked machine decisions without disclosing proposal existence."""
    row = fetch(db, account, pid)
    if row:
        audit(db, row, "denied", actor)
        db.commit()


def create(
    db: Session, *, replaces: models.PolicyProposal | None = None, **fields: Any
) -> models.PolicyProposal:
    """Publish the immutable document and its audit record together."""
    row = Proposal(**fields, notice_at=datetime.now(UTC))
    db.add(row)
    db.flush()
    if replaces is not None:
        # The proposer locked this row before revalidation. Retire a live
        # conflict together with its replacement and preserve prior decisions.
        replaces.review = {**replaces.review, "resubmitted_as": str(row.id)}
        if replaces.status == "conflict":
            replaces.status = "withdrawn"
            replaces.decided_by = UUID(row.proposer["user_id"])
            replaces.decided_at = datetime.now(UTC)
            replaces.notice_at = replaces.decided_at
            audit(db, replaces, "withdrawn")
    audit(db, row, "proposed")
    db.commit()
    return row


def expire(db: Session, account: UUID) -> None:
    """Materialize expired statuses on reads, even without a scheduler."""
    rows = db.scalars(
        select(Proposal)
        .where(
            Proposal.account_id == account,
            Proposal.status.in_(("pending", "conflict")),
            Proposal.expires_at <= datetime.now(UTC),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for row in rows:
        row.status = "expired"
        row.notice_at = datetime.now(UTC)
        audit(db, row, row.status)
    if rows:
        db.commit()


def fetch(
    db: Session,
    account: UUID,
    pid: UUID,
    *,
    authors: tuple[str, ...] | None = None,
    proposer_id: UUID | None = None,
    lock: bool = False,
) -> models.PolicyProposal | None:
    """Lock a single pending decision or read a credential's own proposal."""
    query = select(Proposal).where(Proposal.account_id == account, Proposal.id == pid)
    if proposer_id is not None:
        query = query.where(Proposal.proposer["user_id"].astext == str(proposer_id))
    if authors is not None:
        query = query.where(Proposal.author.in_(authors))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _decidable(reviewer: UUID) -> Any:
    """Match the independent-review checks used when applying and declining."""
    own = Proposal.proposer["user_id"].astext == str(reviewer)
    independent = (
        Proposal.review["bulk"].as_boolean().is_(True)
        | (Proposal.patch["tools"][1].is_not(None))
        | Proposal.patch.has_key("member_rule")
        | Proposal.patch.has_key("scoped_rule")
    )
    return (own & independent).is_not(True)


def page(
    db: Session,
    account: UUID,
    *,
    authors: tuple[str, ...] | None = None,
    proposer_id: UUID | None = None,
    offset: int = 0,
    limit: int = 50,
    reviewer: UUID | None = None,
    prefix: str = "",
) -> list[models.PolicyProposal]:
    """List the console queue or the caller's own history."""
    expire(db, account)
    query = select(Proposal).where(Proposal.account_id == account)
    if reviewer is not None:
        query = query.where(_decidable(reviewer))
    if prefix:
        # Use the UUID index and allow prefixes with or without separators.
        query = query.where(
            Proposal.id.between(
                UUID(prefix.ljust(32, "0")), UUID(prefix.ljust(32, "f"))
            )
        )
    if proposer_id is not None:
        query = query.where(Proposal.proposer["user_id"].astext == str(proposer_id))
    if authors is not None:
        query = query.where(Proposal.author.in_(authors))
    else:
        visible = Proposal.status.in_(("pending", "conflict"))
        if proposer_id is not None:
            # Keep requested updates in the proposer's list until replaced
            # or expired, without returning them to the reviewer queue.
            visible = visible | (
                (Proposal.status == "declined")
                & Proposal.review["update_requested"].as_boolean().is_(True)
                & Proposal.review["resubmitted_as"].astext.is_(None)
            )
        query = query.where(visible, Proposal.expires_at > datetime.now(UTC))
    return list(
        db.scalars(
            query.order_by(Proposal.created_at.desc(), Proposal.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )


def count_waiting(db: Session, account: UUID, reviewer: UUID) -> int:
    """Count the reviews the console lists, without reading or changing one."""
    return int(
        db.scalar(
            select(func.count(Proposal.id)).where(
                _decidable(reviewer),
                Proposal.account_id == account,
                Proposal.status.in_(("pending", "conflict")),
                Proposal.expires_at > datetime.now(UTC),
            )
        )
        or 0
    )


def lock_policy(db: Session, account: UUID) -> None:
    """Serialize reviews and hold existing policy rows through the final write.

    Parent locks also interlock with foreign-key checks on new child rows.
    Refresh the identity map before re-exporting the reviewed base.
    """
    db.execute(
        select(models.Account.id)
        .where(models.Account.id == account)
        .with_for_update(nowait=True)
    )
    for model in (
        models.MCPServer,
        models.ApprovalWorkflow,
        models.ToolConfiguration,
        models.ToolAccessRule,
        models.ToolSet,
        models.AccessRule,
    ):
        db.execute(
            select(model.id)
            .where(model.account_id == account)
            .order_by(model.id)
            .with_for_update(nowait=True)
        ).all()
    for share in (models.ResourceShare, models.ResourceShareRecipient):
        db.execute(
            select(share.id)
            .where(share.owner_account_id == account)
            .order_by(share.id)
            .with_for_update(nowait=True)
        ).all()
    sets = select(models.ToolSet.id).where(models.ToolSet.account_id == account)
    for child in (models.ToolSetMember, models.ToolSetRule):
        db.execute(
            select(child.id)
            .where(child.tool_set_id.in_(sets))
            .with_for_update(nowait=True)
        ).all()
    db.expire_all()


def finish(
    db: Session, row: models.PolicyProposal, status: str, actor: UUID | None
) -> None:
    """Commit a decision atomically with the policy and audit record."""
    row.status = status
    row.decided_by = actor
    row.decided_at = datetime.now(UTC)
    row.notice_at = row.decided_at
    audit(db, row, status, actor)
    db.commit()


def fail_import(db: Session, row: models.PolicyProposal, actor: UUID) -> None:
    """Roll back partial writes before auditing a failed human attempt."""
    db.rollback()
    audit(db, row, "apply_failed", actor)
    db.commit()


def is_owner(db: Session, account: models.Account, user: models.User) -> bool:
    """Match the owner requirement for reviewing a personal rule."""
    return user.id == account.primary_user_id or any(
        role.is_system_role
        and role.name == "owner"
        and role.account_id in (None, account.id)
        for role in crud_user_role.get_user_roles(db, user_id=user.id)
    )


def still_pending(db: Session, account: UUID, pid: UUID) -> bool:
    """Check for a decision made while delivering to another recipient."""
    return (
        db.scalar(
            select(Proposal.id).where(
                Proposal.id == pid,
                Proposal.account_id == account,
                Proposal.status == "pending",
                Proposal.expires_at > datetime.now(UTC),
            )
        )
        is not None
    )


def due_notice(db: Session, now: datetime) -> models.PolicyProposal | None:
    """Lock one due proposal without waiting on a decision or another replica."""
    return db.scalar(
        select(Proposal)
        .where(Proposal.notice_at <= now)
        .order_by(Proposal.notice_at)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )


def receipt_statuses(
    db: Session, account: UUID, pending: dict[str, dict[str, str]]
) -> dict[str, str]:
    """Look up only this proposal's outstanding outbox primary keys."""
    result = {}
    for model in (models.ChatWork, models.WebhookDelivery, models.NotificationDelivery):
        ids = [
            UUID(key)
            for key, item in pending.items()
            if (item["channel"] == "webhook") == (model is models.WebhookDelivery)
            and (item["channel"] in {"email", "push"})
            == (model is models.NotificationDelivery)
        ]
        if ids and model is models.NotificationDelivery:
            for key, state, due in db.execute(
                select(model.id, model.state, model.due).where(
                    model.account_id == account, model.id.in_(ids)
                )
            ):
                result[str(key)] = (
                    "pending"
                    if due
                    else {"sent": "delivered", "skipped": "cancelled"}.get(state, state)
                )
        elif ids:
            result.update(
                {
                    str(key): status
                    for key, status in db.execute(
                        select(model.id, model.status).where(
                            model.account_id == account, model.id.in_(ids)
                        )
                    )
                }
            )
    return result


def audit_delivery(
    db: Session,
    row: models.PolicyProposal,
    phase: str,
    channel: str,
    sent: int,
    failed: int,
) -> None:
    """Record transport outcomes without destinations, policy text or credentials."""
    event = "notification" if channel else "no_reviewer_notified"
    crud_audit_log.log_action(
        db,
        account_id=row.account_id,
        user_id=UUID(row.proposer["user_id"]),
        action=f"policy_proposal_{event}",
        resource_type="policy_proposal",
        resource_id=str(row.id),
        status="success" if sent and not failed else "failure",
        details=dict(phase=phase, channel=channel, sent=sent, failed=failed),
        commit=False,
    )

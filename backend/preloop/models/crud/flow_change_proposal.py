"""Scoped, insert-only persistence for flow change reviews."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models


def get_proposal(
    db: Session,
    *,
    account_id: UUID,
    project_id: UUID | None,
    flow_id: UUID,
    digest: str,
) -> models.FlowChangeProposal | None:
    """Read the digest only inside its exact target scope."""
    return db.scalar(
        select(models.FlowChangeProposal).filter_by(
            account_id=account_id, project_id=project_id, flow_id=flow_id, digest=digest
        )
    )


def store_proposal(
    db: Session,
    *,
    account_id: UUID,
    project_id: UUID | None,
    flow_id: UUID,
    digest: str,
    document: str,
    proposer_flow_id: UUID,
    proposer_execution_id: UUID,
) -> bool:
    """Commit once per canonical document, including concurrent submissions."""
    db.execute(
        insert(models.FlowChangeProposal)
        .values(
            account_id=account_id,
            project_id=project_id,
            flow_id=flow_id,
            digest=digest,
            document=document,
            proposer_flow_id=proposer_flow_id,
            proposer_execution_id=proposer_execution_id,
        )
        .on_conflict_do_nothing(index_elements=["digest"])
    )
    row = get_proposal(
        db, account_id=account_id, project_id=project_id, flow_id=flow_id, digest=digest
    )
    if row is None or row.document != document:
        return False
    db.commit()
    return True


def count_for_run(db: Session, account_id: UUID, execution_id: UUID) -> int:
    """Count distinct proposals under the proposing flow's lock."""
    proposal = models.FlowChangeProposal
    return (
        db.scalar(
            select(func.count())
            .select_from(proposal)
            .where(
                proposal.account_id == account_id,
                proposal.proposer_execution_id == execution_id,
            )
        )
        or 0
    )


def list_reviews(
    db: Session,
    *,
    account_id: UUID,
    proposer_flow_id: UUID | None = None,
    status: str | None = None,
    after: UUID | None = None,
    limit: int = 25,
) -> list[models.FlowChangeProposal]:
    """Page decisions without crossing account or author boundaries."""
    proposal = models.FlowChangeProposal
    query = select(proposal).where(proposal.account_id == account_id)
    if status:
        query = query.where(proposal.status == status)
    if proposer_flow_id:
        query = query.where(proposal.proposer_flow_id == proposer_flow_id)
    if after:
        anchor = (
            select(proposal.created_at, proposal.id)
            .where(proposal.account_id == account_id, proposal.id == after)
            .scalar_subquery()
        )
        query = query.where(tuple_(proposal.created_at, proposal.id) < anchor)
    return list(
        db.scalars(
            query.order_by(proposal.created_at.desc(), proposal.id.desc()).limit(limit)
        )
    )


def by_digest(
    db: Session, *, account_id: UUID, digest: str, lock: bool = False
) -> models.FlowChangeProposal | None:
    """Optionally serialize decisions on the exact immutable document."""
    query = select(models.FlowChangeProposal).filter_by(
        account_id=account_id, digest=digest
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def record_decision(
    db: Session,
    *,
    row: models.FlowChangeProposal,
    user: models.User,
    status: str,
    note: str,
    now: datetime,
    revision: int | None,
) -> None:
    """Commit revision, decision and audit entry as one transaction."""
    from preloop.models.crud import crud_audit_log

    row.status = status
    row.note = note
    row.decided_by = user.id
    row.decided_at = now
    row.applied_revision = revision
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action="flow_change_" + status,
        resource_type="flow_change_proposal",
        resource_id=row.digest,
        status="success",
        details={"flow_id": str(row.flow_id), "revision": revision, "note": note},
        commit=False,
    )
    db.commit()

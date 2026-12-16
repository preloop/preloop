"""Scoped, insert-only persistence for flow change reviews."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, cast, func, or_, select, true, tuple_
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_decisions import visible_ids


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


@dataclass(frozen=True)
class ReviewFilter:
    """One authorized queue predicate shared across all projections."""

    status: str | None = None
    flow_id: UUID | None = None
    since: datetime | None = None
    search: str = ""

    def predicates(self) -> list[Any]:
        """Only search the proposal's public summary and the target name."""
        row = models.FlowChangeProposal
        clauses: list[Any] = []
        if self.status:
            clauses.append(
                row.status == ("applied" if self.status == "accepted" else self.status)
            )
        if self.flow_id:
            clauses.append(row.flow_id == self.flow_id)
        if self.since:
            clauses.append(row.created_at >= self.since)
        if term := self.search.strip():
            reason = cast(row.document, JSONB)["reason"].astext
            clauses.append(
                or_(
                    models.Flow.name.icontains(term, autoescape=True),
                    reason.icontains(term, autoescape=True),
                )
            )
        return clauses


def _reviews(
    db: Session, user: models.User
) -> Select[models.FlowChangeProposal, Any, Any]:
    """Restrict both the source and the destination before slicing the queue."""
    row = models.FlowChangeProposal
    flow = models.Flow
    ids = visible_ids(db, user)
    return (
        select(row, flow.name, flow.config_revision)
        .join(flow, flow.id == row.flow_id)
        .where(
            row.account_id == user.account_id,
            row.flow_id.in_(ids),
            or_(row.proposer_flow_id.is_(None), row.proposer_flow_id.in_(ids)),
        )
    )


def visible_review(
    db: Session, user: models.User, digest: str
) -> models.FlowChangeProposal | None:
    """Read one digest within the very same scope as its count."""
    row: models.FlowChangeProposal | None = db.scalar(
        _reviews(db, user).where(models.FlowChangeProposal.digest == digest)
    )
    return row


def source_revision(db: Session, row: models.FlowChangeProposal) -> int | None:
    """Return only the revision recorded by the visible proposing run."""
    run = models.FlowExecution
    return db.scalar(
        select(run.flow_revision).where(
            run.id == row.proposer_execution_id, run.flow_id == row.proposer_flow_id
        )
    )


def review_counts(
    db: Session, user: models.User, filters: ReviewFilter
) -> dict[str, int]:
    """Count matching proposals and targets without loading the documents."""
    row = models.FlowChangeProposal
    matches = and_(true(), *filters.predicates())
    targets = func.count(func.distinct(row.flow_id))
    counts = db.execute(
        _reviews(db, user).with_only_columns(
            func.count().label("total"),
            func.count().filter(matches).label("matched"),
            func.count().filter(matches, row.status == "pending").label("pending"),
            targets.label("targets"),
            targets.filter(matches).label("matched_targets"),
        )
    ).one()
    return dict(counts._mapping)


def review_page(
    db: Session,
    user: models.User,
    filters: ReviewFilter,
    *,
    after: UUID | None,
    limit: int,
    order: str = "newest",
) -> list[Any]:
    """Seek within the filtered queue using a unique tie breaker."""
    row = models.FlowChangeProposal
    query = _reviews(db, user).where(*filters.predicates())
    keys: list[Any] = [row.created_at, row.id]
    if order == "pending":
        keys.insert(0, row.status == "pending")
    if order == "flow":
        keys.insert(0, func.lower(models.Flow.name))
    asc = order in ("oldest", "flow")
    if after:
        anchor = query.with_only_columns(*keys).where(row.id == after).scalar_subquery()
        query = query.where(tuple_(*keys) > anchor if asc else tuple_(*keys) < anchor)
    return list(
        db.execute(
            query.order_by(*(k.asc() if asc else k.desc() for k in keys)).limit(limit)
        )
    )


def target_page(
    db: Session,
    user: models.User,
    filters: ReviewFilter,
    *,
    after: UUID | None,
    limit: int,
) -> list[Any]:
    """Page grouped targets with pending counts for this exact search."""
    row = models.FlowChangeProposal
    flow = models.Flow
    name = func.lower(flow.name)
    query: Select[Any, Any, Any, Any] = (
        _reviews(db, user)
        .where(*filters.predicates())
        .with_only_columns(
            flow.id,
            flow.name,
            func.count().label("matched"),
            func.count().filter(row.status == "pending").label("pending"),
        )
        .group_by(flow.id, flow.name)
    )
    if after:
        anchor = (
            query.with_only_columns(name, flow.id)
            .where(flow.id == after)
            .scalar_subquery()
        )
        query = query.where(tuple_(name, flow.id) > anchor)
    return list(db.execute(query.order_by(name, flow.id).limit(limit)))

"""Private proposal storage. All caller reads require the exact membership."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import literal, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models

Proposal = models.Contribution


def save(db: Session, row: models.Contribution) -> None:
    """Flush without separating consent, quota and result transactions."""
    db.add(row)
    db.flush()


def get(
    db: Session, request_id: UUID, user: models.User, *, lock: bool = False
) -> models.Contribution | None:
    """Hide other people's drafts and submissions, including across accounts."""
    query = select(Proposal).filter_by(
        id=request_id, user_id=user.id, account_id=user.account_id
    )
    if lock:
        query = query.with_for_update()
    return db.scalar(query.execution_options(populate_existing=True))


def by_operation(db: Session, request_id: UUID) -> models.Contribution | None:
    """Internal locked read for an authenticated receipt or admitted work only."""
    return db.scalar(
        select(Proposal)
        .filter_by(id=request_id)
        .where(Proposal.confirmed_at.is_not(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def latest(db: Session, thread: models.FlowConversation) -> models.Contribution | None:
    """Refresh the latest accepted operation in a private conversation."""
    return db.scalar(
        select(Proposal)
        .filter_by(
            account_id=thread.account_id,
            user_id=thread.owner_user_id,
            conversation_id=thread.id,
        )
        .where(Proposal.confirmed_at.is_not(None))
        .order_by(Proposal.confirmed_at.desc(), Proposal.id.desc())
        .limit(1)
    )


def saved(db: Session, thread: models.FlowConversation) -> UUID | None:
    """Find a private draft without projecting any draft text into the transcript."""
    return db.scalar(
        select(Proposal.id)
        .filter_by(
            account_id=thread.account_id,
            user_id=thread.owner_user_id,
            conversation_id=thread.id,
            status="draft",
        )
        .order_by(Proposal.updated_at.desc(), Proposal.id.desc())
        .limit(1)
    )


def previous(db: Session, row: models.Contribution) -> UUID | None:
    """Keyset navigation through earlier receipts, one detail at a time."""
    if row.confirmed_at is None:
        return None
    return db.scalar(
        select(Proposal.id)
        .filter_by(
            account_id=row.account_id,
            user_id=row.user_id,
            conversation_id=row.conversation_id,
        )
        .where(
            tuple_(Proposal.confirmed_at, Proposal.id)
            < tuple_(literal(row.confirmed_at), literal(row.id))
        )
        .order_by(Proposal.confirmed_at.desc(), Proposal.id.desc())
        .limit(1)
    )


def notices(
    db: Session, user: models.User, flow_id: UUID, limit: int
) -> Sequence[models.Contribution]:
    """Select only verified milestones on conversations still owned by the user."""
    thread = models.FlowConversation
    return db.scalars(
        select(Proposal)
        .join(thread, thread.id == Proposal.conversation_id)
        .where(
            Proposal.account_id == user.account_id,
            Proposal.user_id == user.id,
            thread.account_id == user.account_id,
            thread.owner_user_id == user.id,
            thread.flow_id == flow_id,
            Proposal.result.has_key("notices"),
        )
        .order_by(Proposal.updated_at.desc(), Proposal.id)
        .limit(limit)
    ).all()


OBSERVABLE = (
    "publication_pending",
    "opened",
    "closed",
    "declined",
    "merged",
    "released",
    "available",
)


def observations(db: Session, after: UUID | None, limit: int) -> Sequence[UUID]:
    """Walk signed operations in bounded primary-key pages, including rollbacks."""
    query = select(Proposal.id).where(
        Proposal.confirmed_at.is_not(None), Proposal.status.in_(OBSERVABLE)
    )
    if after is not None:
        query = query.where(Proposal.id > after)
    return db.scalars(query.order_by(Proposal.id).limit(limit)).all()

"""Private proposal storage. All caller reads require the exact membership."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, literal, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.contribution import WATCHED

Proposal = models.Contribution


def _moment(value: Any) -> datetime | None:
    """Read a moment recorded in a result, or None."""
    try:
        read = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return read if read.tzinfo else read.replace(tzinfo=UTC)


def save(db: Session, row: models.Contribution) -> None:
    """Flush without separating consent and result transactions.

    The two moments a person's limits are counted over are copied from the
    result into their own columns, where an index bounds the count.
    """
    result = row.result or {}
    row.published_at = _moment(result.get("published_at"))
    row.run_at = _moment(result.get("run_at"))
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


# A pull request that is being prepared, waits for the person or is public.
OPEN_PULL = (
    "confirmed",
    "running",
    "change_ready",
    "authorizing",
    "publication_pending",
    "opened",
)
# More rows than this waiting for a code at once is not one person.
MAX_WAITING = 50


def _naive(moment: datetime) -> datetime:
    """Bring a moment to the form the two row timestamps are stored in."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def issues_published(
    db: Session, user: models.User, since: datetime, skip: UUID | None = None
) -> int:
    """Count the issues a person published after a moment.

    A statement over the window, bounded by ``ix_contribution_published``:
    how many drafts the person made in between does not matter.
    """
    query = (
        select(func.count())
        .select_from(Proposal)
        .filter_by(account_id=user.account_id, user_id=user.id)
        .where(Proposal.published_at > since, Proposal.review["kind"].astext == "issue")
    )
    if skip is not None:
        query = query.where(Proposal.id != skip)
    return int(db.scalar(query) or 0)


def runs_started(
    db: Session, user: models.User, since: datetime, skip: UUID | None = None
) -> int:
    """Count the runs a person started after a moment.

    Bounded by ``ix_contribution_run``.
    """
    query = (
        select(func.count())
        .select_from(Proposal)
        .filter_by(account_id=user.account_id, user_id=user.id)
        .where(Proposal.run_at > since)
    )
    if skip is not None:
        query = query.where(Proposal.id != skip)
    return int(db.scalar(query) or 0)


def waiting(
    db: Session, user: models.User, since: datetime
) -> Sequence[models.Contribution]:
    """Read what a person approved recently and GitHub still waits for.

    Bounded by the owner index and the time range: a code lives minutes.
    """
    return db.scalars(
        select(Proposal)
        .filter_by(account_id=user.account_id, user_id=user.id, status="authorizing")
        .where(Proposal.updated_at >= _naive(since))
        .order_by(Proposal.updated_at.desc())
        .limit(MAX_WAITING)
    ).all()


def drafts_started(db: Session, user: models.User, since: datetime) -> int:
    """Count the drafts a person or their agent started after a moment.

    Bounded by the owner index: a row made in the window changed in it.
    """
    return int(
        db.scalar(
            select(func.count())
            .select_from(Proposal)
            .filter_by(account_id=user.account_id, user_id=user.id)
            .where(
                Proposal.updated_at >= _naive(since),
                Proposal.created_at >= _naive(since),
            )
        )
        or 0
    )


def last_identity(db: Session, user: models.User) -> tuple[int, str] | None:
    """Return the GitHub account a person last published under, if any.

    The first match on ``ix_contribution_published``.
    """
    result = db.scalar(
        select(Proposal.result)
        .filter_by(account_id=user.account_id, user_id=user.id)
        .where(Proposal.published_at.is_not(None))
        .order_by(Proposal.published_at.desc())
        .limit(1)
    )
    if not isinstance(result, dict):
        return None
    try:
        return int(result["github_id"]), str(result["login"])
    except (KeyError, TypeError, ValueError):
        return None


def open_pull(db: Session, user: models.User, skip: UUID | None = None) -> UUID | None:
    """Find a pull request this person has in progress or open, if any."""
    query = (
        select(Proposal.id)
        .filter_by(account_id=user.account_id, user_id=user.id)
        .where(
            Proposal.status.in_(OPEN_PULL),
            Proposal.review["kind"].astext == "pull",
        )
    )
    if skip is not None:
        query = query.where(Proposal.id != skip)
    return db.scalar(query.limit(1))


# Names read of one kind. More than this is a list nobody reviews by hand.
MAX_NAMES = 1000


def account_names(db: Session, account_id: UUID) -> dict[str, str]:
    """Collect what the account calls its things, for a local comparison.

    Args:
        db: Session to read with.
        account_id: The account whose names are read.

    Returns:
        The kind of thing each name belongs to, by name. Never sent anywhere.
    """
    tracker, organization, project = (
        models.Tracker,
        models.Organization,
        models.Project,
    )
    flow, member, server = models.Flow, models.User, models.MCPServer
    names: dict[str, str] = {}

    def add(kind: str, query: Any) -> None:
        for row in db.execute(query.limit(MAX_NAMES)):
            for value in row:
                if value and str(value).strip():
                    names.setdefault(str(value).strip(), kind)

    add(
        "A repository or project in your account",
        select(project.name, project.slug)
        .join(organization, organization.id == project.organization_id)
        .join(tracker, tracker.id == organization.tracker_id)
        .where(tracker.account_id == account_id, tracker.is_deleted.is_(False)),
    )
    add(
        "An organization in a tracker",
        select(organization.name)
        .join(tracker, tracker.id == organization.tracker_id)
        .where(tracker.account_id == account_id, tracker.is_deleted.is_(False)),
    )
    add(
        "A tracker in your account",
        select(tracker.name).where(
            tracker.account_id == account_id, tracker.is_deleted.is_(False)
        ),
    )
    add(
        "A flow in your account",
        select(flow.name).where(
            flow.account_id == account_id, flow.builtin_agent.is_(False)
        ),
    )
    add(
        "An agent in your account",
        select(models.ManagedAgent.display_name).where(
            models.ManagedAgent.account_id == account_id
        ),
    )
    add(
        "A server in your account",
        select(server.name).where(server.account_id == account_id),
    )
    for url in db.scalars(
        select(server.url).where(server.account_id == account_id).limit(MAX_NAMES)
    ):
        if host := urlsplit(str(url or "")).hostname:
            names.setdefault(host, "A server address in your account")
    add(
        "A person in your account",
        select(member.full_name, member.username).where(
            member.account_id == account_id
        ),
    )
    return names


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
    """Walk signed operations in bounded primary-key pages, including rollbacks.

    A change that waits for its second approval, and anything that waits for
    the person's code on GitHub, is walked too: its files are discarded when
    nobody approved or published them in time, and a code nobody entered
    stops holding the row. So is a run that was approved and never started
    or never came back. ``ix_contribution_watched`` holds exactly these rows,
    so a pass costs what it finds and nothing on a table of drafts.
    """
    query = select(Proposal.id).where(
        Proposal.confirmed_at.is_not(None), Proposal.status.in_(WATCHED)
    )
    if after is not None:
        query = query.where(Proposal.id > after)
    return db.scalars(query.order_by(Proposal.id).limit(limit)).all()

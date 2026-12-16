"""Atomic New flow requests and scoped picker reads."""

from typing import Any
from uuid import UUID

from sqlalchemy import Select, case, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased, load_only

from preloop.models import models
from preloop.models.crud.tracker import visible_projects
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable, get_authorizer


def receipt(
    db: Session, user: models.User, request_id: UUID
) -> models.FlowCreation | None:
    """Read the request in its original account and caller scope."""
    return (
        db.query(models.FlowCreation)
        .filter_by(account_id=user.account_id, user_id=user.id, request_id=request_id)
        .populate_existing()
        .one_or_none()
    )


def reserve(
    db: Session, user: models.User, request_id: UUID, digest: str
) -> tuple[models.FlowCreation, bool]:
    """Claim the request in the flow transaction, waiting out concurrent inserts.

    Returns:
        The caller's receipt and whether this transaction must fill it in.
    """
    inserted = db.execute(
        insert(models.FlowCreation)
        .values(
            account_id=user.account_id,
            user_id=user.id,
            request_id=request_id,
            digest=digest,
        )
        .on_conflict_do_nothing(constraint="uq_flow_creation_request")
        .returning(models.FlowCreation.id)
    ).scalar_one_or_none()
    row = receipt(db, user, request_id)
    if row is None:
        raise LookupError("Creation receipt unavailable")
    return row, inserted is not None


def presets(
    db: Session, user: models.User, search: str, offset: int, count_only: bool
) -> int | list[models.Flow]:
    """Apply optional row authorization before counting or slicing the catalogue."""
    from preloop.flow_presets import PRESET_SLUGS_BY_NAME

    f = models.Flow
    query = db.query(f).filter(
        f.is_preset, or_(f.account_id == user.account_id, f.account_id.is_(None))
    )
    # Match the existing picker: a visible account copy replaces its original.
    copies = aliased(f)
    copied: Select[tuple[UUID]] | list[UUID]
    if get_authorizer() is None:
        copied = select(copies.source_preset_id).where(
            copies.is_preset,
            copies.account_id == user.account_id,
            copies.source_preset_id.is_not(None),
        )
    else:
        account_rows = query.filter(
            f.account_id == user.account_id, f.source_preset_id.is_not(None)
        ).all()
        copied = [
            row.source_preset_id
            for row in filter_viewable(db, user, VISIBLE_FLOW, account_rows)
        ]
    query = query.filter(or_(f.account_id.is_not(None), f.id.not_in(copied)))
    suggestions = {
        "pull-request-reviewer": "review every pull request",
        "daily-ci-qa-review": "ci triage qa review",
        "weekly-flow-review": "metafactory",
    }
    promoted = {
        name: list(suggestions).index(slug)
        for name, slug in PRESET_SLUGS_BY_NAME.items()
        if slug in suggestions
    }
    if search:
        aliases = [
            name
            for name in promoted
            if search.casefold() in suggestions[PRESET_SLUGS_BY_NAME[name]]
        ]
        query = query.filter(
            or_(
                f.name.icontains(search, autoescape=True),
                f.description.icontains(search, autoescape=True),
                f.name.in_(aliases),
            )
        )
    if get_authorizer() is None and count_only:
        return query.count()
    fields: tuple[Any, ...] = (
        f.id,
        f.name,
        f.account_id,
        f.source_preset_id,
        f.description,
        f.icon,
        f.trigger_event_source,
        f.trigger_event_types,
        f.allowed_mcp_tools,
        f.git_clone_config,
        f.agent_type,
        f.is_enabled,
    )
    query = query.options(load_only(*fields)).order_by(
        case(promoted, value=f.name, else_=3) if promoted else f.name,
        f.name,
        f.account_id.is_(None),
        f.id,
    )
    if get_authorizer() is None:
        return list(query.offset(offset).limit(50))
    rows = list(filter_viewable(db, user, VISIBLE_FLOW, query.all()))
    return len(rows) if count_only else rows[offset : offset + 50]


def projects(
    db: Session,
    user: models.User,
    tracker_id: UUID,
    org_id: UUID | None,
    *,
    search: str = "",
    offset: int = 0,
    count_only: bool = False,
    ids: list[UUID] | None = None,
) -> int | list[models.Project]:
    """Use exactly the same inclusion and exclusion rules on selection and save."""
    p = models.Project
    query = visible_projects(db, user.account_id).filter(
        models.Tracker.id == tracker_id
    )
    if org_id is not None:
        query = query.filter(p.organization_id == org_id)
    if ids is not None:
        return list(query.filter(p.id.in_(ids)).order_by(p.id))
    if search:
        query = query.filter(
            or_(
                p.name.icontains(search, autoescape=True),
                p.slug.icontains(search, autoescape=True),
            )
        )
    if count_only:
        return query.count()
    return list(query.order_by(p.name, p.id).offset(offset).limit(50))


def chat_ready(db: Session, account_id: UUID) -> bool:
    """Check for an enabled chat connection without returning workspace data."""
    return (
        db.query(models.ChatConnection.id)
        .filter_by(account_id=account_id, enabled=True)
        .first()
        is not None
    )


def alias_taken(db: Session, account_id: UUID, alias: str) -> bool:
    """Check alias uniqueness without returning a possibly hidden flow."""
    return (
        db.query(models.Flow.id)
        .filter_by(account_id=account_id, chat_alias=alias)
        .first()
        is not None
    )


def originals(
    db: Session, user: models.User, rows: list[models.Flow]
) -> dict[UUID, models.Flow]:
    """Get visible sources for the current page of account copies only."""
    ids = {row.source_preset_id for row in rows if row.source_preset_id}
    if not ids:
        return {}
    fields: tuple[Any, ...] = (models.Flow.id, models.Flow.name, models.Flow.account_id)
    query = (
        db.query(models.Flow)
        .options(load_only(*fields))
        .filter(
            models.Flow.is_preset,
            models.Flow.account_id.is_(None),
            models.Flow.id.in_(ids),
        )
    )
    return {row.id: row for row in filter_viewable(db, user, VISIBLE_FLOW, query.all())}


def connected_kinds(db: Session, account_id: UUID) -> set[str]:
    """Return only providers with a usable connection and a visible project."""
    t = models.Tracker
    rows = (
        visible_projects(db, account_id)
        .with_entities(t.tracker_type)
        .filter(t.is_valid)
        .distinct()
    )
    return {str(getattr(kind, "value", kind)) for (kind,) in rows}

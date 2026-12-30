"""Batched identity and family reads for choosing runtime sessions."""

from datetime import UTC, datetime
from typing import Any, Sequence
from uuid import UUID

from sqlalchemy import String, and_, case, cast, false, func, or_, select, true, union
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import among, ordinary_session_id
from preloop.models.crud.runtime_session_activity import (
    sessions_with_withheld_prompt,
    text_withheld,
)
from preloop.models.crud.session_supervision import _owned_sessions

OPENING_PROMPT_SEARCH_LIMIT = 500


def opening_prompt(candidates: Any, since: datetime | None) -> Any:
    """Select the earliest captured user request without loading its transcript.

    A withheld first prompt gives nothing: neither a later prompt nor a copy of
    its text may take its place.
    """
    activity = models.RuntimeSessionActivity
    transcript = (
        select(
            case(
                (
                    and_(
                        ~text_withheld(),
                        activity.timestamp >= since if since else true(),
                    ),
                    func.substr(activity.summary, 1, 1000),
                )
            )
        )
        .where(
            activity.account_id == candidates.c.account_id,
            activity.runtime_session_id == candidates.c.id,
            activity.activity_type == "transcript_message",
            activity.metadata_["role"].astext == "user",
            activity.summary.isnot(None),
        )
        .order_by(activity.timestamp, activity.id)
        .limit(1)
        .correlate(candidates)
        .scalar_subquery()
    )

    document = models.SessionSearchDocument
    captured = (
        select(
            case(
                (document.occurred_at >= since, func.substr(document.content, 1, 1000)),
                else_=None,
            )
            if since
            else func.substr(document.content, 1, 1000)
        )
        .where(
            document.account_id == candidates.c.account_id,
            document.runtime_session_id == candidates.c.id,
            document.role == "user",
            document.chunk_index == 0,
            document.redaction_state.in_(("clear", "redacted")),
            candidates.c.id.notin_(
                sessions_with_withheld_prompt(select(candidates.c.id).correlate(None))
            ),
        )
        .order_by(document.occurred_at, document.id)
        .limit(1)
        .correlate(candidates)
        .scalar_subquery()
    )
    return func.coalesce(transcript, captured)


def matching_opening_prompt_ids(
    db: Session, *, session_query: Any, query: str, since: datetime | None
) -> list[Any]:
    """Probe the opening-prompt indexes once for each of the newest eligible rows."""
    session = models.RuntimeSession
    candidates = (
        session_query.with_entities(session.id, session.account_id)
        .order_by(session.started_at.desc(), session.id.desc())
        .limit(OPENING_PROMPT_SEARCH_LIMIT)
        .subquery()
    )
    # Use the bounded relation itself for correlation. Using the base table
    # here would repeat a transcript probe for every session on every sort.
    prompt = opening_prompt(candidates, since)
    return list(
        db.scalars(
            select(candidates.c.id).where(
                prompt.icontains(" ".join(query.split()), autoescape=True)
            )
        )
    )


def identity_match(
    query: str, *, prompt_ids: Sequence[Any], session: Any = models.RuntimeSession
) -> Any:
    """Match literal identity text and either session id by prefix."""
    escaped = " ".join(query.strip().split()).replace("\\", "\\\\")
    escaped = escaped.replace("%", "\\%").replace("_", "\\_")
    contains, prefix = f"%{escaped}%", f"{escaped}%"
    return or_(
        *(
            column.ilike(contains, escape="\\")
            for column in (
                session.title,
                session.alias,
                session.cwd,
                session.runtime_principal_name,
                session.session_source_type,
            )
        ),
        session.id.in_(prompt_ids),
        cast(session.id, String).ilike(prefix, escape="\\"),
        session.session_reference.ilike(prefix, escape="\\"),
        session.session_source_id.ilike(prefix, escape="\\"),
        func.split_part(session.session_source_id, ":", 2).ilike(prefix, escape="\\"),
    )


def opening_prompts(
    db: Session,
    *,
    account_id: str,
    session_ids: Sequence[str],
    since: datetime | None = None,
) -> dict[str, str]:
    """Probe the first transcript per session, then documents for missing IDs."""
    if not session_ids:
        return {}

    def requested(ids: Sequence[str]) -> Any:
        """Expose a batch of unique keys for correlated index probes."""
        keys = [UUID(str(key)) for key in dict.fromkeys(ids)]
        return select(func.unnest(cast(keys, ARRAY(PG_UUID()))).label("id")).subquery()

    sessions = requested(session_ids)
    activity = models.RuntimeSessionActivity
    transcript = (
        select(
            # A withheld first prompt still counts: a later one is not the first.
            case((~text_withheld(), func.substr(activity.summary, 1, 1000))).label(
                "prompt"
            ),
            activity.timestamp,
        )
        .where(
            activity.account_id == account_id,
            activity.runtime_session_id == sessions.c.id,
            activity.activity_type == "transcript_message",
            activity.metadata_["role"].astext == "user",
            activity.summary.isnot(None),
        )
        .order_by(activity.timestamp, activity.id)
        .limit(1)
        .correlate(sessions)
        .lateral()
    )
    rows = list(
        db.execute(
            select(
                sessions.c.id, transcript.c.prompt, transcript.c.timestamp
            ).select_from(sessions.join(transcript, true()))
        )
    )
    # Apply the history cutoff only after choosing the opening prompt. An
    # expired transcript still takes precedence over a later captured request.
    seen = {str(row[0]) for row in rows}
    missing = [session_id for session_id in session_ids if session_id not in seen]
    if missing:
        sessions = requested(missing)
        document = models.SessionSearchDocument
        captured = (
            select(
                func.substr(document.content, 1, 1000).label("prompt"),
                document.occurred_at,
            )
            .where(
                document.account_id == account_id,
                document.runtime_session_id == sessions.c.id,
                document.role == "user",
                document.chunk_index == 0,
                document.redaction_state.in_(("clear", "redacted")),
                sessions.c.id.notin_(sessions_with_withheld_prompt(missing)),
            )
            .order_by(document.occurred_at, document.id)
            .limit(1)
            .correlate(sessions)
            .lateral()
        )
        rows.extend(
            db.execute(
                select(
                    sessions.c.id, captured.c.prompt, captured.c.occurred_at
                ).select_from(sessions.join(captured, true()))
            )
        )
    cutoff = since.replace(tzinfo=UTC) if since and since.tzinfo is None else since
    return {
        str(session_id): prompt
        for session_id, prompt, timestamp in rows
        if prompt is not None
        and (cutoff is None or timestamp.replace(tzinfo=UTC) >= cutoff)
    }


def family_ids(
    db: Session,
    *,
    account_id: str,
    session_ids: Sequence[str],
    owner_user_id: UUID | None = None,
    limit: int = 500,
    since: datetime | None = None,
) -> tuple[list[str], bool]:
    """Return ancestors, siblings and children in one account-bounded query.

    Recursive UNION removes duplicates and terminates even for malformed cycles.
    Context does not inherit a text or state filter: a matching child must still
    identify its parent. The caller applies the account's history entitlement.
    """
    from .agent_settings import private_aliases

    if not session_ids:
        return [], False
    session = models.RuntimeSession

    def lineage(name: str, visible: Sequence[Any]) -> Any:
        """Walk up from the sessions, then name that lineage and its children."""
        ancestors = (
            select(session.id, session.parent_session_id)
            .where(
                session.account_id == account_id, session.id.in_(session_ids), *visible
            )
            .cte(name, recursive=True)
        )
        # Follow each link by its index and check the account afterwards.
        # Offered both, the planner reads every session of the account.
        parent = (
            select(session.id, session.parent_session_id, session.account_id)
            .where(session.id == ancestors.c.parent_session_id, *visible)
            .correlate(ancestors)
            .offset(0)
            .lateral()
        )
        ancestors = ancestors.union(
            select(parent.c.id, parent.c.parent_session_id)
            .select_from(ancestors.join(parent, true()))
            .where(parent.c.account_id == account_id)
        )
        # A parent the reader may not see still groups the sessions under it.
        parents = union(
            select(ancestors.c.id), select(ancestors.c.parent_session_id)
        ).subquery()
        child = (
            select(session.id, session.account_id)
            .where(session.parent_session_id == parents.c.id)
            .correlate(parents)
            .offset(0)
            .lateral()
        )
        return union(
            select(ancestors.c.id),
            select(child.c.id)
            .select_from(parents.join(child, true()))
            .where(child.c.account_id == account_id),
        )

    # Decide privacy for this family only, not for every session of the account.
    # The walk without the rule finds at least what the walk with it can reach.
    family = lineage("session_family", [])
    visible = [
        session.id.notin_(select(hidden.cte().c.id))
        for hidden in private_aliases(db, account_id, target_ids=family)
    ]
    if owner_user_id is not None:
        visible.append(session.id.in_(_owned_sessions(account_id, owner_user_id)))
    query = db.query(session.id).filter(
        session.account_id == account_id,
        among(session.id, lineage("session_ancestors", visible)),
        *visible,
    )
    if since is not None:
        query = query.filter(
            func.coalesce(session.last_activity_at, session.started_at) >= since
        )
    rows = query.order_by(session.started_at, session.id).limit(limit + 1).all()
    return [str(row.id) for row in rows[:limit]], len(rows) > limit


def reserve_initial_titles(
    db: Session,
    *,
    account_id: str,
    session_ids: Sequence[str],
) -> list[str]:
    """Atomically admit at most one automatic title attempt per session.

    The existing watermark also marks an attempted generation. A refresh of
    an unchanged or quiet session cannot spend again or replace its identity.
    """
    from sqlalchemy import update

    session = models.RuntimeSession
    ids = (
        db.execute(
            update(session)
            .where(
                session.account_id == account_id,
                session.id.in_(session_ids),
                ordinary_session_id(session.id, account_id),
                or_(session.title.is_(None), session.title == ""),
                session.title_request_count.is_(None),
            )
            .values(title_request_count=0)
            .returning(session.id)
        )
        .scalars()
        .all()
    )
    db.commit()
    return [str(value) for value in ids]


def selection_ids(
    db: Session,
    *,
    account_id: Any,
    session_ids: Sequence[Any] | None = None,
    principals: Sequence[tuple[str, str]] | None = None,
    owner_user_id: UUID | None = None,
    source_types: Sequence[str] | None = None,
    source_type: str | None = None,
    status: str | None = None,
    has_artifacts: str | None = None,
    workspace_id: str | None = None,
) -> Any:
    """Build the account-bounded selection subquery before content ranking."""
    from preloop.models.crud.runtime_session import crud_runtime_session
    from preloop.models.crud.runtime_session_artifact import (
        sessions_with_available_artifacts,
    )

    session = models.RuntimeSession
    query = db.query(session.id).filter(
        session.account_id == account_id, ordinary_session_id(session.id, account_id)
    )
    if owner_user_id is not None:
        query = query.filter(
            session.id.in_(_owned_sessions(str(account_id), owner_user_id))
        )
    if session_ids is not None:
        query = query.filter(session.id.in_(session_ids))
    if principals is not None or source_types is not None:
        alternatives = [
            crud_runtime_session._principal_condition(kind, identifier)
            for kind, identifier in principals or ()
        ]
        if source_types:
            alternatives.append(session.session_source_type.in_(source_types))
        query = query.filter(or_(*alternatives) if alternatives else false())
    if source_type:
        query = query.filter(session.session_source_type == source_type)
    if status == "active":
        query = query.filter(session.ended_at.is_(None))
    elif status == "ended":
        query = query.filter(session.ended_at.isnot(None))
    if has_artifacts:
        holders = sessions_with_available_artifacts(
            db,
            account_id=account_id,
            kind=None if has_artifacts == "any" else has_artifacts,
        )
        query = query.filter(session.id.in_(holders))
    if workspace_id is not None:
        query = query.filter(
            session.terminal_location["workspace_id"].astext == workspace_id
        )
    return query

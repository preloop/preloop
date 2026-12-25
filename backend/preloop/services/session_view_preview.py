"""Read-only decisions for the two operations exposed by a draft share."""

from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth.email_verification import verification_required
from preloop.api.auth.identity import require_active_identity
from preloop.api.auth.permissions import has_permission
from preloop.models import models
from preloop.models.crud import (
    crud_runtime_session_activity,
    crud_session_saved_search,
    flow_conversation,
    session_collection,
    tool_sets,
)
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.session_reader import (
    QueryFilters,
    SessionQuery,
    SessionViewFilters,
)
from preloop.schemas.session_saved_search import (
    SessionViewMember,
    SessionViewMembers,
    SessionViewPreview,
    SessionViewPreviewRequest,
)
from preloop.services import builtin_conversation, effective_access, session_reader
from preloop.services.analytics_history import history_cutoff
from preloop.services.effective_access import PreviewNotFoundError, Stage
from preloop.services.member_scope import ensure_session_visible
from preloop.services.session_saved_search import utc_now

PAGE_SIZE = 50


def _permitted(db: Session, user: models.User, action: str) -> bool:
    """Check role grants and the same endpoint authorizer used on live reads."""
    context = AuthorizationContext(account_id=user.account_id, user=user, db=db)
    return has_permission(user, action, db) and authorize(context, action).allowed


def check_operator(db: Session, author: models.User) -> None:
    """Apply the gateway preview gate before exposing any directory information."""
    if not (
        builtin_conversation.personal(author)
        and builtin_conversation.new_console(db, author)
        and tool_sets.can_manage(db, author)
        and _permitted(db, author, "view_users")
        and authorize(
            AuthorizationContext(account_id=author.account_id, user=author, db=db),
            "share_session_searches",
        ).allowed
    ):
        raise PreviewNotFoundError


def members(db: Session, author: models.User, offset: int) -> SessionViewMembers:
    """Return one account-scoped page using canonical, active identities only."""
    rows = crud_session_saved_search.preview_members(
        db,
        account_id=author.account_id,
        author_id=author.id,
        offset=offset,
        limit=PAGE_SIZE + 1,
    )
    return SessionViewMembers(
        items=[SessionViewMember(id=key, name=name) for key, name in rows[:PAGE_SIZE]],
        next_offset=offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
    )


def _readable_turn(db: Session, author: models.User, target: str) -> bool:
    """Require a real turn with readable content under the reader's redaction rules."""
    if target.startswith("thread-"):
        thread = flow_conversation.get(db, UUID(target[7:]), author.account_id)
        if thread is None:
            return False
        page = flow_conversation.turn_window(
            db,
            thread,
            limit=1,
            before=None,
            after=None,
            around=None,
            changed_since=None,
            count_only=False,
            costs=False,
        )
    else:
        page = crud_runtime_session_activity.turn_window(
            db,
            account_id=author.account_id,
            runtime_session_id=UUID(target),
            limit=1,
            before=None,
            after=None,
            around=None,
            changed_since=None,
            count_only=False,
            costs=False,
            captured_since=history_cutoff(db, account=author.account),
        )
    items = page["items"]
    return isinstance(items, list) and any(t.prompt or t.answer for t in items)


def _visible(
    db: Session,
    user: models.User,
    scope: session_collection.ReaderScope,
    target: str,
    now: datetime,
) -> bool:
    """Apply both the runtime path guard and the typed reader's resource filter."""
    if not target.startswith("thread-"):
        try:
            ensure_session_visible(db, user, UUID(target))
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return False
    return session_collection.visible_target(db, scope, target, now)


def _turn_stage(
    db: Session,
    author: models.User,
    member: models.User,
    request: SessionViewPreviewRequest,
) -> Stage:
    """Use only the author's matches. Never search another member's corpus."""
    unknown = Stage("turn", "Read a turn", "unknown", "No verifiable sample")
    draft = request.draft
    if not isinstance(draft.filters, SessionViewFilters):
        # Legacy ranked searches may require a provider and write run counters.
        return unknown
    scope = session_reader.reader_scope(db, author)
    if draft.filters.sort == "cost" and not scope.costs:
        return unknown
    query = SessionQuery(
        query=draft.query,
        cursor=None,
        limit=1,
        filters=QueryFilters.model_validate(draft.filters.model_dump()),
        include_snippet_text=False,
    )
    viewer = session_reader.reader_scope(db, member)
    now = utc_now()
    target = session_collection.preview_target(db, scope, viewer, query, now)
    if not target or not _visible(db, author, scope, target, now):
        return unknown
    if not _readable_turn(db, author, target):
        return unknown
    if not _visible(db, member, viewer, target, now):
        return Stage("turn", "Read a turn", "block", "Session visibility")
    return Stage("turn", "Read a turn", "pass", "Session visibility")


def preview(
    db: Session, author: models.User, request: SessionViewPreviewRequest
) -> SessionViewPreview:
    """Evaluate the proposed definition without changing the authenticated actor.

    The saved view and turn routes are console reads with no tool workflow.
    Use the gateway's membership and stage precedence, then the actual checks
    on each read. Return no resource, member, rule detail or argument values.
    """
    member, membership = effective_access.resolve_member(
        db, author.account_id, request.member_id
    )
    if membership.outcome != "pass" or member.id == author.id:
        raise PreviewNotFoundError
    try:
        require_active_identity(db, member)
    except HTTPException as exc:
        raise PreviewNotFoundError from exc
    if not crud_session_saved_search.visible_to(
        owner_user_id=author.id, visibility=request.draft.visibility, user_id=member.id
    ):
        return SessionViewPreview(definition="blocked", turn="indeterminate")
    if verification_required(member, db):
        return SessionViewPreview(definition="indeterminate", turn="indeterminate")
    permission = Stage(
        "view_runtime_sessions",
        "Session access",
        "pass" if _permitted(db, member, "view_runtime_sessions") else "block",
        "Session visibility",
    )
    stages = [membership, permission]
    definition, _ = effective_access.combine_stages(stages)
    if definition == "allowed":
        stages.append(_turn_stage(db, author, member, request))
    turn, _ = effective_access.combine_stages(stages)
    return SessionViewPreview.model_validate({"definition": definition, "turn": turn})

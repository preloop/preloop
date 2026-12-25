"""Saved session searches: save a question once, re-run it in one click.

The routes hang off ``/runtime-sessions/search/saved`` rather than
``/runtime-sessions/saved-searches`` because the account router already owns
``/runtime-sessions/{runtime_session_id}``, and a two segment sibling of it
would be matched as a session id before it ever reached this module. Sitting
under the search path also says what these are: the saved form of the search
one segment up.

Personal saved searches require ``view_runtime_sessions``. Sharing a saved
search with the account additionally requires ``share_session_searches``.
A saved search can only return sessions the caller may read, and the account
bound is applied in SQL on every read here.

Sharing is explicit. A saved search is private until its author sets
``visibility`` to ``account``, and only its author may rename, edit, share or
delete it. Running a private or shared question also requires the reader's
current content search permission.
"""

from __future__ import annotations

from typing import Annotated, Any, Dict, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import crud_session_saved_search
from preloop.models.crud.session_saved_search import SessionSavedSearchNameConflictError
from preloop.models.db.session import get_db_session
from preloop.models.models.session_saved_search import (
    FILTER_SCHEMA_VERSION,
    VIEW_SCHEMA_VERSION,
    VISIBILITY_ACCOUNT,
    VISIBILITY_PRIVATE,
)
from preloop.schemas.session_reader import (
    QueryFilters,
    SessionQuery,
    SessionViewFilters,
)
from preloop.schemas.session_saved_search import (
    SessionSavedSearchCreate,
    SessionSavedSearchList,
    SessionSavedSearchRead,
    SessionSavedSearchRunRequest,
    SessionSavedSearchRunResponse,
    SessionSavedSearchUpdate,
    SessionViewMembers,
    SessionViewPreview,
    SessionViewPreviewRequest,
    validate_definition,
)
from preloop.services import session_saved_search as saved_search_service
from preloop.services import session_search_audit
from preloop.services import session_view_preview
from preloop.services.effective_access import PreviewNotFoundError
from preloop.services.member_scope import (
    own_session_principals,
    restrict_search_results,
)
from preloop.services.runtime_session_visibility import (
    can_search_session_content,
    can_view_session_cost,
    private_session_response,
)
from preloop.services.session_reader import read_page, require_active_member
from preloop.services.session_search_fusion import ranking_identity
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

router = APIRouter()

#: Saved searches per page. A person's saved searches are a short list; this
#: is a bound on a pathological one, not a paging story.
MAX_SAVED_SEARCHES_PER_PAGE = 100


def _supported_versions(
    max_filters_version: Annotated[
        Literal["1", "2"],
        Query(description="Use 2 for ranked searches and cursor-based views."),
    ] = "1",
) -> tuple[int, ...]:
    """Negotiate per request, independently of the caller's console preference."""
    if max_filters_version == "2":
        return FILTER_SCHEMA_VERSION, VIEW_SCHEMA_VERSION
    return (FILTER_SCHEMA_VERSION,)


SupportedVersions = Annotated[tuple[int, ...], Depends(_supported_versions)]


def _check_write_version(
    payload: SessionSavedSearchCreate | SessionSavedSearchUpdate,
    versions: tuple[int, ...],
) -> None:
    """An edit must not switch to a protocol the caller cannot read."""
    if (
        isinstance(payload.filters, SessionViewFilters)
        and VIEW_SCHEMA_VERSION not in versions
    ):
        raise HTTPException(422, "Session views require max_filters_version=2")


def _ensure_can_share(
    db: Session, *, account: models.Account, user: models.User
) -> None:
    """Check the payload-dependent sharing permission in every edition."""
    permission = "share_session_searches"
    ensure_permission_in_oss(db, user, permission)
    if (
        user.is_superuser
        or str(account.primary_user_id) == str(user.id)
        or user_holds_permission(db, user, permission)
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Insufficient permissions. Required: {permission}",
    )


def _load_visible(
    db: Session,
    *,
    account: models.Account,
    user: models.User,
    saved_search_id: UUID,
    versions: tuple[int, ...],
    for_update: bool = False,
) -> models.SessionSavedSearch:
    """Load a saved search the caller may see, or refuse with a 404.

    A private saved search belonging to somebody else is not found rather
    than forbidden: its existence, and the name its author gave it, are not
    the caller's business.
    """
    saved = crud_session_saved_search.get_visible(
        db,
        account_id=account.id,
        user_id=user.id,
        saved_search_id=saved_search_id,
        versions=versions,
        for_update=for_update,
    )
    if saved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Saved search not found"
        )
    return saved


def _load_owned(
    db: Session,
    *,
    account: models.Account,
    user: models.User,
    saved_search_id: UUID,
    versions: tuple[int, ...],
) -> models.SessionSavedSearch:
    """Load a saved search the caller wrote, or refuse.

    A shared search the caller did not write is refused with a 403: they can
    see it, so pretending it does not exist would be a worse answer than
    saying it is not theirs to change.
    """
    owned = crud_session_saved_search.get_owned(
        db,
        account_id=account.id,
        user_id=user.id,
        saved_search_id=saved_search_id,
        versions=versions,
    )
    if owned is not None:
        return owned
    visible = crud_session_saved_search.get_visible(
        db,
        account_id=account.id,
        user_id=user.id,
        saved_search_id=saved_search_id,
        versions=versions,
    )
    if visible is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the author of a saved search can change it",
        )
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Saved search not found"
    )


def _snapshot_and_commit(
    db: Session, saved: models.SessionSavedSearch, user: models.User
) -> SessionSavedSearchRead:
    """Capture our definition before a concurrent edit can change its protocol."""
    response = saved_search_service.to_read(saved, caller_user_id=user.id)
    crud_session_saved_search.commit(db)
    return response


def _create(
    db: Session,
    *,
    account: models.Account,
    user: models.User,
    payload: SessionSavedSearchCreate,
) -> SessionSavedSearchRead:
    """Store one saved search and return it as its author now sees it."""
    try:
        saved = crud_session_saved_search.create_for_user(
            db,
            account_id=account.id,
            owner_user_id=user.id,
            name=payload.name,
            query=payload.query,
            mode=payload.mode,
            filters=saved_search_service.filters_payload(payload.filters),
            filters_version=VIEW_SCHEMA_VERSION
            if isinstance(payload.filters, SessionViewFilters)
            else FILTER_SCHEMA_VERSION,
            ranking_identity=ranking_identity(),
            max_snippets_per_session=payload.max_snippets_per_session,
            include_snippet_text=payload.include_snippet_text,
            visibility=payload.visibility,
        )
    except SessionSavedSearchNameConflictError as conflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(conflict)
        ) from conflict
    return _snapshot_and_commit(db, saved, user)


def _update(
    db: Session,
    *,
    user: models.User,
    saved: models.SessionSavedSearch,
    payload: SessionSavedSearchUpdate,
) -> SessionSavedSearchRead:
    """Apply an edit to a saved search the caller wrote."""
    # ``None`` means "leave this alone" on every field here, because none of
    # them is nullable: a saved search always has a name, a query and a mode.
    values: Dict[str, Any] = {
        key: value
        for key, value in payload.model_dump(
            exclude_unset=True, exclude={"filters"}
        ).items()
        if value is not None
    }
    if payload.filters is not None:
        values["filters"] = saved_search_service.filters_payload(payload.filters)
        values["filters_version"] = (
            VIEW_SCHEMA_VERSION
            if isinstance(payload.filters, SessionViewFilters)
            else FILTER_SCHEMA_VERSION
        )
    existing = saved_search_service.to_read(saved, caller_user_id=user.id)
    try:
        validate_definition(
            values.get("query", saved.query),
            payload.filters or existing.filters,
            values.get("mode", saved.mode),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not values:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No changes were requested",
        )
    visibility: Optional[str] = values.get("visibility")
    if visibility is not None and visibility != saved.visibility:
        # The share timestamp records the last time it became shared, and is
        # cleared when it stops being shared, so "shared since" is never a
        # date from a share that was already undone.
        values["shared_at"] = (
            saved_search_service.utc_now() if visibility == VISIBILITY_ACCOUNT else None
        )
    if _changes_the_question(values):
        # The ordering this search now produces is the one its constants
        # produce today, so the identity it is compared against moves with the
        # edit. Nothing is pinned either way.
        values["ranking_identity"] = ranking_identity()
    try:
        updated = crud_session_saved_search.update_owned(db, saved=saved, values=values)
    except SessionSavedSearchNameConflictError as conflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(conflict)
        ) from conflict
    return _snapshot_and_commit(db, updated, user)


def _changes_the_question(values: Dict[str, Any]) -> bool:
    """Whether an edit changed what is being asked, not just how it is labelled."""
    return bool({"query", "mode", "filters"} & set(values))


def _delete(
    db: Session,
    *,
    account: models.Account,
    user: models.User,
    saved_search_id: UUID,
    versions: tuple[int, ...],
) -> None:
    """Delete a saved search the caller wrote. Sessions are untouched."""
    saved = _load_owned(
        db,
        account=account,
        user=user,
        saved_search_id=saved_search_id,
        versions=versions,
    )
    crud_session_saved_search.delete_owned(db, saved=saved, commit=True)


def _run(
    db: Session,
    *,
    account: models.Account,
    user: models.User,
    saved_search_id: UUID,
    paging: SessionSavedSearchRunRequest,
    versions: tuple[int, ...],
    actor: session_search_audit.SearchActor,
) -> SessionSavedSearchRunResponse:
    """Authorize each visible question before resolving filters or ranking."""
    saved = _load_visible(
        db,
        account=account,
        user=user,
        saved_search_id=saved_search_id,
        versions=versions,
        for_update=True,
    )
    if saved.filters_version == VIEW_SCHEMA_VERSION:
        if paging.offset or paging.limit > 50:
            raise HTTPException(422, "Use a view cursor and a limit of at most 50")
        try:
            filters = SessionViewFilters.model_validate(saved.filters)
            validate_definition(saved.query, filters, saved.mode)
        except ValueError as exc:
            raise HTTPException(422, "Invalid saved session view") from exc
        query = SessionQuery(
            query=saved.query,
            filters=QueryFilters.model_validate(saved.filters),
            find_scope=None,
            cursor=paging.cursor,
            nest=paging.nest,
            parent_id=None,
            limit=paging.limit if "limit" in paging.model_fields_set else 50,
            include_snippet_text=saved.include_snippet_text
            and saved.max_snippets_per_session > 0,
        )
        with crud_session_saved_search.run_reader(db) as reader:
            page = read_page(reader, user, query)
        crud_session_saved_search.record_run(db, saved=saved)
        return SessionSavedSearchRunResponse(
            saved_search=_snapshot_and_commit(db, saved, user),
            search=page,
            ranking_changed=False,
        )
    if not saved.query.strip():
        raise HTTPException(422, "Legacy saved searches require a query")
    if paging.cursor or (
        VIEW_SCHEMA_VERSION not in versions and "cursor" in paging.model_fields_set
    ):
        raise HTTPException(422, "Legacy saved searches use offset")
    can_view_cost = can_view_session_cost(db, user)
    if not can_search_session_content(db, user):
        session_search_audit.record_search(
            db,
            account_id=account.id,
            actor=actor,
            query=saved.query,
            mode=saved.mode,
            status=session_search_audit.STATUS_DENIED,
            reason="permission:search_session_content",
            limit=paging.limit,
            offset=paging.offset,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions. Required: search_session_content",
        )
    response = saved_search_service.run_saved_search(
        db,
        account_id=account.id,
        actor=actor,
        saved=saved,
        paging=paging,
        visible_principals=own_session_principals(db, user),
        withhold_gateway_cost=not can_view_cost,
    )
    restrict_search_results(db, user, response.search)
    return response


@router.post(
    "/runtime-sessions/search/saved",
    response_model=SessionSavedSearchRead,
    status_code=status.HTTP_201_CREATED,
    summary="Save a session search under a name",
)
@require_permission("view_runtime_sessions")
def create_saved_session_search(
    payload: SessionSavedSearchCreate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionSavedSearchRead:
    """Save a query, mode, filters and snippet preferences under a name.

    The filters are validated here, so a saved search that cannot run cannot
    be stored. Visibility defaults to private. Account visibility requires
    permission to share saved searches.
    """
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    _check_write_version(payload, versions)
    if payload.visibility == VISIBILITY_ACCOUNT:
        _ensure_can_share(db, account=account, user=current_user)
    return _create(db, account=account, user=current_user, payload=payload)


@router.get(
    "/runtime-sessions/search/saved",
    response_model=SessionSavedSearchList,
    summary="List saved session searches",
)
@require_permission("view_runtime_sessions")
def list_saved_session_searches(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    limit: int = Query(50, ge=1, le=MAX_SAVED_SEARCHES_PER_PAGE),
    offset: int = Query(0, ge=0),
) -> SessionSavedSearchList:
    """Return the caller's saved searches plus the ones shared with the account.

    Most recently run first, so the searches somebody actually repeats are at
    the top of the list.
    """
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    rows, total = crud_session_saved_search.list_visible(
        db,
        account_id=account.id,
        user_id=current_user.id,
        versions=versions,
        limit=limit,
        offset=offset,
    )
    return SessionSavedSearchList(
        items=[
            saved_search_service.to_read(row, caller_user_id=current_user.id)
            for row in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


def _preview_operator(
    db: Session, account: models.Account, user: models.User, response: Response
) -> None:
    """Recheck the sharing and directory permissions for every preview read."""
    response.headers["Cache-Control"] = "no-store"
    ensure_permission_in_oss(db, user, "view_runtime_sessions")
    _ensure_can_share(db, account=account, user=user)
    try:
        session_view_preview.check_operator(db, user)
    except PreviewNotFoundError as exc:
        raise HTTPException(404, "Preview unavailable") from exc


@router.get("/runtime-sessions/search/saved/preview/members")
@require_permission("view_runtime_sessions")
def session_view_preview_members(
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    offset: int = Query(0, ge=0),
) -> SessionViewMembers:
    """List selectable peers for an authorized sharing preview."""
    _preview_operator(db, account, current_user, response)
    return session_view_preview.members(db, current_user, offset)


@router.post("/runtime-sessions/search/saved/preview")
@require_permission("view_runtime_sessions")
def preview_session_view(
    payload: SessionViewPreviewRequest,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionViewPreview:
    """Check a draft share without saving, rerunning or contacting anyone."""
    _preview_operator(db, account, current_user, response)
    if payload.saved_search_id is not None:
        saved = crud_session_saved_search.get_visible(
            db,
            account_id=account.id,
            user_id=current_user.id,
            saved_search_id=payload.saved_search_id,
            versions=versions,
        )
        if saved is None or saved.owner_user_id != current_user.id:
            raise HTTPException(404, "Preview unavailable")
    try:
        return session_view_preview.preview(db, current_user, payload)
    except PreviewNotFoundError as exc:
        raise HTTPException(404, "Preview unavailable") from exc


@router.get(
    "/runtime-sessions/search/saved/{saved_search_id}",
    response_model=SessionSavedSearchRead,
    summary="Read one saved session search",
)
@require_permission("view_runtime_sessions")
def get_saved_session_search(
    saved_search_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionSavedSearchRead:
    """Return one saved search the caller may see."""
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    return saved_search_service.to_read(
        _load_visible(
            db,
            account=account,
            user=current_user,
            saved_search_id=saved_search_id,
            versions=versions,
        ),
        caller_user_id=current_user.id,
    )


@router.patch(
    "/runtime-sessions/search/saved/{saved_search_id}",
    response_model=SessionSavedSearchRead,
    summary="Rename, edit or share a saved session search",
)
@require_permission("view_runtime_sessions")
def update_saved_session_search(
    saved_search_id: UUID,
    payload: SessionSavedSearchUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionSavedSearchRead:
    """Change a saved search the caller wrote.

    Renaming, changing the question and sharing are one route because they are
    one thing: this saved question is not what it was. Only the author may do
    any of them. Changing visibility to ``account`` also requires
    ``share_session_searches``.
    """
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    saved = _load_owned(
        db,
        account=account,
        user=current_user,
        saved_search_id=saved_search_id,
        versions=versions,
    )
    _check_write_version(payload, versions)
    if (
        payload.visibility == VISIBILITY_ACCOUNT
        and saved.visibility != VISIBILITY_ACCOUNT
    ):
        _ensure_can_share(db, account=account, user=current_user)
    return _update(
        db,
        user=current_user,
        saved=saved,
        payload=payload,
    )


@router.delete(
    "/runtime-sessions/search/saved/{saved_search_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a saved session search",
)
@require_permission("view_runtime_sessions")
def delete_saved_session_search(
    saved_search_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Delete a saved search the caller wrote. The sessions are untouched."""
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    _delete(
        db,
        account=account,
        user=current_user,
        saved_search_id=saved_search_id,
        versions=versions,
    )
    return None


@router.post(
    "/runtime-sessions/search/saved/{saved_search_id}/run",
    response_model=SessionSavedSearchRunResponse,
    summary="Run a saved session search",
)
@require_permission("view_runtime_sessions")
def run_saved_session_search(
    saved_search_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    versions: SupportedVersions,
    request: Request,
    response: Response,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    paging: Optional[SessionSavedSearchRunRequest] = None,
) -> SessionSavedSearchRunResponse:
    """Run a saved search against the corpus as it is now.

    The answer is the search endpoint's answer, degraded block and all: a
    saved semantic search on a deployment whose semantic half cannot run comes
    back as keyword results with a reason, not as an error. Alongside it the
    response names every saved filter that no longer resolves, and says
    whether the ranking constants have moved since the search was saved.

    The body is optional: it carries paging only, because the saved search
    owns everything else about the question.
    """
    require_active_member(db, current_user)
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    private_session_response(response)
    actor = session_search_audit.user_actor(
        current_user,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    # An absent body is an empty body: the defaults on the paging model are
    # the first page.
    requested = paging or SessionSavedSearchRunRequest.model_validate({})
    return _run(
        db,
        account=account,
        user=current_user,
        saved_search_id=saved_search_id,
        versions=versions,
        paging=requested,
        actor=actor,
    )


__all__ = ["router", "VISIBILITY_ACCOUNT", "VISIBILITY_PRIVATE"]

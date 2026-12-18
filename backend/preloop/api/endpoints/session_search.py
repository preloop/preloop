"""Ranked keyword, semantic and hybrid search across session content.

``POST``, not ``GET``, and deliberately so. The two search surfaces that
already exist (``GET /account/gateway-usage/search`` and ``GET /search``) put
the query text in the request path, where every proxy, load balancer and
access log on the way keeps a copy. The text an operator types here is what
they are hunting for in their own agent transcripts, which is the last kind of
string that should be sitting in a log file. A body costs a caller nothing and
keeps it out.

Session reads require ``view_runtime_sessions``. The finder also checks
``search_session_content`` before searching text, so a caller can still
look up session identities when content search is unavailable.

The semantic half embeds the query, which spends money under the account's own
opt in and daily cap. It is still one route and one body: a mode the account
cannot serve is answered with what it can serve plus a marker saying what is
missing, so a client never has to ask which modes this deployment supports.

The similar sessions route beside it is a ``GET``, and for the same reason the
search is a ``POST``: it carries no free text at all. Its only input is a
session id the caller already has, so nothing an operator typed can end up in
an access log, and a list that depends only on a path is one a browser may
cache and revisit.

Each ranked search writes one audit row (#688). A content search is a read across
every captured prompt, response and tool call the account holds, which is the
broadest read the product offers, and the record of who ran it is what makes
the feature answerable to whoever is asked whether anyone grepped the
transcripts. The row never carries snippet text, and carries the query text
only when the account opted in; see
``preloop.services.session_search_audit``.
"""

from __future__ import annotations

from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.api.common import get_account_for_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.models.crud import crud_managed_agent, crud_runtime_session
from preloop.models.crud.session_search_document import (
    MAX_SIMILAR_MATCHES_PER_SESSION,
    MAX_SIMILAR_SESSIONS,
)
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.session_search import (
    SessionSearchRequest,
    SessionSearchResponse,
)
from preloop.schemas.session_similarity import (
    DEFAULT_SIMILAR_MATCHES_PER_SESSION,
    DEFAULT_SIMILAR_SESSIONS,
    MAX_SIMILAR_WINDOW_DAYS,
    SimilarSessionsResponse,
)
from preloop.schemas.gateway_usage import AccountRuntimeSessionListResponse
from preloop.schemas.session_find import SessionFindRequest
from preloop.services.session_find import find_sessions
from preloop.services.runtime_session_visibility import (
    private_session_response,
    project_session_list,
    require_session_reader,
)
from preloop.services import session_search, session_search_audit, session_similarity
from preloop.services.member_scope import (
    own_work_user_id,
    restrict_search_results,
    scope_search_request,
    restrict_session_list,
    visible_session_ids,
)
from preloop.utils.permissions import require_permission

router = APIRouter()


def _require_content_reader(db: Session, user: User, response: Response) -> bool:
    """Require both grants before ranking and return the separate cost decision."""
    can_view_cost = require_session_reader(db, user, response)
    if not can_search_session_content(db, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions. Required: search_session_content",
        )
    return can_view_cost


@router.post(
    "/runtime-sessions/search",
    response_model=SessionSearchResponse,
    summary="Search session content by relevance",
)
@require_permission("view_runtime_sessions")
async def search_runtime_sessions(
    response: Response,
    payload: SessionSearchRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionSearchResponse:
    """Rank the caller's runtime sessions by relevance to a query.

    Returns sessions ordered by relevance, each with snippets that name the
    turn the match came from and a reason saying whether the words, the
    vector or both put it there. ``semantic`` and ``hybrid`` embed the query
    and search the corpus vectors; when that half cannot run, the answer is
    keyword results with a degraded marker naming the cause, never an error.

    The call is audited either way. A refusal raised inside the handler is
    recorded as denied and a broken search as failed, so a trail with no row
    for a search means no search ran, not that one was hidden.
    """
    actor = session_search_audit.user_actor(
        current_user,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

    def _query() -> SessionSearchResponse:
        # Keep the query, including the cost decision, inside the audit.
        scope_search_request(db, current_user, payload)
        found = session_search_audit.audited_search(
            db,
            account_id=account.id,
            request=payload,
            actor=actor,
            run=lambda: session_search.search_sessions(
                db,
                account_id=account.id,
                request=payload,
                withhold_gateway_cost=not require_session_reader(
                    db, current_user, response
                ),
            ),
        )
        return SessionSearchResponse.model_validate(
            restrict_search_results(db, current_user, found)
        )

    return await run_db_off_loop(_query)


@router.get(
    "/runtime-sessions/{runtime_session_id}/similar",
    response_model=SimilarSessionsResponse,
    summary="List sessions similar to this one",
)
@require_permission("view_runtime_sessions")
async def similar_runtime_sessions(
    response: Response,
    runtime_session_id: UUID,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    limit: int = Query(
        DEFAULT_SIMILAR_SESSIONS,
        ge=1,
        le=MAX_SIMILAR_SESSIONS,
        description="Similar sessions to return.",
    ),
    max_matches_per_session: int = Query(
        DEFAULT_SIMILAR_MATCHES_PER_SESSION,
        ge=0,
        le=MAX_SIMILAR_MATCHES_PER_SESSION,
        description=(
            "Matching passages returned per session. Zero returns the ranking "
            "with no captured content at all."
        ),
    ),
    window_days: Optional[int] = Query(
        None,
        ge=1,
        le=MAX_SIMILAR_WINDOW_DAYS,
        description=(
            "Only compare content this recent. Unset compares the whole "
            "corpus, which is the default: the session worth finding is often "
            "an old one."
        ),
    ),
    include_match_text: bool = Query(
        True,
        description=(
            "When false no chunk text is read, so no captured content leaves "
            "the database; matches still name the turn they came from."
        ),
    ),
) -> SimilarSessionsResponse:
    """Rank other sessions of this account by similarity to this one.

    The comparison reads vectors the indexing worker already wrote: nothing is
    embedded, no provider is called and no spend is recorded, so an account at
    its daily embedding cap still gets this list. A session with no vectors of
    its own, or an account whose corpus holds no other session embedded with
    the same model, is answered with an empty list and a degraded reason
    naming which of those it was, never with an error.

    Raises:
        HTTPException: 404 when the session does not belong to this account,
            so a probe cannot tell an existing session of another account
            apart from one that never existed.
    """
    session = await run_db_off_loop(
        lambda: crud_runtime_session.get_account_session(
            db,
            account_id=str(account.id),
            runtime_session_id=str(runtime_session_id),
        )
    )
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Runtime session not found",
        )
    similar = await run_db_off_loop(
        lambda: session_similarity.similar_sessions(
            db,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            limit=limit,
            max_matches_per_session=max_matches_per_session,
            window_days=window_days,
            include_match_text=include_match_text,
            withhold_gateway_cost=not require_session_reader(
                db, current_user, response
            ),
        )
    )
    visible = await run_db_off_loop(
        lambda: visible_session_ids(
            db, current_user, (row.runtime_session_id for row in similar.results)
        )
    )
    if visible is not None:
        similar.results = [
            row for row in similar.results if str(row.runtime_session_id) in visible
        ]
    return similar


@router.post(
    "/runtime-sessions/find",
    response_model=AccountRuntimeSessionListResponse,
    summary="Find sessions by identity and captured content with family context",
)
@require_permission("view_runtime_sessions")
def find_runtime_sessions(
    response: Response,
    payload: SessionFindRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AccountRuntimeSessionListResponse:
    """Use the same relevance search as the CLI, retaining identity-only hits.

    A plain handler so FastAPI runs it, and its session, on the threadpool.
    """
    if (
        current_user.account_id != account.id
        or not current_user.is_active
        or not crud_managed_agent.active_reader(db, user=current_user)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Active membership required")
    actor = session_search_audit.user_actor(
        current_user,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    session_reader.require_active_member(db, current_user)
    can_view_cost = require_session_reader(db, current_user, response)
    if payload.sort == "cost" and not can_view_cost:
        payload = payload.model_copy(update={"sort": "last_activity"})
    owner = own_work_user_id(db, current_user)
    permission = "search_session_content"
    can_search_content = (
        bool(payload.query.strip())
        and has_permission(current_user, permission, db)
        and authorize(
            AuthorizationContext(account_id=account.id, db=db, user=current_user),
            permission,
        ).allowed
    )
    found = find_sessions(
        db,
        account=account,
        payload=payload,
        actor=actor,
        owner_user_id=str(owner) if owner else None,
        can_search_content=can_search_content,
        withhold_gateway_cost=not can_view_cost,
    )
    if owner is not None:
        restrict_session_list(db, current_user, found)
        if found.content_search:
            visible = {row.id for row in found.items}
            found.content_search["results"] = [
                result
                for result in found.content_search["results"]
                if result["runtime_session_id"] in visible
            ]
    return project_session_list(found, can_view_cost=can_view_cost)


@router.post("/sessions/query")
@require_permission("view_runtime_sessions")
def query_sessions(
    payload: SessionQuery,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionPage:
    """Page or count the current reader's sessions, keeping words out of URLs."""
    private_session_response(response)
    if payload.find_scope is not None:
        from preloop.api.endpoints.console_navigation import operator_id
        from preloop.models.crud import console_preference

        operator = operator_id(request, response, current_user)
        if payload.find_scope != console_preference.scope_key(current_user, operator):
            raise HTTPException(403, "The active account changed.")
    return session_reader.read_page(db, current_user, payload)


@router.get("/sessions/resolve")
@require_permission("view_runtime_sessions")
def resolve_session(
    response: Response,
    session_id: str = Query(..., max_length=64),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionRow:
    """Resolve an exact session or its permanent thread alias in viewer scope."""
    private_session_response(response)
    return session_reader.resolve(db, current_user, session_id)

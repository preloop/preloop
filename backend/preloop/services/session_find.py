"""Session selection combines cheap identity reads with ranked content search."""

from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.session_search_document import MAX_SESSION_RESULTS
from preloop.schemas.gateway_usage import AccountRuntimeSessionListResponse
from preloop.schemas.session_find import SessionFindRequest
from preloop.schemas.session_search import (
    SessionSearchFilters,
    SessionSearchRequest,
    SessionSearchResponse,
)
from preloop.services import session_search, session_search_audit
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService

_CONTENT_UNAVAILABLE = "Content search is unavailable. Showing identity matches."
_SEARCH_UNAVAILABLE = "Search is unavailable. Try again."


def _content_page(
    db: Session,
    *,
    account: models.Account,
    actor: session_search_audit.SearchActor,
    query: str,
    filters: SessionSearchFilters,
    withhold_gateway_cost: bool,
    owner_user_id: str | None,
    limit: int,
    offset: int,
) -> SessionSearchResponse:
    """Fill a finder page using the smaller audited keyword search windows."""

    def search(start: int, size: int) -> SessionSearchResponse:
        request = SessionSearchRequest(
            query=query,
            mode="keyword",
            limit=min(size, MAX_SESSION_RESULTS),
            offset=start,
            max_snippets_per_session=3,
            filters=filters,
        )

        def run() -> SessionSearchResponse:
            # Isolate a failing query without enclosing the audit commit and
            # refresh in a savepoint that the commit would close.
            with db.begin_nested():
                return session_search.search_sessions(
                    db,
                    account_id=account.id,
                    request=request,
                    owner_user_id=UUID(owner_user_id) if owner_user_id else None,
                    withhold_gateway_cost=withhold_gateway_cost,
                )

        return session_search_audit.audited_search(
            db, account_id=account.id, actor=actor, request=request, run=run
        )

    page = search(offset, limit)
    if limit <= MAX_SESSION_RESULTS:
        return page

    # Keep offsets tied to rank even if a concurrent write shifts a session
    # across a window boundary. Show each matching session only once.
    results = {row.runtime_session_id: row for row in page.results}
    elapsed = page.elapsed_ms
    total = page.total
    for start in range(
        offset + MAX_SESSION_RESULTS, offset + limit, MAX_SESSION_RESULTS
    ):
        if start >= total:
            break
        chunk = search(start, offset + limit - start)
        elapsed += chunk.elapsed_ms
        total = chunk.total
        for row in chunk.results:
            results.setdefault(row.runtime_session_id, row)
    return page.model_copy(
        update={
            "limit": limit,
            "results": list(results.values()),
            "elapsed_ms": elapsed,
            "total": total,
        }
    )


def find_sessions(
    db: Session,
    *,
    account: models.Account,
    payload: SessionFindRequest,
    actor: session_search_audit.SearchActor,
    can_search_content: bool,
    owner_user_id: str | None = None,
    withhold_gateway_cost: bool = False,
) -> AccountRuntimeSessionListResponse:
    """Return matching rows plus bounded family context in one HTTP response.

    Empty queries only read the list. For a text query the caller's content
    decision covers both the opening prompt lookup and the ranked index.
    Both paths apply the list filters before paging.
    """
    explorer = RuntimeSessionExplorerService(db)
    query = payload.query.strip()
    filters = payload.model_dump(exclude={"query", "offset", "limit", "session_ids"})
    content_denied = bool(query) and not can_search_content
    if content_denied:
        # The list can match opening prompts before it counts identity hits.
        filters["include_opening_prompts"] = False
        session_search_audit.record_search(
            db,
            account_id=account.id,
            actor=actor,
            query=query,
            mode="keyword",
            status=session_search_audit.STATUS_DENIED,
            reason="permission:search_session_content",
            limit=payload.limit,
            offset=payload.offset,
        )
    if owner_user_id is not None:
        filters["owner_user_id"] = owner_user_id
    try:
        with db.begin_nested():
            page = explorer.list_account_sessions(
                account=account,
                query=query or None,
                session_ids=[str(value) for value in payload.session_ids]
                if payload.session_ids is not None
                else None,
                **filters,
                offset=payload.offset,
                limit=payload.limit,
                include_related=True,
                include_source_only=not (
                    (payload.agent or "").strip() or (payload.agent_kind or "").strip()
                ),
            )
    except SQLAlchemyError:
        if not query:
            raise
        # Retain the list bounds even when its identity predicate failed.
        page = explorer.list_account_sessions(
            account=account,
            session_ids=[],
            **filters,
            offset=payload.offset,
            limit=payload.limit,
        )
        page.search_warning = (
            _SEARCH_UNAVAILABLE
            if content_denied
            else "Identity search is unavailable. Showing content matches."
        )
    page.next_offset = payload.offset + payload.limit if page.has_more else None
    if not query:
        return page
    if content_denied:
        page.search_warning = page.search_warning or _CONTENT_UNAVAILABLE
        return page
    if query:
        filters["start_date"] = page.period_start
        filters["end_date"] = page.period_end
        principals, source_types = explorer._resolve_agent_filters(
            account=account,
            agent=payload.agent,
            agent_kind=payload.agent_kind,
            owner_user_id=owner_user_id,
        )
        try:
            matches = _content_page(
                db,
                account=account,
                actor=actor,
                query=query,
                owner_user_id=owner_user_id,
                limit=payload.limit,
                offset=payload.offset,
                withhold_gateway_cost=withhold_gateway_cost,
                filters=SessionSearchFilters(
                    start_date=page.period_start,
                    end_date=page.period_end,
                    session_ids=payload.session_ids,
                    session_principals=principals,
                    session_source_types=source_types,
                    session_source_type=payload.session_source_type,
                    session_status=payload.status,
                    session_has_artifacts=payload.has_artifacts,
                    session_workspace_id=payload.workspace_id,
                ),
            )
        except SQLAlchemyError:
            page.search_warning = (
                _SEARCH_UNAVAILABLE if page.search_warning else _CONTENT_UNAVAILABLE
            )
            return page
        scope_ids = (
            {str(value) for value in payload.session_ids}
            if payload.session_ids is not None
            else None
        )
        match_ids = [
            str(result.runtime_session_id)
            for result in matches.results
            if scope_ids is None or str(result.runtime_session_id) in scope_ids
        ]
        if match_ids:
            content = explorer.list_account_sessions(
                account=account,
                **filters,
                session_ids=match_ids,
                limit=100,
            )
            by_id = {item.id: item for item in content.items}
            seen = {item.id for item in page.items}
            page.items.extend(
                by_id[sid] for sid in match_ids if sid in by_id and sid not in seen
            )
            page.matching_snippets = {
                str(result.runtime_session_id): result.snippets[0].text or ""
                for result in matches.results
                if result.snippets and str(result.runtime_session_id) in by_id
            }
        allowed = {item.id for item in page.items}
        visible_results = [
            result
            for result in matches.results
            if str(result.runtime_session_id) in allowed
        ]
        page.content_search = {
            **matches.model_dump(mode="json"),
            "results": [result.model_dump(mode="json") for result in visible_results],
        }
        page.matching_turns = {
            str(result.runtime_session_id): str(result.snippets[0].source_id)
            for result in visible_results
            if result.snippets
            and result.snippets[0].source_kind
            in {
                "transcript_message",
                "gateway_interaction",
                "tool_call",
                "operator_note",
            }
        }
        page.has_more = page.has_more or matches.total > payload.offset + payload.limit
        page.total = None if page.has_more else len(page.items)
    page.next_offset = payload.offset + payload.limit if page.has_more else None
    page.related_sessions, page.related_truncated = explorer.session_family(
        account=account,
        items=page.items,
        owner_user_id=UUID(owner_user_id) if owner_user_id else None,
        start_date=page.period_start,
        end_date=page.period_end,
    )
    return page

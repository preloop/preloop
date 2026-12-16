"""Account-wide artifact search: ``GET /api/v1/artifacts`` (#1086).

Users with ``view_runtime_sessions`` search every session's artifacts in
their account. Items are the session artifact descriptor (#1080) plus the
session title and agent name; ``q`` adds a redacted excerpt with hit offsets.
"""

from __future__ import annotations

from datetime import datetime, UTC
from typing import Any, Literal
from uuid import UUID
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from preloop.services.artifact_deposit import (
    decode_cursor,
    encode_cursor,
    parse_label_filters,
    describe,
)
from preloop.services.session_search_index import artifact_header
from preloop.models.crud import runtime_session_artifact as files
from preloop.models.crud import crud_session_search_document
from preloop.services.member_scope import own_work_user_id
from preloop.services.record_expiry import require_console, projection, effective
from preloop.api.endpoints.console_navigation import permitted_children
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User as UserModel
from preloop.schemas.runtime_session_artifact import ArtifactSearchOut
from preloop.services import artifact_search
from preloop.services.analytics_history import history_cutoff
from preloop.services.artifact_deposit import LIST_LIMIT_DEFAULT, ArtifactDepositError
from preloop.services.member_scope import restrict_artifact_search
from preloop.utils.permissions import require_permission

router = APIRouter()


@router.get(
    "/artifacts",
    response_model=ArtifactSearchOut,
    responses={
        401: {"description": "Missing or invalid credentials"},
        403: {"description": "User lacks view_runtime_sessions"},
        422: {"description": "Bad kind, label, id, date, limit or cursor"},
    },
)
@require_permission("view_runtime_sessions")
def search_artifacts(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    q: Optional[str] = Query(
        None, description="Full text over artifact text chunks, plus name."
    ),
    kind: list[str] = Query(default_factory=list, description="Repeatable."),
    label: list[str] = Query(
        default_factory=list,
        description="Repeatable `key:value`; all must match.",
    ),
    agent_id: Optional[str] = Query(None),
    tool_name: Optional[str] = Query(None, max_length=255),
    producer: Optional[str] = Query(None, max_length=64),
    runtime_session_id: Optional[str] = Query(None),
    created_from: Optional[datetime] = Query(
        None, alias="from", description="ISO 8601; `created_at >= from`."
    ),
    created_to: Optional[datetime] = Query(
        None, alias="to", description="ISO 8601; `created_at < to`."
    ),
    held: Optional[bool] = Query(None, description="Legal hold state."),
    availability: Optional[str] = Query(
        None, description="available, evicted or expired."
    ),
    limit: int = Query(LIST_LIMIT_DEFAULT, description="1 to 200."),
    cursor: Optional[str] = Query(None),
) -> ArtifactSearchOut:
    """Search artifacts across sessions, newest first, with facets.

    Ordered by ``created_at`` then id (also with ``q``) so the cursor is
    stable while artifacts arrive. Facets count kinds and ``labels.site``
    over the whole filter, up to 10000 rows (``facets_truncated``).
    """
    try:
        found = artifact_search.search(
            db,
            account_id=account.id,
            q=q,
            kinds=kind,
            labels=label,
            agent_id=agent_id,
            tool_name=tool_name,
            producer=producer,
            runtime_session_id=runtime_session_id,
            created_from=created_from,
            created_to=created_to,
            held=held,
            availability=availability,
            limit=limit,
            cursor=cursor,
            session_cutoff=history_cutoff(db, account=account),
        )
    except ArtifactDepositError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None
    return restrict_artifact_search(db, current_user, found)


class FileSelection(BaseModel):
    """A session restriction is part of the predicate, before pagination."""

    model_config = ConfigDict(extra="forbid")
    q: str = Field("", max_length=500)
    kind: list[str] = Field(default_factory=list, max_length=32)
    label: list[str] = Field(default_factory=list, max_length=32)
    agent_id: UUID | None = None
    tool_name: str | None = None
    runtime_session_id: UUID | None = None
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    held: bool | None = None
    availability: Literal["available", "expired", "evicted", "unavailable"] | None = (
        None
    )
    order: Literal["newest", "oldest"] = "newest"


@router.post("/artifacts/records/{mode}", dependencies=[Depends(require_console)])
@require_permission("view_runtime_sessions")
def file_records(
    mode: Literal["page", "count"],
    selection: FileSelection,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    cursor: str | None = Query(None, max_length=128),
    limit: int = Query(50, ge=1, le=50),
) -> dict[str, Any]:
    """Project actual availability and count only readable session files."""
    if selection.start and selection.end and selection.start >= selection.end:
        raise HTTPException(422, "Choose an end after start.")
    try:
        labels = [parse_label_filters([value]) for value in selection.label]
        before = decode_cursor(cursor) if cursor else None
    except ValueError as exc:
        raise HTTPException(422, "Check the labels and page cursor.") from exc
    filters = dict(
        created_from=selection.start,
        created_to=selection.end,
        session_cutoff=history_cutoff(db, account=account),
    )
    scope = dict(
        account_id=account.id,
        owner_id=own_work_user_id(db, current_user),
        now=datetime.now(UTC),
    )
    restricted = dict(
        **filters,
        query=selection.q,
        kinds=selection.kind,
        labels=labels,
        agent_id=selection.agent_id,
        tool_name=selection.tool_name,
        runtime_session_id=selection.runtime_session_id,
        held=selection.held,
    )
    if mode == "count":
        matched = files.evidence_files(
            db,
            **scope,
            filters=restricted,
            count=True,
            availability=selection.availability,
        )
        total = files.evidence_files(db, **scope, filters=filters, count=True)
        facets = files.evidence_files(
            db,
            **scope,
            filters=restricted,
            facets=True,
            availability=selection.availability,
        )
        return {"matched": matched, "total": total, "facets": facets}
    rows = files.evidence_files(
        db,
        **scope,
        filters=restricted,
        availability=selection.availability,
        before=before,
        limit=limit + 1,
        oldest=selection.order == "oldest",
    )
    page = rows[:limit]
    excerpts = (
        crud_session_search_document.artifact_excerpts(
            db,
            account_id=account.id,
            artifact_ids=[r[0].id for r in page],
            query=selection.q,
            headers={str(r[0].id): artifact_header(r[0]) for r in page},
        )
        if selection.q
        else {}
    )
    rule = effective(db, account)["runtime_sessions"]
    can_export = "events" in permitted_children(db, current_user).get("audit", [])
    results = []
    for file, title, agent, held, state, stamp in page:
        hit = excerpts.get(str(file.id))
        results.append(
            {
                **describe(file).model_dump(mode="json"),
                "session_title": title,
                "agent_name": agent,
                "availability": state,
                "legal_hold": held,
                "expires_at": file.expires_at,
                "can_include": can_export and state == "available",
                "retention": projection(rule, stamp, held=held),
                "excerpt": artifact_search.split_highlights(hit[0]) if hit else None,
                "cue_start": hit[1] if hit and file.kind == "transcript" else None,
            }
        )
    return {
        "items": results,
        "nextCursor": encode_cursor(page[-1][0]) if len(rows) > limit else None,
    }

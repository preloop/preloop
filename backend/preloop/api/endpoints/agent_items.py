"""Human items for the CLI's local MCP bridge (``/agents/items``).

The bridge shows an ``ask_user`` question as a terminal dialog while the same
question is open in Preloop; the first answer wins. These routes let it file
the item without blocking, read it back, answer it from the dialog, and
acknowledge that a session picked the answer up.

Every route authenticates as the agent's runtime credential (the bearer
``/agents/permission-check`` takes) and is refused for an account without
``meta_data.human_items_enabled``. Rules live in ``services/human_items.py``.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse

from preloop.api.endpoints.agent_permission import (
    PermissionIdentity,
    _resolve_permission_identity,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.models.crud import human_items as crud_items
from preloop.models.db.session import get_async_db_session, get_session_factory
from preloop.models.models.approval_request import ApprovalRequest
from preloop.schemas.human_items import (
    HumanItemConflict,
    HumanItemCreate,
    HumanItemExpireResult,
    HumanItemFiled,
    HumanItemList,
    HumanItemState,
    HumanItemTerminalAnswer,
)
from preloop.services import human_items

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agents/items", tags=["Human Items"])

#: Header that carries an item's one-time token on reads.
ITEM_TOKEN_HEADER = "X-Preloop-Item-Token"


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


async def _authenticate(
    authorization: Optional[str],
) -> tuple[PermissionIdentity, dict[str, Any], Optional[UUID]]:
    """The agent credential, its account's ``meta_data`` and its items' user.

    The user is the one the credential was issued for. A durable
    managed-agent credential authenticates as the agent, so its identity
    carries no user id; its key row still names that user, and items are
    owned by the user of the credential that filed them.

    Raises:
        HTTPException: 401 or 403 when the credential is refused, and 403
            when the account does not have human items enabled.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    identity = await run_db_off_loop(lambda: _resolve_permission_identity(token))
    meta = await run_db_off_loop(lambda: human_items.account_meta(identity.account_id))
    if not human_items.human_items_enabled(meta):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "human_items_disabled",
                "message": "Human items are not enabled for this account.",
            },
        )
    owner = identity.user_id
    if owner is None:
        owner = await run_db_off_loop(lambda: _credential_user_id(identity))
    if owner is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime credential is not issued to a user",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return identity, meta, owner


def _credential_user_id(identity: PermissionIdentity) -> Optional[UUID]:
    with get_session_factory()() as db:
        return crud_items.credential_user_id(db, identity.api_key_id)


def _now() -> datetime:
    return human_items._utcnow()


# ---------------------------------------------------------------------------
# Row -> wire state
# ---------------------------------------------------------------------------


def _state(db: Any, row: ApprovalRequest, *, now: datetime) -> HumanItemState:
    args = row.tool_args if isinstance(row.tool_args, dict) else {}
    decided = row.status in ("approved", "declined")
    return HumanItemState(
        id=row.id,
        status=row.status,
        tool_name=row.tool_name,
        question=args.get("question"),
        options=[str(o) for o in args.get("options") or []],
        kind=row.item_kind,  # type: ignore[arg-type]
        urgency=row.urgency,  # type: ignore[arg-type]
        effective_urgency=human_items.effective_urgency(  # type: ignore[arg-type]
            row.item_kind, row.last_polled_at, row.urgency, now=now
        ),
        due_at=row.due_at,
        repo_key=row.repo_key,
        requested_at=row.requested_at,
        resolved_at=row.resolved_at,
        answer=row.approver_comment if decided else None,
        structured_answer=row.structured_answer if decided else None,
        answered_via=row.answered_via if decided else None,  # type: ignore[arg-type]
        answered_by=human_items._answered_by(db, row) if decided else None,
        outcome=human_items.item_outcome(row),  # type: ignore[arg-type]
        unverified=decided and row.answered_via == "terminal",
        picked_up_at=row.picked_up_at,
        defaulted_at=row.defaulted_at,
        held_at=row.held_at,
        last_polled_at=row.last_polled_at,
        delivery_stale=row.delivery_stale_at is not None,
    )


def _conflict(state: HumanItemState) -> JSONResponse:
    body = HumanItemConflict(
        status=state.status,
        answer=state.answer,
        answered_via=state.answered_via,
        answered_by=state.answered_by,
    )
    return JSONResponse(status_code=409, content=body.model_dump(mode="json"))


def _load(db: Any, item_id: UUID, identity: PermissionIdentity) -> ApprovalRequest:
    row = crud_items.get_item(db, request_id=item_id, account_id=identity.account_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return row


def _require_owner(db: Any, row: ApprovalRequest, user_id: UUID) -> None:
    """Without the item token, only the item's own user may touch it."""
    owner = crud_items.item_user_id(db, row)
    if owner is None or owner != user_id:
        raise HTTPException(status_code=404, detail="Item not found")


def _check_token(row: ApprovalRequest, token: Optional[str]) -> None:
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "item_token_required", "message": "Item token required"},
        )
    if not human_items.token_matches(row.terminal_token_hash, token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "invalid_item_token", "message": "Invalid item token"},
        )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("", response_model=HumanItemFiled, status_code=201)
async def file_item(
    payload: HumanItemCreate, authorization: Optional[str] = Header(None)
) -> HumanItemFiled:
    """File a human item without blocking and return its one-time token.

    Same policy, workflow resolution, notifications and approval machinery
    as ``ask_user`` (``require_approval`` in file-only mode). A call the
    account's rules deny is refused with 403 and a ``code``.
    """
    from preloop.services.approval_attribution import (
        CallerAttribution,
        caller_attribution_override,
    )
    from preloop.services.approval_helper import require_approval
    from preloop.services.question_schema import (
        QuestionSchemaError,
        normalize_input_schema,
        normalize_items,
        validate_schema_items,
    )

    identity, meta, _user_id = await _authenticate(authorization)
    if not await run_db_off_loop(
        lambda: human_items.ask_user_enabled_for(identity, meta)
    ):
        raise HTTPException(
            status_code=403,
            detail={"code": "tool_disabled", "message": "ask_user is disabled"},
        )
    # The policy an MCP ask_user call passes in DynamicFastMCP.call_tool:
    # sensitive-data rules, access rules and a resource owner's ceiling. It
    # sees the arguments an MCP call would carry, so the repository and the
    # dialog flag (which the CLI adds) are left out.
    call_arguments = payload.model_dump(
        exclude={"repository", "dialog_shown"}, exclude_none=True
    )
    policy = await human_items.evaluate_filing_policy(identity, call_arguments)
    if policy.denial:
        raise HTTPException(
            status_code=403,
            detail={"code": policy.code, "message": policy.denial},
        )
    if policy.arguments is not call_arguments:
        # A sensitive-data rule redacts what the tool receives: file the
        # redacted question, as the MCP tool would.
        payload = HumanItemCreate.model_validate(
            {
                **policy.arguments,
                "repository": payload.repository,
                "dialog_shown": payload.dialog_shown,
            }
        )
    options = [str(o) for o in (payload.options or []) if str(o).strip()]
    try:
        spec = human_items.validate_item_arguments(
            kind=payload.kind,
            urgency=payload.urgency,
            due=payload.due,
            default_option=payload.default_option,
            apply_default_at_due=payload.apply_default_at_due,
            blocks=payload.blocks,
            source=payload.source,
            continuation=(
                payload.continuation.model_dump(exclude_none=True)
                if payload.continuation
                else None
            ),
            options=options,
            meta_data=meta,
        )
        dropped: set[str] = set()
        schema = normalize_input_schema(payload.input_schema)
        rows = normalize_items(payload.items, dropped_keys=dropped)
        validate_schema_items(schema, rows)
    except (human_items.HumanItemError, QuestionSchemaError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    workflow_id, error, _meta = await run_db_off_loop(
        lambda: human_items.resolve_question_workflow(
            identity.account_id, payload.approval_workflow
        )
    )
    if error or workflow_id is None:
        raise HTTPException(status_code=422, detail=error)

    arguments: dict[str, Any] = {
        "is_question": True,
        "question": payload.question,
        "options": options,
        "allow_free_text": bool(payload.allow_free_text),
        "context": payload.context or "",
    }
    if rows:
        arguments["items"] = rows
    if schema:
        arguments["input_schema"] = schema
    if dropped:
        arguments["dropped_item_keys"] = sorted(dropped)
    arguments.update(spec.tool_args)

    token, token_hash = human_items.new_item_token()
    extra = {
        "repo_key": human_items.repo_key_for(payload.repository),
        "dialog_shown": bool(payload.dialog_shown),
        "terminal_token_hash": token_hash,
    }
    attribution = CallerAttribution(
        managed_agent_id=identity.managed_agent_id,
        runtime_session_id=identity.runtime_session_id,
        api_key_id=identity.api_key_id,
        execution_id=str(identity.flow_execution_id)
        if identity.flow_execution_id
        else None,
        managed_agent_name=identity.managed_agent_name,
    )
    with caller_attribution_override(attribution):
        _answered, message = await require_approval(
            tool_name="ask_user",
            tool_source="builtin",
            account_id=identity.account_id,
            arguments=arguments,
            workflow_id=workflow_id,
            return_comment_on_approve=True,
            requested_timeout_seconds=payload.timeout_seconds,
            rule_context=policy.rule_context,
            **human_items.require_approval_item_kwargs(spec, extra_columns=extra),
        )
    try:
        filed = json.loads(message) if message else None
    except ValueError:
        filed = None
    if not isinstance(filed, dict) or filed.get("status") != "filed":
        raise HTTPException(
            status_code=409,
            detail={"code": "not_filed", "message": message or "Not filed"},
        )
    allowed = await run_db_off_loop(
        lambda: human_items.terminal_answer_allowed_for(filed["request_id"], meta=meta)
    )
    return HumanItemFiled(
        id=UUID(filed["request_id"]),
        token=token,
        terminal_answer_allowed=allowed,
        status=filed.get("request_status") or "pending",
        warnings=list(spec.warnings),
    )


@router.get("", response_model=HumanItemList)
async def list_items(
    status_filter: Optional[str] = Query(
        None, alias="status", description="open | answered"
    ),
    repo_key: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
) -> HumanItemList:
    """Open and answered-not-picked-up items for the credential's user.

    A list read never stamps ``last_polled_at``: only a token-bearing read
    of one item is a waiting signal.
    """
    identity, _meta, user_id = await _authenticate(authorization)
    if status_filter not in (None, "open", "answered"):
        raise HTTPException(status_code=422, detail="status must be open or answered")

    def read() -> HumanItemList:
        with get_session_factory()() as db:
            now = _now()
            rows = crud_items.list_for_user(
                db,
                account_id=identity.account_id,
                user_id=user_id,
                status=status_filter,
                repo_key=human_items.normalize_repo_key(repo_key),
            )
            return HumanItemList(items=[_state(db, row, now=now) for row in rows])

    return await run_db_off_loop(read)


@router.post("/expire", response_model=HumanItemExpireResult)
async def expire_items(
    authorization: Optional[str] = Header(None),
) -> HumanItemExpireResult:
    """Apply defaults and holds to the caller's past-due items."""
    identity, meta, user_id = await _authenticate(authorization)
    return await human_items.expire_due_items(
        account_id=identity.account_id, user_id=user_id, meta_data=meta
    )


@router.get("/{item_id}", response_model=HumanItemState)
async def get_item(
    item_id: UUID,
    authorization: Optional[str] = Header(None),
    item_token: Optional[str] = Header(None, alias=ITEM_TOKEN_HEADER),
) -> HumanItemState:
    """Status of one item, and the answer once decided.

    A read that presents the item's valid token is the waiter's signal: it
    stamps ``last_polled_at``, at most once per 15 s per item. A read
    without the token is allowed for the item's own user and stamps nothing.
    """
    identity, _meta, user_id = await _authenticate(authorization)

    def read() -> HumanItemState:
        with get_session_factory()() as db:
            now = _now()
            row = _load(db, item_id, identity)
            if item_token is not None:
                _check_token(row, item_token)
                if row.status == "pending" and crud_items.stamp_polled(
                    db, request_id=row.id, now=now
                ):
                    db.refresh(row)
            else:
                _require_owner(db, row, user_id)
            return _state(db, row, now=now)

    return await run_db_off_loop(read)


@router.post(
    "/{item_id}/terminal-answer",
    response_model=HumanItemState,
    responses={409: {"model": HumanItemConflict}},
)
async def terminal_answer(
    item_id: UUID,
    payload: HumanItemTerminalAnswer,
    authorization: Optional[str] = Header(None),
) -> Any:
    """Answer from the terminal dialog; first answer wins.

    Accepted only when the item allows terminal answers (an ``ask_user``
    item, one-approval workflow, account switch on), the token matches and
    the item is still pending. Decided under the row lock with
    ``answered_via="terminal"`` and marked unverified. Deliberately skips
    the requester-credential rule and step-up; ``ApprovalService.
    record_terminal_answer`` limits that to one-approval ``ask_user`` rows.
    On conflict returns 409 with the recorded answer and its surface.
    """
    from preloop.services.approval_service import ApprovalService

    identity, meta, _user_id = await _authenticate(authorization)

    def precheck() -> tuple[bool, Optional[HumanItemState]]:
        with get_session_factory()() as db:
            row = _load(db, item_id, identity)
            _check_token(row, payload.token)
            if row.status != "pending":
                return False, _state(db, row, now=_now())
            allowed = human_items.terminal_answer_allowed_for(row.id, meta=meta, db=db)
            return allowed, None

    allowed, decided_state = await run_db_off_loop(precheck)
    if decided_state is not None:
        return _conflict(decided_state)
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "terminal_answer_not_allowed",
                "message": "This item must be answered in Preloop.",
            },
        )

    base_url = os.getenv("PRELOOP_URL", "http://localhost:8000")
    async with get_async_db_session() as async_db:
        service = ApprovalService(async_db, base_url)
        won, _row = await service.record_terminal_answer(item_id, payload.answer)

    def read() -> HumanItemState:
        with get_session_factory()() as db:
            return _state(db, _load(db, item_id, identity), now=_now())

    state = await run_db_off_loop(read)
    return state if won else _conflict(state)


@router.post("/{item_id}/ack", response_model=HumanItemState)
async def ack_item(
    item_id: UUID, authorization: Optional[str] = Header(None)
) -> HumanItemState:
    """Record that a session picked the answer up. Idempotent."""
    identity, _meta, user_id = await _authenticate(authorization)

    def ack() -> HumanItemState:
        with get_session_factory()() as db:
            row = _load(db, item_id, identity)
            _require_owner(db, row, user_id)
            if row.status not in ("approved", "declined"):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "not_answered", "message": "Not answered yet"},
                )
            now = _now()
            row = crud_items.mark_picked_up(db, row=row, now=now)
            return _state(db, row, now=now)

    return await run_db_off_loop(ack)

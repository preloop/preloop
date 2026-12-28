"""Operator note endpoints: send, list, cancel, and the harness-side pull.

Sending a note is a governed action, not a chat message. It requires
``control_managed_agent``, the same permission that already lets the caller
stop the agent, and it is written to the audit log before the API answers. The
API never reaches outside the caller's account: every target is resolved with
an account-scoped query, so an id from another account is a 404 and can never
become a delivery.

The pull route (``POST /agents/notes/pending``) is the other half, for agents
whose model calls bypass the gateway. It authenticates with the managed-agent
runtime bearer token and is called by a harness hook, a Claude Code channel
server or an inbox bridge. The model never calls it and never spends a token
deciding to.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from functools import partial

import anyio
from typing import Any, Optional, Tuple
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.jwt import authenticate_runtime_bearer_token
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_agent_control_command,
    crud_audit_log,
    crud_managed_agent,
    crud_runtime_session,
)
from preloop.models.db.session import get_db_session, get_session_factory
from preloop.schemas.operator_notes import (
    OperatorNoteAuthor,
    OperatorNoteState,
    OperatorNoteAckRequest,
    OperatorNoteAckResponse,
    OperatorNoteCreate,
    OperatorNoteList,
    OperatorNotePendingRequest,
    OperatorNotePendingResponse,
    OperatorNoteResponse,
    OperatorNoteSessionTarget,
    OperatorNoteSessionTargets,
    OperatorSessionEndRequest,
    OperatorSessionEndResponse,
)
from preloop.services import operator_notes
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)

router = APIRouter()

#: Sending a note is the same class of act as stopping the agent, so it takes
#: the same permission. The decorator enforces it on EE; ``CONTROL_PERMISSION``
#: with :func:`ensure_permission_in_oss` enforces the equivalent on OSS builds,
#: where the decorator is a no-op and a viewer would otherwise be able to steer
#: someone else's run.
CONTROL_PERMISSION = "control_managed_agent"

#: Re-exported from the service, which owns it now that the ``send_note``
#: builtin tool counts against the same ceiling with an agent as the author.
NOTE_RATE_LIMIT_PER_HOUR = operator_notes.NOTE_RATE_LIMIT_PER_HOUR
CHILDREN_PAGE_SIZE = 50


def _to_response(note: Any) -> OperatorNoteResponse:
    """Serialise one stored note, including where and how it landed."""
    if getattr(note, "kind", None) == "command":
        return OperatorNoteResponse(
            note_id=note.command_id,
            command_id=note.command_id,
            state=operator_notes.note_state(note),
            text=(note.envelope or {}).get("payload", {}).get("text", ""),
            managed_agent_id=note.managed_agent_id,
            runtime_session_id=note.runtime_session_id,
            author=OperatorNoteAuthor(user_id=note.created_by_user_id),
            created_at=note.created_at,
            expires_at=note.expires_at,
        )
    return OperatorNoteResponse(
        note_id=note.command_id,
        state=operator_notes.note_state(note),
        text=note.body or "",
        managed_agent_id=note.managed_agent_id,
        runtime_session_id=note.runtime_session_id,
        next_session=(note.envelope or {}).get("metadata", {}).get("next_session")
        is True,
        author=OperatorNoteAuthor(
            user_id=note.created_by_user_id,
            agent_id=getattr(note, "created_by_managed_agent_id", None),
            display=note.author_display,
            auth_method=note.author_auth_method,
        ),
        created_at=note.created_at,
        expires_at=note.expires_at,
        claimed_at=note.claimed_at,
        expired_at=note.expired_at,
        undeliverable_at=note.undeliverable_at,
        undeliverable_reason=note.undeliverable_reason,
        delivered_at=note.delivered_at,
        delivery_channel=note.delivery_channel,
        delivery_event=note.delivery_event,
        delivered_turn_index=note.delivered_turn_index,
        delivery_request_kind=operator_notes.delivery_request_kind(note),
        acknowledged_turn_id=note.acknowledged_turn_id,
        cancelled_at=note.cancelled_at,
    )


def _resolve_target(
    db: Session, *, account_id: str, payload: OperatorNoteCreate
) -> Tuple[Optional[UUID], Optional[UUID]]:
    """Resolve the note's target to (managed agent, runtime session).

    Delegates to the shared resolver so this route and the ``send_note``
    builtin tool reach exactly the same set of targets, and translates its
    "not in this account" into the 404 the API has always returned.
    """
    try:
        session_id = payload.runtime_session_id
        if payload.alias or payload.external_session_id:
            if payload.alias:
                matches = crud_runtime_session.resolve_alias(
                    db, account_id=account_id, alias=payload.alias
                )
            else:
                from preloop.services.agent_session_lineage import (
                    resolve_external_session,
                )

                matches = resolve_external_session(
                    db,
                    account_id=account_id,
                    external_session_id=payload.external_session_id,
                )
            if not matches:
                raise operator_notes.NoteTargetError(
                    "No matching session in this account."
                )
            if len(matches) > 1:
                raise HTTPException(
                    status_code=409,
                    detail="target_ambiguous: name a runtime_session_id",
                )
            session_id = matches[0].id
        target_agent_id, target_session_id = operator_notes.resolve_note_target(
            db,
            account_id=account_id,
            agent_id=payload.agent_id,
            runtime_session_id=session_id,
            execution_id=payload.execution_id,
        )
        return target_agent_id, None if payload.next_session else target_session_id
    except operator_notes.NoteTargetError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=exc.detail
        ) from exc


def _author_auth_method(db: Session, request: Request) -> str:
    """Name the credential this request's author used, derived server side.

    Never taken from a header the sender controls: the classification itself
    lives in the service, which also knows the agent case.
    """
    header = request.headers.get("authorization") or ""
    token = header.split(" ", 1)[1].strip() if " " in header else ""
    return operator_notes.classify_author_auth_method(db, token=token)


def _resume_note_target(
    db: Session,
    *,
    current_user: models.User,
    payload: OperatorNoteCreate,
    agent_id: Any,
    session_id: Any,
) -> Any:
    """Run the same consent-checked prompt path from the sync note handler."""
    from preloop.api.endpoints.agent_control import _route_managed_agent_prompt
    from preloop.schemas.agent_control import AgentControlSendMessageRequest

    response = anyio.from_thread.run(
        partial(
            _route_managed_agent_prompt,
            agent_id=str(agent_id),
            request=AgentControlSendMessageRequest(
                message=payload.text,
                target_session_id=session_id,
                metadata={"source": payload.source},
            ),
            current_user=current_user,
            db=db,
        )
    )
    return crud_agent_control_command.get_for_consumer(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent_id,
        command_id=response.command_id,
    )


def _create_note(
    db: Session,
    *,
    request: Request,
    current_user: models.User,
    payload: OperatorNoteCreate,
    route_session: bool = True,
    commit: bool = True,
    count_by_session: bool = False,
) -> Any:
    """Persist one note, audited before the author is told it worked."""
    ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)
    account_id = str(current_user.account_id)
    managed_agent_id, runtime_session_id = _resolve_target(
        db, account_id=account_id, payload=payload
    )

    if route_session and runtime_session_id is not None:
        from preloop.services.agent_control_dispatch import (
            resolve_session_control_mode,
            resume_command,
            native_control_session,
            session_managed_agent,
        )

        session = crud_runtime_session.get_account_session(
            db, account_id=account_id, runtime_session_id=runtime_session_id
        )
        custom_agent = (
            session_managed_agent(db, account_id=account_id, session=session)
            if session is not None and session.session_source_type == "custom"
            else None
        )
        if session is not None and native_control_session(custom_agent, session):
            decision = resolve_session_control_mode(
                db, account_id=account_id, session=session
            )
            # An explicit note keeps its meaning: a queued prompt is a Talk
            # follow-up, so a note on a busy session stays a note.
            if (
                decision.mode == "command"
                and not decision.queued
                and not decision.daemon_thread_id
                and decision.agent is not None
            ):
                return _resume_note_target(
                    db,
                    current_user=current_user,
                    payload=payload,
                    agent_id=decision.agent.id,
                    session_id=runtime_session_id,
                )
            if decision.reason_code in {"agent_blocked", "herdr_unavailable"}:
                raise HTTPException(
                    409, {"code": decision.reason_code, "message": decision.reason}
                )
            # ``session_owner_unknown`` only means nothing confirmed the run
            # recently. A note needs no owner: it waits for the run's next hook
            # or expires, so a quiet worker can still be steered.
            if not decision.daemon_thread_id and decision.reason_code not in {
                "session_owner_unknown",
                "terminal_session",
                "turn_in_progress",
                "not_managed",
            }:
                raise HTTPException(
                    409,
                    {
                        "code": "session_unavailable",
                        "message": decision.reason,
                        "resume_command": resume_command(session, decision.agent),
                    },
                )

    now = datetime.now(timezone.utc)
    recent = crud_agent_control_command.count_recent_notes_by_author(
        db,
        account_id=account_id,
        managed_agent_id=None if count_by_session else managed_agent_id,
        runtime_session_id=(
            runtime_session_id if count_by_session or managed_agent_id is None else None
        ),
        created_by_user_id=current_user.id,
        since=(now - timedelta(hours=1)).replace(tzinfo=None),
    )
    if recent >= NOTE_RATE_LIMIT_PER_HOUR:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit reached: {NOTE_RATE_LIMIT_PER_HOUR} notes per "
                "hour per agent or session. Steering this often usually "
                "means restarting with a better prompt."
            ),
        )

    note_id = operator_notes.new_note_id()
    author_display = (
        current_user.full_name or current_user.username or current_user.email
    )
    auth_method = _author_auth_method(db, request)
    ttl = payload.expires_in_seconds or operator_notes.DEFAULT_NOTE_TTL_SECONDS
    expires_at = now + timedelta(seconds=ttl)
    envelope = operator_notes.build_note_envelope(
        note_id=note_id,
        body=payload.text,
        runtime_session_id=str(runtime_session_id) if runtime_session_id else None,
        managed_agent_id=str(managed_agent_id) if managed_agent_id else None,
        author_user_id=str(current_user.id),
        author_display=author_display,
        author_auth_method=auth_method,
        created_at=now,
        expires_at=expires_at,
    )
    if payload.next_session:
        envelope.setdefault("metadata", {})["next_session"] = True
    note = crud_agent_control_command.create_note(
        db,
        account_id=account_id,
        managed_agent_id=managed_agent_id,
        runtime_session_id=runtime_session_id,
        note_id=note_id,
        body=payload.text,
        envelope=envelope,
        author_display=author_display,
        author_auth_method=auth_method,
        created_by_user_id=current_user.id,
        expires_at=expires_at,
        source=payload.source,
        commit=False,
    )
    # Written before the note can be delivered, and before the author is told
    # it worked: a note the model saw is never missing from the record.
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=current_user.id,
        action=operator_notes.AUDIT_NOTE_SENT,
        resource_type="operator_note",
        resource_id=note_id,
        status="success",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        details={
            "source": payload.source,
            "next_session": payload.next_session,
            "correlation_id": str(payload.correlation_id)
            if payload.correlation_id
            else None,
            "note_id": note_id,
            "managed_agent_id": str(managed_agent_id) if managed_agent_id else None,
            "runtime_session_id": (
                str(runtime_session_id) if runtime_session_id else None
            ),
            "author_display": author_display,
            "author_auth_method": auth_method,
            "expires_at": expires_at.isoformat(),
            "body_chars": len(payload.text),
        },
        commit=False,
    )
    from preloop.services.event_webhooks.emitters import emit_agent_note_sent

    emit_agent_note_sent(db, note)
    if commit:
        db.commit()
        db.refresh(note)
    return note


@router.post(
    "/operator-notes",
    response_model=OperatorNoteResponse | OperatorNoteList,
    status_code=status.HTTP_201_CREATED,
    tags=["Operator Notes"],
)
@require_permission(CONTROL_PERMISSION)
# Declared ``def`` rather than ``async def`` on purpose, here and on the two
# routes below: they hold a synchronous ``Session``, and FastAPI runs sync
# handlers on the threadpool, so a pool checkout here can never block the event
# loop the liveness probe shares (``tests/api/test_event_loop_pool_wait.py``).
def create_operator_note(
    request: Request,
    payload: OperatorNoteCreate,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OperatorNoteResponse | OperatorNoteList:
    """Send a note to a running agent, delivered at its next turn boundary."""
    if payload.children:
        ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)

        parent = crud_runtime_session.get_account_session(
            db,
            account_id=current_user.account_id,
            runtime_session_id=payload.parent_session_id,
        )
        if parent is None:
            raise HTTPException(
                status_code=404, detail="Parent session not found in this account"
            )
        batch = payload.children == "all"
        cursor = None
        if payload.children_cursor is not None:
            cursor = crud_runtime_session.get_account_session(
                db,
                account_id=current_user.account_id,
                runtime_session_id=payload.children_cursor,
            )
            if cursor is None or cursor.parent_session_id != parent.id:
                raise HTTPException(404, "Child cursor not found for this parent")
        children = crud_runtime_session.list_live_children(
            db,
            account_id=str(current_user.account_id),
            parent_session_ids=[parent.id],
            limit=CHILDREN_PAGE_SIZE + 1 if batch else 1,
            page_by_creation=batch,
            cursor=cursor,
        )
        if not children:
            if cursor is not None:
                return OperatorNoteList()
            raise HTTPException(status_code=404, detail="no_live_children")
        next_cursor = None
        if len(children) > CHILDREN_PAGE_SIZE:
            children = children[:CHILDREN_PAGE_SIZE]
            next_cursor = children[-1].id
        notes = []
        for child in children:
            target = payload.model_copy(
                update={
                    "children": None,
                    "children_cursor": None,
                    "parent_session_id": None,
                    "runtime_session_id": child.id,
                }
            )
            notes.append(
                _to_response(
                    _create_note(
                        db,
                        request=request,
                        current_user=current_user,
                        payload=target,
                        route_session=not batch,
                        count_by_session=batch,
                        commit=not batch,
                    )
                )
            )
        if batch:
            # One session-pinned note per child. A shared control agent does
            # not redirect the batch to its current conversation.
            db.commit()
            return OperatorNoteList(
                notes=notes, total=len(notes), next_child_cursor=next_cursor
            )
        return notes[0]
    note = _create_note(db, request=request, current_user=current_user, payload=payload)
    return _to_response(note)


@router.get(
    "/operator-notes",
    response_model=OperatorNoteList,
    tags=["Operator Notes"],
)
@require_permission(CONTROL_PERMISSION)
def list_operator_notes(
    agent_id: Optional[UUID] = Query(None),
    runtime_session_id: Optional[UUID] = Query(None),
    execution_id: Optional[UUID] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    state: Optional[OperatorNoteState] = Query(None),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OperatorNoteList:
    """List notes for one agent, session or execution, newest first.

    Paged with ``limit``/``offset``; ``total`` counts every match, so a page
    can say "Notes (N)" and load older ones on demand.
    """
    ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)
    account_id = str(current_user.account_id)

    def _load() -> tuple[list[Any], int]:
        session_id = runtime_session_id
        if execution_id is not None:
            session = operator_notes.session_for_execution(
                db, account_id=account_id, execution_id=execution_id
            )
            if session is None:
                return [], 0
            session_id = session.id
        elif (
            session_id is not None
            and crud_runtime_session.get_account_session(
                db, account_id=account_id, runtime_session_id=str(session_id)
            )
            is None
        ):
            return [], 0
        if agent_id is None and session_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Name an agent_id, runtime_session_id or execution_id",
            )
        crud_agent_control_command.expire_notes(
            db, account_id=account_id, now=datetime.now(timezone.utc)
        )
        db.commit()
        scope = {
            "account_id": account_id,
            "managed_agent_id": agent_id,
            "runtime_session_id": session_id,
            "state": state,
        }
        notes = crud_agent_control_command.list_notes(
            db, limit=limit, offset=offset, **scope
        )
        if offset == 0 and len(notes) < limit:
            return notes, len(notes)
        return notes, crud_agent_control_command.count_notes(db, **scope)

    notes, total = _load()
    return OperatorNoteList(notes=[_to_response(note) for note in notes], total=total)


@router.get(
    "/operator-notes/session-targets",
    response_model=OperatorNoteSessionTargets,
    tags=["Operator Notes"],
)
@require_permission(CONTROL_PERMISSION)
def list_operator_note_session_targets(
    agent_id: UUID = Query(...),
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OperatorNoteSessionTargets:
    """List the agent's live conversations that an operator can explicitly steer."""
    ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)
    account_id = str(current_user.account_id)
    agent = crud_managed_agent.get_for_account(
        db, account_id=account_id, agent_id=str(agent_id)
    )
    if agent is None:
        raise HTTPException(status_code=404, detail="Managed agent not found")
    sessions, total = crud_runtime_session.list_note_targets(
        db, account_id=account_id, agent=agent, limit=limit, offset=offset
    )
    return OperatorNoteSessionTargets(
        sessions=[
            OperatorNoteSessionTarget(
                id=session.id,
                alias=session.alias,
                session_source_type=session.session_source_type,
                started_at=(
                    session.started_at
                    if session.started_at.tzinfo is not None
                    else session.started_at.replace(tzinfo=timezone.utc)
                ),
                session_reference=session.session_reference,
            )
            for session in sessions
        ],
        total=total,
    )


@router.get(
    "/operator-notes/{note_id}",
    response_model=OperatorNoteResponse,
    tags=["Operator Notes"],
)
@require_permission(CONTROL_PERMISSION)
def get_operator_note(
    note_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OperatorNoteResponse:
    """Read one delivery receipt within the same account and permission as list."""
    ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)
    account_id = str(current_user.account_id)
    note = crud_agent_control_command.get_note(
        db, account_id=account_id, note_id=note_id
    )
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found")
    crud_agent_control_command.expire_notes(
        db, account_id=account_id, now=datetime.now(timezone.utc)
    )
    db.commit()
    return _to_response(note)


@router.post(
    "/operator-notes/{note_id}/cancel",
    response_model=OperatorNoteResponse,
    tags=["Operator Notes"],
)
@require_permission(CONTROL_PERMISSION)
def cancel_operator_note(
    note_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OperatorNoteResponse:
    """Withdraw a note that has not been delivered yet.

    Cancelling is a state, never a delete. A delivered note cannot be unsent,
    so this returns it unchanged and the caller can see why.
    """

    def _cancel() -> Any:
        ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)
        note = crud_agent_control_command.cancel_note(
            db,
            account_id=str(current_user.account_id),
            note_id=note_id,
            cancelled_at=datetime.now(timezone.utc),
            cancelled_by_user_id=current_user.id,
        )
        if note is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Note not found"
            )
        return note

    return _to_response(_cancel())


def _hosted_runner_session_id(
    db: Session, context: Any, external_session_id: Optional[str]
) -> Optional[str]:
    """The runner session hosting this harness id, when the caller may use it.

    A runner-hosted harness (#1482) reports the id the runner minted. Its
    hooks run as the session's actor or as the runner's owner; the same rule
    as the permission hook decides (``runner_session_for_external``).
    """
    external = (external_session_id or "").strip()
    if not external:
        return None
    from preloop.services.agent_session_lineage import runner_session_for_external

    try:
        hosted = runner_session_for_external(
            db,
            account_id=str(context.api_key.account_id),
            external_session_id=external,
            # A key without a human creator is checked as itself, so the
            # runner-session ownership guard refuses it rather than skipping.
            actor_user_id=context.api_key.user_id or context.api_key.id,
        )
    except Exception:
        logger.warning("Resolving the hosted runner session failed")
        return None
    return str(hosted.id) if hosted is not None else None


def _hook_origin_session_id(
    db: Session, context: Any, external_session_id: Optional[str]
) -> Optional[str]:
    """Resolve a harness session id to a runtime session the token may use.

    A durable hook credential can be bound to the agent's identity session
    rather than the ``claude -p`` run that just started, so claiming only the
    token's session would miss notes addressed to the run. The harness's own
    session id is resolved against the caller's own principal (the key the
    SessionStart hook registered), so this can only ever name a session the
    same managed agent already owns. Returns ``None`` when the id is absent,
    the agent has no durable principal, or nothing matches.
    """
    external = (external_session_id or "").strip()
    agent = context.managed_agent
    principal_type = getattr(agent, "session_source_type", None)
    principal_id = getattr(agent, "session_source_id", None)
    if not external or not principal_type or not principal_id:
        return None
    from preloop.services.agent_session_lineage import resolve_external_session

    try:
        matches = resolve_external_session(
            db,
            account_id=str(context.api_key.account_id),
            external_session_id=external,
            principal_type=principal_type,
            principal_id=principal_id,
        )
    except Exception:
        logger.warning("Resolving the hook origin session failed")
        return None
    # Ownership must be positive: a session with no runtime principal (an
    # importer row keyed on the bare id) or another principal's session in the
    # same account is never the caller's, so it is never claimed into or ended.
    qualified = f"{principal_id}:{external}"
    for session in matches:
        runtime_principal_id = getattr(session, "runtime_principal_id", None)
        runtime_principal_type = getattr(session, "runtime_principal_type", None)
        if runtime_principal_type != principal_type:
            continue
        if runtime_principal_id not in {principal_id, qualified}:
            continue
        return str(session.id)
    return None


def _claim_for_hook(
    token: str, payload: OperatorNotePendingRequest
) -> OperatorNotePendingResponse:
    """Authenticate a runtime token and claim its session's pending notes."""
    with get_session_factory()() as db:
        context = authenticate_runtime_bearer_token(
            db, token, enforce_current_binding=False
        )
        account_id = str(context.api_key.account_id)
        managed_agent_id = str(context.managed_agent.id)
        # The run session first: a note addressed to the agent (no session) is
        # bound to the conversation that claimed it, and that must be the run
        # the hook is serving, not the agent's identity session.
        session_ids: list[Optional[str]] = []
        origin = _hosted_runner_session_id(
            db, context, payload.session_id
        ) or _hook_origin_session_id(db, context, payload.session_id)
        if origin:
            session_ids.append(origin)
        if not origin and context.runtime_session is not None:
            # A positively identified conversation must not claim notes pinned
            # to the credential's separate enrollment or previous session.
            session_ids.append(str(context.runtime_session.id))
        if not session_ids:
            session_ids.append(None)

        notes: list[Any] = []
        for session_id in session_ids:
            claimed = operator_notes.claim_pending_notes(
                db,
                account_id=account_id,
                managed_agent_id=managed_agent_id,
                runtime_session_id=session_id,
                channel=payload.channel,
                event=payload.event,
                defer_delivery=payload.defer_delivery,
            )
            notes.extend(claimed)
        answers = _pending_item_answers(db, context, payload)
        if not notes:
            return OperatorNotePendingResponse(
                notes=[], text=answers, channel_event=None
            )
        text = operator_notes.render_notes_block(notes)
        return OperatorNotePendingResponse(
            notes=operator_notes.notes_payload(notes),
            text=f"{text}\n\n{answers}" if answers else text,
            channel_event=operator_notes.render_channel_event(notes),
        )


def _pending_item_answers(
    db: Session, context: Any, payload: OperatorNotePendingRequest
) -> Optional[str]:
    """Answers to the user's human items, offered until a session acks one.

    Every session of the item's user in the item's repository is offered
    each answered item nobody picked up, whatever the answer row's own claim
    status, for 14 days. Nothing for an account without human items, so
    their response is unchanged.
    """
    from preloop.api.endpoints.agent_permission import AgentPermissionRepository
    from preloop.services import human_items

    user_id = getattr(context.api_key, "user_id", None)
    if user_id is None:
        return None
    account_id = context.api_key.account_id
    try:
        meta = getattr(crud_account.get(db, id=account_id), "meta_data", None)
        if not human_items.human_items_enabled(meta):
            return None
        repository = (
            AgentPermissionRepository.model_validate(payload.repository)
            if payload.repository
            else None
        )
        return human_items.pending_answers_text(
            db,
            account_id=account_id,
            user_id=user_id,
            repo_key=human_items.repo_key_for(repository),
        )
    except Exception as exc:  # noqa: BLE001 - notes must still be delivered
        db.rollback()
        logger.warning("Pending item answers unavailable: %s", type(exc).__name__)
        return None


def _end_session(
    token: str, payload: OperatorSessionEndRequest
) -> OperatorSessionEndResponse:
    """Fail the run's remaining session-only notes, then end it.

    The runtime bearer is the authority: the body may name the harness's own
    session id but never selects an arbitrary session. The harness id is
    resolved against the caller's own principal, so a durable credential whose
    token is bound to the agent's identity session still aims the sweep at the
    ``claude -p`` run that just ended. Ending is idempotent: a session already
    ended keeps its timestamp and the sweep only looks at uncarried rows.
    """
    from preloop.models.crud import crud_runtime_session

    with get_session_factory()() as db:
        context = authenticate_runtime_bearer_token(
            db, token, enforce_current_binding=False
        )
        account_id = str(context.api_key.account_id)
        session = None
        hosted_id = _hosted_runner_session_id(db, context, payload.external_session_id)
        if hosted_id:
            # Copilot runs one process per turn on a runner, so its SessionEnd
            # hook fires after every turn. The runner's session_state frames
            # alone end a runner session; its notes stay pending for the
            # next turn (#1482).
            return OperatorSessionEndResponse(
                runtime_session_id=UUID(hosted_id), marked=0
            )
        origin_id = _hook_origin_session_id(db, context, payload.external_session_id)
        if origin_id:
            session = crud_runtime_session.get_account_session(
                db, account_id=account_id, runtime_session_id=origin_id
            )
        if session is None and (payload.external_session_id or "").strip():
            # The harness named a run the caller never registered. Ending the
            # token's bound session instead would end a durable credential's
            # identity session on every headless exit, so do nothing.
            return OperatorSessionEndResponse(runtime_session_id=None, marked=0)
        if session is None:
            session = context.runtime_session
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Runtime bearer token is not bound to a session",
            )
        reason = (payload.reason or "session_end").strip() or "session_end"
        marked = operator_notes.undeliver_session_notes(
            db,
            account_id=account_id,
            runtime_session_id=session.id,
            reason=f"session ended ({reason})",
        )
        # One conditional end shared with /agents/session-event (#1889):
        # whichever route ends the session records and announces it.
        from preloop.services.session_hook_events import end_session_by_hook

        end_session_by_hook(
            db,
            session=session,
            api_key_id=context.api_key.id,
            actor_user_id=context.api_key.user_id,
            source="session_end_route",
            reason=reason,
        )
        return OperatorSessionEndResponse(
            runtime_session_id=session.id,
            marked=marked,
        )


@router.post(
    "/agents/session-end",
    response_model=OperatorSessionEndResponse,
    tags=["Operator Notes"],
)
async def agent_session_end(
    payload: OperatorSessionEndRequest,
    authorization: Optional[str] = Header(None),
) -> OperatorSessionEndResponse:
    """End a harness session and fail the notes that were addressed to it.

    Called by the SessionEnd hook with the same runtime bearer the other hook
    routes use. A note addressed to the session can never reach it now, so it
    moves to ``undeliverable`` in this one request instead of sitting pending
    until expiry. A note addressed to the agent (no session) is untouched.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    from preloop.services.session_end_approvals import close_left_approvals

    ended = await run_db_off_loop(lambda: _end_session(token, payload))
    await close_left_approvals(runtime_session_id=ended.runtime_session_id)
    return ended


@router.post(
    "/agents/notes/pending",
    response_model=OperatorNotePendingResponse,
    tags=["Operator Notes"],
)
async def pending_operator_notes(
    payload: OperatorNotePendingRequest,
    authorization: Optional[str] = Header(None),
) -> OperatorNotePendingResponse:
    """Hand a harness the notes its session has been given.

    Claiming is the delivery: what this returns is marked delivered on the
    named channel, audited and evented before it leaves. Call it from the hook
    process, not from the model.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    return await run_db_off_loop(lambda: _claim_for_hook(token, payload))


@router.post(
    "/agents/notes/ack", response_model=OperatorNoteAckResponse, tags=["Operator Notes"]
)
async def acknowledge_operator_notes(
    payload: OperatorNoteAckRequest, authorization: Optional[str] = Header(None)
) -> OperatorNoteAckResponse:
    """Acknowledge only claims belonging to the authenticated runtime session."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()

    def acknowledge() -> OperatorNoteAckResponse:
        with get_session_factory()() as db:
            context = authenticate_runtime_bearer_token(
                db, token, enforce_current_binding=False
            )
            origin = _hook_origin_session_id(db, context, payload.session_id)
            session_id = origin or (
                str(context.runtime_session.id) if context.runtime_session else None
            )
            if session_id:
                operator_notes.acknowledge_notes(
                    db,
                    account_id=str(context.api_key.account_id),
                    managed_agent_id=str(context.managed_agent.id),
                    runtime_session_id=session_id,
                    note_ids=payload.note_ids,
                    undeliverable_reason=payload.undeliverable_reason,
                )
            return OperatorNoteAckResponse()

    return await run_db_off_loop(acknowledge)

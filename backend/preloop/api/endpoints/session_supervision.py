"""Process supervision API for enrolled runtimes."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
)
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.jwt import get_current_user
from preloop.api.endpoints.agent_permission import (
    PermissionIdentity,
    _origin_matches_principal,
    _resolve_permission_identity,
    resolve_permission_identity_in_session,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_audit_log,
    crud_runtime_session,
)
from preloop.models.crud import session_supervision as supervision
from preloop.models.db.session import get_db_session, get_session_factory
from preloop.plugins import get_plugin_manager
from preloop.services import operator_notes
from preloop.services.last_step import LastStep, read_last_step
from preloop.services.member_scope import ensure_session_visible, own_work_user_id
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)
from preloop.services.event_webhooks.emitters import emit_session_ended
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

router = APIRouter(tags=["Session Supervision"])


def bearer_token(authorization: Annotated[str | None, Header()] = None) -> str:
    """Extract the bearer credential supplied by the CLI."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(401, "Bearer token required")
    return token.strip()


Token = Annotated[str, Depends(bearer_token)]


def identity(token: Token) -> PermissionIdentity:
    """Authenticate an enrolled runtime."""
    return _resolve_permission_identity(token)


RuntimeIdentity = Annotated[PermissionIdentity, Depends(identity)]


class SpawnRequest(BaseModel):
    """Describe an intended supervised process."""

    parent_session_id: UUID | None = None
    remote: bool = False
    alias: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    task: str | None = Field(None, max_length=255)
    harness: str | None = Field(None, max_length=64)
    model: str | None = Field(None, max_length=255)
    host: str | None = Field(None, max_length=255)


class SpawnTicket(BaseModel):
    """Identify a spawn and provide its one-use claim secret."""

    id: UUID
    ticket: str


class SupervisorHandoff(BaseModel):
    """Exchange a one-use transfer secret for the child's claim ticket."""

    handoff: str = Field(min_length=1, max_length=128)
    host: str | None = Field(None, max_length=255)


class TransferredSpawn(SpawnTicket):
    """Return the controller-recorded lineage to the remote supervisor."""

    alias: str
    parent_session_id: UUID | None = None


class Heartbeat(BaseModel):
    """Process facts reported by the supervising CLI."""

    pid: int = Field(gt=0)
    process_group: int = Field(gt=0)


class HeartbeatResult(BaseModel):
    """Return a stop request over the existing supervisor channel."""

    stop_requested: bool


class ExitReport(BaseModel):
    """Exit status from the operating system."""

    exit_code: int = Field(ge=0, le=255)
    exit_signal: int | None = Field(None, gt=0, le=255)


class Outcome(BaseModel):
    """A worker-declared result for this invocation."""

    state: Literal["clean", "needs_owner", "failed"]
    summary: str | None = Field(None, max_length=2000)
    question: str | None = Field(None, max_length=1000)
    pull_requests: list[Annotated[str, Field(max_length=512)]] = Field(
        default_factory=list, max_length=10
    )

    @model_validator(mode="after")
    def require_result(self) -> "Outcome":
        """Require the worker to describe its result or decision."""
        if self.state == "clean" and not (
            (self.summary or "").strip() or self.pull_requests
        ):
            raise ValueError("A clean result requires a summary or PR")
        if self.state == "needs_owner" and not (self.question or "").strip():
            raise ValueError("A decision requires a question")
        for reference in self.pull_requests:
            url = urlsplit(reference)
            if url.scheme not in {"https", "http"} or not url.hostname or url.username:
                raise ValueError(
                    "PR references must be HTTP(S) URLs without credentials"
                )
        return self


class OutcomeRequest(Outcome):
    """Provide a worker capability or name a supervised session."""

    ticket: str | None = Field(None, min_length=1, max_length=128)
    session_id: UUID | None = None
    parent_session_id: UUID | None = None

    @model_validator(mode="after")
    def require_target(self) -> "OutcomeRequest":
        """Require one declaration target."""
        if (self.ticket is None) == (self.session_id is None):
            raise ValueError("Provide either a spawn ticket or a session id")
        return self


class StopRequest(BaseModel):
    """Request a deliberate process-group stop."""

    parent_session_id: UUID | None = None
    reason: str | None = Field(None, max_length=1000)


class TreeNode(BaseModel):
    """A runtime session or an unclaimed process invocation."""

    id: UUID
    parent_session_id: UUID | None = None
    root_session_id: UUID | None = None
    spawn_id: UUID | None = None
    spawned_at: datetime | None = None
    alias: str | None = None
    supervision_state: str | None = None
    task: str | None = None
    exit_code: int | None = None
    exit_signal: int | None = None
    stop_reason: str | None = None
    exited: bool = False
    outcome: Outcome | None = None
    inbox_item_id: str | None = Field(
        None, description="Set while this result waits in the caller's Inbox."
    )


def _session_access(
    db: Session,
    request: Request,
    token: str,
    permission: str,
    session_id: UUID | None = None,
) -> tuple[str, PermissionIdentity | None, models.User | None]:
    """Authorize a runtime or an account operator for this session action.

    A member kept to their own work gets 404 for another member's
    ``session_id``, as on every other session route.
    """
    try:
        runtime = resolve_permission_identity_in_session(db, token)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        user = get_current_user(token=token, db=db, request=request)
        if not (user.is_superuser or user_holds_permission(db, user, permission)):
            raise HTTPException(
                403, f"Insufficient permissions: {permission}"
            ) from error
        if session_id is not None:
            ensure_session_visible(db, user, session_id)
        return str(user.account_id), None, user
    return runtime.account_id, runtime, None


def _require_parent(
    db: Session,
    caller: PermissionIdentity | None,
    parent_id: UUID | None,
    spawn: models.SessionSpawn,
) -> None:
    """Limit runtime actors to process runs under their own session."""
    if caller is None:
        return
    if parent_id is None:
        raise HTTPException(
            422, "A parent session is required for a runtime credential"
        )
    parent = _own_session(db, caller, parent_id)
    if spawn.parent_session_id == parent.id:
        return
    if spawn.parent_session_id not in {
        row.id for row in supervision.tree_sessions(db, caller.account_id, parent.id)
    }:
        raise HTTPException(404, "Child spawn not found")


def _continues_itself(
    db: Session,
    caller: PermissionIdentity | None,
    own_id: UUID | None,
    spawn: models.SessionSpawn,
) -> bool:
    """Whether a runtime reports on the record of its own continued run.

    A worker that a person's decision resumed or started again has no
    supervisor and no ticket in its environment. It reports by the id of the
    invocation recorded for it, and only for that one, only while it runs,
    and only from the session that invocation names.

    Args:
        db: Database session.
        caller: The runtime identity, or None for an account operator.
        own_id: The session the caller says it is.
        spawn: The invocation it names.

    Returns:
        True when the caller is the session of that open continued run.

    Raises:
        HTTPException: 404 when ``own_id`` is not the caller's own session.
    """
    if (
        caller is None
        or own_id is None
        or spawn.continued_from_id is None
        or spawn.finalized_at is not None
        or spawn.runtime_session_id != own_id
    ):
        return False
    _own_session(db, caller, own_id)
    return True


def _own_session(
    db: Session, caller: PermissionIdentity, session_id: UUID
) -> models.RuntimeSession:
    session = crud_runtime_session.get_account_session(
        db, account_id=caller.account_id, runtime_session_id=str(session_id)
    )
    if session is None:
        raise HTTPException(404, "Runtime session not found")
    if caller.runtime_session_id is not None:
        if caller.runtime_session_id != session_id:
            raise HTTPException(404, "Runtime session not found")
    elif not (
        session.runtime_principal_type == caller.runtime_principal_type
        and caller.runtime_principal_id
        and _origin_matches_principal(
            session,
            caller.runtime_principal_type,
            caller.runtime_principal_id,
            session.session_source_id
            if session.session_source_id.startswith(caller.runtime_principal_id + ":")
            else None,
        )
        and session.runtime_principal_id
    ):
        raise HTTPException(404, "Runtime session not found")
    return session


@router.post("/agents/session-spawns", status_code=201)
def create_spawn(payload: SpawnRequest, caller: RuntimeIdentity) -> SpawnTicket:
    """Record intent before the child starts."""
    with get_session_factory()() as db:
        if payload.parent_session_id is not None:
            _own_session(db, caller, payload.parent_session_id)
        spawn, ticket = supervision.create_spawn(
            db,
            account_id=caller.account_id,
            supervisor_key_id=caller.api_key_id,
            **payload.model_dump(),
        )
        return SpawnTicket(id=spawn.id, ticket=ticket)


@router.post("/agents/session-spawns/handoff")
def handoff_spawn(
    payload: SupervisorHandoff, caller: RuntimeIdentity
) -> TransferredSpawn:
    """Transfer a spawn to an enrolled supervisor on the destination host."""
    with get_session_factory()() as db:
        result = supervision.receive_supervisor_handoff(
            db,
            account_id=caller.account_id,
            key_id=caller.api_key_id,
            handoff=payload.handoff,
            host=payload.host,
        )
        if result is None:
            raise HTTPException(404, "Pending supervisor handoff not found")
        spawn, ticket = result
        return TransferredSpawn(
            id=spawn.id,
            ticket=ticket,
            alias=spawn.alias,
            parent_session_id=spawn.parent_session_id,
        )


def _supervisor_spawn(
    db: Session, caller: PermissionIdentity, spawn_id: UUID
) -> models.SessionSpawn:
    spawn = supervision.lock_spawn(db, caller.account_id, spawn_id)
    if spawn is None or spawn.supervisor_key_id != caller.api_key_id:
        raise HTTPException(404, "Spawn not found")
    return spawn


@router.post("/agents/session-spawns/{spawn_id}/heartbeat")
def heartbeat(
    spawn_id: UUID, payload: Heartbeat, caller: RuntimeIdentity
) -> HeartbeatResult:
    """Record liveness and return any pending stop request."""
    with get_session_factory()() as db:
        spawn = _supervisor_spawn(db, caller, spawn_id)
        if spawn.exited_at is None:
            spawn.pid = payload.pid
            spawn.process_group = payload.process_group
            spawn.last_heartbeat_at = supervision.now()
            db.commit()
        return HeartbeatResult(stop_requested=spawn.stop_requested_at is not None)


def _outcome_value(outcome: models.SessionOutcome | None) -> Outcome | None:
    if outcome is None:
        return None
    return Outcome.model_validate(outcome, from_attributes=True)


def _parent_note(
    db: Session,
    spawn: models.SessionSpawn,
    parent: models.RuntimeSession,
    state: str,
    outcome: models.SessionOutcome | None,
) -> None:
    now = supervision.now().replace(tzinfo=UTC)
    expires = now + timedelta(seconds=operator_notes.DEFAULT_NOTE_TTL_SECONDS)
    note_id = operator_notes.new_note_id()
    exit_status = (
        f"signal {spawn.exit_signal}"
        if spawn.exit_signal
        else f"exit {spawn.exit_code}"
    )
    lines = [f"[preloop] Subsession {spawn.alias} exited ({exit_status}): {state}."]
    if spawn.stop_reason:
        lines.append(f"Stop reason: {spawn.stop_reason}")
    if outcome:
        if outcome.summary:
            lines.append(outcome.summary)
        if outcome.question:
            lines.append(f"Question: {outcome.question}")
        lines.extend(f"PR: {ref}" for ref in outcome.pull_requests)
    body = "\n".join(lines)[: operator_notes.MAX_NOTE_BODY_CHARS]
    author = "Preloop session supervision"
    auth = operator_notes.AUTH_METHOD_AGENT
    envelope = operator_notes.build_note_envelope(
        note_id=note_id,
        body=body,
        runtime_session_id=str(parent.id),
        managed_agent_id=None,
        author_user_id=None,
        author_display=author,
        author_auth_method=auth,
        created_at=now,
        expires_at=expires,
    )
    crud_agent_control_command.create_note(
        db,
        account_id=spawn.account_id,
        managed_agent_id=None,
        runtime_session_id=parent.id,
        note_id=note_id,
        body=body,
        envelope=envelope,
        author_display=author,
        author_auth_method=auth,
        created_by_user_id=None,
        expires_at=expires,
        source="session_supervision",
        commit=False,
    )
    crud_audit_log.log_action(
        db,
        account_id=spawn.account_id,
        action=operator_notes.AUDIT_NOTE_SENT,
        resource_type="operator_note",
        resource_id=note_id,
        status="success",
        details={
            "actor_type": "system",
            "source": "session_supervision",
            "runtime_session_id": str(parent.id),
            "spawn_id": str(spawn.id),
        },
        commit=False,
    )
    spawn.parent_note_id = note_id


_EXIT_OUTCOME_GRACE = timedelta(seconds=10)


def _record_exit(
    spawn_id: UUID, payload: ExitReport, caller: PermissionIdentity
) -> float:
    """Persist exit facts once and return the remaining declaration grace."""
    with get_session_factory()() as db:
        spawn = _supervisor_spawn(db, caller, spawn_id)
        if spawn.finalized_at is not None:
            return 0
        if spawn.exited_at is None:
            spawn.exited_at = supervision.now()
            spawn.exit_code = payload.exit_code
            spawn.exit_signal = payload.exit_signal
            db.commit()
        if spawn.stop_requested_at or supervision.latest_outcome(db, spawn.id):
            return 0
        remaining = spawn.exited_at + _EXIT_OUTCOME_GRACE - supervision.now()
        return max(remaining.total_seconds(), 0)


def _publish_state(
    account_id: str, spawn: models.SessionSpawn, state: str, event_type: str
) -> None:
    """Refresh Sessions after a committed process state change."""
    emit_account_event(
        build_account_event(
            account_id=account_id,
            topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
            event_type=event_type,
            payload={
                "spawn_id": str(spawn.id),
                "supervision_state": state,
            },
            runtime_session_id=spawn.runtime_session_id,
        )
    )


def _finalize_exit(spawn_id: UUID, caller: PermissionIdentity) -> str | None:
    """Mark the run ended and queue its parent note in one transaction."""
    with get_session_factory()() as db:
        spawn = _supervisor_spawn(db, caller, spawn_id)
        if spawn.finalized_at is not None:
            return None
        spawn.finalized_at = supervision.now()
        if spawn.runtime_session_id:
            latest = supervision.latest_spawns(
                db, caller.account_id, [spawn.runtime_session_id]
            ).get(spawn.runtime_session_id)
            if latest is not None and latest.id == spawn.id:
                child, ended = crud_runtime_session.mark_ended_by_hook(
                    db,
                    account_id=caller.account_id,
                    runtime_session_id=spawn.runtime_session_id,
                    ended_at=spawn.exited_at,
                    commit=False,
                )
                if child is not None and ended:
                    operator_notes.undeliver_session_notes(
                        db,
                        account_id=caller.account_id,
                        runtime_session_id=child.id,
                        reason="process exited",
                        commit=False,
                    )
                    emit_session_ended(db, child, reason="process_exit")
        parent = None
        if spawn.parent_session_id:
            parent = crud_runtime_session.get_account_session(
                db,
                account_id=caller.account_id,
                runtime_session_id=str(spawn.parent_session_id),
            )
        outcome = supervision.latest_outcome(db, spawn.id)
        state = supervision.state(spawn, outcome)
        if parent is not None:
            _parent_note(db, spawn, parent, state, outcome)
        _prepare_owner_notification(db, spawn, state, parent)
        db.commit()
        _publish_state(
            caller.account_id, spawn, state, "runtime_session_supervision_changed"
        )
        return state


def _prepare_owner_notification(
    db: Session,
    spawn: models.SessionSpawn,
    state: str,
    parent: models.RuntimeSession | None = None,
) -> None:
    """Let Enterprise persist an alert intent in the exit transaction."""
    notifier = get_plugin_manager().get_service("session_supervision_notifications")
    if notifier is not None:
        notifier.prepare_notification(db, spawn, state, parent)


def _queue_owner_notification(
    tasks: BackgroundTasks, account_id: str, spawn_id: UUID
) -> None:
    """Wake Enterprise delivery after the alert intent commits."""
    notifier = get_plugin_manager().get_service("session_supervision_notifications")
    if notifier is not None:
        tasks.add_task(notifier.schedule_notification, account_id, spawn_id)


@router.post("/agents/session-spawns/{spawn_id}/exit", status_code=204)
async def report_exit(
    spawn_id: UUID, payload: ExitReport, caller: RuntimeIdentity, tasks: BackgroundTasks
) -> None:
    """Finalize one exit after giving an in-flight declaration time to arrive."""
    delay = await run_db_off_loop(lambda: _record_exit(spawn_id, payload, caller))
    if delay:
        await asyncio.sleep(delay)
    state = await run_db_off_loop(lambda: _finalize_exit(spawn_id, caller))
    if state is not None:
        from preloop.services.session_end_approvals import close_left_approvals

        await close_left_approvals(account_id=caller.account_id)
    if state in {"needs_owner", "failed", "ended_without_outcome"}:
        _queue_owner_notification(tasks, caller.account_id, spawn_id)


def _named_spawn(db: Session, account_id: str, target_id: UUID) -> models.SessionSpawn:
    """Lock a spawn by invocation id or the latest one for a session id."""
    spawn = supervision.lock_spawn(db, account_id, target_id)
    if spawn is None:
        latest = supervision.latest_spawns(db, account_id, [target_id]).get(target_id)
        if latest is not None:
            spawn = supervision.lock_spawn(db, account_id, latest.id)
    if spawn is None:
        raise HTTPException(404, "Spawn not found")
    return spawn


@router.post("/agents/session-outcome", status_code=204)
def declare_outcome(
    payload: OutcomeRequest, request: Request, token: Token, tasks: BackgroundTasks
) -> None:
    """Append a result declared by its worker, parent, or account operator."""
    with get_session_factory()() as db:
        if payload.ticket is not None:
            caller = resolve_permission_identity_in_session(db, token)
            account_id = caller.account_id
            spawn = supervision.spawn_by_ticket(db, account_id, payload.ticket)
            if spawn is None or spawn.runtime_session_id is None:
                raise HTTPException(404, "Claimed spawn not found")
            _own_session(db, caller, spawn.runtime_session_id)
            if spawn.finalized_at is not None:
                raise HTTPException(409, "The process exit is already finalized")
            declared_by = "session"
        else:
            account_id, caller, _ = _session_access(
                db, request, token, "manage_runtime_sessions"
            )
            assert payload.session_id is not None
            spawn = _named_spawn(db, account_id, payload.session_id)
            if _continues_itself(db, caller, payload.parent_session_id, spawn):
                declared_by = "session"
            else:
                _require_parent(db, caller, payload.parent_session_id, spawn)
                declared_by = "parent" if caller else "operator"
        outcome = supervision.append_outcome(
            db,
            spawn.id,
            declared_by=declared_by,
            commit=False,
            **payload.model_dump(exclude={"ticket", "session_id", "parent_session_id"}),
        )
        state = supervision.state(spawn, outcome)
        _prepare_owner_notification(db, spawn, state)
        db.commit()
        _publish_state(account_id, spawn, state, "runtime_session_outcome_declared")
        if state in {"needs_owner", "failed", "ended_without_outcome"}:
            _queue_owner_notification(tasks, account_id, spawn.id)


def _worker_node(
    spawn: models.SessionSpawn, outcome: models.SessionOutcome | None
) -> TreeNode:
    """Project only public invocation facts, even for an unregistered child."""
    state = supervision.state(spawn, outcome)
    return TreeNode(
        id=spawn.runtime_session_id or spawn.id,
        parent_session_id=spawn.parent_session_id,
        alias=spawn.alias,
        spawn_id=spawn.id,
        spawned_at=spawn.created_at.replace(tzinfo=UTC),
        supervision_state=state,
        exited=spawn.finalized_at is not None or state == "never_started",
        task=spawn.task,
        exit_code=spawn.exit_code,
        exit_signal=spawn.exit_signal,
        stop_reason=spawn.stop_reason,
        outcome=_outcome_value(outcome),
    )


def _link_inbox(db: Session, user: models.User, nodes: list[TreeNode]) -> None:
    """Name the Inbox item of each result that still waits for this person."""
    from preloop.api.endpoints.console_inbox import inbox_access
    from preloop.models.crud import console_inbox
    from preloop.services.worker_inbox import item_id

    open_ids = [
        node.spawn_id
        for node in nodes
        if node.spawn_id and node.supervision_state in supervision.EXCEPTION_RESULTS
    ]
    if not open_ids:
        return
    waiting = console_inbox.waiting_workers(db, user, inbox_access(db, user), open_ids)
    for node in nodes:
        if node.spawn_id and item_id(node.spawn_id) in waiting:
            node.inbox_item_id = item_id(node.spawn_id)


class WorkerNode(TreeNode):
    """One worker, with what it did last."""

    last_step: LastStep | None = Field(
        None,
        description=(
            "The newest recorded tool call of a worker that asked, failed or "
            "ended without a report. Null for other results, when nothing is "
            "recorded, or when the caller may not open the worker's session."
        ),
    )


class WorkerResults(BaseModel):
    """One bounded page of supervised invocations."""

    items: list[TreeNode]
    has_more: bool


class WorkerResultCounts(BaseModel):
    """Visible results per outcome, scoped like the page."""

    counts: dict[str, int]


def _naive_utc(value: datetime | None) -> datetime | None:
    """Turn a request time into the UTC convention of supervision columns."""
    if value is None or value.tzinfo is None:
        return value
    try:
        return value.astimezone(UTC).replace(tzinfo=None)
    except OverflowError as error:
        raise HTTPException(422, "Time out of range") from error


@router.get("/runtime-sessions/workers/results/counts")
@require_permission("view_runtime_sessions")
def count_worker_results(
    current_user: Annotated[models.User, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db_session)],
    parent: UUID | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    since: Annotated[
        datetime | None,
        Query(
            description=(
                "Count only workers whose process ended at this time or later. "
                "A time without an offset is UTC."
            )
        ),
    ] = None,
) -> WorkerResultCounts:
    """Count worker results per outcome within the caller's visibility."""
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    return WorkerResultCounts(
        counts=supervision.worker_result_counts(
            db,
            str(current_user.account_id),
            owner_id=own_work_user_id(db, current_user),
            parent_id=parent,
            search=(q or "").strip() or None,
            since=_naive_utc(since),
        )
    )


@router.get("/runtime-sessions/workers/spawns/{spawn_id}")
@require_permission("view_runtime_sessions")
def read_worker_spawn(
    spawn_id: UUID,
    current_user: Annotated[models.User, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db_session)],
) -> WorkerNode:
    """Read one worker by spawn id, so a parent can show the exact child.

    An unclaimed worker has no session of its own and is visible through its
    parent. A hidden or unknown spawn is 404, never a sibling.
    """
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    row = supervision.worker_by_spawn(
        db,
        str(current_user.account_id),
        spawn_id,
        owner_id=own_work_user_id(db, current_user),
    )
    if row is None:
        raise HTTPException(404, "Worker not found")
    node = WorkerNode(**dict(_worker_node(*row)))
    _link_inbox(db, current_user, [node])
    if node.supervision_state in supervision.EXCEPTION_RESULTS:
        node.last_step = read_last_step(db, current_user, row[0].runtime_session_id)
    return node


@router.get("/runtime-sessions/workers/results")
@require_permission("view_runtime_sessions")
def list_worker_results(
    current_user: Annotated[models.User, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db_session)],
    result: Literal[
        "exceptions",
        "needs_owner",
        "failed",
        "ended_without_outcome",
        "clean",
        "stopped",
    ]
    | None = None,
    parent: UUID | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WorkerResults:
    """List recent worker results within the caller's session visibility."""
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    rows = supervision.worker_results(
        db,
        str(current_user.account_id),
        owner_id=own_work_user_id(db, current_user),
        result=result,
        parent_id=parent,
        search=(q or "").strip() or None,
        limit=limit + 1,
        offset=offset,
    )
    items = [_worker_node(*row) for row in rows[:limit]]
    _link_inbox(db, current_user, items)
    return WorkerResults(items=items, has_more=len(rows) > limit)


@router.get("/runtime-sessions/{session_id}/tree")
def read_tree(session_id: UUID, request: Request, token: Token) -> list[TreeNode]:
    """Read the caller's subtree, including children that never registered."""
    with get_session_factory()() as db:
        account_id, caller, user = _session_access(
            db, request, token, "view_runtime_sessions", session_id
        )
        if caller is not None:
            _own_session(db, caller, session_id)
        if user is not None:
            from preloop.services.artifact_access import bind_user

            bind_user(db, user)
        owner_id = own_work_user_id(db, user) if user is not None else None
        sessions = supervision.tree_sessions(db, account_id, session_id, owner_id)
        if not sessions:
            raise HTTPException(404, "Runtime session not found")
        ids = [session.id for session in sessions]
        spawns = supervision.latest_spawns(db, account_id, ids)
        unclaimed = supervision.unclaimed_spawns(db, account_id, ids)
        outcomes = supervision.latest_outcomes(
            db, [spawn.id for spawn in (*spawns.values(), *unclaimed)]
        )
        nodes = []
        for session in sessions:
            spawn = spawns.get(session.id)
            outcome = outcomes.get(spawn.id) if spawn else None
            node = (
                _worker_node(spawn, outcome)
                if spawn
                else TreeNode(id=session.id, exited=session.ended_at is not None)
            )
            node.parent_session_id = session.parent_session_id
            node.root_session_id = session.root_session_id
            node.alias = session.alias or session.title or node.alias
            nodes.append(node)
        for spawn in unclaimed:
            nodes.append(_worker_node(spawn, outcomes.get(spawn.id)))
        return nodes


@router.post("/runtime-sessions/{session_id}/stop", status_code=204)
def stop_spawn(
    session_id: UUID, payload: StopRequest, request: Request, token: Token
) -> None:
    """Record a deliberate stop for an account operator or parent."""
    with get_session_factory()() as db:
        account_id, caller, _ = _session_access(
            db, request, token, "manage_runtime_sessions", session_id
        )
        spawn = _named_spawn(db, account_id, session_id)
        if caller is None and spawn.parent_session_id is not None:
            # A spawn that never registered has no session of its own; its
            # parent's owner decides who may stop it.
            _session_access(
                db, request, token, "manage_runtime_sessions", spawn.parent_session_id
            )
        _require_parent(db, caller, payload.parent_session_id, spawn)
        if spawn.exited_at is not None:
            raise HTTPException(409, "The process has already exited")
        if spawn.stop_requested_at is None:
            spawn.stop_requested_at = supervision.now()
            spawn.stop_reason = payload.reason
            db.commit()

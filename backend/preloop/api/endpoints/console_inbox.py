"""Routed Inbox reads shared by the console Inbox, Home and the badge."""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import (
    decision_endpoint,
    is_pairing_key,
    key_has_decision_scope,
)
from preloop.api.auth.permissions import get_user_permissions
from preloop.api.endpoints.console_navigation import operator_id, reader_id
from preloop.api.endpoints.operator_notes import CONTROL_PERMISSION
from preloop.api.managed_credentials import (
    is_managed_execution_credential,
    is_runtime_key,
)
from preloop.models import models
from preloop.models.crud import (
    console_inbox,
    console_preference,
    crud_agent_control_command,
    crud_attention_dismissal,
    session_supervision,
)
from preloop.models.crud.agent_control_command import is_hook_prompt
from preloop.models.db.session import get_db_session
from preloop.models.gateway_usage import PRICE_GAP_ITEM_ID_MAX_LENGTH
from preloop.models.schemas.approval_request import (
    ContinuationReceipt,
    ContinueWith,
)
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services import (
    continuation,
    continuation_workers,
    inbox_dismissal,
    operator_notes,
    worker_inbox,
)
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)
from preloop.services.authentication_policy import require_account_step_up
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    members_have_full_access,
    require_permission,
)

router = APIRouter()

RANGES = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "1y": timedelta(days=365),
}
#: Rolling periods, shared with Home and saved views.
Range = Literal["24h", "7d", "30d", "1y"]
#: Inbox only: ``all`` has no lower bound. Reads stay paged.
InboxRange = Literal["24h", "7d", "30d", "1y", "all"]
HistoryStatus = Literal["pending", "approved", "declined", "expired", "cancelled"]
Kind = Literal[
    "approvals",
    "questions",
    "access",
    "steps",
    "discoveries",
    "failures",
    "limits",
    "assignments",
]


class InboxPage(BaseModel):
    """One page of routed items in tab order."""

    scope: str
    items: list[dict[str, Any]]
    next_cursor: str | None


class InboxWebOnly(BaseModel):
    """How many decisions wait in the web console and not on a phone."""

    access: int
    server_requests: int
    rule_reviews: int


class InboxCount(BaseModel):
    """Independent counts; ``waiting`` is what the badge and Home show."""

    scope: str
    count: int
    next_expiry: datetime | None
    waiting: int
    decisions: int = 0
    routed_to_me: int = 0
    #: What other people decide, in the state asked for. Never in ``waiting``.
    for_others: int = 0
    partial: bool = False
    #: Worker rows that need nobody any more. Never in ``waiting``.
    earlier: int = 0
    decided: int
    mine: int
    by_kind: dict[str, int]
    tools: list[str]
    mine_by_kind: dict[str, int]
    #: How the decided approvals and questions ended, on ``state=decided``.
    outcomes: dict[str, int | None] = {}
    web_only: InboxWebOnly | None = Field(
        None,
        description=(
            "Only for a paired phone: decisions its owner can make in the web "
            "console and not here. In no other number, and never filtered. "
            "`decisions` plus these is the number on the console's Inbox."
        ),
    )


class HomeInbox(BaseModel):
    """The waiting queue as Home shows it, from one evaluation.

    A part that could not be read is null and named in ``failed``. The caller
    can then ask for that part alone.
    """

    scope: str
    page: InboxPage | None
    #: The first budget notices and failures, whatever ``page`` reaches.
    behind: dict[str, list[dict[str, Any]]] | None
    counts: InboxCount | None
    failed: list[Literal["notices", "workers", "items", "counts"]] = []


class InboxDismissed(BaseModel):
    """Advisory rows hidden by a dismissal that still matches."""

    scope: str
    items: list[dict[str, Any]]


def _rights(db: Session, user: models.User) -> Callable[[str], bool]:
    """Read the person's permissions once and return the check for one action."""
    permissions = (
        None if members_have_full_access() else set(get_user_permissions(user, db))
    )
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)

    def can(action: str) -> bool:
        return (permissions is None or action in permissions) and authorize(
            context, action
        ).allowed

    return can


def inbox_access(db: Session, user: models.User) -> console_inbox.InboxAccess:
    """Resolve the caller's rights per source once, before any read.

    Args:
        db: Active session.
        user: The signed-in caller.

    Returns:
        The caller's rights for every Inbox source.
    """
    can = _rights(db, user)
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    key = vars(user).get("_auth_api_key")
    human = not is_managed_execution_credential(user)
    decision_scope = human and (key is None or key_has_decision_scope(key))
    return console_inbox.InboxAccess(
        private_approvals=human,
        view_approvals=can("view_approvals"),
        decide_approvals=decision_scope and can("decide_approvals"),
        view_owner_consent=human and authorize(context, "view_owner_consent").allowed,
        decide_owner_consent=decision_scope
        and authorize(context, "decide_owner_consent").allowed,
        manage_agents=can("manage_agents"),
        view_agents=can("view_agents"),
        manage_own_agents=can("manage_own_agents"),
        view_sessions=can("view_runtime_sessions"),
        view_flows=can("view_flows"),
        view_projects=can("view_projects"),
        view_cost=can("view_cost"),
        manage_budgets=can("manage_budgets"),
        manage_models=can("edit_ai_models"),
        view_policies=can("view_policies"),
        name_people=own_work_user_id(db, user) is None,
        # Only a signed-in person can connect a server a member asked for.
        connect_servers=human and key is None and can("create_mcp_servers"),
        answer_workers=human and can("control_managed_agent"),
        view_mcp_findings=(
            get_plugin_manager().get_enabled_features()["features"].get("mcp_findings")
            is True
            and can("view_mcp_findings")
        ),
    )


def _web_only(
    db: Session, user: models.User, access: console_inbox.InboxAccess
) -> InboxWebOnly | None:
    """Count for a paired phone what only its owner's console session shows."""
    if not is_pairing_key(vars(user).get("_auth_api_key")):
        return None
    can = _rights(db, user)
    return InboxWebOnly(
        **console_inbox.web_only_counts(
            db,
            user,
            access,
            connect_servers=can("create_mcp_servers"),
            review_rules=can("manage_policies"),
        )
    )


def _since(range_: InboxRange) -> datetime | None:
    if range_ == "all":
        return None
    return datetime.now(UTC) - RANGES[range_]


#: Longest free-text Inbox search.
SEARCH_LIMIT = 200

# A cursor carries the full item id. Each non-BMP character can take two
# JSON Unicode escapes (12 bytes, 16 after base64). Allow another 128 for
# the scope binding, priority, timestamps and separators.
CURSOR_LIMIT = 128 + 16 * PRICE_GAP_ITEM_ID_MAX_LENGTH


def _check_search(q: str | None) -> None:
    """Refuse a search longer than free text allows unless it is a price id.

    Args:
        q: The search as sent.

    Raises:
        HTTPException: 422 when the search is too long for its form.
    """
    if q is None or len(q) <= SEARCH_LIMIT:
        return
    if not q.startswith("price:"):
        raise HTTPException(422, f"Search is limited to {SEARCH_LIMIT} characters")


@router.get("/inbox")
def read_inbox(
    state: Literal["waiting", "decided"] = "waiting",
    kind: Kind | None = None,
    status: HistoryStatus | None = None,
    tool: str | None = Query(None, min_length=1, max_length=255),
    q: str | None = Query(None, max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH),
    range_: InboxRange = Query("30d", alias="range"),
    cursor: str | None = Query(None, max_length=CURSOR_LIMIT),
    limit: int = Query(50, ge=1, le=50),
    routed: Literal["me", "others"] | None = None,
    group: Literal["requests", "problems", "earlier"] | None = None,
    clear: bool = False,
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(reader_id),
    db: Session = Depends(get_db_session),
) -> InboxPage:
    """Return one page of the caller's routed queue.

    Authorization and routing apply before sorting, counting and paging.
    ``routed=me`` keeps only requests whose rule names the caller or one of
    their teams. ``routed=others`` lists the requests that other people decide,
    for a caller who may see them. ``group`` keeps what a person must decide, the
    problems, or what needs nobody any more (``earlier``). A settled item is
    in no other group. A search for its exact id finds it in any group.
    ``q`` also matches the exact id of a request (``approval:<id>``).
    ``clear`` keeps only waiting skills and extensions whose whole text was
    checked without finding a risk.
    """
    _check_search(q)
    try:
        items, next_cursor = console_inbox.read_page(
            db,
            user,
            inbox_access(db, user),
            state=state,
            kind=kind,
            search=q,
            since=_since(range_),
            status=status,
            tool=tool,
            cursor_scope=console_preference.scope_key(user, _operator),
            period=range_,
            cursor=cursor,
            limit=limit,
            routed_to_me=routed == "me",
            for_others=routed == "others",
            group=group,
            clear=clear,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    from preloop.models.crud import crud_account, notification_delivery

    if items:
        keys = [item["id"] for item in items]
        receipts = notification_delivery.receipts(db, user.account_id, user.id, keys)
        account = crud_account.get(db, id=user.account_id)
        unreachable = (
            notification_delivery.unreachable(db, user.account_id, keys)
            if (account and account.primary_user_id == user.id)
            else set()
        )
        for item in items:
            if records := receipts.get(item["id"]):
                item["delivery"] = records
            if item["id"] in unreachable and item.get("state") == "waiting":
                item["unreachable"] = True
    return InboxPage(
        scope=console_preference.scope_key(user, _operator),
        items=items,
        next_cursor=next_cursor,
    )


@router.get("/inbox/count")
def read_inbox_count(
    response: Response,
    state: Literal["waiting", "decided"] = "waiting",
    kind: Kind | None = None,
    status: HistoryStatus | None = None,
    tool: str | None = Query(None, min_length=1, max_length=255),
    q: str | None = Query(None, max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH),
    range_: InboxRange = Query("30d", alias="range"),
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(reader_id),
    db: Session = Depends(get_db_session),
) -> InboxCount:
    """Count waiting and decided items with the same routing as the list."""
    _check_search(q)
    access = inbox_access(db, user)
    counts = console_inbox.read_counts(
        db,
        user,
        access,
        search=q,
        since=_since(range_),
        kind=kind,
        status=status,
        tool=tool,
        history=state == "decided",
    )
    response.headers["Cache-Control"] = "private, no-store"
    return InboxCount(
        scope=console_preference.scope_key(user, _operator),
        web_only=_web_only(db, user, access),
        **counts,
    )


#: Home shows a few rows and names the failing flows behind them.
HOME_ROWS = 10
HOME_BEHIND_ROWS = 50


@router.get("/inbox/home")
def read_home_inbox(
    response: Response,
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> HomeInbox:
    """Return the first waiting rows, the notices behind them and the counts.

    The same rights, routing and order as ``/inbox`` and ``/inbox/count``. The
    cursor continues on ``/inbox``. Nothing is kept between requests.
    """
    period: InboxRange = "30d"
    scope = console_preference.scope_key(user, _operator)
    home = console_inbox.read_home(
        db,
        user,
        inbox_access(db, user),
        since=_since(period),
        cursor_scope=scope,
        period=period,
        limit=HOME_ROWS,
        behind_limit=HOME_BEHIND_ROWS,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return HomeInbox(
        scope=scope,
        page=None
        if home.items is None
        else InboxPage(scope=scope, items=home.items, next_cursor=home.next_cursor),
        behind=home.behind,
        counts=None if home.counts is None else InboxCount(scope=scope, **home.counts),
        failed=home.failed,
    )


@router.get("/inbox/dismissed")
def read_inbox_dismissed(
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(reader_id),
    db: Session = Depends(get_db_session),
) -> InboxDismissed:
    """List dismissed advisory rows with reason, actor and time for Restore."""
    return InboxDismissed(
        scope=console_preference.scope_key(user, _operator),
        items=console_inbox.read_dismissed(db, user, inbox_access(db, user)),
    )


class WorkerAnswerRequest(BaseModel):
    """An answer to the question a worker asked when it declared its result."""

    answer: str = Field(min_length=1, max_length=worker_inbox.ANSWER_LIMIT)
    outcome_id: UUID = Field(
        description="The declaration being answered (`evidence.outcome_id`)."
    )
    continue_with: ContinueWith | None = Field(
        default=None,
        description=(
            "How the answer continues the work. Omit it for the default the "
            "item shows in if_decided. A value the item does not list is "
            "refused with 422."
        ),
    )


class WorkerAnswerTarget(BaseModel):
    """The session an answer was sent to."""

    kind: Literal["worker", "parent"]
    session_id: UUID
    name: str | None = None
    alias: str | None = None
    agent: str | None = None


class WorkerAnswerReceipt(BaseModel):
    """Where an answer went and how it will be read."""

    item_id: str
    delivered_to: WorkerAnswerTarget | None = Field(
        description=(
            "The session the answer went to. For a new session, the worker it "
            "continues. Null when the answer was recorded only."
        )
    )
    delivery: Literal["prompt", "note"] = Field(
        description=(
            "prompt: runs as a turn of that session. "
            "note: read at the session's next step, because no managed agent "
            "can take a prompt for it."
        )
    )
    queued: bool = Field(
        description="The prompt waits for the running turn or a reconnect."
    )
    reason: str | None = Field(
        default=None, description="Why it is queued, or why it is a note."
    )
    state: str = Field(description="Delivery state of the note or prompt.")
    continuation: ContinuationReceipt = Field(
        description=(
            "What the answer did next. A repeated answer returns this same receipt."
        )
    )


def _answer_receipt(
    db: Session,
    account_id: str,
    item: str,
    spawn: models.SessionSpawn,
    stored: dict[str, Any],
) -> WorkerAnswerReceipt:
    """Build the response of the answer route from a stored receipt.

    Args:
        db: Database session.
        account_id: Account of the reader.
        item: The Inbox item id.
        spawn: The invocation that asked.
        stored: The receipt, as kept with the answer.

    Returns:
        The response, the same for the first answer and for every repeat.
    """
    receipt = {key: value for key, value in stored.items() if key != "answer"}
    command_id = receipt.get("command_id")
    record = (
        crud_agent_control_command.readable_by(
            db, account_id=account_id, command_id=command_id
        )
        if command_id
        else None
    )
    target = continuation_workers.delivered_to(receipt, spawn)
    # A terminal's hooks read a prompt from a flagged note row.
    note = record is None or (record.kind == "note" and not is_hook_prompt(record))
    return WorkerAnswerReceipt(
        item_id=item,
        delivered_to=WorkerAnswerTarget(**target) if target else None,
        delivery="note" if note else "prompt",
        queued=not note and receipt.get("state") == continuation.QUEUED,
        reason=receipt.get("reason"),
        state=operator_notes.note_state(record) if record is not None else "recorded",
        continuation=ContinuationReceipt.model_validate(receipt),
    )


@router.post("/inbox/workers/{spawn_id}/answer")
@require_permission(CONTROL_PERMISSION)
def answer_worker(
    spawn_id: UUID,
    payload: WorkerAnswerRequest,
    request: Request,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WorkerAnswerReceipt:
    """Send the owner's answer to the agent that can continue the work.

    The item says in ``if_decided`` what the answer does: a running worker
    reads it itself; else the session that started it takes it as a prompt;
    else the worker's own session is resumed, or a new one starts in its
    directory; else the answer is kept as a note. ``continue_with`` picks one
    of the listed alternatives. A repeated answer sends nothing and returns
    the first receipt.
    """
    ensure_permission_in_oss(db, current_user, CONTROL_PERMISSION)
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    if is_managed_execution_credential(current_user):
        raise HTTPException(403, "Only a person can answer a worker")
    answer = payload.answer.strip()
    if not answer:
        raise HTTPException(422, "Write an answer first")
    account_id = str(current_user.account_id)
    row = session_supervision.worker_by_spawn(
        db, account_id, spawn_id, owner_id=own_work_user_id(db, current_user)
    )
    # The lock keeps two people from answering the same question at once.
    spawn = session_supervision.lock_spawn(db, account_id, spawn_id) if row else None
    if spawn is None:
        raise HTTPException(404, "Worker not found")
    item = worker_inbox.item_id(spawn.id)
    outcome = session_supervision.latest_outcome(db, spawn.id)
    earlier = crud_attention_dismissal.get_by_item(
        db, account_id=current_user.account_id, item_id=item
    )
    if outcome is not None and outcome.id == payload.outcome_id:
        first = continuation_workers.receipt_in(
            earlier.fingerprint if earlier else None, outcome.id
        )
        if first is not None and item not in console_inbox.waiting_workers(
            db, current_user, inbox_access(db, current_user), [spawn.id]
        ):
            # Answered already, by this person or another: nothing is sent.
            return _answer_receipt(db, account_id, item, spawn, first)
    if (
        outcome is None
        or outcome.id != payload.outcome_id
        # A failure waits in the Inbox too, but it asked nothing.
        or session_supervision.state(spawn, outcome) != "needs_owner"
        or item
        not in console_inbox.waiting_workers(
            db, current_user, inbox_access(db, current_user), [spawn.id]
        )
    ):
        raise HTTPException(409, "This question is no longer waiting for an answer")
    choice = (
        {
            "action": payload.continue_with.action,
            "session_id": str(payload.continue_with.session_id)
            if payload.continue_with.session_id
            else None,
        }
        if payload.continue_with
        else None
    )
    plan = continuation_workers.worker_plan(db, current_user, spawn)
    if plan is None:
        raise HTTPException(409, "No session is left that could read the answer")
    try:
        plan.choose(choice)
    except continuation.ChoiceError as error:
        raise HTTPException(422, str(error)) from error

    def record(fingerprint: str) -> None:
        crud_attention_dismissal.upsert(
            db,
            account_id=current_user.account_id,
            item_id=item,
            fingerprint=fingerprint,
            reason="fixed",
            dismissed_by_user_id=current_user.id,
        )

    # The prompt route commits, which ends the lock above. Claim the question
    # first, so that nobody else can answer it while this answer is sent.
    previous = (
        {
            "fingerprint": earlier.fingerprint,
            "reason": earlier.reason,
            "snooze_until": earlier.snooze_until,
            "dismissed_by_user_id": earlier.dismissed_by_user_id,
        }
        if earlier
        else None
    )
    record(
        f"{session_supervision.ANSWER_PREFIX}{outcome.id}:"
        f"{session_supervision.ANSWER_SENDING}"
    )

    def release() -> None:
        db.rollback()
        if previous is None:
            crud_attention_dismissal.delete_by_item(
                db, account_id=current_user.account_id, item_id=item
            )
        else:
            crud_attention_dismissal.upsert(
                db, account_id=current_user.account_id, item_id=item, **previous
            )

    try:
        receipt = continuation_workers.answer_question(
            db,
            user=current_user,
            request=request,
            spawn=spawn,
            outcome=outcome,
            answer=answer,
            choice=choice,
        )
    except continuation_workers.NobodyLeftError as error:
        release()
        raise HTTPException(
            409, "No session is left that could read the answer"
        ) from error
    except continuation.ChoiceError as error:
        release()
        raise HTTPException(422, str(error)) from error
    except Exception:
        release()
        raise
    stored = receipt.to_dict()
    if receipt.state == continuation.FAILED:
        # Nothing took the answer, not even as a note: the question waits on.
        release()
        raise HTTPException(
            409,
            {
                "code": "answer_not_delivered",
                "message": receipt.reason or "The answer could not be delivered.",
                "continuation": stored,
            },
        )
    if receipt.command_id is None:
        # Recorded only: no prompt or note holds the words, so the row does.
        stored["answer"] = answer
    record(continuation_workers.answer_fingerprint(outcome.id, stored))
    if receipt.command_id:
        from preloop.models.crud import notification_delivery
        from datetime import timezone

        saved = session_supervision.worker_answers(
            db, str(account_id), item_ids=[item]
        ).get(item)
        if saved and saved.note and saved.note.expires_at:
            notification_delivery.publish(
                db,
                current_user.account_id,
                item,
                "worker_pickup",
                phase=f"lost:{outcome.id}:{saved.note.id}",
                due=saved.note.expires_at.astimezone(timezone.utc).replace(tzinfo=None),
            )
            db.commit()
    emit_account_event(
        build_account_event(
            account_id=account_id,
            topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
            event_type="runtime_session_question_answered",
            payload={"spawn_id": str(spawn.id)},
            runtime_session_id=spawn.runtime_session_id,
        )
    )
    return _answer_receipt(db, account_id, item, spawn, stored)


#: Most items one dismissal takes, like one bulk decision.
DISMISS_LIMIT = 200


class InboxDismissItem(BaseModel):
    """One item of the selection, as the person saw it."""

    id: str = Field(
        min_length=1, max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH, pattern=r"^[^\x00]+$"
    )
    revision: str = Field(max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH)


class InboxDismissRequest(BaseModel):
    """The items to dismiss."""

    items: list[InboxDismissItem] = Field(min_length=1, max_length=DISMISS_LIMIT)


class InboxDismissResult(BaseModel):
    """What became of one item."""

    id: str
    result: inbox_dismissal.Outcome = Field(
        description=(
            "dismissed: closed by this request. already_decided: somebody, or "
            "the deadline, was first. changed: it is not what the revision "
            "showed, and stays as it is. forbidden: this person may not decide "
            "it. not_found: it does not exist for this person."
        )
    )
    by: str | None = Field(
        None, description="Who decided or dismissed it first, when it may be named."
    )
    can_restore: bool = Field(
        False,
        description=(
            "Undo with DELETE /api/v1/attention/dismissals/{id}. Never for "
            "approvals and questions of a waiting caller."
        ),
    )


class InboxDismissReceipt(BaseModel):
    """One result per item, in the order sent."""

    scope: str
    results: list[InboxDismissResult]


@router.post(
    "/inbox/dismiss",
    dependencies=[Depends(require_account_step_up("approval.decline"))],
)
@decision_endpoint
def dismiss_inbox_items(
    payload: InboxDismissRequest,
    request: Request,
    tasks: BackgroundTasks,
    current_user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(reader_id),
    db: Session = Depends(get_db_session),
) -> InboxDismissReceipt:
    """Close items without deciding them. This never starts or resumes work.

    An approval or a question ends as cancelled. Whoever waits for it is told
    that it was closed without a decision, and a parked run ends as cancelled.
    A worker or advisory row is hidden until it changes. Whoever may decide or
    answer an item may dismiss it, except the credential of an agent.
    """
    from preloop.api.endpoints import approval_requests

    if is_runtime_key(vars(current_user).get("_auth_api_key")):
        raise HTTPException(403, "Only a person can dismiss an item")

    async def authorize_request(service: Any, row: models.ApprovalRequest) -> None:
        await approval_requests._bind_console_vote(service, request, current_user, row)

    async def closed(row: models.ApprovalRequest) -> None:
        await approval_requests._advance_security_maintenance(db, row)

    seen: dict[str, str] = {}
    for item in payload.items:
        seen.setdefault(item.id, item.revision)
    results = inbox_dismissal.dismiss(
        db,
        inbox_dismissal.Caller(
            user=current_user,
            access=inbox_access(db, current_user),
            base_url=os.getenv("PRELOOP_URL", str(request.base_url).rstrip("/")),
            channel=approval_requests._decision_channel(request, current_user),
            authorize=authorize_request,
            closed=closed,
            later=tasks.add_task,
        ),
        list(seen.items()),
    )
    by_id = {result.id: result for result in results}
    return InboxDismissReceipt(
        scope=console_preference.scope_key(current_user, _operator),
        results=[InboxDismissResult(**vars(by_id[item.id])) for item in payload.items],
    )


class InventoryAcceptance(BaseModel):
    """The exact review displayed to the signed-in person."""

    token: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.get("/inbox/inventory/{review_id}")
def preview_inventory(
    review_id: UUID,
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """List a first inventory for its assigned reviewer in either console."""
    from preloop.models.crud import inventory_review

    try:
        return inventory_review.review(db, user, review_id)
    except ValueError as exc:
        raise HTTPException(409, inventory_review.CHANGED) from exc


@router.post("/inbox/inventory/{review_id}")
def approve_inventory(
    review_id: UUID,
    body: InventoryAcceptance,
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Approve only the versions in a current personal review."""
    from preloop.models.crud import inventory_review
    from preloop.services.fleet_findings import evaluate_fleet_findings
    from preloop.utils.audit import decision_actor, log_config_change

    try:
        result = inventory_review.review(db, user, review_id, token=body.token)
        if result["approved"]:
            log_config_change(
                db,
                user=user,
                config_type="discovery_inventory",
                action="approved",
                new_value={
                    "review_id": str(review_id),
                    "approved": result["approved"],
                    "decided_by": decision_actor(user),
                },
                commit=False,
            )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, inventory_review.CHANGED) from exc
    if result["approved"]:
        evaluate_fleet_findings(db, account_id=user.account_id)
    return result

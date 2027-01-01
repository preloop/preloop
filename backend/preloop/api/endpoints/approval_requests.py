"""API endpoints for approval requests."""

import functools
import inspect
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import (
    Annotated,
    Any,
    AsyncGenerator,
    Callable,
    Dict,
    Literal,
    Optional,
    Union,
)

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.utils.approval_closure import closed_reason
from preloop.utils.approval_origin import recorded_tool_source
from preloop.services.authentication_policy import require_account_step_up
from preloop.api.auth import get_current_active_user
from preloop.api.permission_dependencies import permission_checked
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.auth.approval_credentials import (
    decision_endpoint,
    require_decision_credential,
    require_decision_key_scope,
    requester_fields,
)
from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.services.approval_attribution import (
    attach_attribution,
    attributed,
    attributed_async,
    console_caller,
    console_summary,
    notification_caller,
)
from preloop.services.approval_service import (
    ApprovalService,
    requires_reason,
    requires_reason_async,
)
from preloop.services.member_scope import own_work_user_id
from preloop.models.crud.member_display import member_name
from preloop.services.continuation import (
    decided_by,
    plan_for_request,
    stored_receipt,
)
from preloop.services.human_items import (
    is_overrulable_default,
    provide_value_missing,
)
from preloop.services.product_provenance import confers_publication_authority
from preloop.models.crud import (
    UNSCOPABLE_TOOLS,
    crud_approval_event,
    crud_approval_request,
    crud_approval_scope_grant,
)
from preloop.models.crud.approval_scope_grant import agreed_scope
from preloop.models.crud.owner_consent import visible_approval
from preloop.models.db.session import get_async_db_session, get_db_session
from preloop.models.models import ApprovalRequest
from preloop.models.models.user import User
from preloop.models.schemas.approval_request import (
    ApprovalBatchDecision,
    ApprovalBatchItemResult,
    ApprovalBatchResponse,
    ApprovalRequestResponse,
    ApprovalDecision,
    ApprovalEditForm,
    ApprovalEventResponse,
    ContinuationReceipt,
    IfDecided,
)
from preloop.services.question_schema import (
    AnswerValidationError,
    prepare_answer,
    question_form,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

from preloop.schemas.approval_readiness import ApprovalReadiness
from preloop.services.approval_edit import (
    NOT_PENDING,
    EditRefusedError,
    edit_form,
    is_edited,
)
from preloop.services.approval_rule_context import asked_by_argument_rule
from preloop.services.approval_readiness import describe_readiness
from preloop.models.crud import crud_account, crud_approval_workflow

router = APIRouter(
    prefix="/approval-requests",
    tags=["approval_requests"],
)

logger = logging.getLogger(__name__)

#: Channel label recorded on the timeline for decisions made through the
#: authenticated API from a browser session (the web console).
AUTHENTICATED_DECISION_CHANNEL = "console"
#: Decisions made with an API key (scripts, receiving systems, or the CLI
#: when it authenticates with a key).
API_DECISION_CHANNEL = "api"
#: Decisions made from the CLI with a user session rather than an API key.
CLI_DECISION_CHANNEL = "cli"
#: The CLI's requests carry this User-Agent prefix (see the CLI's
#: ``version.UserAgent``), e.g. "preloop-cli/0.16.0 (darwin; arm64)".
_CLI_USER_AGENT_MARKER = "preloop-cli/"
#: The iOS app's requests carry URLSession's default user agent, which
#: starts with the app's bundle name ("PreloopAI/<build> CFNetwork/...").
_MOBILE_USER_AGENT_MARKER = "preloopai"


def _decision_channel(request: Request, current_user: User) -> str:
    """Name the surface an authenticated decision came through.

    The user agent identifies the watch, CLI or phone surface for history.
    API keys otherwise report ``api``; an authenticated browser reports
    ``console``. These labels carry no authorization.
    """
    provider = getattr(getattr(request, "state", None), "channel_provider", None)
    if provider in ("slack", "mattermost", "discord", "teams"):
        return provider
    headers = getattr(request, "headers", None) or {}
    user_agent = headers.get("user-agent")
    normalized = user_agent.lower() if isinstance(user_agent, str) else ""
    if normalized.startswith("preloop watch /"):
        return "watch"
    # The attribute is only set by API-key auth.
    if getattr(current_user, "__dict__", {}).get("_auth_api_key") is not None:
        return API_DECISION_CHANNEL
    if normalized.startswith(_CLI_USER_AGENT_MARKER):
        return CLI_DECISION_CHANNEL
    if normalized.startswith(_MOBILE_USER_AGENT_MARKER):
        return "mobile"
    return AUTHENTICATED_DECISION_CHANNEL


def _decider_identity(current_user: User) -> str:
    """How the platform names the person taking this decision.

    Used for ``x-autofill: author`` fields: a waiver author is stamped from
    the authenticated session, never typed into the form.
    """
    return (
        getattr(current_user, "email", None)
        or getattr(current_user, "username", None)
        or str(getattr(current_user, "id", ""))
    )


def _resolve_form_answer(
    approval_request: ApprovalRequest,
    decision: ApprovalDecision,
    *,
    author: Optional[str],
    approving: bool,
) -> tuple[Optional[dict], Optional[str]]:
    """Validate the submitted form answer against the request's schema.

    Returns ``(answer, comment)``: the JSON to store and the sentence to put
    on the timeline. The console validates the same rules while the operator
    types, but this is the check that decides, because a decision recorded
    from an unvalidated payload cannot be relied on afterwards. A decline
    needs no answer: dismissing a question is not filling its form.
    """
    schema, _items = question_form(approval_request)
    if schema is None and provide_value_missing(
        approval_request, decision.effective_comment, approving=approving
    ):
        # A provide item is answered with the value itself. An approve that
        # carries none would hand the asking agent an empty answer.
        raise HTTPException(
            status_code=422,
            detail={
                "code": "item_value_required",
                "message": "This item asks for a value; send it as answer_text",
            },
        )
    if schema is None or not approving:
        return None, decision.effective_comment
    try:
        answer, summary = prepare_answer(
            approval_request, decision.answer, author=author
        )
    except AnswerValidationError as invalid:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "The answer does not fit this question's form",
                "errors": invalid.errors,
            },
        ) from None
    comment = "; ".join(part for part in (summary, decision.comment) if part)
    return answer, comment or decision.effective_comment


async def _bind_console_vote(
    service: ApprovalService, request: Request, user: User, row: ApprovalRequest
) -> None:
    """Supply interactive identity only to this request's locked vote."""
    service.plan_voter = None
    service.note_voter = None
    context = row.rule_context if isinstance(row.rule_context, dict) else {}
    note = context.get("connection_note_review") is True
    if note or context.get("agent_plan"):
        from preloop.services.builtin_conversation import human
        from preloop.models.crud import action_plan

        # Only the internal broker can mint a method- and path-bound action.
        # Neither the user agent nor a public approval token proves a chat link.
        if (
            note
            and getattr(user, "_auth_bound_channel_action", False) is True
            and getattr(request.state, "paired_channel_action", False) is True
            and request.state.channel_provider
            in {"slack", "mattermost", "discord", "teams"}
        ):
            service.note_voter = (row.id, user.id)
            return
        human(user, request.headers.get("authorization", ""))
        if _decision_channel(request, user) != AUTHENTICATED_DECISION_CHANNEL:
            raise HTTPException(403, "Use your signed-in console session.")
        if note:
            if not getattr(user, "_auth_session_digest", None):
                raise HTTPException(403, "Use your signed-in console session.")
            service.note_voter = (row.id, user.id)
            return
        # Owner decisions and routed votes lock the plan before any cases.
        try:
            plan_id = uuid.UUID(str(row.rule_context["agent_plan"]))
        except ValueError as exc:
            raise HTTPException(403, "Invalid plan review.") from exc
        await service.db.run_sync(
            lambda db: action_plan.for_vote(db, user.account_id, plan_id)
        )
        service.plan_voter = (row.id, user.id, user.person_id)


def _reject_managed_maintenance_decision(
    current_user: User, approval_request: ApprovalRequest
) -> None:
    """Deny managed credentials before a maintenance ApprovalService decision."""
    if getattr(approval_request, "tool_name", None) != "security_maintenance":
        return
    from preloop.api.endpoints.security_maintenance import _reject_managed_credentials

    _reject_managed_credentials(current_user)


async def _advance_security_maintenance(db: Session, updated: ApprovalRequest) -> None:
    """Let a console/token ApprovalService decision advance a maintenance item.

    The ApprovalService write is already committed. A reconcile failure is
    logged and left retryable (sweep / a later decide) so the caller still
    receives the committed decision without claiming maintenance advanced.
    """
    if getattr(updated, "tool_name", None) != "security_maintenance":
        return
    from preloop.services.security_maintenance import SecurityMaintenanceService

    try:
        db.expire_all()
        service = SecurityMaintenanceService(db, account_id=updated.account_id)
        await service.reconcile_platform_approval(updated.id)
    except Exception:
        logger.error(
            "Security-maintenance reconcile failed after committed approval %s; retryable",
            updated.id,
        )


def _managed_execution_credential(current_user: User) -> bool:
    """True when this principal authenticated with a managed execution key."""
    return is_managed_execution_credential(current_user)


def _reject_managed_publication_decision(
    current_user: User, approval_request: ApprovalRequest
) -> None:
    """Deny managed execution/agent credentials a publication-authority vote.

    Runs before ApprovalService so a blocked call leaves pending state
    and votes unchanged. Canonical ``action=isolated_publication`` and
    legacy ``publish`` / ``isolated_publication`` tool or action names
    are in scope. Ordinary unrelated approvals are not.
    """
    if getattr(
        approval_request, "tool_name", None
    ) != "owner_consent" and not confers_publication_authority(approval_request):
        return
    if not _managed_execution_credential(current_user):
        return
    raise HTTPException(status_code=403, detail="managed_credential_cannot_decide")


async def _async_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session for handlers that must not block the event loop.

    ``get_db_session`` on an ``async def`` route is a latent liveness risk:
    the first sync query waits on the loop. Bulk decide uses this instead.
    """
    async with get_async_db_session() as session:
        yield session


@require_permission("decide_approvals")
def _require_decide_approvals(
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Session:
    """Enforce ``decide_approvals`` for a handler that holds an async session.

    The RBAC check behind ``@require_permission`` runs synchronous CRUD
    (``crud_user_role.get_by_user``, ``db.query``) against whatever arrives as
    ``db``, so a handler that declares an ``AsyncSession`` under that name
    fails the check itself with a 500 on every request once RBAC is on.

    Declaring the check as a plain ``def`` dependency gives it the sync
    ``Session`` it needs and keeps the blocking pool checkout on FastAPI's
    threadpool rather than on the event loop, which is the liveness risk the
    ratchet in ``tests/api/test_event_loop_pool_wait.py`` exists to bound. The
    handler keeps its own async session for the decisions and reuses this
    sync session to reconcile security-maintenance items after a batch
    decision, matching the single-item endpoints.
    """
    ensure_permission_in_oss(db, current_user, "decide_approvals")
    return db


def check_global_approval_permission(
    permission: str, *, current_user: User, db: Session, request: Request | None = None
) -> None:
    """Apply the approval route's global role and account authorization checks."""

    @require_permission(permission)
    def global_check(
        *,
        current_user: User,
        db: Session,
        request: Request | None,
    ) -> None:
        pass

    global_check(current_user=current_user, db=db, request=request)
    ensure_permission_in_oss(db, current_user, permission)


def _consent_viewer(user: User) -> uuid.UUID | None:
    """Only a human credential may read requests bound to this membership."""
    return None if _managed_execution_credential(user) else user.id


def _visible_request(
    db: Session, request_id: uuid.UUID, current_user: User
) -> ApprovalRequest:
    """Check the account and binding before recording views or reading details."""
    row = crud_approval_request.get_visible(
        db,
        request_id=request_id,
        account_id=current_user.account_id,
        viewer_id=_consent_viewer(current_user),
    )
    if row is None:
        raise HTTPException(404, "Approval request not found")
    return row


def _decision_ids(db: Session, user: User, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Filter a selection before handing any ids to the decision service."""
    return crud_approval_request.visible_ids(
        db, ids=ids, account_id=user.account_id, viewer_id=_consent_viewer(user)
    )


async def _require_visible_decision(
    db: Session, user: User, request_id: uuid.UUID
) -> None:
    """Reject hidden requests before the service loads status or arguments."""
    visible = await run_db_off_loop(lambda: _decision_ids(db, user, [request_id]))
    if request_id not in visible:
        raise HTTPException(404, "Approval request not found")


def _check_approval_permission(
    permission: str,
    *,
    request_id: uuid.UUID,
    current_user: User,
    db: Session,
    request: Request | None = None,
) -> None:
    """Allow a bound human owner to decide only their private consent."""

    try:
        check_global_approval_permission(
            permission, current_user=current_user, db=db, request=request
        )
        return
    except HTTPException as denied:
        if denied.status_code != 403:
            raise
        if not isinstance(current_user, User) or _managed_execution_credential(
            current_user
        ):
            raise
        from preloop.models.crud.owner_consent import belongs_to_owner
        from preloop.utils.permissions import _check_authorizer

        if not belongs_to_owner(
            db,
            approval_id=request_id,
            account_id=current_user.account_id,
            owner_user_id=current_user.id,
        ):
            raise
        # The account authorizer retains a separate veto over this private
        # resource operation. Global tool-approval permission is not granted.
        action = (
            "view_owner_consent"
            if permission == "view_approvals"
            else "decide_owner_consent"
        )
        _check_authorizer(action, {"current_user": current_user, "db": db})


def _require_approval_permission(permission: str) -> Callable:
    """Preserve endpoint dispatch shape while checking one private consent."""

    def decorate(func: Callable) -> Callable:
        signature = inspect.signature(func)

        def check(args: tuple, kwargs: dict) -> None:
            bound = signature.bind_partial(*args, **kwargs).arguments
            _check_approval_permission(
                permission,
                request_id=bound["request_id"],
                current_user=bound["current_user"],
                db=bound["db"],
                request=bound.get("request"),
            )

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_checked(*args: Any, **kwargs: Any) -> Any:
                await run_db_off_loop(lambda: check(args, kwargs))
                return await func(*args, **kwargs)

            return permission_checked(async_checked)

        @functools.wraps(func)
        def sync_checked(*args: Any, **kwargs: Any) -> Any:
            check(args, kwargs)
            return func(*args, **kwargs)

        return permission_checked(sync_checked)

    return decorate


class OwnerConsentStatusResponse(BaseModel):
    """Minimal decision visibility without approval payload or queue access."""

    status: str
    expires_at: datetime | None


@router.get("/{request_id}/consent-status", response_model=OwnerConsentStatusResponse)
def get_owner_consent_status(
    request_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OwnerConsentStatusResponse:
    """Let a human requester wait for their own session permission."""
    from preloop.models.crud.owner_consent import status_for_requester
    from preloop.utils.permissions import _check_authorizer

    if not isinstance(current_user, User) or _managed_execution_credential(
        current_user
    ):
        raise HTTPException(status_code=403, detail="Human authentication required")
    result = status_for_requester(
        db,
        approval_id=request_id,
        account_id=current_user.account_id,
        user_id=current_user.id,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Consent request not found")
    _check_authorizer("view_owner_consent", {"current_user": current_user, "db": db})
    resource_account_id = result.pop("account_id", current_user.account_id)
    if resource_account_id != current_user.account_id:
        from preloop.plugins.account_hooks import AuthorizationContext, authorize

        decision = authorize(
            AuthorizationContext(
                account_id=resource_account_id, db=db, user=current_user
            ),
            "view_owner_consent",
        )
        if not decision.allowed:
            raise HTTPException(403, decision.reason or "Consent status access denied")
    expires_at = result["expires_at"]
    if expires_at is not None and expires_at.tzinfo is None:
        result["expires_at"] = expires_at.replace(tzinfo=timezone.utc)
    return OwnerConsentStatusResponse(**result)


def _record_viewed_event(
    db: Session, approval_request: ApprovalRequest, actor_id: Union[uuid.UUID, None]
) -> None:
    """Append one ``viewed`` timeline entry per viewer (best-effort).

    Deduped so refreshing the page does not flood the history; anonymous
    (token) views are recorded by the public endpoint instead.
    """
    try:
        already_viewed = crud_approval_event.has_event(
            db,
            approval_request_id=approval_request.id,
            event_type="viewed",
            actor_id=actor_id,
        )
        if not already_viewed:
            crud_approval_event.record(
                db,
                approval_request_id=approval_request.id,
                account_id=approval_request.account_id,
                event_type="viewed",
                detail="Approval request opened",
                actor_id=actor_id,
            )
    except Exception:
        db.rollback()
        # View tracking must never break reading the request.
        logger.debug(
            "Failed to record viewed event for approval %s",
            approval_request.id,
            exc_info=True,
        )


class ChatDeliveryFailure(BaseModel):
    """Pending approvals that could not be posted to a chat provider."""

    provider: str
    count: int
    since: datetime
    reason: str


class ApprovalRequestStats(BaseModel):
    """Account-wide counts behind the approvals page's stat strip."""

    total: int
    pending: int
    approved: int
    declined: int
    expired: int
    cancelled: int
    human_approved: int = Field(
        description="Approved by a person: no bypass, not decided by AI."
    )
    human_declined: int = Field(
        description="Declined by a person: no bypass, not decided by AI."
    )
    auto_approved_by_bypass: int
    avg_response_minutes: Optional[int] = Field(
        None, description="Mean request-to-decision time of decided requests."
    )
    chat_delivery_failures: list[ChatDeliveryFailure] = Field(default_factory=list)
    has_native_delivery_warning: bool = Field(
        False, description="A native approval lacked a mobile or chat destination."
    )
    tools: list[str] = Field(
        default_factory=list, description="Tool names seen, for the filter."
    )


# Declared before ``/{request_id}`` so "stats" is not parsed as an id.
@router.get("/stats", response_model=ApprovalRequestStats)
@require_permission("view_approvals")
def get_approval_request_stats(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalRequestStats:
    """Counts by status, human approval inputs and mean response time.

    Computed over the requests visible to this viewer in the account,
    before paging.
    """
    ensure_permission_in_oss(db, current_user, "view_approvals")
    viewer_id = _consent_viewer(current_user)
    crud_approval_request.expire_stale_pending(
        db, account_id=current_user.account_id, visibility=visible_approval(viewer_id)
    )
    return ApprovalRequestStats(
        **crud_approval_request.stats_by_account(
            db, account_id=current_user.account_id, viewer_id=viewer_id
        ),
        chat_delivery_failures=crud_approval_request.pending_chat_failures(
            db, current_user.account_id, viewer_id=viewer_id
        ),
    )


def _refuse_lost_decision(row: Any, *, resolved_here: bool, approving: bool) -> None:
    """Refuse a decision that somebody else, or the deadline, was faster than.

    The status check at the start of a decision can pass while another
    decision is being written. The service then keeps what stands, and an
    answer of 200 would read as this decision having counted.

    Args:
        row: The request as the service left it.
        resolved_here: Whether this call decided it.
        approving: Whether the caller approved or declined.

    Raises:
        HTTPException: 409 when the request ended in a different way.
    """
    wanted = "approved" if approving else "declined"
    if not resolved_here and row.status not in ("pending", wanted):
        raise HTTPException(409, f"Request already {row.status}")


async def _first_receipt(async_db: AsyncSession, row: Any) -> dict[str, Any] | None:
    """Read what the first decision on a request did next.

    A second decision can arrive while the first is still starting a session.
    It waits a few seconds for that receipt instead of answering without one.

    Args:
        async_db: The handler's session.
        row: The decided request.

    Returns:
        The stored receipt, or None when the decision continued nothing.
    """
    import asyncio

    from preloop.services import continuation

    for _ in range(20):
        if not continuation.in_flight(row):
            break
        await asyncio.sleep(0.25)
        await async_db.refresh(row)
    return continuation.stored_receipt(row)


def _receipt_model(receipt: dict[str, Any] | None) -> ContinuationReceipt | None:
    """Type a stored receipt for a response.

    Args:
        receipt: The receipt as stored on the request, or None.

    Returns:
        The receipt as the response schema, or None.
    """
    return ContinuationReceipt.model_validate(receipt) if receipt else None


def _edit_refused(error: EditRefusedError) -> JSONResponse:
    """Answer an approval whose changes, or whose version, were not accepted.

    ``detail`` is the sentence for the person. ``code`` tells a client whether
    to keep the text for another try, and ``argument`` which field it is about.
    """
    content: dict[str, Any] = {"detail": error.detail, "code": error.code}
    if error.argument is not None:
        content["argument"] = error.argument
    return JSONResponse(status_code=error.status, content=content)


def _edit_fields(decision: ApprovalDecision) -> dict[str, Any]:
    """The changes and the version of an approval, for the service."""
    fields: dict[str, Any] = {}
    if decision.arguments_version is not None:
        fields["arguments_version"] = decision.arguments_version
    if decision.changes_arguments:
        fields["edited_arguments"] = decision.edited_arguments or {}
        fields["removed_arguments"] = decision.removed_arguments or []
    return fields


def _refuse_edit_on_decline(decision: ApprovalDecision) -> None:
    """Changes belong to an approval; a denial of changed text means nothing."""
    if decision.changes_arguments:
        raise HTTPException(422, "Arguments can be changed only when approving.")


async def _already_decided(async_db: AsyncSession, row: Any) -> JSONResponse:
    """Refuse a decision on a decided request, with the first receipt.

    A repeat, a retry and a second person change nothing and start nothing.
    They read what the first decision did.

    Args:
        async_db: The handler's session.
        row: The request, no longer pending.

    Returns:
        A 400 whose body carries ``detail`` and, when the first decision
        continued the work, ``continuation``.
    """
    content: dict[str, Any] = {"detail": f"Request already {row.status}"}
    if row.status in ("approved", "declined"):
        receipt = await _first_receipt(async_db, row)
        if receipt is not None:
            content["continuation"] = receipt
    return JSONResponse(status_code=400, content=content)


async def _continuation_choice(
    db: Session, current_user: User, row: Any, decision: ApprovalDecision
) -> dict[str, Any] | None:
    """Check ``continue_with`` against what the request offers this person.

    Args:
        db: Sync session of the request.
        current_user: The person who decides.
        row: The open request.
        decision: The decision body.

    Returns:
        The choice, or None for the default.

    Raises:
        HTTPException: 422 when the request does not offer that way.
    """
    from preloop.services import continuation

    chosen = decision.continue_with
    if chosen is None:
        return None
    choice = {
        "action": chosen.action,
        "session_id": str(chosen.session_id) if chosen.session_id else None,
    }
    try:
        await run_db_off_loop(
            lambda: continuation.check_choice(db, row, current_user, choice)
        )
    except continuation.ChoiceError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return choice


async def _with_receipt(
    async_db: AsyncSession,
    item: ApprovalRequestResponse,
    row: Any,
    receipt: dict[str, Any] | None,
) -> ApprovalRequestResponse:
    """Attach what the decision did next to the response of a decision route.

    Args:
        async_db: The handler's session.
        item: The response.
        row: The request as the service left it.
        receipt: The receipt of this call, or None when another decision was
            first (then that one's receipt is read).

    Returns:
        The response with ``continuation`` set.
    """
    if receipt is None and row.status in ("approved", "declined"):
        receipt = await _first_receipt(async_db, row)
    item.continuation = _receipt_model(receipt)
    return item


def _for_caller(
    row: Any,
    current_user: User,
    *,
    require_reason: bool | None = None,
    has_vote_event: bool = False,
    own_only: bool = False,
) -> ApprovalRequestResponse:
    """Serialize an approval request with the caller's own vote attached.

    Args:
        row: The approval request row (attribution already attached).
        current_user: The user the response is for.
        require_reason: Policy resolved on the async session for decisions.
        has_vote_event: Whether CRUD found a recorded vote for this request.
        own_only: Only show the reader their own attribution.

    Returns:
        The response with ``my_decision`` set from the caller's vote, if any.
    """
    from preloop.services.approval_review import policy_review

    from preloop.services.approval_outcome import decline_count

    item = ApprovalRequestResponse.model_validate(row)
    item.require_reason = (
        requires_reason(row) if require_reason is None else require_reason
    )
    if own_only and getattr(row, "requester_user_id", None) != current_user.id:
        item.requester_name = None
    item.managed_agent_name = console_caller(row, current_user.id if own_only else None)
    item.summary = console_summary(row, item.managed_agent_name)
    item.closed_reason = closed_reason(row)
    item.decline_count = decline_count(row)
    item.continuation = _receipt_model(stored_receipt(row))
    if review := policy_review(row, caller=item.managed_agent_name):
        item.summary = review.question
    votes = getattr(row, "responses", None) or []
    if item.status == "pending":
        item.scope_limit = agreed_scope(votes)
    item.human_decision_recorded = (
        item.status in {"approved", "declined"}
        and not item.decided_by_ai
        and item.auto_approved_reason is None
        and (
            has_vote_event
            or any(
                isinstance(vote, dict)
                and isinstance(vote.get("user_id"), str)
                and bool(vote.get("user_id"))
                and vote.get("decision") in {"approved", "declined"}
                for vote in votes
            )
        )
    )
    user_id = str(current_user.id)
    decision = None
    for vote in votes:
        if isinstance(vote, dict) and vote.get("user_id") == user_id:
            if vote.get("decision") in ("approved", "declined"):
                decision = vote["decision"]
    if decision is None:
        return item
    return item.model_copy(update={"my_decision": decision})


@router.post("/{request_id}/desktop-delivery")
@_require_approval_permission("view_approvals")
def desktop_delivery(
    request_id: uuid.UUID,
    action: Literal["claim", "sent", "failed"],
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> bool:
    """Authorize a browser alert for the caller and record its local outcome."""
    from preloop.models.crud import notification_delivery
    from preloop.services import notification_dispatch as dispatch

    request = _visible_request(db, request_id, current_user)
    kind = dispatch.approval_kind(request)
    if action == "claim":
        if request.expires_at and request.expires_at <= datetime.utcnow():
            return False
        if dispatch.current(db, request, current_user.id, "desktop"):
            return False
        rules = dispatch.settings_for(
            db, request.account_id, request.approval_workflow, request.execution_id
        )
        if not dispatch.alerts_enabled(rules, kind):
            return False
    return notification_delivery.desktop(db, request, current_user.id, kind, action)


@router.get("/{request_id}", response_model=ApprovalRequestResponse)
@_require_approval_permission("view_approvals")
def get_approval_request(
    request_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalRequestResponse:
    """Get an approval request by ID.

    Args:
        request_id: Approval request ID
        current_user: Current authenticated user
        db: Database session

    Returns:
        Approval request

    Raises:
        HTTPException: If request not found or unauthorized
    """
    approval_request = _visible_request(db, request_id, current_user)

    # Track who opened the request (one timeline entry per viewer).
    _record_viewed_event(db, approval_request, current_user.id)

    # Name the agent, key, session and flow run instead of leaving the detail
    # page with four bare ids (the "Agent: AI agent" report), then convert
    # while the request session is still open so serialization cannot hit a
    # detached instance.
    voted_ids = crud_approval_event.request_ids_with_votes(
        db, account_id=current_user.account_id, request_ids=[approval_request.id]
    )
    item = _for_caller(
        attributed(db, approval_request),
        current_user,
        has_vote_event=approval_request.id in voted_ids,
        own_only=own_work_user_id(db, current_user) is not None,
    )
    item.tool_source = recorded_tool_source(approval_request.rule_context) or (
        crud_approval_request.tool_sources(
            db, current_user.account_id, [approval_request]
        ).get(approval_request.tool_configuration_id)
        if approval_request.tool_configuration_id
        else None
    )
    if item.status == "pending" and item.my_decision == "declined":
        from preloop.services.approval_outcome import remaining_approver_label

        item.remaining_approver = remaining_approver_label(db, approval_request)
    from preloop.models.crud import crud_account, notification_delivery

    key = f"approval:{approval_request.id}"
    item.delivery = notification_delivery.receipts(
        db, current_user.account_id, current_user.id, [key]
    ).get(key, [])
    if item.webhook_posted_at or item.webhook_error:
        item.delivery.append(
            dict(
                channel="route_webhook",
                state="sent" if item.webhook_posted_at else "failed",
                reason=None,
            )
        )
    if item.status == "pending":
        account = crud_account.get(db, id=current_user.account_id)
        if account and account.primary_user_id == current_user.id:
            item.unreachable = key in notification_delivery.unreachable(
                db, current_user.account_id, [key]
            )
    item.chat_delivery_status = crud_approval_request.chat_delivery_states(
        db, current_user.account_id, [approval_request.id]
    ).get(approval_request.id)
    _attach_dismissal(db, current_user, approval_request, item)
    if item.status == "pending":
        # What a decision of this reader would do next, as on the Inbox row.
        plan = plan_for_request(db, approval_request, current_user)
        item.if_decided = (
            IfDecided.model_validate(plan.to_dict()) if plan is not None else None
        )
    return item


def _attach_dismissal(
    db: Session,
    current_user: User,
    approval_request: ApprovalRequest,
    item: ApprovalRequestResponse,
) -> None:
    """Say whether this person may dismiss a request, or who already did."""
    from preloop.api.endpoints.console_inbox import inbox_access
    from preloop.models.crud import console_inbox

    access = inbox_access(db, current_user)
    item.revision = console_inbox.request_revision(approval_request)
    item.can_dismiss = console_inbox.may_dismiss(
        db, current_user, access, approval_request
    )
    item.dismissed_by = console_inbox.dismissed_by(
        db, current_user, access, approval_request
    )


@router.get("/{request_id}/original-args")
@require_permission("decide_approvals")
def get_approval_original_args(
    request_id: uuid.UUID,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, Any]:
    """Return original content for an authenticated pending approval.

    The original is encrypted until decision and returned without caching.
    """
    ensure_permission_in_oss(db, current_user, "decide_approvals")
    from preloop.models.crud import crud_chat
    from preloop.services.approval_review import pending_original

    approval_request = _visible_request(db, request_id, current_user)
    if not crud_chat.eligible_approver(db, current_user, request_id):
        raise HTTPException(404, "No original arguments are available for this request")
    require_decision_credential(db, current_user, approval_request)
    original = pending_original(approval_request)
    if original is None:
        raise HTTPException(
            status_code=404,
            detail="No original arguments are available for this request",
        )
    response.headers["Cache-Control"] = "no-store"
    return {"request_id": str(approval_request.id), "tool_args": original}


@router.get("/{request_id}/edit-form", response_model=ApprovalEditForm)
@require_permission("decide_approvals")
def get_approval_edit_form(
    request_id: uuid.UUID,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalEditForm:
    """Return the arguments of a waiting call as an approver can change them.

    Approve with ``edited_arguments`` and ``arguments_version`` afterwards. A
    request that cannot be changed answers 409, and ``detail`` says why.
    """
    ensure_permission_in_oss(db, current_user, "decide_approvals")
    from preloop.models.crud import crud_chat

    approval_request = _visible_request(db, request_id, current_user)
    if approval_request.status != "pending":
        raise HTTPException(409, NOT_PENDING)
    if not crud_chat.eligible_approver(db, current_user, request_id):
        raise HTTPException(403, "Only an approver of this request can change it")
    require_decision_credential(db, current_user, approval_request)
    try:
        form = edit_form(db, approval_request)
    except EditRefusedError as error:
        raise HTTPException(error.status, error.detail) from None
    response.headers["Cache-Control"] = "no-store"
    return ApprovalEditForm(
        request_id=str(approval_request.id),
        arguments_version=approval_request.arguments_version,
        arguments=form.arguments,
        schema_=form.schema,
        fixed=form.fixed,
        changes=approval_request.argument_changes,
    )


@router.get("/{request_id}/history", response_model=list[ApprovalEventResponse])
@_require_approval_permission("view_approvals")
def get_approval_request_history(
    request_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[ApprovalEventResponse]:
    """Get the workflow-history timeline of an approval request.

    Returns every lifecycle event in order: request creation, per-channel
    notification fan-outs, opens, votes (with actor), escalations, and the
    final resolution or expiry.

    Args:
        request_id: Approval request ID
        current_user: Current authenticated user
        db: Database session

    Returns:
        Timeline events ordered by timestamp

    Raises:
        HTTPException: If request not found or unauthorized
    """
    approval_request = _visible_request(db, request_id, current_user)

    events = crud_approval_event.get_by_request(
        db, approval_request_id=approval_request.id
    )

    # Resolve actor identities in one query so the timeline can show WHO
    # voted without exposing a bare UUID.
    actor_ids = {event.actor_id for event in events if event.actor_id is not None}
    from preloop.models.crud import crud_user

    actors = {
        user.id: user
        for user in crud_user.get_by_ids(
            db, account_id=current_user.account_id, user_ids=actor_ids
        )
    }

    recorded = getattr(approval_request, "managed_agent_name", None)
    caller = recorded
    if isinstance(recorded, str) and ", signed in as " in recorded:
        from preloop.services.approval_attribution import visible_requester

        caller = notification_caller(
            recorded, visible_requester(db, approval_request, current_user)
        )
    response: list[ApprovalEventResponse] = []
    for event in events:
        actor = actors.get(event.actor_id) if event.actor_id else None
        label = member_name(actor) if actor else None
        detail = event.detail
        if (
            event.event_type == "approval_requested"
            and detail
            and caller
            and isinstance(recorded, str)
            and recorded != caller
        ):
            detail = detail.replace(recorded, caller)
        # Older vote rows stored the voter UUID in the sentence itself.
        if event.event_type == "vote_received" and detail:
            prefix, separator, voter = detail.partition(" by ")
            old_label, count_separator, rest = voter.partition(" (")
            if separator and count_separator:
                try:
                    uuid.UUID(old_label)
                except ValueError:
                    pass
                else:
                    detail = f"{prefix} by {label or 'unidentified'} ({rest}"
        response.append(
            ApprovalEventResponse(
                id=event.id,
                event_type=event.event_type,
                detail=detail,
                comment=event.comment,
                actor_id=event.actor_id,
                actor_email=label,
                timestamp=event.timestamp,
            )
        )
    return response


def _require_scopable(approval_request: Any, scope: str) -> None:
    """Refuse a ``session``/``always`` scope the request cannot carry.

    Args:
        approval_request: The pending request.
        scope: Requested scope.

    Raises:
        HTTPException: 400 when the scope does not apply to this request.
    """
    if scope == "once":
        return
    if is_edited(approval_request):
        # The agent asked for something else, so this says nothing about the
        # calls it makes next.
        raise HTTPException(400, "A call with changed arguments is approved once.")
    if approval_request.tool_name in UNSCOPABLE_TOOLS:
        raise HTTPException(
            status_code=400,
            detail=f"{approval_request.tool_name} is decided one call at a time",
        )
    if approval_request.managed_agent_id is None:
        raise HTTPException(
            status_code=400,
            detail="scope needs a request raised by a managed agent",
        )
    context = getattr(approval_request, "rule_context", None)
    if isinstance(context, dict) and context.get("approval_behavior") == "every_call":
        raise HTTPException(400, "This rule requires approval on every call.")
    if asked_by_argument_rule(context):
        raise HTTPException(
            status_code=400,
            detail=(
                "this request was raised by a rule on the call's arguments; "
                "a remembered decision would cover every call of the tool"
            ),
        )
    if scope == "session" and approval_request.runtime_session_id is None:
        raise HTTPException(
            status_code=400,
            detail="scope=session needs a request raised inside a session",
        )


def _remember_scope(
    db: Session, approval_request: Any, scope: str, user_id: uuid.UUID
) -> None:
    """Store a ``session``/``always`` approval as a scope grant.

    Args:
        db: Sync database session.
        approval_request: The approved request.
        scope: Scope this approver chose. Several approvers may have agreed on
            less, which is what the request carries.
        user_id: Approver.
    """
    agreed = approval_request.approval_scope
    if (
        scope == "once"
        or approval_request.status != "approved"
        or agreed not in ("session", "always")
        or approval_request.auto_approved_reason is not None
        or is_edited(approval_request)
    ):
        # A timeout can approve the call without accepting this person's scope.
        return
    crud_approval_scope_grant.create_grant(
        db,
        account_id=approval_request.account_id,
        managed_agent_id=approval_request.managed_agent_id,
        tool_name=approval_request.tool_name,
        scope=agreed,
        runtime_session_id=approval_request.runtime_session_id,
        created_by_user_id=user_id,
        source_approval_request_id=approval_request.id,
    )


def _decision_for_path(
    decision: Optional[ApprovalDecision], *, approving: bool
) -> ApprovalDecision:
    """Normalize the body of /approve or /decline, where the path is the decision.

    The body is optional. ``approved`` may still be sent by older callers; if
    it is, it must agree with the path, so a contradictory request is refused
    instead of silently doing the opposite of what one half of it says.
    """
    decision = decision or ApprovalDecision()
    if not approving and decision.scope != "once":
        raise HTTPException(
            status_code=400,
            detail="scope applies to approvals only; a decline is always once",
        )
    if decision.approved is not None and decision.approved != approving:
        route = "approve" if approving else "decline"
        raise HTTPException(
            status_code=400,
            detail=(
                f"'approved': {str(decision.approved).lower()} contradicts "
                f"/{route}. Omit 'approved', or use /decide."
            ),
        )
    decision.approved = approving
    return decision


@router.get("", response_model=list[ApprovalRequestResponse])
@require_permission("view_approvals")
def list_approval_requests(
    response: Response,
    status: Optional[str] = Query(None, description="Filter by status"),
    execution_id: Optional[str] = Query(None, description="Filter by execution ID"),
    runtime_session_id: Annotated[
        Optional[uuid.UUID],
        Query(description="Filter by runtime session ID (agent conversation)"),
    ] = None,
    tool_name: Annotated[
        Optional[str], Query(description="Filter by tool name")
    ] = None,
    q: Annotated[
        Optional[str],
        Query(
            max_length=200,
            description=(
                "Case-insensitive text match on tool, summary, agent, "
                "execution id, reasoning and arguments"
            ),
        ),
    ] = None,
    uncollected_human_items: Annotated[
        bool,
        Query(description="Only answered human items awaiting later delivery"),
    ] = False,
    inbox: Annotated[
        bool, Query(description="Only waiting requests routed to this member")
    ] = False,
    awaiting_me: Annotated[
        bool,
        Query(
            description=(
                "Leave out requests the caller already voted on. With several "
                "approvers such a request stays pending for the others."
            )
        ),
    ] = False,
    limit: int = Query(50, ge=1, le=100, description="Maximum number of results"),
    skip: int = Query(0, ge=0, description="Number of results to skip"),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    include_total: Annotated[
        bool, Query(description="Return the matching row count in X-Total-Count")
    ] = True,
) -> list[ApprovalRequestResponse]:
    """List approval requests for the current account, newest first.

    The body stays a plain list for existing clients; the number of rows the
    filter matches is by default in the ``X-Total-Count`` header, so a pager can say
    "51-100 of 40,000" without loading them.

    Args:
        response: Carries the ``X-Total-Count`` header.
        status: A request status or "decided" for final outcomes and the
            caller's votes on requests still pending for other approvers.
        execution_id: Filter by execution ID
        runtime_session_id: Filter by a validated runtime session ID
            (agent conversation)
        tool_name: Filter by tool name
        q: Text search
        uncollected_human_items: Only answered human items awaiting later delivery.
        inbox: Limit the pending preview to the current recipient.
        include_total: Include the matching count for paginated clients.
        awaiting_me: Leave out requests the caller already voted on
        limit: Maximum number of results
        skip: Number of results to skip
        current_user: Current authenticated user

    Returns:
        List of approval requests

    Raises:
        HTTPException: 422 when ``runtime_session_id`` is not a UUID. The
            filter is typed rather than string-matched so a typo returns an
            explicit validation error instead of an empty list that reads as
            "this session needs nothing".
    """
    ensure_permission_in_oss(db, current_user, "view_approvals")
    # A pure read: the periodic sweep writes expiry. A request past its
    # deadline that the sweep has not reached yet is still filtered and
    # shown as expired, so a poller sees the same state either way.
    now = datetime.utcnow()
    halt_cutoff = crud_approval_request.stale_pending_cutoff(
        db, account_id=current_user.account_id
    )
    # Use CRUD layer to get approval requests with filters. `runtime_session_id`
    # is ANDed with the caller's account inside the CRUD layer, so a session id
    # from another account yields no rows rather than that account's approvals.
    filters: dict[str, Any] = {
        "account_id": current_user.account_id,
        "viewer_id": _consent_viewer(current_user),
        "execution_id": execution_id,
        "status": status,
        "runtime_session_id": runtime_session_id,
        "tool_name": tool_name,
        "search": q,
        "now": now,
        "halt_cutoff": halt_cutoff,
    }
    if uncollected_human_items:
        filters["uncollected_human_items"] = True
    if inbox:
        from preloop.api.endpoints.console_inbox import inbox_access
        from preloop.models.crud.console_inbox import waiting_recipient

        filters["inbox_recipient"] = waiting_recipient(
            db, current_user, inbox_access(db, current_user)
        )
        filters["not_voted_by"] = current_user.id
    if awaiting_me:
        filters["not_voted_by"] = current_user.id
    if status == "decided":
        filters["decided_for"] = current_user.id
    rows = crud_approval_request.get_multi_by_account(
        db, skip=skip, limit=limit, **filters
    )
    if include_total:
        # A short first page is its own count; only a full page or a later one
        # needs the COUNT query.
        if skip == 0 and len(rows) < limit:
            total = len(rows)
        else:
            total = crud_approval_request.count_by_account(db, **filters)
        response.headers["X-Total-Count"] = str(total)
    # One batched pass for the page, not four lookups per row, then convert
    # every row while the request session is still open.
    responses = []
    voted_ids = crud_approval_event.request_ids_with_votes(
        db, account_id=current_user.account_id, request_ids=[row.id for row in rows]
    )
    delivery_states = crud_approval_request.chat_delivery_states(
        db, current_user.account_id, [row.id for row in rows]
    )
    sources = crud_approval_request.tool_sources(db, current_user.account_id, rows)
    own_only = own_work_user_id(db, current_user) is not None
    for row in attach_attribution(db, rows):
        item = _for_caller(
            row, current_user, has_vote_event=row.id in voted_ids, own_only=own_only
        )
        item.tool_source = recorded_tool_source(row.rule_context) or (
            sources.get(row.tool_configuration_id)
            if row.tool_configuration_id
            else None
        )
        item.chat_delivery_status = delivery_states.get(row.id)
        if crud_approval_request.is_stale_pending(
            row, now=now, halt_cutoff=halt_cutoff
        ):
            item = item.model_copy(
                update={"status": "expired", "resolved_at": row.expires_at}
            )
        responses.append(item)
    return responses


@router.post(
    "/{request_id}/approve",
    response_model=ApprovalRequestResponse,
    dependencies=[Depends(require_account_step_up("approval.approve"))],
)
@decision_endpoint
@_require_approval_permission("decide_approvals")
async def approve_request(
    request_id: uuid.UUID,
    request: Request,
    decision: Optional[ApprovalDecision] = None,
    current_user: User = Depends(get_current_active_user),
    # Required by @require_permission (fail-closed checks kwargs["db"]).
    # Handler body uses get_async_db_session() for ApprovalService work.
    db: Session = Depends(get_db_session),
) -> ApprovalRequestResponse | JSONResponse:
    """Approve an approval request.

    Args:
        request_id: Approval request ID
        decision: Approval decision with optional comment
        request: HTTP request
        current_user: Current authenticated user

    Returns:
        Updated approval request

    Raises:
        HTTPException: If request not found or unauthorized
    """
    decision = _decision_for_path(decision, approving=True)
    # Get base URL from request
    base_url = os.getenv("PRELOOP_URL", str(request.base_url).rstrip("/"))

    async with get_async_db_session() as async_db:
        await _require_visible_decision(db, current_user, request_id)
        approval_service = ApprovalService(async_db, base_url)

        # Get approval request
        approval_request = await approval_service.get_approval_request(request_id)
        if not approval_request:
            raise HTTPException(status_code=404, detail="Approval request not found")

        # Check authorization
        if approval_request.account_id != current_user.account_id:
            raise HTTPException(
                status_code=403, detail="Not authorized to approve this request"
            )

        await run_db_off_loop(
            lambda: require_decision_credential(db, current_user, approval_request)
        )

        # Check if already resolved
        if approval_request.status != "pending" and not is_overrulable_default(
            approval_request
        ):
            return await _already_decided(async_db, approval_request)

        _reject_managed_publication_decision(current_user, approval_request)
        _reject_managed_maintenance_decision(current_user, approval_request)
        await _bind_console_vote(
            approval_service, request, current_user, approval_request
        )

        _require_scopable(approval_request, decision.scope)
        if decision.changes_arguments and decision.scope != "once":
            raise HTTPException(400, "A call with changed arguments is approved once.")

        answer, comment = _resolve_form_answer(
            approval_request,
            decision,
            author=_decider_identity(current_user),
            approving=True,
        )

        choice = await _continuation_choice(
            db, current_user, approval_request, decision
        )

        # Approve (pass user_id for quorum tracking)
        try:
            with decided_by(
                current_user,
                choice=choice,
                request=request,
                typed=decision.effective_comment if decision else None,
            ) as deciding:
                updated = await approval_service.approve_request(
                    request_id,
                    comment,
                    user_id=current_user.id,
                    channel=_decision_channel(request, current_user),
                    **(
                        {"result": decision.result}
                        if getattr(decision, "result", None) is not None
                        else {}
                    ),
                    structured_answer=answer,
                    scope=decision.scope,
                    **_edit_fields(decision),
                )
        except EditRefusedError as error:
            return _edit_refused(error)
        if not updated:
            raise HTTPException(status_code=500, detail="Failed to approve request")
        _refuse_lost_decision(
            updated,
            resolved_here=approval_service.resolved_in_this_call,
            approving=True,
        )

        if approval_service.resolved_in_this_call:
            await _advance_security_maintenance(db, updated)
            await run_db_off_loop(
                lambda: _remember_scope(db, updated, decision.scope, current_user.id)
            )

        # Name the agent, key, session and flow run on the async session the
        # handler already holds (the sync request session would block the
        # event loop), then convert while the write session is still open to
        # avoid DetachedInstanceError during response serialization.
        item = _for_caller(
            await attributed_async(async_db, updated),
            current_user,
            require_reason=await requires_reason_async(async_db, updated),
            own_only=await run_db_off_loop(
                lambda: own_work_user_id(db, current_user) is not None
            ),
        )
        return await _with_receipt(async_db, item, updated, deciding.receipt)


@router.post(
    "/{request_id}/decline",
    response_model=ApprovalRequestResponse,
    dependencies=[Depends(require_account_step_up("approval.decline"))],
)
@decision_endpoint
@_require_approval_permission("decide_approvals")
async def decline_request(
    request_id: uuid.UUID,
    request: Request,
    decision: Optional[ApprovalDecision] = None,
    current_user: User = Depends(get_current_active_user),
    # Required by @require_permission (fail-closed checks kwargs["db"]).
    # Handler body uses get_async_db_session() for ApprovalService work.
    db: Session = Depends(get_db_session),
) -> ApprovalRequestResponse | JSONResponse:
    """Decline an approval request.

    Args:
        request_id: Approval request ID
        decision: Approval decision with optional comment
        request: HTTP request
        current_user: Current authenticated user

    Returns:
        Updated approval request

    Raises:
        HTTPException: If request not found or unauthorized
    """
    decision = _decision_for_path(decision, approving=False)
    _refuse_edit_on_decline(decision)
    # Get base URL from request
    base_url = os.getenv("PRELOOP_URL", str(request.base_url).rstrip("/"))

    async with get_async_db_session() as async_db:
        await _require_visible_decision(db, current_user, request_id)
        approval_service = ApprovalService(async_db, base_url)

        # Get approval request
        approval_request = await approval_service.get_approval_request(request_id)
        if not approval_request:
            raise HTTPException(status_code=404, detail="Approval request not found")

        # Check authorization
        if approval_request.account_id != current_user.account_id:
            raise HTTPException(
                status_code=403, detail="Not authorized to decline this request"
            )

        await run_db_off_loop(
            lambda: require_decision_credential(db, current_user, approval_request)
        )

        # Check if already resolved
        if approval_request.status != "pending" and not is_overrulable_default(
            approval_request
        ):
            return await _already_decided(async_db, approval_request)

        _reject_managed_publication_decision(current_user, approval_request)
        _reject_managed_maintenance_decision(current_user, approval_request)
        await _bind_console_vote(
            approval_service, request, current_user, approval_request
        )

        choice = await _continuation_choice(
            db, current_user, approval_request, decision
        )

        # Decline (pass user_id for quorum tracking)
        with decided_by(
            current_user,
            choice=choice,
            request=request,
            typed=decision.effective_comment if decision else None,
        ) as deciding:
            updated = await approval_service.decline_request(
                request_id,
                decision.effective_comment,
                user_id=current_user.id,
                channel=_decision_channel(request, current_user),
                **(
                    {"result": decision.result}
                    if getattr(decision, "result", None) is not None
                    else {}
                ),
            )
        if not updated:
            raise HTTPException(status_code=500, detail="Failed to decline request")
        _refuse_lost_decision(
            updated,
            resolved_here=approval_service.resolved_in_this_call,
            approving=False,
        )

        if approval_service.resolved_in_this_call:
            await _advance_security_maintenance(db, updated)

        # Name the agent, key, session and flow run on the async session the
        # handler already holds (the sync request session would block the
        # event loop), then convert while the write session is still open to
        # avoid DetachedInstanceError during response serialization.
        item = _for_caller(
            await attributed_async(async_db, updated),
            current_user,
            require_reason=await requires_reason_async(async_db, updated),
            own_only=await run_db_off_loop(
                lambda: own_work_user_id(db, current_user) is not None
            ),
        )
        if item.status == "pending" and item.my_decision == "declined":
            from preloop.services.approval_outcome import remaining_approver_label

            item.remaining_approver = await run_db_off_loop(
                lambda: remaining_approver_label(db, updated)
            )
        return await _with_receipt(async_db, item, updated, deciding.receipt)


@router.post(
    "/{request_id}/decide",
    response_model=ApprovalRequestResponse,
    dependencies=[Depends(require_account_step_up("approval.decide"))],
)
@decision_endpoint
@_require_approval_permission("decide_approvals")
async def decide_request(
    request_id: uuid.UUID,
    decision: ApprovalDecision,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    # Required by @require_permission (fail-closed checks kwargs["db"]).
    # Handler body uses get_async_db_session() for ApprovalService work.
    db: Session = Depends(get_db_session),
) -> ApprovalRequestResponse | JSONResponse:
    """Approve or decline an approval request based on decision.approved.

    This is a convenience endpoint that calls approve or decline based on
    the decision.approved boolean.

    Args:
        request_id: Approval request ID
        decision: Approval decision with approved flag and optional comment
        request: HTTP request
        current_user: Current authenticated user

    Returns:
        Updated approval request

    Raises:
        HTTPException: If request not found or unauthorized
    """
    if decision.approved is None:
        # /decide is the one route whose path does not name the decision.
        raise HTTPException(
            status_code=422,
            detail=(
                "'approved' (true or false) is required on /decide. "
                "Or POST to /approve or /decline, which need no body."
            ),
        )
    if not decision.approved:
        _refuse_edit_on_decline(decision)
    # Get base URL from request
    base_url = os.getenv("PRELOOP_URL", str(request.base_url).rstrip("/"))

    async with get_async_db_session() as async_db:
        await _require_visible_decision(db, current_user, request_id)
        approval_service = ApprovalService(async_db, base_url)

        # Get approval request
        approval_request = await approval_service.get_approval_request(request_id)
        if not approval_request:
            raise HTTPException(status_code=404, detail="Approval request not found")

        # Check authorization
        if approval_request.account_id != current_user.account_id:
            raise HTTPException(
                status_code=403, detail="Not authorized to decide on this request"
            )

        await run_db_off_loop(
            lambda: require_decision_credential(db, current_user, approval_request)
        )

        # Check if already resolved
        if approval_request.status != "pending" and not is_overrulable_default(
            approval_request
        ):
            return await _already_decided(async_db, approval_request)

        _reject_managed_publication_decision(current_user, approval_request)
        _reject_managed_maintenance_decision(current_user, approval_request)
        await _bind_console_vote(
            approval_service, request, current_user, approval_request
        )

        answer, comment = _resolve_form_answer(
            approval_request,
            decision,
            author=_decider_identity(current_user),
            approving=decision.approved,
        )

        choice = await _continuation_choice(
            db, current_user, approval_request, decision
        )

        # Approve or decline based on decision (pass user_id for quorum tracking)
        try:
            with decided_by(
                current_user,
                choice=choice,
                request=request,
                typed=decision.effective_comment if decision else None,
            ) as deciding:
                if decision.approved:
                    updated = await approval_service.approve_request(
                        request_id,
                        comment,
                        user_id=current_user.id,
                        channel=_decision_channel(request, current_user),
                        **(
                            {"result": decision.result}
                            if getattr(decision, "result", None) is not None
                            else {}
                        ),
                        structured_answer=answer,
                        **_edit_fields(decision),
                    )
                else:
                    updated = await approval_service.decline_request(
                        request_id,
                        decision.effective_comment,
                        user_id=current_user.id,
                        channel=_decision_channel(request, current_user),
                        **(
                            {"result": decision.result}
                            if getattr(decision, "result", None) is not None
                            else {}
                        ),
                    )
        except EditRefusedError as error:
            return _edit_refused(error)

        if not updated:
            raise HTTPException(status_code=500, detail="Failed to process decision")
        _refuse_lost_decision(
            updated,
            resolved_here=approval_service.resolved_in_this_call,
            approving=decision.approved,
        )

        if approval_service.resolved_in_this_call:
            await _advance_security_maintenance(db, updated)

        # Name the agent, key, session and flow run on the async session the
        # handler already holds (the sync request session would block the
        # event loop), then convert while the write session is still open to
        # avoid DetachedInstanceError during response serialization.
        item = _for_caller(
            await attributed_async(async_db, updated),
            current_user,
            require_reason=await requires_reason_async(async_db, updated),
            own_only=await run_db_off_loop(
                lambda: own_work_user_id(db, current_user) is not None
            ),
        )
        return await _with_receipt(async_db, item, updated, deciding.receipt)


@router.post(
    "/decide-batch",
    response_model=ApprovalBatchResponse,
    dependencies=[Depends(require_account_step_up("approval.decide_batch"))],
    # decide_approvals is enforced by a sync dependency instead of the
    # handler decorator: the RBAC check needs a sync Session and must not run
    # on the event loop. See _require_decide_approvals.
)
@decision_endpoint
async def decide_requests_batch(
    decision: ApprovalBatchDecision,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    # Async session: a sync Session here would grow the event-loop pool-wait
    # surface (see test_async_sync_session_route_count_does_not_grow).
    db: AsyncSession = Depends(_async_db_session),
    sync_db: Session | None = Depends(_require_decide_approvals),
) -> ApprovalBatchResponse:
    """Approve or decline several requests with one decision.

    An operator clearing an inbox picks the rows first and decides once. Doing
    that as N round trips means N approvals racing for the same expiry window
    and N chances for the page to lose track of which ones landed, so the
    console sends the whole selection here.

    Credential authorization covers the entire selection before any vote.
    After that check, each request is decided individually and
    reported on its own, so an id that expired while the operator was reading
    costs that row and nothing else.

    Args:
        decision: The ids to decide, the decision, and an optional comment
        request: HTTP request
        current_user: Current authenticated user
        db: Async session used for the decisions
        sync_db: Sync session from the RBAC dependency; used to reconcile
            security-maintenance items after a successful decision

    Returns:
        One result per requested id, in the order they were sent
    """
    base_url = os.getenv("PRELOOP_URL", str(request.base_url).rstrip("/"))

    fields = requester_fields(current_user)

    def check_batch_requester(session: Session) -> set[uuid.UUID]:
        visible = _decision_ids(session, current_user, decision.unique_ids)
        if visible and any(fields.values()):
            key = vars(current_user).get("_auth_api_key")
            if key is not None:
                require_decision_key_scope(session, key)
            candidates = crud_approval_request.requiring_credential_check(
                session,
                account_id=current_user.account_id,
                ids=list(visible),
                **fields,
            )
            for candidate in candidates:
                require_decision_credential(session, current_user, candidate)

        return visible

    if isinstance(sync_db, Session):
        visible_ids = await run_db_off_loop(lambda: check_batch_requester(sync_db))
    else:
        visible_ids = await db.run_sync(check_batch_requester)

    results: list[ApprovalBatchItemResult] = []
    approval_service = ApprovalService(db, base_url)
    expected_status = "approved" if decision.approved else "declined"

    # Sequential on purpose. Each decision writes the request, appends
    # timeline events and broadcasts, and several of those running at once
    # against one session is how a batch turns into a deadlock.
    for request_id in decision.unique_ids:
        approval_request = (
            await approval_service.get_approval_request(request_id)
            if request_id in visible_ids
            else None
        )
        if not approval_request:
            results.append(
                ApprovalBatchItemResult(
                    id=request_id, ok=False, error="Approval request not found"
                )
            )
            continue
        if approval_request.account_id != current_user.account_id:
            # Same message as "not found" on purpose: a caller must not be
            # able to probe another account's request ids.
            results.append(
                ApprovalBatchItemResult(
                    id=request_id, ok=False, error="Approval request not found"
                )
            )
            continue
        if approval_request.status != "pending" and not is_overrulable_default(
            approval_request
        ):
            results.append(
                ApprovalBatchItemResult(
                    id=request_id,
                    ok=False,
                    status=approval_request.status,
                    error=f"Request already {approval_request.status}",
                )
            )
            continue
        schema, _items = question_form(approval_request)
        if schema is not None and decision.approved:
            # A batch carries one comment for many requests, and a form
            # answer belongs to exactly one. Approving this in bulk would
            # store no answer at all and the agent would fail closed on an
            # empty one, so say so instead.
            results.append(
                ApprovalBatchItemResult(
                    id=request_id,
                    ok=False,
                    status=approval_request.status,
                    error="This request needs its form filled in; open it to answer",
                )
            )
            continue
        if provide_value_missing(
            approval_request, decision.comment, approving=decision.approved
        ):
            results.append(
                ApprovalBatchItemResult(
                    id=request_id,
                    ok=False,
                    status=approval_request.status,
                    error="This item asks for a value; open it to answer",
                )
            )
            continue
        try:
            _reject_managed_publication_decision(current_user, approval_request)
            _reject_managed_maintenance_decision(current_user, approval_request)
            await _bind_console_vote(
                approval_service, request, current_user, approval_request
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            results.append(
                ApprovalBatchItemResult(id=request_id, ok=False, error=detail)
            )
            continue
        # A past-deadline row is not pre-checked here. Expiry belongs to
        # ApprovalService._reject_if_not_actionable, which holds the row lock,
        # persists the expired transition, and honours the kill-switch freeze
        # (#157) that keeps a frozen past-deadline request decidable. The
        # post-check below reports whatever status the decision actually left.
        try:
            if decision.approved:
                updated = await approval_service.approve_request(
                    request_id,
                    decision.comment,
                    user_id=current_user.id,
                    channel=_decision_channel(request, current_user),
                    **(
                        {"result": decision.result}
                        if getattr(decision, "result", None) is not None
                        else {}
                    ),
                    **(
                        {"arguments_version": decision.arguments_versions[request_id]}
                        if request_id in decision.arguments_versions
                        else {}
                    ),
                )
            else:
                updated = await approval_service.decline_request(
                    request_id,
                    decision.comment,
                    user_id=current_user.id,
                    channel=_decision_channel(request, current_user),
                    **(
                        {"result": decision.result}
                        if getattr(decision, "result", None) is not None
                        else {}
                    ),
                )
        except EditRefusedError as error:
            # The arguments changed since the person saw this request.
            results.append(
                ApprovalBatchItemResult(
                    id=request_id,
                    ok=False,
                    status=approval_request.status,
                    error=error.detail,
                )
            )
            continue
        except Exception as error:  # noqa: BLE001 - one bad id, not the batch
            await db.rollback()
            if isinstance(error, HTTPException) and error.status_code == 403:
                results.append(
                    ApprovalBatchItemResult(
                        id=request_id,
                        ok=False,
                        status=None,
                        error="Not authorized to decide this request",
                    )
                )
                continue
            logger.warning(
                "Batch decision failed for approval %s: %s",
                request_id,
                type(error).__name__,
            )
            results.append(
                ApprovalBatchItemResult(
                    id=request_id, ok=False, error="Failed to process decision"
                )
            )
            continue

        if not updated:
            results.append(
                ApprovalBatchItemResult(
                    id=request_id, ok=False, error="Failed to process decision"
                )
            )
            continue

        updated_status = getattr(updated, "status", None)
        if updated_status != expected_status:
            results.append(
                ApprovalBatchItemResult(
                    id=request_id,
                    ok=False,
                    status=updated_status,
                    error=f"Request {updated_status}",
                )
            )
            continue

        results.append(
            ApprovalBatchItemResult(id=request_id, ok=True, status=updated_status)
        )
        if approval_service.resolved_in_this_call and isinstance(sync_db, Session):
            await _advance_security_maintenance(sync_db, updated)

    return ApprovalBatchResponse(results=results)


@router.get("/{request_id}/readiness", response_model=ApprovalReadiness)
@require_permission("view_approvals")
def get_pending_approval_route(
    request_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalReadiness:
    """Read the request's current workflow, including a completed escalation."""
    row = _visible_request(db, request_id, current_user)
    account = crud_account.get(db, id=current_user.account_id)
    if account is None:
        raise HTTPException(404, "Account not found")
    workflow = crud_approval_workflow.get(
        db,
        id=row.approval_workflow_id,
        account_id=str(current_user.account_id),
        include_member=True,
    )
    result = describe_readiness(
        db,
        account=account,
        workflow=workflow,
        agent_id=row.managed_agent_id,
        pending=True,
    )
    if (row.rule_context or {}).get("member_decision"):
        from preloop.services.member_asks import LABEL

        result.workflow_name = LABEL
        if row.expires_at and row.requested_at:
            result.timeout_seconds = round(
                (row.expires_at - row.requested_at).total_seconds()
            )
    return result

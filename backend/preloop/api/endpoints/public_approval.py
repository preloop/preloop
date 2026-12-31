"""Public approval endpoints (token-based authentication, no login required)."""

import json
import logging
import uuid
from datetime import datetime
from typing import Literal, List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from sqlalchemy.orm import Session

from preloop.services.approval_edit import (
    EditRefusedError,
    changed_names,
    edits_of,
    is_edited,
)
from preloop.services.rate_limit import (
    APPROVAL_PUBLIC_IP,
    APPROVAL_PUBLIC_REQUEST,
    limit_by_ip,
    limit_by_path_param_and_ip,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.auth.approval_credentials import (
    decision_endpoint,
    require_decision_credential,
)
from preloop.api.auth.jwt import get_current_user
from preloop.models import models
from preloop.models.crud import crud_approval_event, crud_approval_request
from preloop.models.db.session import get_async_db_session, get_db_session
from preloop.models.schemas.external_approval import ExternalApprovalResult
from preloop.models.schemas.approval_request import (
    ApprovalEventPublic,
    is_question_tool,
)
from preloop.services.approval_outcome import approval_user_label
from preloop.services.approval_service import ApprovalService
from preloop.services.approval_window import (
    ASKED_LOCALLY_BY,
    ASKED_LOCALLY_ON_EXPIRY,
    asked_locally_on_expiry,
)
from preloop.services.local_prompt_run import LOCAL_RUN, local_run
from preloop.services.question_schema import (
    AnswerValidationError,
    prepare_answer,
    question_form,
)
from preloop.services import approval_rule_context as rule
from preloop.utils.approval_closure import closed_by, closed_reason, is_dismissed
from preloop.utils.approval_origin import shown_tool_name
from preloop.utils.redaction import REDACTED_STRING

logger = logging.getLogger(__name__)

#: Channel recorded for decisions made with the approval token URL.
TOKEN_URL_DECISION_CHANNEL = "token_url"

router = APIRouter(prefix="/approval", tags=["public-approval"])

# EE #66: per client, and per (approval request, client), never per request
# alone, so a caller who knows the id cannot stop another approver deciding.
_PUBLIC_LIMITS = [
    Depends(limit_by_ip(APPROVAL_PUBLIC_IP)),
    Depends(limit_by_path_param_and_ip(APPROVAL_PUBLIC_REQUEST, "request_id")),
]

# One fixed sentence for every internal failure on the decision path. The
# endpoint authenticates with a link token only, so the response body must not
# vary with the internal cause. Operators read the cause in the logs.
DECISION_FAILED_DETAIL = (
    "The approval decision could not be recorded. Please retry, "
    "or contact the person who sent you this link."
)


class ApprovalDecisionRequest(BaseModel):
    """Request to approve or decline."""

    action: str  # "approve" or "decline"
    result: Optional[ExternalApprovalResult] = None
    comment: Optional[str] = None
    arguments_version: Optional[int] = None
    # The filled form, for a question that carries an input_schema. Validated
    # against that schema exactly as on the authenticated path: a token link
    # is a different door into the same decision, not a looser one.
    answer: Optional[dict] = None


class ApprovalRequestPublic(BaseModel):
    """Public view of approval request (no sensitive account data)."""

    id: str
    tool_name: str
    # Keep the response shape for older clients. Only the authenticated read
    # supplies the call arguments.
    tool_args: dict
    require_reason: bool = False
    managed_agent_name: Optional[str] = None
    rule_draft_eligible: bool = False
    agent_reasoning: Optional[str]
    external_url: Optional[str] = None
    external_reference: Optional[str] = None
    external_handoff_state: Optional[str] = None
    execution_notice: Optional[str] = None
    awaiting_poll: bool = False
    timeout_decision: Literal["decline", "approve"] = "decline"
    timeout_approval_notice: Optional[str] = None
    auto_approved_reason: Optional[str] = None
    summary: Optional[str] = None
    status: str
    requested_at: str
    expires_at: Optional[str]
    resolved_at: Optional[str] = None
    # Why a request ended without a decision: "dismissed" or "session_ended".
    closed_reason: Optional[str] = None
    dismissed_by: Optional[str] = None
    history: List[ApprovalEventPublic] = Field(default_factory=list)
    # An approver changed the call. Only the names: the values are arguments,
    # which this page leaves to the signed-in read.
    arguments_version: int = 0
    changed_arguments: List[str] = Field(default_factory=list)
    # The question surface, mirrored from tool_args so the token page renders
    # the same form as the console. Nothing here is account data: it is what
    # the agent asked, which the holder of the link is being asked to answer.
    is_question: bool = False
    question: Optional[str] = None
    question_options: List[str] = Field(default_factory=list)
    allow_free_text: bool = True
    question_items: List[dict] = Field(default_factory=list)
    question_schema: Optional[dict] = None
    # Runner owner consent only: the display snapshot of what the owner is
    # asked to allow (``{"runner_flow": {...}}``). No other rule context
    # (policy expressions, internal bindings) leaves through the token page.
    rule_context: Optional[dict] = None


def _rule_draft_eligible(request: models.ApprovalRequest) -> bool:
    """Mirror approvalRuleHref before stripping private arguments and rule context.

    Eligibility only controls navigation. The console checks access to the call
    and permission to edit rules.
    """
    args = request.tool_args
    if request.tool_name == "owner_consent" or not isinstance(args, dict):
        return False
    if is_edited(request):
        return False
    snapshot = getattr(request, "rule_context", None)
    context = snapshot if isinstance(snapshot, dict) else {}
    source = context.get("source")
    if source and source not in (
        rule.SOURCE_TOOL_ACCESS_RULE,
        rule.SOURCE_TOOL_DEFAULT_WORKFLOW,
        rule.SOURCE_AGENT_PERMISSION_HOOK,
        rule.SOURCE_UNKNOWN_TOOLS_DEFAULT,
        rule.SOURCE_RULE_EVALUATION_ERROR,
    ):
        return False
    if source == rule.SOURCE_RULE_EVALUATION_ERROR and not context.get("rule_id"):
        return False
    legacy_hook = snapshot is None and any(
        args.get(key)
        for key in ("_preloop_tool_origin", "_preloop_source", "_preloop_origin")
    )
    if source == rule.SOURCE_AGENT_PERMISSION_HOOK or legacy_hook:
        if (
            not request.tool_configuration_id
            or args.get("_preloop_tool_origin") == "mcp"
            or request.tool_name.startswith("mcp__")
        ):
            return False
    if (
        context.get("reference_only")
        or context.get("tool_args_redacted")
        or context.get("has_held_content")
        or args.get("_preloop_reference") is True
        or "_preloop_sealed_args" in args
        or "_preloop_policy_held_args" in args
    ):
        return False
    stored = json.dumps(args)
    return "[REDACTED:" not in stored and REDACTED_STRING not in stored


def _public_rule_context(approval_request: models.ApprovalRequest) -> Optional[dict]:
    """Return the runner flow and terminal outcome, but nothing of the rule."""
    context = getattr(approval_request, "rule_context", None)
    if not isinstance(context, dict):
        return None
    public: dict = {}
    if isinstance(context.get("runner_flow"), dict):
        public["runner_flow"] = context["runner_flow"]
    if asked_locally_on_expiry(context):
        public[ASKED_LOCALLY_ON_EXPIRY] = True
        if asked_by := context.get(ASKED_LOCALLY_BY):
            public[ASKED_LOCALLY_BY] = asked_by
        if run := local_run(context):
            public[LOCAL_RUN] = {"at": run["at"].isoformat(), "status": run["status"]}
    return public or None


def _text_or_none(value: object) -> Optional[str]:
    """Return a string field, ignoring non-string mocks and Nones."""
    return value if isinstance(value, str) and value else None


def _iso_or_none(value: object) -> Optional[str]:
    """Serialize a datetime-like value, ignoring non-datetime mocks."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    isoformat = getattr(value, "isoformat", None)
    if not callable(isoformat):
        return None
    rendered = isoformat()
    return rendered if isinstance(rendered, str) else None


def _dismissed_by(db: Session, request: models.ApprovalRequest) -> Optional[str]:
    """Name the person who closed a request without deciding it.

    The link was sent to somebody who could decide the request. They are told
    who put it away; no other person is named on this page.
    """
    person = closed_by(request)
    if person is None:
        return None
    return approval_user_label(db, str(request.account_id), person, shared=True)


def _ended_as(db: Session, request: models.ApprovalRequest) -> str:
    """Say how a request ended, for a decision that came too late."""
    if not is_dismissed(request):
        return request.status
    name = _dismissed_by(db, request)
    return f"dismissed by {name}" if name else "dismissed"


def _to_public_request(
    approval_request: models.ApprovalRequest,
    events: Sequence[models.ApprovalEvent],
    dismissed_by: Optional[str] = None,
) -> ApprovalRequestPublic:
    """Build the token-page payload, redacting secrets and identities."""
    from preloop.services.approval_review import policy_review
    from preloop.services.chat_approval_context import chat_requester
    from preloop.services.event_webhooks.approval_shim import resolve_webhook_target

    from preloop.services.approval_attribution import shared_caller

    # Only a Slack webhook sends a token link alongside this recorded label.
    # Never resolve a member profile on the public page.
    target = resolve_webhook_target(
        getattr(approval_request, "approval_workflow", None)
    )
    agent_name = (
        chat_requester(
            shared_caller(
                _text_or_none(getattr(approval_request, "managed_agent_name", None))
            )
        )
        if target and target[0] == "slack"
        else None
    )
    review = policy_review(
        approval_request,
        caller=shared_caller(
            _text_or_none(getattr(approval_request, "managed_agent_name", None))
        ),
    )
    args = approval_request.tool_args
    args = args if isinstance(args, dict) else {}
    is_question = review is None and is_question_tool(
        approval_request.tool_name, args, approval_request.rule_context
    )
    # Only questions need form fields. Ordinary tools can also have arguments
    # named "items", "options" or "question".
    question_args = args if is_question else {}
    context = _public_rule_context(approval_request)
    if review:
        context = {
            "source": approval_request.rule_context["source"],
            "rule_name": review.rule,
            "explanation": review.reason,
        }
    schema, items = question_form(approval_request) if is_question else (None, [])
    options = question_args.get("options")
    return ApprovalRequestPublic(
        id=str(approval_request.id),
        tool_name=shown_tool_name(
            approval_request.tool_name, args, approval_request.rule_context
        ),
        tool_args={},
        require_reason=getattr(
            getattr(approval_request, "approval_workflow", None),
            "require_reason",
            False,
        )
        is True,
        arguments_version=len(edits_of(approval_request)),
        changed_arguments=changed_names(approval_request),
        managed_agent_name=agent_name or None,
        rule_draft_eligible=not is_question and _rule_draft_eligible(approval_request),
        agent_reasoning=None if review else approval_request.agent_reasoning,
        execution_notice=_text_or_none(
            getattr(approval_request, "execution_notice", None)
        ),
        awaiting_poll=getattr(approval_request, "awaiting_poll", None) is True,
        timeout_decision=(
            "approve"
            if getattr(approval_request, "timeout_decision", None) == "approve"
            else "decline"
        ),
        timeout_approval_notice=_text_or_none(
            getattr(approval_request, "timeout_approval_notice", None)
        ),
        auto_approved_reason=_text_or_none(
            getattr(approval_request, "auto_approved_reason", None)
        ),
        summary=review.question
        if review
        else _text_or_none(getattr(approval_request, "summary", None)),
        rule_context=context,
        is_question=is_question,
        question=_text_or_none(question_args.get("question")),
        question_options=[str(option) for option in options or []],
        allow_free_text=bool(question_args.get("allow_free_text", True)),
        question_items=items,
        question_schema=schema,
        status=approval_request.status,
        requested_at=_iso_or_none(approval_request.requested_at) or "",
        expires_at=_iso_or_none(approval_request.expires_at),
        resolved_at=_iso_or_none(approval_request.resolved_at),
        closed_reason=closed_reason(approval_request),
        dismissed_by=dismissed_by,
        external_url=getattr(approval_request, "external_url", None)
        if isinstance(getattr(approval_request, "external_url", None), str)
        else None,
        external_reference=getattr(approval_request, "external_reference", None)
        if isinstance(getattr(approval_request, "external_reference", None), str)
        else None,
        external_handoff_state=getattr(approval_request, "external_handoff_state", None)
        if isinstance(getattr(approval_request, "external_handoff_state", None), str)
        else None,
        history=[
            ApprovalEventPublic(
                event_type=event.event_type,
                detail=event.detail,
                comment=event.comment,
                timestamp=event.timestamp,
            )
            for event in events
        ],
    )


@router.get("/{request_id}/data", dependencies=_PUBLIC_LIMITS)
def get_approval_request_public(
    request_id: uuid.UUID,
    token: str = Query(..., description="Approval token"),
    db: Session = Depends(get_db_session),
) -> ApprovalRequestPublic:
    """Get approval request details using token (no authentication required).

    Args:
        request_id: UUID of the approval request
        token: Secure token from the approval link
        db: Database session

    Returns:
        Public approval request details

    Raises:
        HTTPException: If token is invalid or request not found
    """
    # Get approval request and validate token using CRUD layer
    approval_request = crud_approval_request.get_by_id_and_token(
        db, request_id=str(request_id), token=token
    )

    if not approval_request:
        logger.warning(f"Invalid token or request not found: {request_id}")
        raise HTTPException(
            status_code=404, detail="Approval request not found or invalid token"
        )

    # Track that the link was opened (one anonymous timeline entry per
    # request; no actor identity is available on the token path).
    try:
        if not crud_approval_event.has_event(
            db,
            approval_request_id=approval_request.id,
            event_type="viewed",
            actor_is_null=True,
        ):
            crud_approval_event.record(
                db,
                approval_request_id=approval_request.id,
                account_id=approval_request.account_id,
                event_type="viewed",
                detail="Approval link opened (token link)",
            )
    except Exception:
        # View tracking must never break reading the request.
        logger.debug(
            "Failed to record token view for approval %s",
            approval_request.id,
            exc_info=True,
        )

    history = crud_approval_event.get_by_request(
        db, approval_request_id=approval_request.id
    )
    return _to_public_request(
        approval_request, history, _dismissed_by(db, approval_request)
    )


class TokenDecisionBody(BaseModel):
    """Body of a token decision. Optional on /approve and /decline.

    ``action`` is required on /decide only, where the path does not name the
    decision; on /approve and /decline the path is the decision.
    """

    action: Optional[str] = None
    result: Optional[ExternalApprovalResult] = None
    comment: Optional[str] = None
    answer: Optional[dict] = None
    arguments_version: Optional[int] = Field(
        None,
        ge=0,
        description=(
            "The version this page showed. An approval of arguments that "
            "somebody changed since is refused with 409."
        ),
    )


#: Path segments that decide. /approve and /decline are what the generic
#: webhook payload advertises as decision.approve_url and decision.decline_url.
_TOKEN_DECISION_ROUTES = ("approve", "decline", "decide")


# One async route serves all three paths. Separate handlers would each hold a
# synchronous Session on the event loop (see the ratchet in
# tests/api/test_event_loop_pool_wait.py); the shared body offloads its sync
# reads with run_db_off_loop instead.
@router.post("/{request_id}/{route}", dependencies=_PUBLIC_LIMITS)
@decision_endpoint
async def decide_approval_request_public(
    request_id: uuid.UUID,
    route: str,
    token: str = Query(..., description="Approval token"),
    body: Optional[TokenDecisionBody] = None,
    db_sync: Session = Depends(get_db_session),
    request: Request = None,
) -> ApprovalRequestPublic:
    """Approve or decline with the token from the link (no login required).

    - ``POST /approval/{id}/approve?token=...``, body optional
      ``{"comment": "...", "answer": {...}}``
    - ``POST /approval/{id}/decline?token=...``, body optional
      ``{"comment": "..."}``
    - ``POST /approval/{id}/decide?token=...`` with
      ``{"action": "approve" | "decline", "comment": "..."}``

    Raises:
        HTTPException: 404 for an unknown path, id or token; 422 if /decide
            has no action; 400 for an invalid action or a resolved request.
    """
    if route not in _TOKEN_DECISION_ROUTES:
        raise HTTPException(status_code=404, detail="Not Found")
    body = body or TokenDecisionBody()
    if route == "decide":
        if body.action is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "'action' ('approve' or 'decline') is required on /decide. "
                    "Or POST to /approve or /decline, which need no body."
                ),
            )
        action = body.action
    else:
        # The path names the decision; a body action is not consulted.
        action = route
    decision = ApprovalDecisionRequest(
        action=action,
        comment=body.comment,
        answer=body.answer,
        result=body.result,
        arguments_version=body.arguments_version,
    )
    return await _decide_with_token(request_id, decision, token, db_sync, request)


async def _decide_with_token(
    request_id: uuid.UUID,
    decision: ApprovalDecisionRequest,
    token: str,
    db_sync: Session,
    request: Request | None = None,
) -> ApprovalRequestPublic:
    """Shared body of every token-authenticated decision route."""
    # Validate token using CRUD layer (sync)
    approval_request = await run_db_off_loop(
        lambda: crud_approval_request.get_by_id_and_token(
            db_sync, request_id=str(request_id), token=token
        )
    )

    if not approval_request:
        logger.warning(f"Invalid token or request not found: {request_id}")
        raise HTTPException(
            status_code=404, detail="Approval request not found or invalid token"
        )

    token_bearer_id = None
    if request is not None and "authorization" in request.headers:

        def check_bearer() -> uuid.UUID:
            """The optional bearer must independently authorize this decision."""
            from preloop.api.endpoints.approval_requests import (
                check_global_approval_permission,
            )

            scheme, _, bearer = request.headers["authorization"].partition(" ")
            if scheme.lower() != "bearer" or not bearer:
                raise HTTPException(401, "Expected a bearer credential")
            user = get_current_user(token=bearer, db=db_sync, request=request)
            if user.account_id != approval_request.account_id:
                raise HTTPException(403, "Credential belongs to a different account")
            require_decision_credential(db_sync, user, approval_request)
            check_global_approval_permission(
                "decide_approvals", current_user=user, db=db_sync, request=request
            )
            return user.id

        token_bearer_id = await run_db_off_loop(check_bearer)

    # Check if already resolved
    if approval_request.status in ["approved", "declined", "cancelled", "expired"]:
        logger.warning(
            f"Approval request {request_id} already resolved: {approval_request.status}"
        )
        ended = await run_db_off_loop(lambda: _ended_as(db_sync, approval_request))
        raise HTTPException(status_code=400, detail=f"Approval request already {ended}")

    if decision.action not in ("approve", "decline"):
        # The submitted action is not echoed back. This endpoint is
        # unauthenticated, so nothing the caller sends should reappear in a
        # response body.
        logger.warning(
            "Invalid action on approval request %s: %r", request_id, decision.action
        )
        raise HTTPException(
            status_code=400,
            detail="Invalid action. Expected 'approve' or 'decline'.",
        )

    # Process decision using approval service (async)
    async with get_async_db_session() as db_async:
        approval_service = ApprovalService(
            db_async, "", token_bearer_id=token_bearer_id
        )  # base_url not needed for this operation

        try:
            # A valid note request token is the bound human's decision
            # credential, delivered through that request's notification links.
            # Other token approvals still make no claim about human identity.
            decision_user_id = None
            if approval_request.tool_name == "send_note":
                workflow = approval_request.approval_workflow
                bound_user = (
                    (workflow.approval_config or {}).get("note_caller_user_id")
                    if workflow is not None
                    else None
                )
                if bound_user:
                    decision_user_id = uuid.UUID(str(bound_user))
            if decision.action == "approve":
                logger.info(f"Approving request {request_id}")
                # The same validation the console path runs. A token link proves
                # someone was sent here, not who they are, so an x-autofill author
                # stays empty rather than being invented: the agent then sees an
                # answer with no author and can fail closed on it.
                try:
                    answer, summary = prepare_answer(
                        approval_request, decision.answer, author=None
                    )
                except AnswerValidationError as invalid:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "message": "The answer does not fit this question's form",
                            "errors": invalid.errors,
                        },
                    ) from None
                comment = (
                    "; ".join(part for part in (summary, decision.comment) if part)
                    or decision.comment
                )
                updated_request = await approval_service.approve_request(
                    request_id,
                    comment,
                    channel=TOKEN_URL_DECISION_CHANNEL,
                    structured_answer=answer,
                    user_id=decision_user_id,
                    **(
                        {"result": decision.result}
                        if decision.result is not None
                        else {}
                    ),
                    **(
                        {"arguments_version": decision.arguments_version}
                        if decision.arguments_version is not None
                        else {}
                    ),
                )
            else:
                logger.info(f"Declining request {request_id}")
                updated_request = await approval_service.decline_request(
                    request_id,
                    decision.comment,
                    channel=TOKEN_URL_DECISION_CHANNEL,
                    user_id=decision_user_id,
                    **(
                        {"result": decision.result}
                        if decision.result is not None
                        else {}
                    ),
                )
        except HTTPException:
            raise
        except EditRefusedError:
            # The names of people stay off a page that needs no sign-in.
            raise HTTPException(
                status_code=409,
                detail=(
                    "Another approver changed this call after the page was "
                    "opened. Your decision was not sent. Reload the page."
                ),
            ) from None
        except Exception:
            # The full exception, with its traceback, goes to the log. The
            # client gets a fixed sentence: this endpoint is reachable with
            # only a token, and internal failure text can carry database
            # identifiers, file paths and source context.
            logger.error(
                "Failed to record %s decision for approval request %s",
                decision.action,
                request_id,
            )
            raise HTTPException(
                status_code=500, detail=DECISION_FAILED_DETAIL
            ) from None

        if not updated_request:
            logger.error(
                "Approval service returned no request after %s of %s",
                decision.action,
                request_id,
            )
            raise HTTPException(status_code=500, detail=DECISION_FAILED_DETAIL)

        # Re-query the timeline so the token page keeps Workflow History
        # after a decision instead of replacing it with the default [].
        def _history() -> List[models.ApprovalEvent]:
            db_sync.expire_all()
            return crud_approval_event.get_by_request(
                db_sync, approval_request_id=updated_request.id
            )

        history = await run_db_off_loop(_history)
        return _to_public_request(updated_request, history)

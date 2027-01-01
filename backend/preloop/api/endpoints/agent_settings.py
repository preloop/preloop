"""Authenticated eligibility and human-only management of the Preloop agent."""

import hmac
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import agent_review, effective_access
from preloop.models import models
from preloop.models.crud import (
    agent_hold,
    agent_reservation,
    crud_ai_model,
    crud_api_usage,
    flow_conversation,
)
from preloop.models.crud import agent_settings as crud
from preloop.models.db.session import get_db_session
from preloop.services import agent_holds
from preloop.services import builtin_conversation as agent
from preloop.services.builtin_management import release
from preloop.services.model_gateway_budget_enforcer import pays_for_own_model
from preloop.utils.exception_frames import exception_frames
from preloop.utils.permissions import _check_authorizer, require_permission

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agent", tags=["Preloop agent"])
UNVERIFIED = "Could not verify yet. Check again."


class Review(BaseModel):
    """Compare the exact policy and visible default that the person reviewed."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(min_length=64, max_length=64)


class AgentSettingsUpdate(Review):
    """Only these management tools may be granted, subject to caller rights."""

    enabled: StrictBool
    daily_usd: Decimal | None = Field(
        default=None, gt=0, max_digits=18, decimal_places=8
    )
    tools: set[Literal["preloop_find_operations", "preloop_call", "preloop_code_mode"]]
    # People may publish to the public Preloop repository under their own
    # GitHub name, each time with their approval. Absent leaves it unchanged.
    publish: StrictBool | None = None


class AgentRuleUpdate(Review):
    """Only a signed-in person may narrow the additional consent set."""

    held: set[str] = Field(max_length=100)
    confirm_narrowing: StrictBool = False


@router.get("/eligibility")
def agent_eligibility(
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Report the current person's access without granting any flow permission."""
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    return agent.eligibility(db, current_user)


def reviewed(
    db: Session, user: models.User, body: Review, authorization: str, permission: str
) -> tuple[models.AgentSettings, dict[str, Any]]:
    """Serialize review and apply even when this is the first policy write."""
    agent.human(user, authorization)
    state = agent.eligibility(db, user, lock=True)
    if not state[permission]:
        raise HTTPException(
            403, "Only an eligible administrator can change this setting."
        )
    if state["revision"] != body.revision:
        raise HTTPException(409, "Review the change again.")
    policy = crud.get(db, user.account_id) or agent.initial_policy(user, state)
    return policy, state


@router.put("/settings")
@require_permission("manage_account")
def save_agent_settings(
    body: AgentSettingsUpdate,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Apply the access and daily cap to each eligible person.

    The cap limits what the server pays, so a default model on the account's
    own key can be turned on without one.
    """
    policy, state = reviewed(db, current_user, body, authorization, "can_manage")
    if body.enabled:
        if not body.daily_usd and state["model_capped"]:
            raise HTTPException(422, "Set a daily cap before turning on.")
        if not state["model_id"] or not state["hosted"] or state["stopped"]:
            raise HTTPException(
                409, "Choose a compatible default model and check hosted availability."
            )
    if policy.enabled:
        crud.cancel(
            db,
            current_user.account_id,
            "Agent settings changed. Start a new conversation.",
        )
    policy.enabled = body.enabled
    policy.daily_usd = body.daily_usd
    policy.tools = sorted(body.tools)
    if body.publish is not None:
        policy.publish = body.publish
    if body.enabled:
        crud.provision(db, policy, state["model_id"])
    crud.store(db, policy, current_user.id, "agent.configure")
    return agent.eligibility(db, current_user)


@router.put("/rule")
@require_permission("manage_policies")
def save_agent_rule(
    body: AgentRuleUpdate,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Manage requester consent independently of permanent restrictions."""
    policy, state = reviewed(db, current_user, body, authorization, "can_rules")
    if body.held - {item["id"] for item in state["actions"]}:
        raise HTTPException(422, "Unknown action. Review the change again.")
    if set(policy.held) - body.held and not body.confirm_narrowing:
        raise HTTPException(
            409, "Confirm the actions that will no longer wait for you."
        )
    crud.cancel(
        db,
        current_user.account_id,
        "The built-in rule changed. Start a new conversation.",
    )
    policy.held = sorted(body.held)
    crud.store(db, policy, current_user.id, "agentrule.configure")
    return agent.eligibility(db, current_user)


class AgentDecision(BaseModel):
    """The person can accept or decline exactly what the server showed."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    approve: StrictBool
    revision: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    reason: str | None = Field(default=None, max_length=500)


def pending(
    db: Session,
    user: models.User,
    request_id: UUID,
    *,
    lock: bool = False,
    committed: bool = False,
) -> tuple[models.AgentHold, bool]:
    """Scope a consent card to its actual requester and active account.

    ``committed`` also finds a request that was already applied, so a repeated
    approval can return its receipt.
    """
    hold = agent_hold.get(db, user.account_id, user.id, request_id, lock=lock)
    state = agent.eligibility(db, user)
    if (
        not hold
        or "plan_id" in hold.payload
        or hold.status not in ({"held", "committed"} if committed else {"held"})
        or hold.payload.get("agent_id") != agent.AGENT
        or not hold.payload.get("runtime_key_id")
        # Confirming a card makes no model call, so a used-up daily amount
        # leaves it open. Every other refusal closes it.
        or state["reason"] not in {"available", "daily_cap"}
        or "preloop_call" not in state["effective_tools"]
    ):
        raise HTTPException(404, "Request unavailable.")
    operation = hold.payload.get("operation_id")
    if (operation == agent_review.INVITE and not state["can_invite"]) or (
        operation == agent_review.PAUSE and not state["can_pause"]
    ):
        raise HTTPException(403, "You cannot review this change.")
    _check_authorizer("view_owner_consent", {"current_user": user, "db": db})
    if hold.status == "committed":
        return hold, state["can_audit"]
    try:
        agent_holds.check_frozen(hold, hold.payload)
    except ToolError as exc:
        raise HTTPException(409, "This request expired or changed.") from exc
    return hold, state["can_audit"]


@router.get("/holds/{request_id}")
def read_agent_hold(
    request: Request,
    request_id: UUID,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Render a trusted card independently of assistant text or tool output."""
    proof = agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    hold, can_audit = pending(db, current_user, request_id)
    review = agent_review.review(
        db, current_user, hold, agent_review.bridge_for(request), proof, request
    )
    return dict(
        **review,
        actor=member_name(current_user),
        can_audit=can_audit,
        request_id=request_id,
        digest=hold.digest,
        expires_at=hold.expires_at,
        # Signed with the change when it was frozen: who thought of it, the
        # reviewed name of the operation and what the turn had read.
        proposer=hold.payload.get("proposer", "person"),
        title=hold.payload.get("title"),
        read=hold.payload.get("read", []),
        **{
            key: hold.payload[key]
            for key in ("conversation_id", "changes", "workflows", "operation_id")
        },
    )


@router.post("/holds/{request_id}/preview")
def preview_agent_hold(
    request: Request,
    request_id: UUID,
    body: agent_review.Example,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> effective_access.PreviewView:
    """Test one schema-checked example against only this live proposal."""
    proof = agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    hold, _ = pending(db, current_user, request_id)
    if not hmac.compare_digest(hold.digest, body.digest):
        raise HTTPException(409, agent_review.CHANGED)
    review = agent_review.review(
        db, current_user, hold, agent_review.bridge_for(request), proof, request
    )
    draft = review["preview"]
    if not draft:
        raise HTTPException(403, "You cannot test this call.")
    if not hmac.compare_digest(review["revision"], body.revision):
        raise HTTPException(409, agent_review.CHANGED)
    return preview_example(request, db, current_user, body, draft)


def preview_example(
    request: Request,
    db: Session,
    current_user: models.User,
    body: agent_review.Example,
    draft: dict[str, Any],
) -> effective_access.PreviewView:
    """Evaluate one proposed call with the server-selected recipient."""
    try:
        payload = effective_access.PreviewRequest(
            subject=draft["subject"],
            invitee=draft["invitee"],
            tool_id=body.tool_id,
            arguments=body.arguments,
            schema_revision=body.schema_revision,
        )
    except ValueError as exc:
        raise HTTPException(422, "Check the example arguments.") from exc
    return effective_access.preview(payload, request, current_user, db)


def verified_receipts(db: Session, hold: models.AgentHold) -> list[dict[str, str]]:
    """Return the receipts only when each matches its audit record."""
    try:
        return agent_hold.committed_receipts(db, hold)
    except (ValueError, LookupError) as exc:
        raise HTTPException(502, UNVERIFIED) from exc


@router.post("/holds/{request_id}")
def decide_agent_hold(
    request: Request,
    request_id: UUID,
    body: AgentDecision,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Apply one reviewed request or close it without another model turn."""
    proof = agent.human(current_user, authorization)
    hold, _ = pending(
        db, current_user, request_id, lock=not body.approve, committed=body.approve
    )
    if not hmac.compare_digest(hold.digest, body.digest):
        raise HTTPException(409, "Review the change again.")
    if hold.payload.get("consent") is not True:
        raise HTTPException(403, "You are not a decider for this request.")
    if not body.revision:
        raise HTTPException(409, agent_review.CHANGED)
    receipt = dict(
        request_id=request_id,
        conversation_id=hold.payload["conversation_id"],
        digest=hold.digest,
        revision=body.revision,
    )

    def applied() -> dict[str, Any]:
        """Return the stored receipt of a change that is already in place."""
        return dict(
            **receipt,
            status="committed",
            decision="approved",
            receipts=verified_receipts(db, hold),
        )

    def applied_meanwhile() -> bool:
        """Whether a parallel approval of the same request was faster."""
        db.refresh(hold)
        return (
            body.approve
            and hold.status == "committed"
            and hmac.compare_digest(hold.digest, body.digest)
        )

    if hold.status == "committed":
        # The change was applied, but the first answer may have been lost.
        return applied()
    bridge = agent_review.bridge_for(request)

    def verify(session: Session, actor: models.User, row: models.AgentHold) -> None:
        """Check the same decision again under the handler's mutation lock."""
        current = agent_review.review(session, actor, row, bridge, proof, request)
        if not current["can_decide"]:
            raise HTTPException(403, "You are not a decider for this request.")
        if current["revision"] != body.revision or (
            body.approve and not current["can_approve"]
        ):
            raise HTTPException(409, agent_review.CHANGED)

    try:
        verify(db, current_user, hold)
    except HTTPException:
        if applied_meanwhile():
            return applied()
        raise
    if not body.approve:
        event_id = crud.deny(db, hold, (body.reason or "").strip() or None)
        return dict(
            **receipt,
            status="cancelled",
            decision="denied",
            receipts=[],
            audit_id=event_id,
        )
    if body.reason or hold.payload["workflows"]:
        raise HTTPException(409, agent_review.CHANGED)
    try:
        result = release(bridge, hold, proof, db, verify)
    except (ToolError, LookupError) as exc:
        if applied_meanwhile():
            return applied()
        logger.warning(
            "Agent hold %s release failed with %s at %s",
            request_id,
            type(exc).__name__,
            exception_frames(exc),
        )
        raise HTTPException(
            409, "Access or the request changed. Review it again."
        ) from exc
    receipts = verified_receipts(db, hold)
    if result.get("status") != "committed" or result.get("receipts") != receipts:
        raise HTTPException(502, UNVERIFIED)
    return dict(**receipt, status="committed", decision="approved", receipts=receipts)


class ConversationSpend(BaseModel):
    """Confirmed cost and the remaining reservations are distinct amounts.

    Nothing is reserved for a model on the account's own key: ``reserved`` is
    then null, and ``measured`` is null while a call has no price.
    """

    measured: Decimal | None
    reserved: Decimal | None
    requests: int


class ConversationDecision(BaseModel):
    """Only server-owned status and receipt identifiers leave the journal."""

    action: str
    status: str
    requested_at: datetime
    audit_ids: list[UUID]


class ConversationDecisions(BaseModel):
    """A bounded page of the signed-in owner's changes and holds."""

    items: list[ConversationDecision]
    next_offset: int | None


def own_model_spend(
    db: Session, thread: models.FlowConversation, *, reserved: bool
) -> ConversationSpend | None:
    """Total the recorded usage of a conversation on the account's own key.

    A conversation keeps one model, so its recorded calls name the payer.
    Reservations from before such models stopped being reserved are ignored:
    the recorded usage already covers those calls.

    Args:
        db: Database session.
        thread: The owner's conversation.
        reserved: Whether the conversation has any reservation.

    Returns:
        The spend, with an unknown cost when any call has no price, or None
        when the reservations describe the conversation.
    """
    rows = crud_api_usage.get_execution_spend_by_model(
        db,
        account_id=thread.account_id,
        execution_ids=flow_conversation.executions(db, thread.id),
    )
    if not rows:
        return None
    if reserved:
        for row in rows:
            model = (
                crud_ai_model.get(db, id=row.ai_model_id) if row.ai_model_id else None
            )
            if model is None or not pays_for_own_model(model, thread.account_id):
                return None
    known = all(row.cost is not None and not row.unpriced for row in rows)
    return ConversationSpend(
        measured=sum((Decimal(str(row.cost)) for row in rows), Decimal(0))
        if known
        else None,
        reserved=None,
        requests=sum(row.requests for row in rows),
    )


@router.get("/conversations/{conversation_id}/{section}")
def conversation_activity(
    conversation_id: UUID,
    section: Literal["spend", "decisions"],
    response: Response,
    offset: int = Query(0, ge=0),
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationSpend | ConversationDecisions:
    """Follow a conversation link without broadening it to the whole account."""
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    state = agent.eligibility(db, current_user)
    thread = flow_conversation.get(db, conversation_id, current_user.account_id)
    if (
        not thread
        or thread.owner_user_id != current_user.id
        or thread.flow_id != state["history_flow_id"]
        or not state["can_cost" if section == "spend" else "can_decisions"]
    ):
        raise HTTPException(404, "Conversation unavailable.")
    if section == "spend":
        measured, reserved, count = agent_reservation.conversation_totals(db, thread)
        if own := own_model_spend(db, thread, reserved=bool(count)):
            return own
        return ConversationSpend(measured=measured, reserved=reserved, requests=count)

    rows = agent_hold.conversation_decisions(db, thread, offset=offset, limit=51)
    labels = {
        "/api/v1/flows/{flow_id}": "Pause a flow",
        "/api/v1/invitations": "Invite a person",
    }
    now = datetime.now(UTC)
    return ConversationDecisions(
        items=[
            ConversationDecision(
                action=labels.get(row.payload.get("template", ""))
                or str(row.payload.get("title") or "Agent change")[:200],
                status="expired"
                if row.status in {"held", "ready"} and row.expires_at <= now
                else row.status,
                requested_at=row.created_at.replace(tzinfo=UTC),
                audit_ids=[UUID(entry["audit_id"]) for entry in row.receipts]
                if state["can_audit"]
                else [],
            )
            for row in rows[:50]
        ],
        next_offset=offset + 50 if len(rows) > 50 else None,
    )

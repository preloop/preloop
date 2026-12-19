"""Private plan review and authenticated human-only decisions."""

import hmac
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_review, agent_settings, effective_access
from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import action_plan, flow_conversation
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.services import builtin_conversation as agent
from preloop.services import code_planner as planner
from preloop.services import plan_apply
from preloop.tools.builtin_defs import CODE_MODE, CALL_OPERATION

router = APIRouter(prefix="/agent/plans", tags=["Preloop agent"])


class PlanDecision(BaseModel):
    """Apply and consent are distinct human actions on one immutable digest."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    action: Literal["apply", "approve", "deny"]
    reason: str | None = Field(default=None, max_length=500)
    revision: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


def _load(
    db: Session, user: models.User, plan_id: UUID, *, lock: bool = False
) -> tuple[models.ActionPlan, dict[str, Any]]:
    """No cached approval, receipt or plan survives loss of scope."""
    state = agent.eligibility(db, user)
    if not state["available"] or not {CALL_OPERATION, CODE_MODE}.issubset(
        state["effective_tools"]
    ):
        raise HTTPException(404, "Review unavailable.")
    plan = action_plan.get(db, user.account_id, user.id, plan_id, lock=lock)
    if not plan:
        raise HTTPException(404, "Review unavailable.")
    plan_apply.verify(plan)
    thread = flow_conversation.get(db, plan.conversation_id, user.account_id)
    if (
        not thread
        or thread.owner_user_id != user.id
        or thread.flow_id != state["history_flow_id"]
    ):
        raise HTTPException(404, "Review unavailable.")
    targets: set[UUID] = set()
    for item in plan_apply.writes(plan.payload):
        payload = item["payload"]
        op = payload["operation_id"]
        if op in (planner.PAUSE, planner.RETIRE) and state["can_pause"]:
            targets.update(UUID(c["id"]) for c in payload["changes"])
        elif op != planner.INVITE or not state["can_invite"]:
            raise HTTPException(403, planner.REFUSED)
    if targets:
        visible = filter_viewable(
            db, user, VISIBLE_FLOW, action_plan.flows(db, user.account_id, targets)
        )
        if {f.id for f in visible} != targets:
            raise HTTPException(403, planner.REFUSED)
    return plan, state


@router.get("/{plan_id}")
def read_action_plan(
    plan_id: UUID,
    request: Request,
    response: Response,
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=50),
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Page the signed object list. Never return credentials or proof material."""
    proof = agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    plan, state = _load(db, current_user, plan_id)
    data = plan.payload
    status, verified = plan_apply.reconcile(db, plan)
    review = None
    if status in plan_apply.PENDING:
        if plan.expires_at <= datetime.now(UTC):
            status = "expired"
        else:
            try:
                plan_apply.live(
                    db, plan, agent_review.bridge_for(request), proof, plan.id
                )
                if status == "awaiting":
                    review = plan_apply.decision(db, current_user, plan, request, proof)
                    if review["workflow_status"] in {"denied", "expired", "stale"}:
                        status = review["workflow_status"]
                        review = None
            except (ToolError, LookupError, ValueError):
                status = "stale"
    receipts = {r["object_id"]: r["audit_id"] for r in verified}
    rows = []
    for item in plan_apply.writes(data):
        payload = item["payload"]
        op = payload["operation_id"]
        for change in payload["changes"]:
            audit = receipts.get(change["id"])
            outcome = (
                "applied"
                if audit
                else status
                if plan.result.get("stopped") == item["index"]
                else "pending"
                if status in plan_apply.PENDING or status == "applying"
                else "skipped"
            )
            rows.append(
                dict(
                    **change,
                    method=payload["method"],
                    index=item["index"],
                    request_id=payload["request_id"],
                    effect={
                        planner.PAUSE: "Pause",
                        planner.RETIRE: "Retire",
                        planner.INVITE: "Invite",
                    }.get(op, "Change"),
                    rule="Built-in rule and " + item["policy"]["label"]
                    if payload["consent"] and item["policy"]["workflow"]
                    else "Built-in rule"
                    if payload["consent"]
                    else item["policy"]["label"],
                    held=plan_apply.held(item),
                    last_run=item["last_run"],
                    outcome=outcome,
                    audit_id=audit if state["can_audit"] else None,
                )
            )
    page = rows[offset : offset + limit]
    expires = data["expires_at"]
    if review:
        deadline = review.pop("deadline")
        if deadline:
            expires = deadline.isoformat()
        visible = {r["index"] for r in page}
        routes = {
            route["id"]
            for item in plan_apply.writes(data)
            if item["index"] in visible and (route := item["policy"].get("route"))
        }
        review["cases"] = [
            case
            for key, case in review["cases"].items()
            if key in routes and state["can_decisions"]
        ]
    return dict(
        id=plan.id,
        conversation_id=plan.conversation_id,
        digest=plan.digest,
        status=status,
        condition=data["condition"],
        source=data["source"],
        created_at=data["created_at"],
        expires_at=expires,
        total=len(rows),
        applied=len(receipts),
        held=sum(row["held"] for row in rows),
        retires=any(row["effect"] == "Retire" for row in rows),
        effect=rows[0]["effect"]
        if rows and all(row["effect"] == rows[0]["effect"] for row in rows)
        else "Change",
        decision_audit_id=plan.result.get("decision_audit_id")
        if state["can_audit"]
        else None,
        review=review,
        items=page,
    )


@router.post("/{plan_id}/preview")
def preview_plan_access(
    plan_id: UUID,
    request: Request,
    body: agent_review.Example,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> effective_access.PreviewView:
    """Check an example for the exact invitation awaiting the owner's decision."""
    proof = agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    plan, _ = _load(db, current_user, plan_id)
    if (
        plan.status != "awaiting"
        or plan.expires_at <= datetime.now(UTC)
        or not hmac.compare_digest(body.digest, plan.digest)
    ):
        raise HTTPException(409, plan_apply.CHANGED)
    try:
        plan_apply.live(db, plan, agent_review.bridge_for(request), proof, plan.id)
        review = plan_apply.decision(db, current_user, plan, request, proof)
    except (ToolError, LookupError, ValueError) as exc:
        raise HTTPException(409, plan_apply.CHANGED) from exc
    if not hmac.compare_digest(review["revision"], body.revision):
        raise HTTPException(409, plan_apply.CHANGED)
    samples = review["samples"]
    if len(samples) != 1 or not samples[0]["preview"]:
        raise HTTPException(403, "You cannot test this call.")
    return agent_settings.preview_example(
        request, db, current_user, body, samples[0]["preview"]
    )


@router.post("/{plan_id}")
def decide_action_plan(
    plan_id: UUID,
    body: PlanDecision,
    request: Request,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Claim the exact digest once, then return a hint for verified readback."""
    proof = agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    plan, _ = _load(db, current_user, plan_id, lock=True)
    if not hmac.compare_digest(body.digest, plan.digest):
        raise HTTPException(409, plan_apply.CHANGED)
    if body.reason and body.action != "deny":
        raise HTTPException(422, "A reason only applies to a denial.")
    plan_apply.advance(
        db, current_user, plan, request, proof, body.action, body.revision, body.reason
    )
    return dict(id=plan_id, digest=body.digest)

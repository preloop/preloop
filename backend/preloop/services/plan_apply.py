"""One interactive decision, one claim, one verified journal per frozen call."""

import hmac
from copy import copy
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from anyio import from_thread
from fastapi import HTTPException, Request
from fastmcp.exceptions import ToolError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_review
from preloop.models import models
from preloop.models.crud import action_plan, agent_hold
from preloop.services import builtin_management as host
from preloop.services import code_planner as planner
from preloop.services import management_tools as bridge
from preloop.services.agent_holds import Decisions, digest
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.management_auth import Admission
from preloop.tools.builtin_defs import CALL_OPERATION, CODE_MODE
from preloop.utils.permissions import _check_authorizer

PENDING = {"preview", "awaiting"}
CHANGED = "Review the change again."


def verify(plan: models.ActionPlan) -> None:
    """Bind the whole immutable envelope to its database identity."""
    data = plan.payload
    if not hmac.compare_digest(digest(data), plan.digest) or (
        data["id"] != str(plan.id)
        or data["account_id"] != str(plan.account_id)
        or data["user_id"] != str(plan.user_id)
        or data["conversation_id"] != str(plan.conversation_id)
        or data["expires_at"] != plan.expires_at.astimezone(UTC).isoformat()
    ):
        raise HTTPException(409, CHANGED)


def held(item: dict[str, Any]) -> bool:
    """An independent workflow always remains separate from owner consent."""
    payload = item["payload"]
    return bool(
        payload["consent"] or payload["workflows"] or item["policy"]["workflow"]
    )


def writes(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep the original call indices, including positions occupied by reads."""
    return [item for item in data["frozen"] if not item["read"]]


def live(
    db: Session,
    plan: models.ActionPlan,
    service: bridge.ManagementBridge,
    proof: str,
    key: UUID,
) -> tuple[UserContext, Admission, frozenset[str]]:
    """Rebuild the caller from current credentials and fresh interactive proof."""
    caller = host.runtime_caller(db, plan)
    grant = host.admission(db, caller, human_release=key, session=proof, reviewing=True)
    data = plan.payload
    if (
        not grant
        or not grant.enabled(caller, CODE_MODE)
        or not grant.enabled(caller, CALL_OPERATION)
        or any(data.get(k) != v for k, v in grant.scope().items())
    ):
        raise ToolError(planner.REFUSED)
    grant, allowed = service.http.authorize(db, caller, grant, service.manifest)
    if any(call["operation_id"] not in allowed for call in data["calls"]):
        raise ToolError(planner.REFUSED)
    if (
        service.manifest.version != data["manifest"]
        or planner.rule(db, caller, grant, CODE_MODE, {"source": data["source"]})
        != data["policy"]
    ):
        raise ToolError(CHANGED)
    return caller, grant, allowed


def decision(
    db: Session,
    user: models.User,
    plan: models.ActionPlan,
    request: Request,
    proof: str,
) -> dict[str, Any]:
    """Bind consent to current authority and exact recipient access samples."""
    service = agent_review.bridge_for(request)
    _check_authorizer("view_owner_consent", {"current_user": user, "db": db})
    _check_authorizer("decide_owner_consent", {"current_user": user, "db": db})
    samples = []
    workflow = plan.payload["policy"]["workflow"]
    for item in writes(plan.payload):
        payload = item["payload"]
        workflow = workflow or item["policy"]["workflow"] or bool(payload["workflows"])
        if payload["operation_id"] != planner.INVITE:
            continue
        # The same immutable review as a standalone invitation. It is never
        # inserted as an individually releasable request.
        frozen = {**payload, "expires_at": plan.payload["expires_at"]}
        hold = models.AgentHold(
            account_id=plan.account_id,
            user_id=plan.user_id,
            request_id=UUID(payload["request_id"]),
            payload=frozen,
            digest=digest(frozen),
            revision=payload["revision"],
            expires_at=plan.expires_at,
        )
        sample = agent_review.review(db, user, hold, service, proof, request)
        samples.append(sample)
        workflow = workflow or not sample["can_approve"]
    return dict(
        revision=digest([plan.digest, samples, workflow]),
        samples=samples,
        workflow=workflow,
    )


def advance(
    db: Session,
    user: models.User,
    plan: models.ActionPlan,
    request: Request,
    proof: str,
    action: str,
    revision: str | None,
    reason: str | None = None,
) -> None:
    """Advance the locked state machine. A retry can only observe its result."""
    if plan.status not in PENDING:
        return
    if plan.expires_at <= datetime.now(UTC):
        plan.status = "expired"
        action_plan.save(db, plan)
        return
    service = agent_review.bridge_for(request)
    data = plan.payload
    items = writes(data)
    if not items:
        raise HTTPException(409, CHANGED)
    needs = any(held(item) for item in items) or data["policy"]["workflow"]
    if plan.status == "awaiting":
        if action == "apply":
            return
        review = decision(db, user, plan, request, proof)
        if not revision or review["revision"] != revision:
            raise HTTPException(409, CHANGED)
        if action == "deny":
            action_plan.record_consent(
                db,
                plan,
                revision,
                approved=False,
                reason=(reason or "").strip() or None,
            )
            plan.status = "denied"
            action_plan.save(db, plan)
            return
        if review["workflow"]:
            raise HTTPException(409, "An independent approval is still required.")
    elif action != "apply":
        raise HTTPException(409, CHANGED)

    # Revalidate every read, selector, rule and projected effect before row one.
    try:
        caller, grant, allowed = live(db, plan, service, proof, plan.id)
        current = from_thread.run(
            planner.inspect_calls,
            service,
            caller,
            grant,
            allowed,
            plan.id,
            data["calls"],
        )
        if current != data["frozen"]:
            raise ToolError(CHANGED)
    except (ToolError, LookupError, ValueError):
        plan.status = "stale"
        action_plan.save(db, plan)
        return
    if needs and action == "apply":
        plan.status = "awaiting"
        action_plan.save(db, plan)
        return
    account, owner, plan_id = plan.account_id, plan.user_id, plan.id
    if needs and revision:
        action_plan.record_consent(db, plan, revision, approved=True)
    plan.status = "applying"
    action_plan.save(db, plan)
    receipts = []
    for item in items:
        try:
            receipts.extend(
                dispatch(
                    db, request, proof, service, account, owner, plan_id, item, revision
                )
            )
        except (
            ToolError,
            HTTPException,
            LookupError,
            ValueError,
            SQLAlchemyError,
            TimeoutError,
        ) as exc:
            # Even a timed-out handler may have committed. Never retry a write.
            status = (
                "refused"
                if isinstance(exc, ToolError) and str(exc) in {planner.REFUSED, CHANGED}
                else "unknown"
            )
            action_plan.finish(
                db,
                account,
                owner,
                plan_id,
                status,
                dict(receipts=receipts, stopped=item["index"]),
            )
            return
    action_plan.finish(db, account, owner, plan_id, "applied", dict(receipts=receipts))


def dispatch(
    db: Session,
    request: Request,
    proof: str,
    service: bridge.ManagementBridge,
    account: UUID,
    owner: UUID,
    plan_id: UUID,
    item: dict[str, Any],
    revision: str | None,
) -> list[dict[str, str]]:
    """Issue only one frozen call and verify the corresponding audit entries."""
    key = UUID(item["payload"]["request_id"])
    payload = item["payload"]

    def current(
        session: Session,
    ) -> tuple[models.ActionPlan, UserContext, Admission, frozenset[str]]:
        """Recheck the same active claim, credential, policy and permission."""
        row = action_plan.get(session, account, owner, plan_id)
        if not row or row.status != "applying" or row.expires_at <= datetime.now(UTC):
            raise ToolError(CHANGED)
        verify(row)
        caller, grant, allowed = live(session, row, service, proof, key)
        op = payload["operation_id"]
        target = grant.plans.get(bridge.intent_key(op, payload["arguments"]))
        args = {"operation_id": op, **payload["arguments"], "request_id": str(key)}
        if (
            not target
            or op not in allowed
            or target.read_operation_id not in allowed
            or planner.rule(
                session,
                caller,
                grant,
                CALL_OPERATION,
                {
                    "operation_id": target.read_operation_id,
                    "path": target.read_path,
                    "query": target.read_query,
                },
            )
            != item["read_policy"]
            or planner.rule(session, caller, grant, CALL_OPERATION, args)
            != item["policy"]
        ):
            raise ToolError(planner.REFUSED)
        return row, caller, grant, allowed

    row, caller, grant, allowed = current(db)
    args = {**row.payload["calls"][item["index"]], "request_id": str(key)}

    async def admit(context: UserContext) -> Admission | None:
        """A private bridge may authorize only the request currently executing."""
        if context is not caller:
            return None
        return await bridge.run_db_async(lambda session: current(session)[2])

    def locked(session: Session, actor: models.User, hold: models.AgentHold) -> None:
        """Guard the mutation again inside the handler's commit transaction."""
        active, _, _, _ = current(session)
        if hold.request_id != key or hold.payload.get("plan_id") != str(plan_id):
            raise HTTPException(409, CHANGED)
        if payload["operation_id"] in {planner.PAUSE, planner.RETIRE} and grant.batch:
            flow_id = UUID(payload["arguments"]["path"]["flow_id"])
            if action_plan.last_run(session, flow_id) != item["last_run"]:
                raise HTTPException(409, CHANGED)
        if any(held(change) for change in writes(active.payload)):
            review = decision(session, actor, active, request, proof)
            if review["workflow"] or revision != review["revision"]:
                raise HTTPException(409, CHANGED)

    dispatcher = copy(service)
    dispatcher.admit = admit
    approval = Decisions(item["digest"], owner, frozenset(), row.expires_at, locked)

    async def send() -> dict[str, Any]:
        """Never pass a script, proof or decision through a public tool."""
        return await dispatcher._call(
            caller, grant, allowed, args, approval, frozen_call=item
        )

    result = from_thread.run(send)
    hold = agent_hold.get(db, account, owner, key)
    if (
        not hold
        or result.get("status") != "committed"
        or hold.payload.get("plan_id") != str(plan_id)
    ):
        raise ValueError("Incomplete receipt")
    verified = agent_hold.committed_receipts(db, hold)
    if verified != result.get("receipts"):
        raise ValueError("Unverified result")
    return verified


def reconcile(db: Session, plan: models.ActionPlan) -> tuple[str, list[dict[str, str]]]:
    """Recover a missing response from committed receipts without replaying.

    Only the exact scoped request key and matching object-level audit trail
    prove success. Even a recovered commit never starts the remaining calls.
    """
    receipts = list(plan.result.get("receipts", []))
    if plan.status not in {"unknown", "applying"}:
        return plan.status, receipts
    items = writes(plan.payload)
    for item in items:
        if item["index"] < plan.result.get("stopped", 0):
            continue
        key = UUID(item["payload"]["request_id"])
        hold = agent_hold.get(db, plan.account_id, plan.user_id, key)
        if (
            not hold
            or hold.status != "committed"
            or hold.payload.get("plan_id") != str(plan.id)
            or hold.payload.get("plan_index") != item["index"]
        ):
            break
        if any(hold.payload.get(k) != v for k, v in item["payload"].items()):
            break
        try:
            receipts.extend(agent_hold.committed_receipts(db, hold))
        except (ValueError, KeyError):
            break
    if len(receipts) == sum(len(item["payload"]["changes"]) for item in items):
        return "applied", receipts
    if plan.status == "unknown" and len(receipts) > len(
        plan.result.get("receipts", [])
    ):
        return "stopped", receipts
    if plan.status == "applying" and plan.expires_at <= datetime.now(UTC):
        return "unknown", receipts
    return plan.status, receipts

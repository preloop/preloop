"""Owner-authorized routing of individual Ask decisions to the caller."""

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import approval_readiness, crud_approval_workflow, crud_user
from preloop.models.crud.approval_workflow import (
    MEMBER_RULE,
    member_route,
    member_route_id,
)
from preloop.models.crud.member_asks import SETTING, enabled_member
from preloop.services.subject_governance import normalize_subject_governance_store

NOTICE = "The account owner lets this member decide their own calls."
LABEL = "Member decides their own call"


def enabled(meta: dict[str, Any] | None, user_id: Any) -> bool:
    """Check only the authenticated membership, never agent-supplied arguments."""
    if not user_id or not isinstance(meta, dict):
        return False
    config = normalize_subject_governance_store(meta)["members"].get(str(user_id))
    return isinstance(config, dict) and config.get(SETTING) is True


def candidate(meta: dict[str, Any], user_id: Any, agent_id: Any) -> bool:
    """Avoid another read for accounts that have no member setting."""
    if user_id:
        return enabled(meta, user_id)
    return bool(
        agent_id
        and isinstance(meta, dict)
        and any(
            isinstance(value, dict) and value.get(SETTING) is True
            for value in normalize_subject_governance_store(meta)["members"].values()
        )
    )


def resolve(
    db: Session,
    account_id: UUID,
    meta: dict[str, Any],
    user_id: Any,
    agent_id: Any,
    workflow_id: UUID,
) -> models.ApprovalWorkflow | None:
    """Resolve the actor for delivery only, without giving agents human authority."""
    if not user_id and agent_id:
        user_id = enabled_member(db, account_id, None, UUID(str(agent_id)))
    if not enabled(meta, user_id):
        return None
    return destination(db, account_id, UUID(str(user_id)), workflow_id)


def eligible(db: Session, account_id: UUID, member_id: UUID) -> bool:
    """Require the same active sign-in and grants as a named rule recipient."""
    from preloop.api.auth.email_verification import verification_required

    member = crud_user.get(db, id=member_id)
    return bool(
        member
        and member.account_id == account_id
        and member.is_active
        and not verification_required(member, db)
        and approval_readiness.deciders(db, [member])
    )


def destination(
    db: Session,
    account_id: UUID,
    member_id: UUID,
    workflow_id: UUID,
) -> models.ApprovalWorkflow | None:
    """Resolve an enabled override without modifying either saved workflow."""
    from preloop.services.external_approval import uses_external_link

    original = crud_approval_workflow.get(
        db, id=workflow_id, account_id=str(account_id), include_member=True
    )
    if (
        not original
        or original.workflow_type != "simple"
        or original.escalation_user_ids
        or original.escalation_team_ids
        or original.escalation_workflow_id
        or (original.approvals_required or 1) > 1
        or uses_external_link(original)
        or not eligible(db, account_id, member_id)
    ):
        return None
    private = crud_approval_workflow.get(
        db,
        id=member_route_id(account_id, member_id),
        account_id=str(account_id),
        include_member=True,
    )
    if not (
        private
        and private.workflow_type == MEMBER_RULE
        and private.approver_user_ids == [member_id]
        and not private.approver_team_ids
        and not private.is_default
    ):
        return None
    # A transient copy keeps simultaneous asks with different windows independent.
    route = member_route(account_id, member_id)
    route.name = LABEL
    route.timeout_seconds = original.timeout_seconds
    route.async_approval_enabled = original.async_approval_enabled
    route.blocking_wait_seconds = original.blocking_wait_seconds
    return route


def snapshot(
    context: dict[str, Any] | None, original_id: UUID, route: models.ApprovalWorkflow
) -> dict[str, Any]:
    """Record why this request went to the caller, even after a later reset."""
    return {
        **(context or {}),
        "member_decision": {
            "workflow_id": str(original_id),
            "timeout_seconds": route.timeout_seconds,
        },
        "explanation": " ".join(
            filter(
                None,
                [
                    (context or {}).get("explanation"),
                    NOTICE,
                ],
            )
        ),
    }


async def delivery(
    db: Any,
    workflow: models.ApprovalWorkflow,
    user_id: UUID | str | None,
    context: dict[str, Any] | None,
    agent_id: UUID | str | None = None,
) -> tuple[models.ApprovalWorkflow, dict[str, Any] | None]:
    """Recheck a policy choice or route a gate raised after evaluation.

    Only server-selected routes and authenticated user ids reach this function.
    The original route remains authoritative if the member lost eligibility.
    """
    from preloop.models.crud.approval_workflow import get_approval_workflow_async

    if (context or {}).get("source") == "registry":
        return workflow, context
    marker = (context or {}).get("member_decision")
    if marker:
        if workflow.workflow_type == MEMBER_RULE:
            original = await get_approval_workflow_async(
                db, UUID(marker["workflow_id"]), account_id=workflow.account_id
            )
            if original is None:
                raise ValueError("The original approval route is no longer available.")
            workflow = original
        context = dict(context or {})
        context.pop("member_decision")
        explanation = context.pop("explanation", "").removesuffix(NOTICE).rstrip()
        if explanation:
            context["explanation"] = explanation
    if (
        not (user_id or agent_id)
        or getattr(workflow, "workflow_type", None) != "simple"
    ):
        return workflow, context
    try:
        user = UUID(str(user_id)) if user_id else None
        agent = UUID(str(agent_id)) if agent_id and not user else None
    except ValueError:
        return workflow, context
    actor = await db.run_sync(enabled_member, workflow.account_id, user, agent)
    if isinstance(actor, UUID):
        route = await db.run_sync(destination, workflow.account_id, actor, workflow.id)
        if route:
            return route, snapshot(context, workflow.id, route)
    return workflow, context

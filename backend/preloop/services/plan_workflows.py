"""Bind independent Inbox decisions to the frozen list that requested them."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    action_plan,
    crud_account,
    crud_approval_request,
    crud_flow,
    crud_user,
)
from preloop.models.crud.work_case import DECISION_EVIDENCE_VERSION
from preloop.services.agent_holds import digest
from preloop.services.approval_window import resolve_approval_window
from preloop.services.sensitive_data.policy_store import (
    SensitiveDataPolicyError,
    load_sensitive_data_config,
)
from preloop.services.sensitive_data.tool_policy import applicable_rules
from preloop.tools.builtin_defs import CALL_OPERATION


@dataclass(frozen=True)
class Review:
    """Proof stays private. The panel receives only the state and permitted links."""

    state: str
    revision: str = ""
    requests: tuple[tuple[str, str], ...] = ()
    deadline: datetime | None = None


def route(db: Session, account: UUID, workflow_id: Any) -> dict[str, str] | None:
    """Snapshot only an existing account workflow with named human routing."""
    try:
        key = UUID(str(workflow_id))
    except ValueError:
        return None
    row = action_plan.workflow(db, account, key)
    if (
        not row
        or row.approval_type not in {"manual", "standard"}
        or row.approval_mode != "standard"
        or row.workflow_type != "simple"
        or row.timeout_decision != "decline"
        or row.approvals_required < 1
        or not (row.approver_user_ids or row.approver_team_ids)
    ):
        return None
    return dict(
        id=str(key),
        revision=digest(
            [
                row.updated_at.isoformat(),
                row.approvals_required,
                row.require_reason,
                row.close_on_decline,
                row.timeout_seconds,
                list(map(str, row.approver_user_ids or [])),
                list(map(str, row.approver_team_ids or [])),
            ]
        ),
    )


def groups(plan: models.ActionPlan) -> dict[str, list[dict[str, Any]]] | None:
    """Separate routes. An opaque projection or a missing route blocks the list."""
    result: dict[str, list[dict[str, Any]]] = {}
    if plan.payload["policy"]["workflow"]:
        return None
    for item in plan.payload["frozen"]:
        if item["read"]:
            continue
        policy = item["policy"]
        required = item["payload"]["workflows"]
        if policy["workflow"] or required:
            target = policy.get("route")
            if not target or (required and required != [target["id"]]):
                return None
            result.setdefault(target["id"], []).append(item)
    return result


def _binding(plan: models.ActionPlan, row: models.ApprovalRequest) -> str:
    """Bind the entire signed plan and the immutable human-facing request."""
    return digest(
        [
            "plan-workflow",
            plan.digest,
            plan.result.get("review_scope"),
            str(row.id),
            str(row.account_id),
            str(row.approval_workflow_id),
            row.execution_id,
            str(row.api_key_id),
            row.tool_name,
            row.tool_args,
            row.summary,
            row.rule_context,
            row.requested_at.isoformat(),
            row.expires_at.isoformat() if row.expires_at else None,
            row.timeout_decision,
        ]
    )


def reviewable(db: Session, account: UUID) -> bool:
    """Redacted or separately restricted arguments cannot prove exact review."""
    try:
        config = load_sensitive_data_config(db, account, strict=True)
    except SensitiveDataPolicyError:
        return False
    return not applicable_rules(
        config,
        "tool.args",
        tool_name=CALL_OPERATION,
        server_name=None,
        managed_agent_id=None,
    )


def file_requests(
    db: Session,
    plan: models.ActionPlan,
    execution: str,
    flow_id: str,
    samples: list[dict[str, Any]],
) -> None:
    """Stage one non-replayable Inbox case per route, only on explicit Apply."""
    routes = groups(plan)
    if not routes or not reviewable(db, plan.account_id):
        return
    if not all(sample["owner_eligible"] for sample in samples):
        return
    for key in routes:
        workflow = action_plan.workflow(db, plan.account_id, UUID(key))
        if not workflow or (
            not workflow.approver_team_ids
            and len(set(workflow.approver_user_ids or []) - {plan.user_id})
            < workflow.approvals_required
        ):
            return
    plan.result = {**plan.result, "review_scope": digest(samples)}
    flow = crud_flow.get(
        db, id=flow_id, account_id=plan.account_id, include_builtin=True
    )
    account = crud_account.get(db, id=plan.account_id)
    now = datetime.now(UTC).replace(tzinfo=None)
    refs = {}
    for key, items in routes.items():
        workflow = action_plan.workflow(db, plan.account_id, UUID(key))
        if (
            not workflow
            or route(db, plan.account_id, key) != items[0]["policy"]["route"]
        ):
            raise HTTPException(409, "Review the change again.")
        window = resolve_approval_window(flow=flow, workflow=workflow, account=account)
        expires = min(
            plan.expires_at.astimezone(UTC).replace(tzinfo=None),
            now + timedelta(seconds=window.seconds),
        )
        calls = [
            dict(
                request_id=item["payload"]["request_id"],
                method=item["payload"]["method"],
                operation_id=item["payload"]["operation_id"],
                changes=item["payload"]["changes"],
                arguments=item["payload"]["arguments"],
                rule=item["policy"]["label"],
            )
            for item in items
        ]
        row = models.ApprovalRequest(
            id=uuid4(),
            account_id=plan.account_id,
            approval_workflow_id=workflow.id,
            execution_id=execution,
            api_key_id=UUID(plan.payload["runtime_key_id"]),
            tool_name=CALL_OPERATION,
            tool_args={"calls": calls},
            summary=(
                f"Review {len(calls)} held change{'s' if len(calls) != 1 else ''} "
                "in the Preloop agent. The requester must also approve the list."
            ),
            rule_context=dict(
                agent_plan=str(plan.id),
                # A signature authorizes this version only until the plan expires.
                answer_window_seconds=int((expires - now).total_seconds()),
                answer_window_source=window.source
                if expires == now + timedelta(seconds=window.seconds)
                else "plan",
                answer_window_reason="The signed plan must still be valid when approved.",
                original_call_only=True,
                decision="require_approval",
                rule_name=workflow.name,
            ),
            status="pending",
            requested_at=now,
            expires_at=expires,
            timeout_decision="decline",
        )
        action_plan.stage_request(db, row)
        refs[key] = dict(id=str(row.id), binding=_binding(plan, row))
    plan.result = {**plan.result, "workflow_requests": refs}


def _bound(db: Session, plan: models.ActionPlan, row: models.ApprovalRequest) -> bool:
    """Never infer authority from a tool name, correlation id or status alone."""
    key = str(row.approval_workflow_id)
    items = (groups(plan) or {}).get(key)
    ref = plan.result.get("workflow_requests", {}).get(key)
    return bool(
        items
        and ref
        and row.rule_context
        and row.rule_context.get("agent_plan") == str(plan.id)
        and ref["id"] == str(row.id)
        and ref["binding"] == _binding(plan, row)
        and row.account_id == plan.account_id
        and row.api_key_id
        and row.tool_result is None
        and row.auto_approved_reason is None
        and row.auto_approval_bypass_id is None
        and row.decided_by_ai is False
        and row.escalation_triggered_at is None
        and row.defaulted_at is None
        and row.external_reference is None
        and row.expires_at
        and route(db, plan.account_id, key) == items[0]["policy"]["route"]
    )


def _vote_digest(row: models.ApprovalRequest) -> str:
    """Tie the accepted vote sequence to this one request, including its identity."""
    evidence = row.decision_evidence or {}
    return digest(
        [
            "plan-votes",
            str(row.id),
            str(row.account_id),
            str(row.approval_workflow_id),
            row.rule_context,
            row.tool_args,
            row.responses,
            evidence.get("votes"),
            evidence.get("status"),
            evidence.get("plan_people"),
        ]
    )


def seal_votes(row: models.ApprovalRequest, person_id: UUID) -> None:
    """Stamp only votes accepted by the authenticated, locked approval writer."""
    evidence = row.decision_evidence or {}
    row.decision_evidence = {
        **evidence,
        "plan_people": [
            *evidence.get("plan_people", []),
            digest([str(row.id), str(person_id)]),
        ],
    }
    row.decision_evidence["plan_votes"] = _vote_digest(row)


def check_vote(
    db: Session,
    row: models.ApprovalRequest,
    user_id: UUID,
    person_id: UUID,
    *,
    approving: bool,
) -> None:
    """Check a console voter's independence and the locked request before voting."""
    from preloop.services import builtin_conversation as agent, plan_apply

    try:
        plan_id = UUID(str((row.rule_context or {}).get("agent_plan")))
    except ValueError as exc:
        raise HTTPException(403, "Invalid plan review.") from exc
    plan = action_plan.for_vote(db, row.account_id, plan_id)
    voter = crud_user.get(db, id=user_id)
    owner = crud_user.get(db, id=plan.user_id) if plan else None
    if (
        not plan
        or not owner
        or not voter
        or voter.person_id == owner.person_id
        or not person_id
        or person_id != voter.person_id
        or not agent.new_console(db, voter)
        or not reviewable(db, row.account_id)
        or not row.expires_at
        or row.expires_at <= datetime.now(UTC).replace(tzinfo=None)
        or any(v.get("decision") != "approved" for v in row.responses or [])
        or not agent.eligibility(db, owner)["available"]
        or plan.expires_at <= datetime.now(UTC)
        or not _bound(db, plan, row)
        or (
            row.responses
            and (row.decision_evidence or {}).get("plan_votes") != _vote_digest(row)
        )
    ):
        raise HTTPException(403, "This change needs an independent console review.")
    plan_apply.verify(plan)
    if not approving:
        # Keep the actual decline on its own request. Other routes are cancelled.
        action_plan.cancel_requests(db, plan, deciding=row.id)
        plan.status = "denied"


def end_review(db: Session, row: models.ApprovalRequest) -> None:
    """End the plan of a review that a person dismisses without a decision.

    Nobody can approve the plan any more, so its other requests close too. A
    plan that is no longer waiting stays as it is.

    Args:
        db: Active session, in the transaction that closes the request.
        row: The locked request, still pending.
    """
    try:
        plan_id = UUID(str((row.rule_context or {}).get("agent_plan")))
    except ValueError:
        return
    plan = action_plan.for_vote(db, row.account_id, plan_id)
    if plan is not None:
        action_plan.cancel_requests(db, plan, deciding=row.id)
        plan.status = "denied"


def _votes(db: Session, row: models.ApprovalRequest, owner: models.User) -> bool:
    """Require the service's completed quorum and matching current routed people."""
    from preloop.services import builtin_conversation as agent
    from preloop.utils import permissions

    @permissions._require_human_permission("decide_approvals")
    def check_voter(*, db: Session, current_user: models.User) -> None:
        """Check human rights without entering a second mutation handler."""
        permissions.ensure_permission_in_oss(db, current_user, "decide_approvals")
        if not current_user.is_superuser and not permissions.user_holds_permission(
            db, current_user, "decide_approvals"
        ):
            account = crud_account.get(db, id=current_user.account_id)
            if not account or account.primary_user_id != current_user.id:
                raise HTTPException(403, "Approval permission required")

    evidence = row.decision_evidence or {}
    responses = row.responses or []
    workflow = action_plan.workflow(db, row.account_id, row.approval_workflow_id)
    if (
        not workflow
        or row.status != "approved"
        or row.approval_scope != "once"
        or not row.resolved_at
        or not row.expires_at
        or not row.requested_at <= row.resolved_at < row.expires_at
        or row.resolved_at > datetime.now(UTC).replace(tzinfo=None)
        or len(responses) != workflow.approvals_required
        or evidence.get("version") != DECISION_EVIDENCE_VERSION
        or evidence.get("status") != "approved"
        or evidence.get("plan_votes") != _vote_digest(row)
        or len(evidence.get("votes", [])) != len(responses)
        or len(evidence.get("plan_people", [])) != len(responses)
    ):
        return False
    seen = {owner.person_id}
    for response, vote, person in zip(
        responses, evidence["votes"], evidence["plan_people"], strict=True
    ):
        if (
            vote["channel"] != "console"
            or vote["decision"] != "approved"
            or response["decision"] != "approved"
            or vote["actor_id"] != response["user_id"]
            or vote["at"] != response["timestamp"] + "+00:00"
            or not row.requested_at
            <= datetime.fromisoformat(response["timestamp"])
            <= row.resolved_at
            or (workflow.require_reason and not (response.get("comment") or "").strip())
        ):
            return False
        voter = crud_approval_request.active_voter(
            db, account_id=row.account_id, user_id=UUID(vote["actor_id"])
        )
        if (
            not voter
            or not voter.person_id
            or voter.person_id in seen
            or person != digest([str(row.id), str(voter.person_id)])
            or not agent.new_console(db, voter)
            or not crud_approval_request.workflow_routes_to(
                db, row, voter, for_vote=True
            )
        ):
            return False
        check_voter(current_user=voter, db=db)
        seen.add(voter.person_id)
    return True


def inspect(
    db: Session, plan: models.ActionPlan, user: models.User, *, lock: bool = False
) -> Review:
    """Return a safe state, a revision component and the scoped case ids."""
    routes = groups(plan)
    if routes == {}:
        return Review("none")
    refs = plan.result.get("workflow_requests", {})
    if not routes or not refs:
        return Review("unavailable")
    try:
        rows = action_plan.approvals(db, plan, lock=lock)
        if (
            set(refs) != routes.keys()
            or len(rows) != len(routes)
            or not reviewable(db, plan.account_id)
            or not all(_bound(db, plan, row) for row in rows)
        ):
            return Review("stale")
        state = "approved"
        for row in rows:
            if row.status in {"declined", "cancelled"} or any(
                vote["decision"] == "declined" for vote in row.responses or []
            ):
                return Review("denied")
            if (
                row.status == "expired"
                or not row.expires_at
                or row.expires_at <= datetime.now(UTC).replace(tzinfo=None)
            ):
                return Review("expired")
            if row.status == "pending":
                state = "waiting"
            elif not _votes(db, row, user):
                return Review("stale")
        return Review(
            state,
            digest([[str(r.id), r.status, r.decision_evidence] for r in rows]),
            tuple((str(row.approval_workflow_id), str(row.id)) for row in rows),
            min(row.expires_at.replace(tzinfo=UTC) for row in rows if row.expires_at),
        )
    except (HTTPException, KeyError, TypeError, ValueError, AttributeError):
        return Review("stale")

"""Approval and run cases for the console.

One read per case joins what already exists about a held call or a flow run:
who asked, which rule held it, who may decide and how they voted, what ran,
what it cost and which audit records name it. Each part says when it is
missing instead of guessing, and names only people the caller may read.

Routes:

* ``GET /cases/approval/{request_id}``: the approval case.
* ``GET /cases/run/{execution_id}``: the run case.
* ``GET /cases/{kind}/{case_id}/record``: the audit records of a case, with
  retention. Records older than the retention window keep their id and time
  but not their payload.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import (
    key_has_decision_scope,
    requester_denial,
)
from preloop.api.endpoints.approval_requests import (
    _check_approval_permission,
    _require_approval_permission,
)
from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.models.crud import access_request, crud_account, crud_work_case
from preloop.models.crud.work_case import DECISION_EVIDENCE_VERSION, RECORD_LIMIT
from preloop.models.db.session import get_db_session
from preloop.models.models.user import User
from preloop.services.member_scope import (
    ensure_execution_visible,
    own_work_user_id,
)
from preloop.services.retention_policy import (
    CLASS_APPROVALS,
    CLASS_AUDIT,
    CLASS_EVIDENCE,
    resolve_retention,
)
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cases", tags=["work_cases"])

CaseKind = Literal["approval", "run"]


class CaseLink(BaseModel):
    """One object of the case the caller may open."""

    kind: str
    id: str
    label: str
    href: str


class CaseRecordEvent(BaseModel):
    """One audit record that names the case."""

    id: str
    action: str
    status: Optional[str] = None
    timestamp: datetime
    actor: Optional[str] = None
    actor_hidden: bool = False
    expired: bool = False
    href: str


class CaseRecord(BaseModel):
    """Audit records of a case and how long they are kept."""

    retention_days: int
    retention_class: str
    can_open: bool
    events: list[CaseRecordEvent] = Field(default_factory=list)
    more: bool = False
    missing: bool = False
    href: Optional[str] = None


class CaseVote(BaseModel):
    """One vote, with the actor named only when the caller may read them."""

    actor: Optional[str] = None
    actor_hidden: bool = False
    mine: bool = False
    decision: str
    channel: Optional[str] = None
    at: Optional[str] = None


class ApprovalRuleFacts(BaseModel):
    """The rule that held the call, from the frozen snapshot when there is one."""

    source: Literal["snapshot", "current", "missing"]
    rule_name: Optional[str] = None
    expression: Optional[str] = None
    explanation: Optional[str] = None
    rule_id: Optional[str] = None


class ApprovalRouting(BaseModel):
    """Who may decide, how many must agree and what happens on timeout."""

    workflow: Optional[str] = None
    approvers: list[str] = Field(default_factory=list)
    hidden_approvers: int = 0
    approvals_required: int = 1
    timeout_decision: Optional[str] = None
    expires_at: Optional[datetime] = None
    votes: list[CaseVote] = Field(default_factory=list)


class ApprovalReceipt(BaseModel):
    """Whether the tool reported back after the decision."""

    state: Literal["waiting", "received", "missing", "not_run"]
    status: Optional[str] = None
    summary: Optional[str] = None


class RuleDraft(BaseModel):
    """Match fields for a new rule. Names only, never values."""

    tool_name: str
    server_name: Optional[str] = None
    fields: list[str] = Field(default_factory=list)
    propose_only: bool = False
    href: str


class ApprovalCase(BaseModel):
    """Everything the approval case shows, scoped to the caller."""

    kind: Literal["approval"] = "approval"
    id: str
    status: str
    tool_name: str
    server_name: Optional[str] = None
    agent_name: Optional[str] = None
    requester: Optional[str] = None
    requester_hidden: bool = False
    sign_in: Optional[str] = None
    requested_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    rule: ApprovalRuleFacts
    routing: ApprovalRouting
    my_decision: Optional[str] = None
    can_decide: bool = False
    can_approve: bool = False
    cannot_decide_reason: Optional[str] = None
    receipt: ApprovalReceipt
    own_refusal: bool = False
    access_request_state: str | None = None
    rule_draft: Optional[RuleDraft] = None
    links: list[CaseLink] = Field(default_factory=list)
    record: CaseRecord
    decided_href: str = "/console/inbox?tab=decided"


class RunAttempt(BaseModel):
    """One attempt in a run's retry lineage."""

    id: str
    status: str
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    estimated_cost: Optional[float] = None
    relation: Literal["this", "retried", "retry"]
    href: str


class RunCost(BaseModel):
    """Metered spend of this attempt only. Retries carry their own cost."""

    estimated_cost: Optional[float] = None
    total_tokens: Optional[int] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    api_requests: Optional[int] = None
    tool_calls: Optional[int] = None
    partial: bool = False
    unpriced_requests: int = 0
    metered: bool = True
    spend_href: str


class RunPublication(BaseModel):
    """A provider-confirmed review post."""

    provider: str
    repository: str
    pull_request: str
    review_action: str
    at: Optional[datetime] = None


class RunCase(BaseModel):
    """Everything the run case adds to the run read, scoped to the caller."""

    kind: Literal["run"] = "run"
    id: str
    status: str
    flow_id: str
    flow_name: str
    owner: Optional[str] = None
    owner_hidden: bool = False
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    failure_category: Optional[str] = None
    attempts: list[RunAttempt] = Field(default_factory=list)
    cost: RunCost
    publications: list[RunPublication] = Field(default_factory=list)
    publication_verified: bool = False
    can_retry: bool = False
    can_stop: bool = False
    links: list[CaseLink] = Field(default_factory=list)
    record: CaseRecord


def _name(user: Any) -> str:
    """A person's display name."""
    return (
        getattr(user, "full_name", None)
        or getattr(user, "username", None)
        or getattr(user, "email", None)
        or "A member"
    )


def _may(db: Session, user: User, permission: str) -> bool:
    """Soft permission check: True when the caller holds ``permission``."""
    try:
        ensure_permission_in_oss(db, user, permission)
    except HTTPException:
        return False
    return user_holds_permission(db, user, permission)


def _naming(db: Session, user: User) -> Any:
    """Return ``visible(user_id) -> bool`` under the own-work rule."""
    own = own_work_user_id(db, user)

    def visible(user_id: Any) -> bool:
        return own is None or str(user_id) == str(user.id)

    return visible


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """Treat a naive stored time as UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _record(
    db: Session,
    user: User,
    *,
    kind: CaseKind,
    subject_id: uuid.UUID,
    correlation_id: Optional[str] = None,
    record_class: str,
) -> CaseRecord:
    """Audit records of one case with retention, hiding what the caller may not read."""
    account = crud_account.get(db, id=user.account_id)
    meta = getattr(account, "meta_data", None)
    retention = resolve_retention(meta, record_class=record_class)
    payload_window = resolve_retention(meta, record_class=CLASS_AUDIT)
    can_open = _may(db, user, "view_audit_logs")
    record = CaseRecord(
        retention_days=retention.days,
        retention_class=record_class,
        can_open=can_open,
    )
    if not can_open:
        return record
    rows = crud_work_case.records(
        db,
        account_id=user.account_id,
        kind=kind,
        subject_id=subject_id,
        correlation_id=correlation_id,
    )
    record.more = len(rows) > RECORD_LIMIT
    rows = rows[:RECORD_LIMIT]
    visible = _naming(db, user)
    people = crud_work_case.users(
        db,
        account_id=user.account_id,
        user_ids=[row.user_id for row in rows if row.user_id and visible(row.user_id)],
    )
    cutoff = datetime.now(timezone.utc) - timedelta(days=payload_window.days)
    for row in rows:
        at = _aware(row.timestamp) or datetime.now(timezone.utc)
        hidden = row.user_id is not None and not visible(row.user_id)
        person = people.get(str(row.user_id)) if row.user_id else None
        record.events.append(
            CaseRecordEvent(
                id=str(row.id),
                action=row.action,
                status=row.status,
                timestamp=at,
                actor=None if hidden or person is None else _name(person),
                actor_hidden=hidden,
                expired=at < cutoff,
                href=f"/console/audit?entry={row.id}",
            )
        )
    record.missing = not record.events
    record.href = (
        f"/console/audit?approval_id={subject_id}"
        if kind == "approval"
        else f"/console/audit?flow_execution_id={subject_id}"
    )
    return record


def _rule_facts(row: Any) -> ApprovalRuleFacts:
    """Prefer the frozen snapshot; fall back to the stored context, else missing."""
    source: Literal["snapshot", "current"]
    evidence = row.decision_evidence
    if (
        isinstance(evidence, dict)
        and evidence.get("version") == DECISION_EVIDENCE_VERSION
        and isinstance(evidence.get("rule"), dict)
        and evidence["rule"]
    ):
        rule, source = evidence["rule"], "snapshot"
    elif isinstance(row.rule_context, dict) and (
        row.rule_context.get("rule_name") or row.rule_context.get("explanation")
    ):
        rule, source = row.rule_context, "current"
    else:
        return ApprovalRuleFacts(source="missing")
    return ApprovalRuleFacts(
        source=source,
        rule_name=rule.get("rule_name"),
        expression=rule.get("expression"),
        explanation=rule.get("explanation"),
        rule_id=str(rule["rule_id"]) if rule.get("rule_id") else None,
    )


def _receipt(row: Any) -> ApprovalReceipt:
    """Approval alone does not prove the tool ran: read the correlated result."""
    if row.status in {"declined", "expired", "cancelled"}:
        return ApprovalReceipt(state="not_run")
    if row.status == "pending":
        return ApprovalReceipt(state="waiting")
    result = row.tool_result if isinstance(row.tool_result, dict) else None
    if not result:
        return ApprovalReceipt(state="missing")
    status = result.get("status") or ("error" if result.get("error") else "ok")
    summary = result.get("summary") or result.get("error")
    return ApprovalReceipt(
        state="received",
        status=str(status),
        summary=str(summary)[:500] if summary else None,
    )


def _cannot_decide(db: Session, user: User, row: Any) -> Optional[str]:
    """Why this caller may not vote on this request, or None when they may."""
    from preloop.models.crud import crud_chat

    if is_managed_execution_credential(user):
        return "Agents cannot decide approvals."
    if row.status != "pending":
        return "This request is already decided."
    if row.decided_by_ai:
        return "This request was decided automatically."
    expiry = _aware(row.expires_at)
    if expiry is not None and expiry <= datetime.now(timezone.utc):
        return "This request has expired."
    key = vars(user).get("_auth_api_key")
    if key is not None and not key_has_decision_scope(key):
        return "This key cannot decide approvals."
    denied = requester_denial(user, row)
    if denied is not None:
        return denied[1]
    try:
        _check_approval_permission(
            "decide_approvals", request_id=row.id, current_user=user, db=db
        )
    except HTTPException as error:
        if error.status_code != 403:
            raise
        return "Only routed approvers can decide."
    from preloop.models.crud import owner_consent

    if row.tool_name == "owner_consent" or owner_consent.has_binding(
        db, approval_id=row.id
    ):
        return None  # The private binding was checked before projecting the case.
    if row.tool_name == "desktop_control":
        return None  # Any decider may refuse. Approval also needs the view binding.
    if not crud_chat.eligible_approver(db, user, row.id):
        return "Only routed approvers can decide."
    if row.tool_name == "send_note":
        bound = (row.approval_workflow.approval_config or {}).get("note_caller_user_id")
        if bound and str(bound) != str(user.id):
            return "Only the sending agent's human can decide this note."
    return None


def _votes(db: Session, user: User, row: Any, visible: Any) -> list[CaseVote]:
    """Votes from the request, oldest first, naming only readable people."""
    raw = [vote for vote in (row.responses or []) if isinstance(vote, dict)]
    evidence = row.decision_evidence if isinstance(row.decision_evidence, dict) else {}
    channels = {
        (str(vote.get("actor_id")), vote.get("decision")): vote.get("channel")
        for vote in evidence.get("votes") or []
        if isinstance(vote, dict)
    }
    people = crud_work_case.users(
        db,
        account_id=user.account_id,
        user_ids=[vote.get("user_id") for vote in raw if visible(vote.get("user_id"))],
    )
    votes: list[CaseVote] = []
    for vote in raw:
        voter = vote.get("user_id")
        decision = vote.get("decision")
        if decision not in {"approved", "declined"}:
            continue
        hidden = voter is not None and not visible(voter)
        person = people.get(str(voter)) if voter else None
        votes.append(
            CaseVote(
                actor=None if hidden or person is None else _name(person),
                actor_hidden=hidden,
                mine=str(voter) == str(user.id),
                decision=decision,
                channel=channels.get((str(voter), decision)),
                at=vote.get("timestamp"),
            )
        )
    return votes


def _check_consent_binding(db: Session, user: User, row: Any) -> None:
    """Keep private cases and their event lists within the bound membership."""
    from preloop.models.crud import owner_consent

    if (
        row.tool_name == "owner_consent"
        or owner_consent.has_binding(db, approval_id=row.id)
    ) and (
        is_managed_execution_credential(user)
        or not owner_consent.belongs_to_owner(
            db, approval_id=row.id, account_id=user.account_id, owner_user_id=user.id
        )
    ):
        raise HTTPException(404, "Approval request not found")


@router.get("/approval/{request_id}", response_model=ApprovalCase)
@_require_approval_permission("view_approvals")
def read_approval_case(
    request_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalCase:
    """Read one approval case under the caller's account and visibility.

    Args:
        request_id: The approval request.
        current_user: The caller.
        db: Database session.

    Returns:
        The case: request facts, rule, routing and votes, receipt, links and
        record.

    Raises:
        HTTPException: 404 when the request is missing or another account's.
    """
    row = crud_work_case.approval(
        db, account_id=current_user.account_id, request_id=request_id
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    _check_consent_binding(db, current_user, row)
    from preloop.services.approval_attribution import attributed

    attributed(db, row)
    visible = _naming(db, current_user)

    workflow = crud_work_case.workflow(
        db, account_id=current_user.account_id, workflow_id=row.approval_workflow_id
    )
    approver_ids = (
        [str(value) for value in (workflow.approver_user_ids or [])] if workflow else []
    )
    if workflow and row.escalation_triggered_at is not None:
        approver_ids = list(
            dict.fromkeys(
                [
                    *approver_ids,
                    *(str(value) for value in workflow.escalation_user_ids or []),
                ]
            )
        )
    people = crud_work_case.users(
        db,
        account_id=current_user.account_id,
        user_ids=[value for value in approver_ids if visible(value)],
    )
    approvers = [_name(people[value]) for value in approver_ids if value in people]
    routing = ApprovalRouting(
        workflow=workflow.name if workflow else None,
        approvers=approvers,
        hidden_approvers=len(approver_ids) - len(approvers),
        approvals_required=max(1, int(getattr(workflow, "approvals_required", 1) or 1)),
        timeout_decision=row.timeout_decision,
        expires_at=_aware(row.expires_at),
        votes=_votes(db, current_user, row, visible),
    )
    my_decision = next((vote.decision for vote in routing.votes if vote.mine), None)
    from preloop.models.crud import crud_chat

    reason = _cannot_decide(db, current_user, row)
    if reason is None and my_decision is not None:
        reason = "You already voted."

    requester_id = getattr(row, "requester_user_id", None)
    requester_name = getattr(row, "requester_name", None)
    requester_hidden = bool(requester_id) and not visible(requester_id)
    api_key = getattr(row, "api_key", None)
    sign_in = None
    if isinstance(api_key, dict):
        sign_in = api_key.get("name")
    elif api_key is not None:
        sign_in = getattr(api_key, "name", None)

    links: list[CaseLink] = []
    if row.managed_agent_id:
        links.append(
            CaseLink(
                kind="agent",
                id=str(row.managed_agent_id),
                label=row.managed_agent_name or "Agent",
                href=f"/console/agents/{row.managed_agent_id}",
            )
        )
    if requester_id and not requester_hidden and requester_name:
        links.append(
            CaseLink(
                kind="person",
                id=str(requester_id),
                label=requester_name,
                href=f"/console/people/{requester_id}",
            )
        )
    if row.server_name:
        links.append(
            CaseLink(
                kind="tool",
                id=row.server_name,
                label=row.server_name,
                href="/console/tools",
            )
        )
    rule = _rule_facts(row)
    if row.tool_configuration_id:
        links.append(
            CaseLink(
                kind="rule",
                id=str(row.tool_configuration_id),
                label=rule.rule_name or "Rule",
                href=f"/console/rules?tool={row.tool_configuration_id}",
            )
        )
    if row.runtime_session_id:
        links.append(
            CaseLink(
                kind="session",
                id=str(row.runtime_session_id),
                label=getattr(getattr(row, "session", None), "subject", None)
                or "Session",
                href=f"/console/sessions/{row.runtime_session_id}",
            )
        )
    execution = getattr(row, "flow_execution", None)
    execution_id = (
        execution.get("id")
        if isinstance(execution, dict)
        else getattr(execution, "id", None)
    )
    if execution_id:
        links.append(
            CaseLink(
                kind="run",
                id=str(execution_id),
                label=getattr(execution, "flow_name", None) or "Run",
                href=f"/console/runs/{execution_id}",
            )
        )

    draft = None
    from preloop.models.crud import owner_consent

    manage_rules = _may(db, current_user, "manage_tools")
    if (
        not row.item_kind
        and row.tool_name not in ("ask_user", "owner_consent")
        and (manage_rules or _may(db, current_user, "decide_approvals"))
        and not owner_consent.has_binding(db, approval_id=row.id)
    ):
        args = row.tool_args if isinstance(row.tool_args, dict) else {}
        draft = RuleDraft(
            tool_name=row.tool_name,
            server_name=row.server_name,
            propose_only=not manage_rules,
            fields=sorted(key for key in args if not str(key).startswith("_"))[:20]
            if manage_rules
            else [],
            href=f"/console/rule-editor?from_approval={row.id}",
        )

    correlation_id = row.correlation_id
    own_refusal = (
        row.status == "declined"
        and requester_id is not None
        and str(requester_id) == str(current_user.id)
    )
    existing = access_request.latest(db, current_user, row.id) if own_refusal else None
    return ApprovalCase(
        id=str(row.id),
        status=row.status,
        tool_name=row.tool_name,
        server_name=row.server_name,
        agent_name=row.managed_agent_name,
        requester=None if requester_hidden else requester_name,
        requester_hidden=requester_hidden,
        sign_in=sign_in,
        requested_at=_aware(row.requested_at),
        resolved_at=_aware(row.resolved_at),
        rule=rule,
        routing=routing,
        my_decision=my_decision,
        can_decide=reason is None,
        can_approve=reason is None
        and (
            row.tool_name != "desktop_control"
            or crud_chat.eligible_approver(db, current_user, row.id)
        ),
        cannot_decide_reason=reason,
        receipt=_receipt(row),
        own_refusal=own_refusal,
        access_request_state=existing.state if existing else None,
        rule_draft=draft,
        links=links,
        record=_record(
            db,
            current_user,
            kind="approval",
            subject_id=row.id,
            correlation_id=correlation_id,
            record_class=CLASS_APPROVALS,
        ),
    )


def _run_cost(db: Session, rows: Any) -> RunCost:
    """This attempt's metered spend from the existing metrics service."""
    execution = rows.execution
    spend_href = f"/console/spend?flow_execution_id={execution.id}"
    try:
        from preloop.services.execution_metrics import ExecutionMetricsService

        metrics = ExecutionMetricsService(db).get_execution_metrics(str(execution.id))
    except Exception as exc:  # noqa: BLE001 - cost is optional evidence
        logger.warning(
            "Run case metrics unavailable for %s: %s", execution.id, type(exc).__name__
        )
        stored = execution.estimated_cost
        return RunCost(
            estimated_cost=float(stored) if stored else None,
            total_tokens=execution.total_tokens,
            metered=bool(stored),
            spend_href=spend_href,
        )
    usage = metrics.get("token_usage") or {}
    priced = metrics.get("has_pricing")
    requests = int(metrics.get("api_requests") or 0)
    estimated = metrics.get("estimated_cost")
    stored = execution.estimated_cost
    # Runs without gateway usage rows keep the rollup the runner wrote.
    if (estimated is None or requests == 0) and stored:
        estimated, priced = float(stored), True
    return RunCost(
        estimated_cost=estimated,
        total_tokens=usage.get("total_tokens") or execution.total_tokens,
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        api_requests=requests,
        tool_calls=metrics.get("tool_calls"),
        partial=bool(metrics.get("cost_is_partial")),
        unpriced_requests=int(metrics.get("unpriced_requests") or 0),
        metered=requests > 0 or bool(priced),
        spend_href=spend_href,
    )


@router.get("/run/{execution_id}", response_model=RunCase)
@require_permission("view_flows")
def read_run_case(
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RunCase:
    """Read one run case: lineage, cost of this attempt, receipts and record.

    Args:
        execution_id: The run.
        current_user: The caller.
        db: Database session.

    Returns:
        The run case.

    Raises:
        HTTPException: 404 when the run is missing, another account's, or
            another member's under the own-work rule.
    """
    ensure_permission_in_oss(db, current_user, "view_flows")
    ensure_execution_visible(db, current_user, execution_id)
    rows = crud_work_case.run(
        db, account_id=current_user.account_id, execution_id=execution_id
    )
    if rows is None:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    execution, flow = rows.execution, rows.flow
    visible = _naming(db, current_user)

    owner_id = getattr(flow, "created_by_user_id", None)
    owner_hidden = bool(owner_id) and not visible(owner_id)
    owner = None
    if owner_id and not owner_hidden:
        person = crud_work_case.users(
            db, account_id=current_user.account_id, user_ids=[owner_id]
        ).get(str(owner_id))
        owner = _name(person) if person else None

    attempts: list[RunAttempt] = []
    seen = {execution.id}
    attempts.append(
        RunAttempt(
            id=str(execution.id),
            status=str(execution.status),
            started_at=_aware(cast(datetime | None, execution.start_time)),
            ended_at=_aware(cast(datetime | None, execution.end_time)),
            estimated_cost=float(execution.estimated_cost)
            if execution.estimated_cost is not None
            else None,
            relation="this",
            href=f"/console/runs/{execution.id}",
        )
    )
    for attempt in rows.attempts:
        if attempt.id in seen:
            continue
        seen.add(attempt.id)
        attempts.append(
            RunAttempt(
                id=str(attempt.id),
                status=str(attempt.status),
                started_at=_aware(cast(datetime | None, attempt.start_time)),
                ended_at=_aware(cast(datetime | None, attempt.end_time)),
                estimated_cost=float(attempt.estimated_cost)
                if attempt.estimated_cost is not None
                else None,
                relation="retried"
                if attempt.id == execution.retry_of_execution_id
                else "retry",
                href=f"/console/runs/{attempt.id}",
            )
        )

    from preloop.models.crud import crud_review_publication_receipt

    receipts = crud_review_publication_receipt.list_for_execution(
        db, account_id=current_user.account_id, execution_id=execution_id
    )
    publications = [
        RunPublication(
            provider=receipt.provider,
            repository=receipt.repository,
            pull_request=receipt.pull_request,
            review_action=receipt.review_action,
            at=_aware(getattr(receipt, "created_at", None)),
        )
        for receipt in receipts
    ]

    links = [
        CaseLink(
            kind="flow",
            id=str(flow.id),
            label=str(flow.name),
            href=f"/console/flows/{flow.id}",
        )
    ]
    model_id = getattr(flow, "ai_model_id", None)
    if model_id:
        links.append(
            CaseLink(
                kind="model",
                id=str(model_id),
                label=getattr(flow, "ai_model_name", None) or "Model",
                href=f"/console/models/{model_id}",
            )
        )
    if owner_id and owner:
        links.append(
            CaseLink(
                kind="person",
                id=str(owner_id),
                label=owner,
                href=f"/console/people/{owner_id}",
            )
        )

    terminal = str(execution.status).upper() in {
        "SUCCEEDED",
        "FAILED",
        "CANCELLED",
        "STOPPED",
        "TIMEOUT",
    }
    may_execute = _may(db, current_user, "execute_flows")
    return RunCase(
        id=str(execution.id),
        status=str(execution.status),
        flow_id=str(flow.id),
        flow_name=str(flow.name),
        owner=owner,
        owner_hidden=owner_hidden,
        started_at=_aware(cast(datetime | None, execution.start_time)),
        ended_at=_aware(cast(datetime | None, execution.end_time)),
        failure_category=cast(str | None, execution.failure_category),
        attempts=attempts,
        cost=_run_cost(db, rows),
        publications=publications,
        publication_verified=bool(publications),
        can_retry=may_execute and terminal,
        can_stop=may_execute and not terminal and execution.stop_requested_at is None,
        links=links,
        record=_record(
            db,
            current_user,
            kind="run",
            subject_id=execution_id,
            record_class=CLASS_EVIDENCE,
        ),
    )


@router.get("/{kind}/{case_id}/record", response_model=CaseRecord)
def read_case_record(
    kind: CaseKind,
    case_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CaseRecord:
    """Audit records of one case, with retention and explicit gaps.

    Args:
        kind: ``approval`` or ``run``.
        case_id: The request or run id.
        current_user: The caller.
        db: Database session.

    Returns:
        The record. ``missing`` is true when nothing names the case.

    Raises:
        HTTPException: 403 without the case's read permission, 404 when the
            case is missing or hidden from the caller.
    """
    if kind == "approval":
        _check_approval_permission(
            "view_approvals", request_id=case_id, current_user=current_user, db=db
        )
        row = crud_work_case.approval(
            db, account_id=current_user.account_id, request_id=case_id
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Approval request not found")
        _check_consent_binding(db, current_user, row)
        return _record(
            db,
            current_user,
            kind="approval",
            subject_id=row.id,
            correlation_id=row.correlation_id,
            record_class=CLASS_APPROVALS,
        )
    if not _may(db, current_user, "view_flows"):
        raise HTTPException(status_code=403, detail="Permission denied")
    ensure_execution_visible(db, current_user, case_id)
    rows = crud_work_case.run(
        db, account_id=current_user.account_id, execution_id=case_id
    )
    if rows is None:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    return _record(
        db,
        current_user,
        kind="run",
        subject_id=case_id,
        record_class=CLASS_EVIDENCE,
    )

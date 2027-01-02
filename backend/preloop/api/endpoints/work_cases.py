"""Approval and run cases for the console.

One read per case joins what already exists about a held call or a flow run:
who asked, which rule held it, who may decide and how they voted, what ran,
what it cost and which audit records name it. Each part says when it is
missing instead of guessing, and names only people the caller may read.

Routes:

* ``GET /cases/approval/{request_id}``: the approval case.
* ``GET /cases/run/{execution_id}``: the run case.
* ``GET /cases/session/{session_id}``: who asked, the rules evaluated, the
  result, the cost and the record of one session or hosted thread.
* ``GET /cases/{kind}/{case_id}/record``: the audit records of a case, with
  retention. Records older than the retention window keep their id and time
  but not their payload.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional, cast

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import (
    key_has_decision_scope,
    requester_denial,
)
from preloop.api.endpoints import console_rules
from preloop.api.endpoints.approval_requests import (
    _check_approval_permission,
    _require_approval_permission,
    check_global_approval_permission,
)
from preloop.api.managed_credentials import (
    is_managed_execution_credential,
    is_runtime_key,
)
from preloop.models import models
from preloop.models.crud import (
    access_request,
    crud_account,
    crud_approval_request,
    crud_work_case,
)
from preloop.models.crud.approval_request import local_prompt_outcome, seeds_rule
from preloop.models.crud.console_inbox import InboxAccess, request_askers, rule_text
from preloop.models.crud.flow_execution import STOPPABLE_RUN_STATES
from preloop.models.crud.work_case import DECISION_EVIDENCE_VERSION, RECORD_LIMIT
from preloop.models.db.session import get_db_session
from preloop.models.models.user import User
from preloop.models.schemas.flow_execution import ExecutionRetryKind
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.route_fields import RouteFields
from preloop.schemas.session_reader import SessionSubscription
from preloop.services.console_groups import build_run_filter
from preloop.services.approval_window import asked_locally_on_expiry
from preloop.services.local_prompt_run import local_run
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
from preloop.services import human_items, work_selection
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cases", tags=["work_cases"])

CaseKind = Literal["approval", "run"]
RecordKind = Literal["approval", "run", "session"]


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


class ApprovalRouting(RouteFields):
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

    state: Literal[
        "waiting", "awaiting_poll", "running", "received", "missing", "not_run"
    ] = Field(
        description=(
            "awaiting_poll: approved, and the call runs when its agent asks again."
        )
    )
    status: Optional[str] = None
    summary: Optional[str] = None
    ran_at: Optional[datetime] = Field(
        default=None,
        description="Set when the audit log, not the tool's own result, says so.",
    )


class RuleDraft(BaseModel):
    """Match fields for a new rule. Names only, never values."""

    tool_name: str
    server_name: Optional[str] = None
    fields: list[str] = Field(default_factory=list)
    propose_only: bool = False
    # The call can no longer seed a rule; the link opens a blank one for its tool.
    blank: bool = False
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


class RunApprovalEvidence(BaseModel):
    """A recorded gate and its call, without private rule or decision payloads."""

    approval_id: str
    tool_name: str
    called_at: datetime
    requested_at: datetime
    resolved_at: datetime | None = None
    approvers: list[str] = Field(default_factory=list)
    rule: Literal["matched", "default", "hook", "error", "unavailable"] = "unavailable"
    source: Literal["decision", "request"] | None = None
    status: Literal["pending", "approved", "declined", "expired", "cancelled"]
    scope: Literal["once", "session", "always"] | None = None
    automatic: Literal["ai", "timeout", "unreviewed"] | None = None
    wait_seconds: int | None = None
    deadline_passed: bool = False
    enforcement: Literal["allowed", "denied", "held", "timed_out"] | None = None
    outcome: Literal["succeeded", "failed", "refused", "cancelled"] | None = None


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
    evidence: list[RunApprovalEvidence] = Field(
        default_factory=list,
        description=(
            "Up to five linked calls from the latest 50 eligible tool requests. "
            "An empty list means no verified evidence is available to this reader. "
            "It cannot establish that no approval was required."
        ),
    )
    attempts: list[RunAttempt] = Field(default_factory=list)
    cost: Optional[RunCost] = Field(description="Null without view_cost.")
    publications: list[RunPublication] = Field(default_factory=list)
    publication_verified: bool = False
    can_retry: bool = False
    retry_kind: ExecutionRetryKind | None = None
    can_stop: bool = False
    links: list[CaseLink] = Field(default_factory=list)
    record: CaseRecord


def _name(user: Any) -> str:
    """A person's display name."""
    return member_name(user, fallback="A member")


def _may(db: Session, user: User, permission: str) -> bool:
    """Soft check: the caller holds ``permission`` and the account allows it."""
    try:
        ensure_permission_in_oss(db, user, permission)
    except HTTPException:
        return False
    return (
        user_holds_permission(db, user, permission)
        and authorize(
            AuthorizationContext(db=db, user=user, account_id=user.account_id),
            permission,
        ).allowed
    )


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
    kind: RecordKind,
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
        if kind == "run"
        # A hosted thread filters by its conversation; a runtime session is
        # found by its id in the record search.
        else f"/console/audit?conversation_id={correlation_id}&range=all"
        if correlation_id
        else f"/console/audit?q={subject_id}&range=all"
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
        rule_text(row.rule_context) or row.rule_context.get("explanation")
    ):
        rule, source = row.rule_context, "current"
    else:
        return ApprovalRuleFacts(source="missing")
    return ApprovalRuleFacts(
        source=source,
        rule_name=rule.get("rule_name") or rule_text(row.rule_context),
        expression=rule.get("expression"),
        explanation=rule.get("explanation"),
        rule_id=str(rule["rule_id"]) if rule.get("rule_id") else None,
    )


def _receipt(db: Session, user: User, row: Any) -> ApprovalReceipt:
    """Approval alone does not prove the tool ran: read the correlated result.

    A caller that waits for the decision gets the result itself, so nothing is
    stored on the request. The audit log then has the call. That record is only
    for a reader of the audit log.
    """
    if row.status == "expired" and asked_locally_on_expiry(row.rule_context):
        # Claude Code asked the same question itself, so an approval nobody
        # answered here does not say whether the call ran.
        run = local_run(row.rule_context)
        if run is None:
            return ApprovalReceipt(state="missing")
        return ApprovalReceipt(state="received", status=run["status"], ran_at=run["at"])
    if row.status in {"declined", "expired", "cancelled"} or row.did_not_run:
        return ApprovalReceipt(state="not_run")
    if row.status == "pending":
        return ApprovalReceipt(state="waiting")
    if row.awaiting_poll:
        return ApprovalReceipt(state="awaiting_poll")
    result = row.tool_result if isinstance(row.tool_result, dict) else None
    if result and result.get("_executing"):
        return ApprovalReceipt(state="running")
    polled = (row.rule_context or {}).get("mcp_execution") == "poll"
    if not result or polled:
        call = (
            crud_work_case.approved_call(db, account_id=user.account_id, request=row)
            if _may(db, user, "view_audit_logs")
            else None
        )
        if call is not None:
            return ApprovalReceipt(
                state="received", status=call.status, ran_at=_aware(call.timestamp)
            )
        if not result:
            return ApprovalReceipt(state="missing")
        # The stored answer of a polled call is the tool's own. It holds no
        # status, and its text is not for a reader without the audit log.
        ended = (
            "failed"
            if "_error" in result
            else "upstream_error"
            if result.get("is_error") or result.get("isError")
            else "executed"
        )
        return ApprovalReceipt(state="received", status=ended)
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
    # Nobody answered and the default was applied: a person may still answer.
    overrulable = human_items.is_overrulable_default(row)
    if row.status != "pending" and not overrulable:
        return "This request is already decided."
    if row.decided_by_ai:
        return "This request was decided automatically."
    expiry = _aware(row.expires_at)
    if expiry is not None and expiry <= datetime.now(timezone.utc) and not overrulable:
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
    from preloop.services.approval_attribution import notification_caller, shared_caller

    caller = (
        notification_caller(
            row.managed_agent_name, None if requester_hidden else requester_name
        )
        if requester_id
        else shared_caller(row.managed_agent_name)
    )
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
                label=caller or "Agent",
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

    if (
        not row.item_kind
        and row.tool_name not in ("ask_user", "owner_consent")
        and not owner_consent.has_binding(db, approval_id=row.id)
    ):
        manage_rules = console_rules.may_write_case_rule(db, current_user, row)
        suggest = console_rules.may(
            db, current_user, "view_approvals"
        ) and console_rules.may(db, current_user, "decide_approvals")
        blank = not seeds_rule(row)
        # A suggestion repeats a decision. Without one there is nothing to propose.
        if manage_rules or (suggest and not blank):
            args = row.tool_args if isinstance(row.tool_args, dict) else {}
            draft = RuleDraft(
                tool_name=row.tool_name,
                server_name=row.server_name,
                propose_only=not manage_rules,
                fields=sorted(key for key in args if not str(key).startswith("_"))[:20]
                if manage_rules and not blank
                else [],
                blank=blank,
                href=f"/console/rule-editor?{'tool_of' if blank else 'from_approval'}"
                f"={row.id}",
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
        # The same name as the Inbox row, also when the request stored only ids.
        agent_name=(caller or "").strip()
        or request_askers(
            db,
            current_user,
            InboxAccess(
                view_agents=_may(db, current_user, "view_agents"),
                view_flows=_may(db, current_user, "view_flows"),
            ),
            [row],
        ).get(row.id),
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
        receipt=_receipt(db, current_user, row),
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


def _run_approval_evidence(
    db: Session, user: User, execution: models.FlowExecution
) -> list[RunApprovalEvidence]:
    """Project linked, readable tool approvals and recorded outcomes.

    Args:
        db: Database session.
        user: Reader admitted to the run.
        execution: The exact attempt being displayed.

    Returns:
        Recent verified calls only. Private consents confer no general approval
        access and are excluded by the request visibility predicate.
    """
    if is_runtime_key(getattr(user, "_auth_api_key", None)):
        return []
    try:
        check_global_approval_permission("view_approvals", current_user=user, db=db)
    except HTTPException as error:
        if error.status_code not in (401, 403, 404):
            raise
        return []

    if not _may(db, user, "view_runtime_sessions"):
        return []
    evidence: list[RunApprovalEvidence] = []
    for row in crud_work_case.run_approvals(
        db,
        account_id=user.account_id,
        execution=execution,
        owner_id=own_work_user_id(db, user),
    ):
        item = RunApprovalEvidence(
            approval_id=str(row.id),
            tool_name=row.tool_name,
            called_at=row.called_at,
            requested_at=row.requested_at,
            resolved_at=row.resolved_at,
            status=row.status,
        )
        if row.automatic and row.status == "approved":
            item.automatic = "timeout" if row.timed_out else "unreviewed"
        elif row.decided_by_ai and row.status in ("approved", "declined"):
            item.automatic = "ai"
        # Request context is the creation-time gate. It cannot replace a
        # missing or unreadable decision snapshot on a decided request.
        if type(row.version) is int and row.version == DECISION_EVIDENCE_VERSION:
            source, action = row.decision_source, row.decision_action
            item.source = "decision"
        elif row.evidence_type in (None, "null") and row.status == "pending":
            source, action = row.request_source, row.request_action
            item.source = "request"
        else:
            source = action = None
        if action == "require_approval":
            if source in ("tool_access_rule", "subject_scoped_rule"):
                item.rule = "matched"
            elif source in ("tool_default_workflow", "unknown_tools_default"):
                item.rule = "default"
            elif source == "agent_permission_hook":
                item.rule = "hook"
            elif source == "rule_evaluation_error":
                item.rule = "error"
        if item.rule == "unavailable":
            item.source = None
        if (
            row.status == "approved"
            and not item.automatic
            and row.approval_scope in ("once", "session", "always")
        ):
            item.scope = row.approval_scope
        if row.status == "pending":
            deadline = _aware(row.expires_at)
            item.deadline_passed = deadline is not None and deadline <= datetime.now(
                timezone.utc
            )
        elif row.resolved_at and row.resolved_at >= row.requested_at:
            item.wait_seconds = int(
                (row.resolved_at - row.requested_at).total_seconds()
            )

        # A native permission check reports enforcement, never tool success.
        if row.native:
            if row.call_status == "timed_out":
                item.enforcement = "timed_out"
            elif row.call_status == "approved" and row.decision == "allow":
                item.enforcement = "allowed"
            elif row.call_status == "declined" and row.decision == "deny":
                item.enforcement = "denied"
        elif row.call_status == "pending_approval":
            item.enforcement = "held"
        elif row.call_status in ("succeeded", "failed", "refused", "cancelled"):
            item.outcome = row.call_status
        evidence.append(item)
    return evidence


class TrailLink(BaseModel):
    """One visible execution at the other end of a recorded edge."""

    id: uuid.UUID
    direction: Literal["parent", "child"]
    name: str
    status: str
    at: datetime
    reason: Literal["success", "failure", "agent", "retry", "resume", "linked"]


class TrailReceipt(RunPublication):
    """An accepted review of this exact attempt, independent of tool calls."""

    id: uuid.UUID


class RunTrail(BaseModel):
    """Optional timeline evidence, independent of logs, cost and audit history."""

    id: uuid.UUID
    links: list[TrailLink]
    next_offset: int | None
    approvals: list[RunApprovalEvidence]
    receipts: list[TrailReceipt]
    receipts_shortened: bool


def _trail_link(anchor: models.FlowExecution, row: Any, *, parent: bool) -> TrailLink:
    """Describe the start using the child's snapshot and typed references."""
    if parent:
        details: Any = anchor.trigger_event_details
        details = details if isinstance(details, dict) else {}
        source = details.get("source")
        upstream = details.get("upstream")
        upstream = upstream if isinstance(upstream, dict) else {}
        upstream_id, status = upstream.get("execution_id"), upstream.get("status")
        caller, child = row, anchor
    else:
        source, upstream_id, status = row.source, row.upstream_id, row.upstream_status
        caller, child = anchor, row
    link = TrailLink(
        id=row.id,
        direction="parent" if parent else "child",
        name=row.name[:200],
        status=row.status,
        at=cast(datetime, _aware(cast(datetime, child.start_time))),
        reason="linked",
    )
    if caller.resume_execution_id == child.id:
        link.reason = "resume"
    elif child.retry_of_execution_id == caller.id:
        link.reason = "retry"
    elif source == "flow_delegation":
        link.reason = "agent"
    elif source == "flow_execution" and upstream_id == str(caller.id):
        if status == "SUCCEEDED":
            link.reason = "success"
        elif status in ("FAILED", "TIMED_OUT", "TIMEOUT", "ERROR"):
            link.reason = "failure"
    return link


TRAIL_PAGE = 50


@router.get("/run/{execution_id}/trail", response_model=RunTrail)
@require_permission("view_flows")
def read_run_trail(
    execution_id: uuid.UUID,
    offset: int = Query(0, ge=0, le=2147483647),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RunTrail:
    """Read direct relationships and exact-attempt proof for either console.

    Args:
        execution_id: Selected run.
        offset: Number of visible children already displayed.
        current_user: Authenticated reader.
        db: Database session.

    Returns:
        First-page evidence and a page of visible children.
    """
    ensure_permission_in_oss(db, current_user, "view_flows")
    if is_runtime_key(getattr(current_user, "_auth_api_key", None)):
        raise HTTPException(403, "Run trail unavailable")
    ensure_execution_visible(db, current_user, execution_id)
    account_id = current_user.account_id
    scope = build_run_filter(db, current_user, as_of=None)
    anchor = crud_work_case.trail_anchor(
        db,
        execution_id=execution_id,
        scope=scope,
    )
    if anchor is None:
        raise HTTPException(404, "Flow execution not found")

    children = crud_work_case.trail_neighbors(
        db,
        scope=scope,
        anchor=anchor,
        parents=False,
        offset=offset,
        limit=TRAIL_PAGE + 1,
    )
    trail = RunTrail(
        id=execution_id,
        links=[_trail_link(anchor, row, parent=False) for row in children[:TRAIL_PAGE]],
        next_offset=offset + TRAIL_PAGE if len(children) > TRAIL_PAGE else None,
        approvals=[],
        receipts=[],
        receipts_shortened=False,
    )
    if offset:
        return trail

    parents = crud_work_case.trail_neighbors(
        db,
        scope=scope,
        anchor=anchor,
        parents=True,
        offset=0,
        limit=3,
    )
    trail.links[:0] = [_trail_link(anchor, row, parent=True) for row in parents]
    trail.approvals = _run_approval_evidence(db, current_user, anchor)
    if (
        trail.approvals
        and scope.owner_user_id is None
        and _may(db, current_user, "view_users")
    ):
        names = crud_work_case.trail_voters(
            db,
            account_id=account_id,
            request_ids=[uuid.UUID(item.approval_id) for item in trail.approvals],
        )
        for item in trail.approvals:
            item.approvers = names.get(item.approval_id, [])
    if _may(db, current_user, "view_trackers"):
        receipts = crud_work_case.trail_receipts(
            db,
            account_id=account_id,
            execution_id=execution_id,
            limit=TRAIL_PAGE + 1,
        )
        trail.receipts_shortened = len(receipts) > TRAIL_PAGE
        trail.receipts = [
            TrailReceipt(
                id=row.id,
                provider=row.provider,
                repository=row.repository,
                pull_request=row.pull_request,
                review_action=row.review_action,
                at=_aware(row.created_at),
            )
            for row in receipts[:TRAIL_PAGE]
        ]
    return trail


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
    scope = build_run_filter(db, current_user, as_of=None)
    rows = crud_work_case.run(
        db,
        account_id=current_user.account_id,
        execution_id=execution_id,
        scope=scope,
    )
    if rows is None or (
        scope.visible_flow_ids is not None
        and rows.flow.id not in scope.visible_flow_ids
    ):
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

    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    attempts: list[RunAttempt] = []
    seen = {execution.id}
    attempts.append(
        RunAttempt(
            id=str(execution.id),
            status=str(execution.status),
            started_at=_aware(cast(datetime | None, execution.start_time)),
            ended_at=_aware(cast(datetime | None, execution.end_time)),
            estimated_cost=float(execution.estimated_cost)
            if cost_visible and execution.estimated_cost is not None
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
                if cost_visible and attempt.estimated_cost is not None
                else None,
                relation="retried"
                if attempt.id == execution.retry_of_execution_id
                else "retry",
                href=f"/console/runs/{attempt.id}",
            )
        )

    from preloop.models.crud import crud_review_publication_receipt

    receipts = []
    if not is_runtime_key(getattr(current_user, "_auth_api_key", None)) and _may(
        db, current_user, "view_trackers"
    ):
        receipts = crud_review_publication_receipt.list_for_execution(
            db, account_id=current_user.account_id, execution_id=execution_id
        )
    if any(row.execution_id != execution_id for row in receipts):
        from preloop.models.crud import crud_flow_execution

        allowed = crud_flow_execution.visible_references(
            db, scope=scope, ids={row.execution_id for row in receipts}
        )
        receipts = [row for row in receipts if row.execution_id in allowed]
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

    evidence = _run_approval_evidence(db, current_user, execution)
    links.extend(
        CaseLink(
            kind="approval",
            id=item.approval_id,
            label=f"Approval for {item.tool_name}",
            href=f"/console/approvals/{item.approval_id}",
        )
        for item in evidence
    )
    may_execute = work_selection.holds_permission(db, current_user, "execute_flows")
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
        evidence=evidence,
        cost=_run_cost(db, rows) if cost_visible else None,
        publications=publications,
        publication_verified=bool(publications),
        retry_kind=cast(ExecutionRetryKind | None, execution.retry_kind),
        can_retry=may_execute
        and execution.status in work_selection.TERMINAL
        and flow.retired_at is None
        and (flow.git_clone_config or {}).get("publication_mode") != "read_only"
        and (
            execution.retry_kind == "ordinary"
            or (execution.retry_kind == "manual_repair" and flow.is_enabled)
        ),
        can_stop=may_execute
        and execution.status in STOPPABLE_RUN_STATES
        and execution.stop_requested_at is None,
        links=links,
        record=_record(
            db,
            current_user,
            kind="run",
            subject_id=execution_id,
            record_class=CLASS_EVIDENCE,
        ),
    )


class SessionAskedBy(BaseModel):
    """Who started the session, through which connection and sign-in."""

    person: Optional[str] = None
    person_hidden: bool = False
    connection: Optional[str] = None
    sign_in: Optional[str] = None
    missing: bool = False


class SessionRuleRow(BaseModel):
    """One held call raised in the session."""

    id: str
    tool_name: str
    server_name: Optional[str] = None
    rule_name: Optional[str] = None
    status: str
    did_not_run: bool = False
    awaiting_poll: bool = False
    #: The agent asked again at its own prompt after nobody answered: ``ran``
    #: when it reported the call, ``unknown`` when it did not.
    local_prompt: Optional[Literal["ran", "unknown"]] = None
    #: Still undecided, but the agent has gone and the call cannot run.
    agent_gone: bool = False
    requested_at: Optional[datetime] = None
    href: str


class SessionRules(BaseModel):
    """Rules evaluated in the session: the held calls and how they ended.

    ``pending`` counts the calls an agent waits for, ``agent_gone`` the
    undecided calls whose agent has gone.
    """

    total: int = 0
    pending: int = 0
    agent_gone: int = 0
    approved: int = 0
    declined: int = 0
    other: int = 0
    rows: list[SessionRuleRow] = Field(default_factory=list)
    can_open: bool = False
    href: Optional[str] = None


class SessionResult(BaseModel):
    """How the session stands or ended, with the stored summary."""

    state: str
    ended_at: Optional[datetime] = None
    stop_reason: Optional[str] = None
    summary: Optional[str] = None
    #: Why the latest attempt wrote no summary. It can stand beside an older
    #: summary, which stays.
    summary_failure_reason: Optional[str] = None
    #: Set only without a summary, while the account has summaries off.
    summaries_off_since: Optional[datetime] = None
    summaries_off_reason: Optional[str] = None
    run_status: Optional[str] = None
    run_href: Optional[str] = None


class SessionCost(BaseModel):
    """Estimated spend with its unit and how much of it was priced."""

    visible: bool = True
    estimated_cost: Optional[float] = None
    currency: str = "USD"
    requests: int = 0
    unpriced_requests: int = 0
    #: Requests that ended in an error, whatever they cost.
    failed_requests: int = 0
    subscription: Optional[SessionSubscription] = None
    metered: bool = False
    # Preloop's own requests about the session, in USD; not in estimated_cost.
    internal_cost: Optional[float] = None
    spend_href: Optional[str] = None


class SessionCase(BaseModel):
    """The "In this case" blocks of a session or hosted thread."""

    kind: Literal["session"] = "session"
    id: str
    asked_by: SessionAskedBy
    rules: SessionRules
    result: SessionResult
    cost: SessionCost
    record: CaseRecord


_SOURCE_LABELS = {
    "agent_control": "Agent Control",
    "claude_code": "Claude Code",
    "codex": "Codex",
    "flow_execution": "Hosted flow",
    "gateway": "Model gateway",
    "mcp": "MCP",
}

_PRINCIPAL_LABELS = {
    "managed_agent": "Agent sign-in",
    "api_key": "API key",
    "ci_principal": "CI identity",
    "flow_execution": "Flow run credential",
    "user": "Person sign-in",
}


def _label(value: Optional[str], labels: dict[str, str]) -> Optional[str]:
    """A known label, or the raw slug made readable; None when absent."""
    if not value:
        return None
    return labels.get(value) or value.replace("_", " ").strip().capitalize()[:64]


def _started_by(db: Session, user: User, runtime: Any) -> Optional[str]:
    """The run a recorded session belongs to, when this caller may read it.

    Args:
        db: Database session.
        user: The caller.
        runtime: The runtime session, or None for a thread without one.

    Returns:
        The execution id, or None when no run started the session or the run
        is hidden from the caller.
    """
    if getattr(runtime, "session_source_type", None) != "flow_execution":
        return None
    try:
        execution_id = uuid.UUID(str(runtime.session_source_id))
        if not _may(db, user, "view_flows"):
            return None
        ensure_execution_visible(db, user, execution_id)
    except (ValueError, HTTPException):
        return None
    return str(execution_id)


@router.get("/session/{session_id}", response_model=SessionCase)
@require_permission("view_runtime_sessions")
def read_session_case(
    session_id: str,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionCase:
    """Read the "In this case" blocks of one session or hosted thread.

    The session is resolved under the caller's reader scope first, so a
    session the caller cannot read is a 404 here exactly as in the reader.
    Each block says what is missing instead of guessing: people outside the
    own-work rule are hidden, held calls need ``view_approvals`` to be named,
    spend needs ``view_cost`` and records need ``view_audit_logs``.

    Args:
        session_id: A runtime session id or a ``thread-`` alias.
        current_user: The caller.
        db: Database session.

    Returns:
        The session case.

    Raises:
        HTTPException: 404 when the session is missing or hidden.
    """
    from preloop.models.crud import (
        crud_runtime_session,
        crud_session_summary_setting,
        flow_conversation,
    )
    from preloop.services import session_reader
    from preloop.services.runtime_session_summary import off_reason_text

    if len(session_id) > 64:
        raise HTTPException(404, "Session not found")
    scope = session_reader.reader_scope(db, current_user)
    row, hosted_usage = session_reader.resolve_with_usage(
        db, current_user, session_id, scope=scope
    )
    account_id = current_user.account_id
    visible = _naming(db, current_user)

    runtime = (
        crud_runtime_session.get_account_session(
            db,
            account_id=str(account_id),
            runtime_session_id=str(row.runtime_session_id),
        )
        if row.runtime_session_id
        else None
    )
    conversation = (
        flow_conversation.get(db, uuid.UUID(str(row.conversation_id)), account_id)
        if row.conversation_id
        else None
    )

    person_id: Any = None
    if conversation is not None:
        person_id = conversation.owner_user_id
    elif row.agent_id:
        person_id = crud_work_case.agent_owner(
            db, account_id=account_id, agent_id=row.agent_id
        )
    person_hidden = bool(person_id) and not visible(person_id)
    person = None
    if person_id and not person_hidden:
        found = crud_work_case.users(
            db, account_id=account_id, user_ids=[person_id]
        ).get(str(person_id))
        person = _name(found) if found else None
    if conversation is not None:
        connection: Optional[str] = "Hosted flow"
        sign_in: Optional[str] = "Console sign-in"
    else:
        connection = _label(
            getattr(runtime, "session_source_type", None) or row.source,
            _SOURCE_LABELS,
        )
        sign_in = _label(
            getattr(runtime, "runtime_principal_type", None), _PRINCIPAL_LABELS
        )
    asked_by = SessionAskedBy(
        person=person,
        person_hidden=person_hidden,
        connection=connection,
        sign_in=sign_in,
        missing=not (person or person_hidden or connection or sign_in),
    )

    held = crud_work_case.session_approvals(
        db,
        viewer_id=None
        if is_managed_execution_credential(current_user)
        else current_user.id,
        account_id=account_id,
        runtime_session_id=row.runtime_session_id,
        execution_id=row.execution_id if conversation is not None else None,
    )
    counts = held.counts
    may_approvals = _may(db, current_user, "view_approvals")
    rules = SessionRules(
        total=sum(counts.values()),
        pending=counts.get("pending", 0) - held.agent_gone,
        agent_gone=held.agent_gone,
        approved=counts.get("approved", 0),
        declined=counts.get("declined", 0) + counts.get("denied", 0),
        can_open=may_approvals,
    )
    rules.other = (
        rules.total - rules.pending - rules.agent_gone - rules.approved - rules.declined
    )
    if may_approvals:
        states = crud_approval_request.call_states(db, held.rows)
        for item in held.rows:
            did_not_run, awaiting_poll = states.get(item.id, (False, False))
            context = item.rule_context if isinstance(item.rule_context, dict) else {}
            rule_name = context.get("rule_name")
            rules.rows.append(
                SessionRuleRow(
                    id=str(item.id),
                    tool_name=str(item.tool_name)[:120],
                    server_name=item.server_name,
                    rule_name=str(rule_name)[:120] if rule_name else None,
                    status=str(item.status),
                    did_not_run=did_not_run,
                    awaiting_poll=awaiting_poll,
                    local_prompt=local_prompt_outcome(item),
                    agent_gone=item.status == "pending"
                    and item.item_kind is None
                    and bool(context.get("caller_stopped_at")),
                    requested_at=_aware(item.requested_at),
                    href=f"/console/approvals/{item.id}",
                )
            )
        if rules.total:
            rules.href = "/console/inbox?tab=decided"

    run_status = None
    run_id = row.execution_id or _started_by(db, current_user, runtime)
    if run_id:
        # Account-scoped through the run's flow; a hidden run stays unnamed.
        rows = crud_work_case.run(db, account_id=account_id, execution_id=run_id)
        if rows is not None:
            run_status = str(rows.execution.status)
    result = SessionResult(
        state=row.state,
        ended_at=_aware(getattr(runtime, "ended_at", None)),
        stop_reason=getattr(conversation, "stop_reason", None),
        summary=(getattr(runtime, "summary", None) or None),
        summary_failure_reason=getattr(runtime, "summary_failure_reason", None),
        run_status=run_status,
        run_href=f"/console/runs/{run_id}" if run_status else None,
    )
    if not result.summary:
        setting = crud_session_summary_setting.get_for_account(
            db, account_id=account_id
        )
        if setting is not None and not setting.enabled:
            result.summaries_off_since = _aware(setting.disabled_at)
            result.summaries_off_reason = off_reason_text(setting)

    if scope.costs:
        # A hosted row already includes every explicitly linked run. The
        # standalone case also supports historical, non-gateway usage.
        usage = hosted_usage or crud_work_case.session_usage(
            db,
            account_id=account_id,
            runtime_session_id=row.runtime_session_id,
        )
        cost = SessionCost(
            estimated_cost=usage.spend,
            currency=(usage.currency or "USD").upper(),
            requests=usage.requests,
            unpriced_requests=usage.requests - usage.priced,
            failed_requests=usage.failed,
            subscription=usage.subscription,
            metered=usage.requests > 0,
            internal_cost=usage.internal_spend,
            spend_href="/console/spend",
        )
    else:
        cost = SessionCost(visible=False)

    subject = row.runtime_session_id or row.conversation_id
    record = _record(
        db,
        current_user,
        kind="session",
        subject_id=uuid.UUID(str(subject)),
        correlation_id=str(row.conversation_id) if row.conversation_id else None,
        record_class=CLASS_EVIDENCE,
    )
    return SessionCase(
        id=row.id,
        asked_by=asked_by,
        rules=rules,
        result=result,
        cost=cost,
        record=record,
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

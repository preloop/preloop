"""Event payload builders and the emit calls used at each chokepoint.

One module so the shape of every v1 event is reviewable in one place, and so
a chokepoint only has to add two lines. Every function here swallows its own
errors: an unreachable receiver must never break an approval, a policy
decision or a flow run.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud.realtime_visibility import routing_savepoint
from preloop.services.event_webhooks import outbox
from preloop.services.event_webhooks.events import (
    EVENT_AGENT_DISCOVERED,
    EVENT_AGENT_NOTE_DELIVERED,
    EVENT_AGENT_NOTE_UNDELIVERABLE,
    EVENT_AGENT_NOTE_SENT,
    EVENT_AGENT_ONBOARDED,
    EVENT_APPROVAL_CREATED,
    EVENT_APPROVAL_DECIDED,
    EVENT_BUDGET_EXCEEDED,
    EVENT_BUDGET_THRESHOLD,
    EVENT_CRA_REPORTABLE_VULNERABILITY,
    EVENT_FLOW_EXECUTION_FINISHED,
    EVENT_POLICY_DENIED,
    EVENT_SESSION_ENDED,
)
from preloop.services.realtime_visibility import ordinary_session_end
from preloop.utils.approval_origin import called_tool_name

logger = logging.getLogger(__name__)

# Statuses that count as a decision. "pending" and the interim quorum states
# are not decisions and must not fire approval.decided.
DECIDED_STATUSES = frozenset({"approved", "declined", "expired", "cancelled"})

# Actor kinds reported on approval.decided. Kept as a closed set so a
# receiver can branch on it without string matching free text.
ACTOR_USER = "user"
ACTOR_AI = "ai"
ACTOR_BYPASS = "bypass"
ACTOR_SYSTEM = "system"


def _iso(value: Any) -> Optional[str]:
    """Render a timestamp as UTC ISO-8601, or None."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _str(value: Any) -> Optional[str]:
    """Stringify ids without turning None into "None"."""
    return None if value is None else str(value)


# --- approvals -------------------------------------------------------------


def _approval_common(request: Any) -> dict[str, Any]:
    """Fields shared by approval.created and approval.decided.

    Tool arguments are deliberately absent: they routinely carry the payload
    the approval exists to guard, and a webhook target is not the audit log.
    The one exception is an argument that a person changed.
    """
    from preloop.services.approval_attribution import shared_caller

    return {
        "approval_request_id": _str(getattr(request, "id", None)),
        "status": getattr(request, "status", None),
        "tool_name": getattr(request, "tool_name", None),
        "called_name": called_tool_name(
            getattr(request, "tool_name", None) or "",
            getattr(request, "tool_args", None),
            getattr(request, "rule_context", None),
        ),
        "summary": getattr(request, "summary", None),
        "approval_workflow_id": _str(getattr(request, "approval_workflow_id", None)),
        "tool_configuration_id": _str(getattr(request, "tool_configuration_id", None)),
        "execution_id": getattr(request, "execution_id", None),
        "managed_agent_id": _str(getattr(request, "managed_agent_id", None)),
        "managed_agent_name": shared_caller(
            getattr(request, "managed_agent_name", None)
        ),
        "runtime_session_id": _str(getattr(request, "runtime_session_id", None)),
        "api_key_id": _str(getattr(request, "api_key_id", None)),
        "requested_at": _iso(getattr(request, "requested_at", None)),
        "expires_at": _iso(getattr(request, "expires_at", None)),
    }


def _decision_rule(request: Any) -> Optional[dict[str, Any]]:
    """The rule or policy that asked for this approval, when one was recorded.

    Read straight off the snapshot taken at creation time, so a later edit to
    the rule cannot rewrite what the receiver is told.
    """
    context = getattr(request, "rule_context", None)
    if not isinstance(context, Mapping):
        return None
    return {
        "source": context.get("source"),
        "rule_id": _str(context.get("rule_id")),
        "rule_name": context.get("rule_name"),
        "expression": context.get("expression"),
        "priority": context.get("priority"),
    }


def _decision_actor(request: Any) -> dict[str, Any]:
    """Who decided, as a closed kind plus an id when one exists.

    An expiry has no actor; saying "system" is honest, inventing a user is
    not. A bypass is reported as a bypass rather than as an approver, because
    nobody judged the call.
    """
    status = getattr(request, "status", None)
    if getattr(request, "decided_by_ai", False):
        return {
            "kind": ACTOR_AI,
            "id": None,
            "model": getattr(request, "ai_model", None),
            "confidence": getattr(request, "ai_confidence", None),
        }
    if getattr(request, "auto_approved_reason", None) == "timeout":
        return {"kind": ACTOR_SYSTEM, "id": None, "reason": "timeout"}
    if getattr(request, "auto_approved_reason", None) == "question_default":
        return {"kind": ACTOR_SYSTEM, "id": None, "reason": "question_default"}
    if getattr(request, "auto_approved_reason", None):
        return {
            "kind": ACTOR_BYPASS,
            "id": _str(getattr(request, "auto_approval_bypass_id", None)),
            "reason": getattr(request, "auto_approved_reason", None),
        }
    if status in {"expired", "cancelled"}:
        return {"kind": ACTOR_SYSTEM, "id": None}

    responses = getattr(request, "responses", None)
    if isinstance(responses, list):
        for entry in reversed(responses):
            if isinstance(entry, Mapping) and entry.get("user_id"):
                return {"kind": ACTOR_USER, "id": _str(entry.get("user_id"))}
    return {"kind": ACTOR_USER, "id": None}


def approval_created_data(request: Any) -> dict[str, Any]:
    """Body of ``approval.created``."""
    data = _approval_common(request)
    data["rule"] = _decision_rule(request)
    timeout_notice = getattr(request, "timeout_approval_notice", None)
    if isinstance(timeout_notice, str):
        data["timeout_approval_notice"] = timeout_notice
    return data


def approval_decided_data(request: Any) -> dict[str, Any]:
    """Body of ``approval.decided``."""
    data = _approval_common(request)
    data.update(
        {
            "decision": getattr(request, "status", None),
            "resolved_at": _iso(getattr(request, "resolved_at", None)),
            "actor": _decision_actor(request),
            "rule": _decision_rule(request),
            "comment": getattr(request, "approver_comment", None),
        }
    )
    from preloop.services.approval_edit import shown_history

    if history := shown_history(request):
        # A corrected call: what the agent sent and what was approved, with
        # the redaction of the console. Unchanged arguments stay out.
        data["arguments_version"] = len(history)
        data["argument_edits"] = history
    return data


async def emit_approval_event_async(db: Any, request: Any, event_type: str) -> None:
    """Enqueue one approval event on the caller's async session.

    Args:
        db: ``AsyncSession`` (or the sync approval adapter).
        request: The ``ApprovalRequest`` row.
        event_type: ``approval.created`` or ``approval.decided``.
    """
    try:
        request_id = getattr(request, "id", None)
        if request_id is None:
            return
        if event_type == EVENT_APPROVAL_CREATED:
            data = approval_created_data(request)
            occurred_at = getattr(request, "requested_at", None)
            natural_key = f"{EVENT_APPROVAL_CREATED}:{request_id}"
        else:
            status = getattr(request, "status", None)
            if status not in DECIDED_STATUSES:
                return
            data = approval_decided_data(request)
            occurred_at = getattr(request, "resolved_at", None)
            # Keyed on the terminal status too: a request cannot legitimately
            # move between terminal states, and if it somehow does the
            # receiver should hear about it rather than have it swallowed.
            natural_key = f"{EVENT_APPROVAL_DECIDED}:{request_id}:{status}"

        result = await outbox.enqueue_event_async(
            db,
            account_id=getattr(request, "account_id", None),
            event_type=event_type,
            data=data,
            occurred_at=occurred_at,
            natural_key=natural_key,
            subject_id=request_id,
        )
        if result.delivery_ids:
            await db.commit()
    except Exception:  # noqa: BLE001 - approvals must not fail on webhooks
        logger.warning("Failed to emit %s webhook event", event_type)


# --- policy ----------------------------------------------------------------


def policy_denied_data(
    *,
    tool_name: str,
    rule_description: Optional[str],
    condition_matched: Optional[str],
    execution_id: Any,
    user_id: Any,
    correlation_id: Optional[str],
    extra_details: Optional[Mapping[str, Any]],
) -> dict[str, Any]:
    """Body of ``policy.denied``.

    Tool arguments are not included, for the same reason as approvals: the
    denied call's arguments are often exactly what the policy exists to keep
    out of third-party systems.
    """
    return {
        "tool_name": tool_name,
        "decision": "deny",
        "rule_description": rule_description,
        "condition_matched": condition_matched,
        "execution_id": _str(execution_id),
        "user_id": _str(user_id),
        "correlation_id": correlation_id,
        "details": dict(extra_details) if isinstance(extra_details, Mapping) else None,
    }


def emit_policy_denied(
    *,
    account_id: Any,
    tool_name: str,
    rule_description: Optional[str] = None,
    condition_matched: Optional[str] = None,
    execution_id: Any = None,
    user_id: Any = None,
    correlation_id: Optional[str] = None,
    extra_details: Optional[Mapping[str, Any]] = None,
) -> None:
    """Enqueue ``policy.denied`` on a detached session.

    The policy evaluator records a decision rather than changing state, so
    there is no caller transaction worth joining and the row is committed on
    its own. Callers that sit on the deny path should submit this via
    ``db_executor.submit_off_loop`` rather than invoking it inline.
    """
    outbox.enqueue_event_detached(
        account_id=account_id,
        event_type=EVENT_POLICY_DENIED,
        data=policy_denied_data(
            tool_name=tool_name,
            rule_description=rule_description,
            condition_matched=condition_matched,
            execution_id=execution_id,
            user_id=user_id,
            correlation_id=correlation_id,
            extra_details=extra_details,
        ),
    )


# --- runtime sessions ------------------------------------------------------


def session_ended_data(session: Any, *, reason: str) -> dict[str, Any]:
    """Body of ``session.ended``."""
    started_at = getattr(session, "started_at", None)
    ended_at = getattr(session, "ended_at", None)
    duration = None
    if isinstance(started_at, datetime) and isinstance(ended_at, datetime):
        start = started_at.replace(tzinfo=None)
        end = ended_at.replace(tzinfo=None)
        duration = max(0, int((end - start).total_seconds()))
    return {
        "runtime_session_id": _str(getattr(session, "id", None)),
        "reason": reason,
        "session_source_type": getattr(session, "session_source_type", None),
        "session_source_id": getattr(session, "session_source_id", None),
        "runtime_principal_type": getattr(session, "runtime_principal_type", None),
        "runtime_principal_id": getattr(session, "runtime_principal_id", None),
        "runtime_principal_name": getattr(session, "runtime_principal_name", None),
        "started_at": _iso(started_at),
        "ended_at": _iso(ended_at),
        "duration_seconds": duration,
    }


def emit_session_ended(db: Any, session: Any, *, reason: str) -> None:
    """Enqueue ``session.ended`` in the caller's transaction.

    Args:
        db: The sync session that just stamped ``ended_at``.
        session: The ``RuntimeSession`` row.
        reason: Why it ended (``operator``, ``idle``, ``execution_finished``).
    """
    session_id = getattr(session, "id", None)
    if session_id is None:
        return
    data = session_ended_data(session, reason=reason)
    try:
        # A failed routing lookup must not roll back session retirement.
        with routing_savepoint(db):
            if not ordinary_session_end(db, session.account_id, session_id, data):
                return
    except SQLAlchemyError:
        logger.warning("Session event scope unavailable")
        return
    outbox.enqueue_event(
        db,
        account_id=getattr(session, "account_id", None),
        event_type=EVENT_SESSION_ENDED,
        data=data,
        occurred_at=getattr(session, "ended_at", None),
        natural_key=f"{EVENT_SESSION_ENDED}:{session_id}",
        subject_id=session_id,
    )


# --- budgets ---------------------------------------------------------------


def budget_data(
    *,
    scope: str,
    scope_id: Any,
    period: str,
    limit_amount: Any,
    spent_amount: Any,
    threshold_percent: Optional[int],
    currency: str = "USD",
) -> dict[str, Any]:
    """Body of ``budget.threshold`` and ``budget.exceeded``."""
    try:
        percent_used = (
            round(float(spent_amount) / float(limit_amount) * 100, 2)
            if limit_amount
            else None
        )
    except (TypeError, ValueError, ZeroDivisionError):
        percent_used = None
    return {
        "scope": scope,
        "scope_id": _str(scope_id),
        "period": period,
        "currency": currency,
        "limit_amount": float(limit_amount) if limit_amount is not None else None,
        "spent_amount": float(spent_amount) if spent_amount is not None else None,
        "percent_used": percent_used,
        "threshold_percent": threshold_percent,
    }


def emit_budget_event(
    db: Any,
    *,
    account_id: Any,
    exceeded: bool,
    scope: str,
    scope_id: Any = None,
    period: str,
    limit_amount: Any,
    spent_amount: Any,
    threshold_percent: Optional[int] = None,
    currency: str = "USD",
    occurred_at: Optional[datetime] = None,
) -> outbox.EnqueueResult:
    """Enqueue a budget event in the caller's transaction.

    The natural key covers the budget and the period but not the spend, so a
    spend that keeps climbing past a limit produces one event per period
    rather than one per model call. That is the difference between a useful
    alert and a pager loop.

    Returns:
        What the outbox inserted, so callers that cannot join a later commit
        (the model gateway) can commit the row themselves.
    """
    event_type = EVENT_BUDGET_EXCEEDED if exceeded else EVENT_BUDGET_THRESHOLD
    key_parts = [
        event_type,
        _str(account_id) or "",
        scope,
        _str(scope_id) or "",
        period,
        str(limit_amount),
        str(threshold_percent or ""),
    ]
    return outbox.enqueue_event(
        db,
        account_id=account_id,
        event_type=event_type,
        data=budget_data(
            scope=scope,
            scope_id=scope_id,
            period=period,
            limit_amount=limit_amount,
            spent_amount=spent_amount,
            threshold_percent=threshold_percent,
            currency=currency,
        ),
        occurred_at=occurred_at,
        natural_key=":".join(key_parts),
        subject_id=scope_id if isinstance(scope_id, uuid.UUID) else None,
    )


# --- flow executions -------------------------------------------------------

# Receipt keys forwarded verbatim. Availability and retention facts only; the
# digest is identity metadata from the stored manifest and is not a claim
# that anything was verified on the way out (see
# docs/guide/flows/evidence-storage.md).
RECEIPT_KEYS = (
    "status",
    "transport",
    "artifact_id",
    "sha256",
    "manifest_sha256",
    "size_bytes",
    "created_at",
    "expires_at",
    "retention_hours",
    "object_lock",
    "legal_hold",
    "integrity_verified",
)


def _result_schema_valid(execution: Any) -> Optional[bool]:
    """True/False when the flow result schema was checked (#868), else None."""
    validation = getattr(execution, "result_schema_validation", None)
    if isinstance(validation, Mapping) and isinstance(validation.get("valid"), bool):
        return validation["valid"]
    return None


def flow_execution_finished_data(
    execution: Any,
    flow: Any,
    *,
    status: str,
    failure_category: Optional[str],
    db: Any = None,
) -> dict[str, Any]:
    """Body of ``flow.execution.finished``."""
    from preloop.services.review_diff import review_diff_identity

    diff = review_diff_identity(execution)
    receipt = getattr(execution, "evidence_receipt", None)
    evidence = (
        {key: receipt.get(key) for key in RECEIPT_KEYS if key in receipt}
        if isinstance(receipt, Mapping)
        else None
    )
    data = {
        "execution_id": _str(getattr(execution, "id", None)),
        "flow_id": _str(getattr(flow, "id", None)),
        "flow_name": getattr(flow, "name", None),
        "status": status,
        "failure_category": failure_category,
        "result_schema_valid": _result_schema_valid(execution),
        "diff": {"sha256": diff["sha256"]} if diff else None,
        "trigger_type": getattr(execution, "trigger_type", None),
        "started_at": _iso(getattr(execution, "start_time", None)),
        "finished_at": _iso(getattr(execution, "end_time", None)),
        "evidence_receipt": evidence,
    }

    if db is not None:
        data["platform_review"] = _platform_review(db, execution, flow)
    return data


def _platform_review(db: Any, execution: Any, flow: Any) -> Optional[dict[str, Any]]:
    """What Preloop posted on the pull request so far; null without the opt-in.

    The event is queued once per terminal status. A review posted by a later
    retry or an explicit publish call is read from the execution, not from a
    second event.
    """
    try:
        from preloop.services.platform_review import (
            platform_review_block,
            platform_review_projection,
        )

        if platform_review_block(getattr(flow, "git_clone_config", None)) is None:
            return None
        return platform_review_projection(db, execution, flow=flow)
    except Exception:
        return None


def emit_flow_execution_finished(
    db: Any,
    execution: Any,
    flow: Any,
    *,
    status: str,
    failure_category: Optional[str] = None,
) -> outbox.EnqueueResult | None:
    """Enqueue ``flow.execution.finished`` in the caller's transaction."""
    execution_id = getattr(execution, "id", None)
    # Both the orchestrator and the stop writer supply the persisted pair.
    if (
        execution_id is None
        or getattr(flow, "builtin_agent", None) is not False
        or not getattr(flow, "account_id", None)
        or not getattr(flow, "id", None)
        or getattr(execution, "flow_id", None) != flow.id
    ):
        return
    data = flow_execution_finished_data(
        execution, flow, status=status, failure_category=failure_category, db=db
    )
    return outbox.enqueue_event(
        db,
        account_id=getattr(flow, "account_id", None),
        event_type=EVENT_FLOW_EXECUTION_FINISHED,
        data=data,
        occurred_at=getattr(execution, "end_time", None),
        # Keyed on the terminal status: a retried execution keeps its id, and
        # a run that fails then succeeds is two facts, not one.
        natural_key=f"{EVENT_FLOW_EXECUTION_FINISHED}:{execution_id}:{status}",
        subject_id=execution_id,
    )


# --- operator notes --------------------------------------------------------


def operator_note_data(
    note: Any,
    *,
    channel: Optional[str] = None,
    turn_index: Optional[int] = None,
    runtime_session_id: Optional[Any] = None,
) -> dict[str, Any]:
    """Body of ``agent.note_sent`` and ``agent.note_delivered``.

    The note text is included: unlike tool arguments, the text *is* the fact,
    and a receiver that mirrors notes into a ticket or a chat room has nothing
    without it. Everything else is identity and placement.
    """
    return {
        "note_id": getattr(note, "command_id", None),
        "managed_agent_id": _str(getattr(note, "managed_agent_id", None)),
        "runtime_session_id": _str(
            runtime_session_id
            if runtime_session_id is not None
            else getattr(note, "runtime_session_id", None)
        ),
        "text": getattr(note, "body", None),
        "author": {
            "user_id": _str(getattr(note, "created_by_user_id", None)),
            # Set instead of ``user_id`` when another agent wrote the note.
            "agent_id": _str(getattr(note, "created_by_managed_agent_id", None)),
            "display": getattr(note, "author_display", None),
            "auth_method": getattr(note, "author_auth_method", None),
        },
        "created_at": _iso(getattr(note, "created_at", None)),
        "expires_at": _iso(getattr(note, "expires_at", None)),
        "claimed_at": _iso(getattr(note, "claimed_at", None)),
        "expired_at": _iso(getattr(note, "expired_at", None)),
        "undeliverable_at": _iso(getattr(note, "undeliverable_at", None)),
        "undeliverable_reason": getattr(note, "undeliverable_reason", None),
        "delivered_at": _iso(getattr(note, "delivered_at", None)),
        "delivery_channel": channel or getattr(note, "delivery_channel", None),
        "turn_index": (
            turn_index
            if turn_index is not None
            else getattr(note, "delivered_turn_index", None)
        ),
    }


def emit_agent_note_sent(db: Any, note: Any) -> None:
    """Enqueue ``agent.note_sent`` in the caller's transaction."""
    note_id = getattr(note, "command_id", None)
    if note_id is None:
        return
    outbox.enqueue_event(
        db,
        account_id=getattr(note, "account_id", None),
        event_type=EVENT_AGENT_NOTE_SENT,
        data=operator_note_data(note),
        occurred_at=getattr(note, "created_at", None),
        natural_key=f"{EVENT_AGENT_NOTE_SENT}:{note_id}",
        subject_id=getattr(note, "id", None),
    )


def emit_agent_note_delivered(
    db: Any,
    note: Any,
    *,
    channel: str,
    turn_index: Optional[int] = None,
    runtime_session_id: Optional[Any] = None,
) -> None:
    """Enqueue ``agent.note_delivered`` in the caller's transaction.

    Keyed on the note id alone: a note is delivered once, so a repeated emit
    is the same fact and collapses into one delivery.
    """
    note_id = getattr(note, "command_id", None)
    if note_id is None:
        return
    outbox.enqueue_event(
        db,
        account_id=getattr(note, "account_id", None),
        event_type=EVENT_AGENT_NOTE_DELIVERED,
        data=operator_note_data(
            note,
            channel=channel,
            turn_index=turn_index,
            runtime_session_id=runtime_session_id,
        ),
        natural_key=f"{EVENT_AGENT_NOTE_DELIVERED}:{note_id}",
        subject_id=getattr(note, "id", None),
    )


def _reporting_block(result: Any) -> Optional[Mapping[str, Any]]:
    """Find the Article 14 block in a CRA result, whichever schema wrote it.

    Preset 006 nests it under ``vuln_scan``; preset 005 writes it at the top
    level. Anything else has no block and produces no events.
    """
    if not isinstance(result, Mapping):
        return None
    nested = result.get("vuln_scan")
    if isinstance(nested, Mapping) and isinstance(nested.get("reporting"), Mapping):
        return nested["reporting"]
    block = result.get("reporting")
    return block if isinstance(block, Mapping) else None


def cra_reportable_vulnerability_data(
    execution: Any,
    flow: Any,
    candidate: Mapping[str, Any],
    reporting: Mapping[str, Any],
) -> dict[str, Any]:
    """Body of ``cra.reportable_vulnerability``.

    Carries the deadlines the run computed rather than recomputing them, so
    the webhook and the evidence pack cannot disagree about when the clock
    stops.
    """
    affected = candidate.get("affected")
    deadlines = candidate.get("deadlines")
    return {
        "execution_id": _str(getattr(execution, "id", None)),
        "flow_id": _str(getattr(flow, "id", None)),
        "flow_name": getattr(flow, "name", None),
        "cve": candidate.get("id"),
        "actively_exploited": candidate.get("actively_exploited"),
        "exploited_evidence": candidate.get("exploited_evidence"),
        "affected": dict(affected) if isinstance(affected, Mapping) else None,
        "vex_status": candidate.get("vex_status"),
        "discovered_at": candidate.get("discovered_at"),
        "deadlines": dict(deadlines) if isinstance(deadlines, Mapping) else None,
        "status": candidate.get("status"),
        "assessment": reporting.get("assessment"),
        "kev_snapshot_date": reporting.get("kev_snapshot_date"),
        "kev_source_url": reporting.get("kev_source_url"),
        # Said in the payload, not just in the docs: a receiver automating
        # on this event is automating a notification, not a filing.
        "not_a_legal_determination": True,
        "filing_is_manufacturer_responsibility": True,
    }


def emit_cra_reportable_vulnerabilities(db: Any, execution: Any, flow: Any) -> int:
    """Enqueue one ``cra.reportable_vulnerability`` per reportable candidate.

    Idempotent on (execution, cve): a re-emitted run collapses onto the same
    deterministic event ids, so a receiver never sees the same clock twice.

    Returns:
        The number of candidates that produced an enqueue attempt.
    """
    from preloop.cra.reporting import reportable_candidates

    execution_id = getattr(execution, "id", None)
    if execution_id is None:
        return 0
    reporting = _reporting_block(getattr(execution, "result", None))
    if reporting is None:
        return 0
    emitted = 0
    for candidate in reportable_candidates(reporting):
        cve = candidate.get("id")
        if not isinstance(cve, str) or not cve.strip():
            continue
        cve = cve.strip()
        outbox.enqueue_event(
            db,
            account_id=getattr(flow, "account_id", None),
            event_type=EVENT_CRA_REPORTABLE_VULNERABILITY,
            data=cra_reportable_vulnerability_data(
                execution, flow, candidate, reporting
            ),
            # Awareness, not delivery time: the clock in the payload starts
            # here, so the envelope timestamp has to agree with it.
            occurred_at=_discovered_at(candidate)
            or getattr(execution, "end_time", None),
            natural_key=(f"{EVENT_CRA_REPORTABLE_VULNERABILITY}:{execution_id}:{cve}"),
            subject_id=execution_id,
        )
        emitted += 1
    return emitted


def _discovered_at(candidate: Mapping[str, Any]) -> Optional[datetime]:
    """Parse a candidate's discovery timestamp, or None."""
    from preloop.cra.reporting import parse_timestamp

    return parse_timestamp(candidate.get("discovered_at"))


# --- agent discovery --------------------------------------------------------


def agent_discovered_data(candidate: Any) -> dict[str, Any]:
    """Body of ``agent.discovered``.

    Built from a fixed field list on purpose: the candidate row stores salted
    hashes only, and nothing here may grow a hostname, user name, clear path
    or MCP detail.
    """
    return {
        "candidate_id": _str(getattr(candidate, "id", None)),
        "agent_kind": getattr(candidate, "agent_kind", None),
        "agent_version": getattr(candidate, "agent_version", None),
        "workstation_fingerprint": getattr(candidate, "workstation_fingerprint", None),
        "config_path_hash": getattr(candidate, "config_path_hash", None),
        "mcp_server_count": getattr(candidate, "mcp_server_count", None),
        "enrolled": bool(getattr(candidate, "reported_enrolled", False)),
        "os_family": getattr(candidate, "os_family", None),
        "status": getattr(candidate, "status", None),
        "first_seen_at": _iso(getattr(candidate, "first_seen_at", None)),
    }


def emit_agent_discovered(db: Any, candidate: Any) -> None:
    """Enqueue ``agent.discovered`` for a newly created candidate row.

    The natural key is the row id, so a retried emit for the same row is a
    no-op in the outbox. Callers only invoke this for rows the report just
    created; re-reports never reach here.
    """
    candidate_id = getattr(candidate, "id", None)
    if candidate_id is None:
        return
    outbox.enqueue_event(
        db,
        account_id=getattr(candidate, "account_id", None),
        event_type=EVENT_AGENT_DISCOVERED,
        data=agent_discovered_data(candidate),
        occurred_at=getattr(candidate, "first_seen_at", None),
        natural_key=f"{EVENT_AGENT_DISCOVERED}:{candidate_id}",
        subject_id=candidate_id,
    )


# --- agent onboarding ------------------------------------------------------

# How an onboarding relates to agents Preloop already governed. Closed set so
# a receiver can branch on it.
ONBOARDED_CREATED = "created"
ONBOARDED_RELINKED = "relinked"
ONBOARDED_MERGED = "merged"

# ``enrolled_via`` of an agent an operator registered by hand. Everything
# else was found on a workstation by discovery or a runtime session.
_CUSTOM_ENROLLED_VIA = "operator_registration"


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """Treat naive timestamps as UTC so stored values compare safely."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def agent_onboarded_outcome(
    *,
    prior_onboarding_at: Optional[datetime],
    latest_merge_at: Optional[datetime],
) -> str:
    """Classify an onboarding as created, relinked or merged.

    Args:
        prior_onboarding_at: When another enrollment of the agent was last
            validated, or ``None`` if this is its first.
        latest_merge_at: When a duplicate was last merged into the agent, or
            ``None`` if none was.

    Returns:
        ``merged`` when a duplicate was merged in since the agent was last
        onboarded, ``relinked`` when the agent was onboarded before,
        ``created`` otherwise.
    """
    prior = _aware(prior_onboarding_at)
    merged = _aware(latest_merge_at)
    if merged is not None and (prior is None or merged > prior):
        return ONBOARDED_MERGED
    if prior is not None:
        return ONBOARDED_RELINKED
    return ONBOARDED_CREATED


def agent_onboarded_data(
    agent: Any,
    enrollment: Any,
    *,
    outcome: str,
    actor_user_id: Any,
    gateway_routed: bool,
    mcp_rewritten: bool,
) -> dict[str, Any]:
    """Body of ``agent.onboarded``.

    Identity and posture only. Hostnames, OS user names, config paths, MCP
    server URLs and credentials stay out: a receiver learns that a governed
    agent appeared, not where it lives.
    """
    servers = getattr(agent, "managed_mcp_servers", None)
    return {
        "agent_id": _str(getattr(agent, "id", None)),
        "agent_name": getattr(agent, "display_name", None),
        "agent_kind": getattr(agent, "agent_kind", None),
        "source_type": (
            "custom"
            if getattr(agent, "enrolled_via", None) == _CUSTOM_ENROLLED_VIA
            else "discovered"
        ),
        "outcome": outcome,
        "enrollment_id": _str(getattr(enrollment, "id", None)),
        "owner_user_id": _str(getattr(agent, "owner_user_id", None)),
        "actor_user_id": _str(actor_user_id),
        "gateway_routed": bool(gateway_routed),
        "mcp_rewritten": bool(mcp_rewritten),
        "mcp_server_count": len(servers) if isinstance(servers, list) else 0,
    }


def emit_agent_onboarded(
    db: Any,
    agent: Any,
    enrollment: Any,
    *,
    outcome: str,
    actor_user_id: Any,
    gateway_routed: bool,
    mcp_rewritten: bool,
) -> None:
    """Enqueue ``agent.onboarded`` in the caller's transaction.

    Keyed on the enrollment alone, so a re-validation of the same enrollment
    collapses into the delivery that already exists.
    """
    enrollment_id = getattr(enrollment, "id", None)
    if enrollment_id is None:
        return
    outbox.enqueue_event(
        db,
        account_id=getattr(agent, "account_id", None),
        event_type=EVENT_AGENT_ONBOARDED,
        data=agent_onboarded_data(
            agent,
            enrollment,
            outcome=outcome,
            actor_user_id=actor_user_id,
            gateway_routed=gateway_routed,
            mcp_rewritten=mcp_rewritten,
        ),
        occurred_at=getattr(enrollment, "last_validated_at", None),
        natural_key=f"{EVENT_AGENT_ONBOARDED}:{enrollment_id}",
        subject_id=getattr(agent, "id", None),
    )


def emit_agent_note_undeliverable(db: Any, note: Any) -> None:
    """Enqueue one terminal receipt per note in the transition transaction."""
    outbox.enqueue_event(
        db,
        account_id=note.account_id,
        event_type=EVENT_AGENT_NOTE_UNDELIVERABLE,
        data=operator_note_data(note),
        occurred_at=note.undeliverable_at,
        natural_key=f"{EVENT_AGENT_NOTE_UNDELIVERABLE}:{note.command_id}",
        subject_id=note.id,
    )

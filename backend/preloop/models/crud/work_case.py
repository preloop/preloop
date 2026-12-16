"""Reads behind the console's approval and run cases.

A case joins rows that already exist: an approval request with its timeline
events and audit records, or a flow execution with its retry lineage and
audit records. Nothing here copies a payload into a new table. Every read is
bounded by the caller's account, and the record read is bounded in size.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import or_
from sqlalchemy.orm import Session, load_only
from sqlalchemy.orm.attributes import flag_modified

from ..models.approval_event import ApprovalEvent
from ..models.approval_request import ApprovalRequest
from ..models.audit_log import AuditLog
from ..models.flow import Flow
from ..models.flow_execution import FlowExecution
from ..models.tool_configuration import ApprovalWorkflow

#: Version of the ``decision_evidence`` document written by this module.
DECISION_EVIDENCE_VERSION = 1

#: Rule facts copied into the evidence. Arguments and held content are never
#: copied: the rule context is already redacted at source and these keys name
#: the rule, not the values it compared.
_RULE_KEYS = (
    "source",
    "decision",
    "rule_id",
    "rule_name",
    "expression",
    "expression_type",
    "explanation",
    "priority",
    "tool_configuration_id",
)

#: Most audit records a case shows before it says there are more.
RECORD_LIMIT = 50

#: Most attempts of one run's retry lineage a case lists.
LINEAGE_LIMIT = 20


def _uuid(value: Any) -> Optional[uuid.UUID]:
    """Parse an id, or None for a malformed one (read as missing)."""
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class RunCaseRows:
    """A run, its flow and the attempts linked by retry in both directions."""

    execution: FlowExecution
    flow: Flow
    attempts: list[FlowExecution]


class CRUDWorkCase:
    """Account-scoped reads and the one evidence write behind work cases."""

    def approval(
        self, db: Session, *, account_id: Any, request_id: Any
    ) -> Optional[ApprovalRequest]:
        """Return one approval request of the account, or None.

        Args:
            db: Database session.
            account_id: The caller's account.
            request_id: The request id; a malformed id reads as missing.

        Returns:
            The request, or None when it is missing or another account's.
        """
        request_uuid = _uuid(request_id)
        if request_uuid is None:
            return None
        return (
            db.query(ApprovalRequest)
            .filter(
                ApprovalRequest.id == request_uuid,
                ApprovalRequest.account_id == account_id,
            )
            .first()
        )

    def approval_events(
        self, db: Session, *, account_id: Any, request_id: uuid.UUID
    ) -> list[ApprovalEvent]:
        """Timeline events of one request, oldest first, within the account."""
        return (
            db.query(ApprovalEvent)
            .filter(
                ApprovalEvent.approval_request_id == request_id,
                ApprovalEvent.account_id == account_id,
            )
            .order_by(ApprovalEvent.timestamp.asc(), ApprovalEvent.id.asc())
            .all()
        )

    def workflow(
        self, db: Session, *, account_id: Any, workflow_id: Any
    ) -> Optional[ApprovalWorkflow]:
        """The approval workflow that routed a request, within the account."""
        workflow_uuid = _uuid(workflow_id)
        if workflow_uuid is None:
            return None
        return (
            db.query(ApprovalWorkflow)
            .filter(
                ApprovalWorkflow.id == workflow_uuid,
                ApprovalWorkflow.account_id == account_id,
            )
            .first()
        )

    def record_decision_evidence(
        self,
        db: Session,
        *,
        account_id: Any,
        request_id: Any,
        actor_id: Any,
        decision: str,
        channel: Optional[str],
        at: datetime,
    ) -> Optional[dict[str, Any]]:
        """Freeze the redacted rule snapshot and append this vote.

        The rule snapshot is taken on the first vote and kept, so a later
        rule edit cannot change why this request was held. Votes keep only
        actor id, decision, channel and time. Arguments are never copied.

        Args:
            db: Database session.
            account_id: The request's account.
            request_id: The decided request.
            actor_id: The person who voted.
            decision: ``approved`` or ``declined``.
            channel: Where the vote came from (console, chat, phone).
            at: When the vote was accepted.

        Returns:
            The stored evidence, or None when the request is missing.
        """
        request_uuid = _uuid(request_id)
        if request_uuid is None:
            return None
        # Lock the row: two approvers voting at once must both be kept.
        request = (
            db.query(ApprovalRequest)
            .filter(
                ApprovalRequest.id == request_uuid,
                ApprovalRequest.account_id == account_id,
            )
            .with_for_update()
            .first()
        )
        if request is None:
            return None
        current = request.decision_evidence
        evidence: dict[str, Any] = (
            dict(current)
            if isinstance(current, dict)
            and current.get("version") == DECISION_EVIDENCE_VERSION
            else {"version": DECISION_EVIDENCE_VERSION, "votes": []}
        )
        if "rule" not in evidence:
            context = (
                request.rule_context if isinstance(request.rule_context, dict) else {}
            )
            evidence["rule"] = {
                key: context[key] for key in _RULE_KEYS if context.get(key) is not None
            }
        votes = list(evidence.get("votes") or [])
        votes.append(
            {
                "actor_id": str(actor_id) if actor_id else None,
                "decision": decision,
                "channel": channel,
                "at": at.isoformat(),
            }
        )
        evidence["votes"] = votes
        evidence["status"] = request.status
        request.decision_evidence = evidence
        flag_modified(request, "decision_evidence")
        db.flush()
        return evidence

    def run(
        self, db: Session, *, account_id: Any, execution_id: Any
    ) -> Optional[RunCaseRows]:
        """Return a run of the account with its flow and retry lineage.

        Lineage follows ``retry_of_execution_id`` both ways: the attempt this
        one retried, and the attempts that retried this one. Each attempt is
        its own row, so its cost is counted once, on that row.

        Args:
            db: Database session.
            account_id: The caller's account.
            execution_id: The run id; a malformed id reads as missing.

        Returns:
            The rows, or None when the run is missing or another account's.
        """
        execution_uuid = _uuid(execution_id)
        if execution_uuid is None:
            return None
        row = (
            db.query(FlowExecution, Flow)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.flow_id,
                    FlowExecution.status,
                    FlowExecution.start_time,
                    FlowExecution.end_time,
                    FlowExecution.trigger_event_id,
                    FlowExecution.trigger_event_details,
                    FlowExecution.error_message,
                    FlowExecution.failure_category,
                    FlowExecution.model_output_summary,
                    FlowExecution.tool_calls_count,
                    FlowExecution.total_tokens,
                    FlowExecution.estimated_cost,
                    FlowExecution.retry_of_execution_id,
                    FlowExecution.parent_execution_id,
                    FlowExecution.result,
                    FlowExecution.evidence_receipt,
                    FlowExecution.stop_requested_at,
                    FlowExecution.created_at,
                )
            )
            .filter(FlowExecution.id == execution_uuid, Flow.account_id == account_id)
            .first()
        )
        if row is None:
            return None
        execution, flow = row
        related: list[Any] = [FlowExecution.retry_of_execution_id == execution.id]
        if execution.retry_of_execution_id is not None:
            related.append(FlowExecution.id == execution.retry_of_execution_id)
        attempts = (
            db.query(FlowExecution)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.status,
                    FlowExecution.start_time,
                    FlowExecution.end_time,
                    FlowExecution.estimated_cost,
                    FlowExecution.retry_of_execution_id,
                )
            )
            .filter(Flow.account_id == account_id, or_(*related))
            .order_by(FlowExecution.start_time.asc())
            .limit(LINEAGE_LIMIT)
            .all()
        )
        return RunCaseRows(execution=execution, flow=flow, attempts=attempts)

    def records(
        self,
        db: Session,
        *,
        account_id: Any,
        kind: str,
        subject_id: uuid.UUID,
        correlation_id: Optional[str] = None,
        limit: int = RECORD_LIMIT,
    ) -> list[AuditLog]:
        """Audit rows that name one case, newest first, within the account.

        An approval is named by ``details.approval_id`` (and by the
        correlation id of the call it held); a run by its resource id or
        ``details.flow_execution_id``. One row past ``limit`` is returned so a
        caller can tell there are more.

        Args:
            db: Database session.
            account_id: The caller's account.
            kind: ``approval`` or ``run``.
            subject_id: The request or run id.
            correlation_id: The held call's correlation id, when known.
            limit: Most rows to return (one more is read).

        Returns:
            Audit rows, newest first, at most ``limit + 1``.
        """
        subject = str(subject_id)
        if kind == "approval":
            names: list[Any] = [
                AuditLog.details["approval_id"].astext == subject,
                (AuditLog.resource_type.in_(("approval", "approval_request")))
                & (AuditLog.resource_id == subject),
            ]
            if correlation_id:
                names.append(
                    AuditLog.details["correlation_id"].astext == correlation_id
                )
        else:
            names = [
                (AuditLog.resource_type == "flow_execution")
                & (AuditLog.resource_id == subject),
                AuditLog.details["flow_execution_id"].astext == subject,
            ]
        return (
            db.query(AuditLog)
            .filter(AuditLog.account_id == account_id, or_(*names))
            .order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
            .limit(limit + 1)
            .all()
        )

    def users(
        self, db: Session, *, account_id: Any, user_ids: Sequence[Any]
    ) -> dict[str, Any]:
        """Users of the account by id string; ids elsewhere are dropped."""
        from ..models.user import User

        wanted = {value for value in (_uuid(item) for item in user_ids) if value}
        if not wanted:
            return {}
        rows = (
            db.query(User)
            .options(load_only(User.id, User.full_name, User.email, User.username))
            .filter(User.account_id == account_id, User.id.in_(wanted))
            .all()
        )
        return {str(user.id): user for user in rows}


crud_work_case = CRUDWorkCase()

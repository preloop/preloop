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

from sqlalchemy import (
    ColumnElement,
    Row,
    String,
    and_,
    cast,
    func,
    literal,
    literal_column,
    or_,
    select,
    union,
)
from sqlalchemy.orm import Session, load_only

from preloop.models.crud.member_display import named_users
from preloop.models import models

from ..models.approval_event import ApprovalEvent
from ..models.approval_request import ApprovalRequest
from ..models.audit_log import AuditLog
from ..models.flow import Flow
from ..models.flow_execution import FlowExecution
from ..models.tool_configuration import ApprovalWorkflow
from .flow_execution import CRUDFlowExecution, RunGroupFilter, run_visibility
from .session_supervision import _owned_sessions
from .runtime_session_turn_state import holds_agent_up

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

#: Recorded ends of a call that was let through. A call held again or refused
#: is not one of them.
ENDED_CALL = ("executed", "upstream_error", "failed", "cancelled")

#: Most held calls a session case lists under Rules evaluated.
SESSION_RULE_LIMIT = 5

#: Most attempts of one run's retry lineage a case lists.
LINEAGE_LIMIT = 20

#: Bound the candidates and the compact run summary separately.
RUN_EVIDENCE_WINDOW = 50
RUN_APPROVAL_LIMIT = 5


@dataclass(frozen=True)
class SessionApprovalRows:
    """The newest held calls of a session and the count of each status.

    ``agent_gone`` is the part of the pending count that nobody waits for.
    """

    rows: list[Any]
    counts: dict[str, int]
    agent_gone: int = 0


@dataclass(frozen=True)
class SessionUsageTotals:
    """Metered requests of a session."""

    requests: int
    priced: int
    spend: Optional[float]
    currency: Optional[str]
    subscription: Optional[dict[str, Any]] = None
    # What Preloop's own requests about the session cost, such as its summary.
    # The list of sessions leaves these out, so they are never in ``spend``.
    internal_spend: Optional[float] = None
    # Requests that ended in an error, whatever they cost.
    failed: int = 0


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


def _run_caller_scope(
    account_id: uuid.UUID, execution: FlowExecution
) -> ColumnElement[bool]:
    """Require the recorded session, principal and any key bindings to agree."""
    request = models.ApprovalRequest
    session = models.RuntimeSession
    key = models.ApiKey
    agent = models.ManagedAgent
    run_id = str(execution.id)
    details: Any = execution.trigger_event_details
    binding = details.get("_agent_control") if isinstance(details, dict) else None
    binding = binding if isinstance(binding, dict) else {}
    # A session must identify this execution or its bound managed agent.
    # The current session pointer on an agent can have moved since the run.
    session_scope = and_(
        request.managed_agent_id.is_(None),
        session.session_source_type == "flow_execution",
        session.session_source_id == run_id,
        or_(
            session.runtime_principal_type.is_(None),
            session.runtime_principal_type == "flow_execution",
        ),
        or_(
            session.runtime_principal_id.is_(None),
            session.runtime_principal_id == run_id,
        ),
    )
    if binding.get("managed_agent_id"):
        session_scope = and_(
            request.managed_agent_id == _uuid(binding["managed_agent_id"]),
            agent.account_id == account_id,
            or_(
                and_(
                    agent.session_source_type == session.runtime_principal_type,
                    agent.session_source_id == session.runtime_principal_id,
                ),
                and_(
                    session.runtime_principal_type == "managed_agent",
                    session.runtime_principal_id == cast(agent.id, String),
                ),
            ),
            session.session_source_type != "flow_execution",
        )
    scope: list[ColumnElement[bool]] = [
        session.account_id == account_id,
        session_scope,
        or_(request.api_key_id.is_(None), key.account_id == account_id),
    ]
    bound_session = execution.runtime_session_id if binding else None
    if bound_session:
        scope.append(request.runtime_session_id == _uuid(bound_session))
    principal = key.context_data["runtime_principal"]
    for field, expected in (
        (principal["type"], session.runtime_principal_type),
        (principal["id"], session.runtime_principal_id),
        (key.context_data["flow_execution_id"], run_id),
        (key.context_data["flow_id"], str(execution.flow_id)),
        (
            key.context_data["runtime_session_id"],
            cast(request.runtime_session_id, String),
        ),
        (key.context_data["managed_agent_id"], cast(request.managed_agent_id, String)),
    ):
        value = field.as_string()
        scope.append(or_(value.is_(None), value == expected))
    return and_(*scope)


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
        request: ApprovalRequest,
        *,
        actor_id: uuid.UUID | None,
        decision: str,
        channel: Optional[str],
        at: datetime,
        status: str,
    ) -> dict[str, Any]:
        """Stage evidence on the row locked and authorized by the vote transaction.

        The caller has accepted a new vote. Replace the JSON value so it is
        persisted with the response and timeline on the same commit.

        Args:
            request: The locked approval request.
            actor_id: The voter, or None for a request-specific link.
            decision: The accepted approval or decline.
            channel: Where the vote came from.
            at: When the vote was accepted.
            status: The resulting request status, including pending quorum.

        Returns:
            The redacted first rule snapshot and accepted votes.
        """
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
        evidence["status"] = status
        request.decision_evidence = evidence
        return evidence

    def trail_anchor(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        scope: RunGroupFilter,
    ) -> FlowExecution | None:
        """Read only the admitted attempt and its stored trigger and bindings."""
        fields: tuple[Any, ...] = (
            FlowExecution.id,
            FlowExecution.flow_id,
            FlowExecution.start_time,
            FlowExecution.trigger_event_details,
            FlowExecution.parent_execution_id,
            FlowExecution.retry_of_execution_id,
            FlowExecution.resume_execution_id,
        )
        query = (
            select(FlowExecution)
            .join(Flow)
            .options(load_only(*fields))
            .where(
                *run_visibility(scope),
                FlowExecution.id == execution_id,
            )
        )
        return db.scalar(query)

    def trail_neighbors(
        self,
        db: Session,
        *,
        scope: RunGroupFilter,
        anchor: FlowExecution,
        parents: bool,
        offset: int,
        limit: int,
    ) -> list[Row[Any]]:
        """Page visible immediate edges using the indexed execution references.

        The parked run points forward. Retries and delegated runs point back.
        A root or batch identifier never establishes a direct relationship.
        """
        run = FlowExecution
        details = run.trigger_event_details
        if parents:
            links = [run.resume_execution_id == anchor.id]
            for previous in (anchor.parent_execution_id, anchor.retry_of_execution_id):
                if previous is not None:
                    links.append(run.id == previous)
        else:
            links = [
                run.parent_execution_id == anchor.id,
                run.retry_of_execution_id == anchor.id,
            ]
            if anchor.resume_execution_id is not None:
                links.append(run.id == anchor.resume_execution_id)
        query = (
            select(
                run.id,
                run.status,
                run.start_time,
                Flow.name,
                run.resume_execution_id,
                run.retry_of_execution_id,
                details["source"].astext.label("source"),
                details["upstream"]["execution_id"].astext.label("upstream_id"),
                details["upstream"]["status"].astext.label("upstream_status"),
            )
            .join(Flow)
            .where(
                *run_visibility(scope),
                run.id != anchor.id,
                or_(*links),
            )
        )
        return list(
            db.execute(
                query.order_by(run.start_time, run.id).offset(offset).limit(limit)
            )
        )

    def trail_receipts(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        execution_id: uuid.UUID,
        limit: int,
    ) -> list[models.ReviewPublicationReceipt]:
        """Keep provider evidence on exactly the run that produced it."""
        receipt = models.ReviewPublicationReceipt
        return list(
            db.scalars(
                select(receipt)
                .where(
                    receipt.account_id == account_id,
                    receipt.execution_id == execution_id,
                )
                .order_by(receipt.created_at, receipt.id)
                .limit(limit)
            )
        )

    def trail_voters(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        request_ids: list[uuid.UUID],
    ) -> dict[str, list[str]]:
        """Resolve actual affirmative voters for verified requests in one batch."""
        from .member_display import member_directory
        from .owner_consent import visible_approval

        rows = db.execute(
            select(ApprovalRequest.id, ApprovalRequest.responses).where(
                ApprovalRequest.account_id == account_id,
                ApprovalRequest.id.in_(request_ids),
                visible_approval(None),
            )
        )
        voters = {
            str(row.id): [
                voter
                for vote in row.responses or []
                if isinstance(vote, dict)
                and vote.get("decision") == "approved"
                and (voter := _uuid(vote.get("user_id"))) is not None
            ]
            for row in rows
        }
        ids = {voter for values in voters.values() for voter in values}
        if not ids:
            return {}
        directory = member_directory([account_id], email=False).c
        labels = {
            user_id: name
            for user_id, name in db.execute(
                select(directory.id, directory.display_name).where(
                    directory.id.in_(ids)
                )
            )
        }
        return {
            key: [labels[voter] for voter in values if voter in labels]
            for key, values in voters.items()
        }

    def run(
        self,
        db: Session,
        *,
        account_id: Any,
        execution_id: Any,
        scope: RunGroupFilter | None = None,
    ) -> Optional[RunCaseRows]:
        """Return a run of the account with its flow and retry lineage.

        Lineage follows ``retry_of_execution_id`` both ways: the attempt this
        one retried, and the attempts that retried this one. Each attempt is
        its own row, so its cost is counted once, on that row.

        Args:
            db: Database session.
            account_id: The caller's account.
            execution_id: The run id; a malformed id reads as missing.
            scope: Apply the run reader’s resource and creator restrictions.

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
                *CRUDFlowExecution.retry_projection(),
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
                ),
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
            .filter(
                Flow.account_id == account_id,
                or_(*related),
                *(run_visibility(scope) if scope else []),
            )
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
            kind: ``approval``, ``run`` or ``session``.
            subject_id: The request, run or session id.
            correlation_id: The held call's correlation id, when known.
            limit: Most rows to return (one more is read).

        Returns:
            Audit rows, newest first, at most ``limit + 1``.
        """
        subject = str(subject_id)
        # Lookups whose index has no time suffix.
        unordered: list[Any] = []
        if kind == "approval":
            names: list[Any] = [
                AuditLog.details.op("->>")(literal_column("'approval_id'")) == subject,
                (AuditLog.resource_type.in_(("approval", "approval_request")))
                & (AuditLog.resource_id == subject),
            ]
            if correlation_id:
                names.append(
                    AuditLog.details.op("->>")(literal_column("'correlation_id'"))
                    == correlation_id
                )
        elif kind == "session":
            names = [
                (AuditLog.resource_type == "runtime_session")
                & (AuditLog.resource_id == subject),
                AuditLog.details.op("->>")(literal_column("'runtime_session_id'"))
                == subject,
            ]
            if conversation := _uuid(correlation_id) if correlation_id else None:
                # A hosted thread is also named by its conversation. Every
                # writer of that name also sets the indexed column.
                unordered.append(AuditLog.conversation_id == conversation)
                names.append(unordered[-1])
        else:
            names = [
                (AuditLog.resource_type == "flow_execution")
                & (AuditLog.resource_id == subject),
                AuditLog.details.op("->>")(literal_column("'flow_execution_id'"))
                == subject,
            ]

        # A combined OR with a small LIMIT can scan the entire time index
        # on a miss. Each identifier has its own lookup. UNION deduplicates
        # rows that name the same case in both the payload and resource.
        def matches(predicate: Any) -> Any:
            """Take at most one page per lookup before merging identifiers."""
            lookup = select(AuditLog.id, AuditLog.timestamp).where(
                AuditLog.account_id == account_id, predicate
            )
            if kind == "approval" or any(predicate is u for u in unordered):
                # The approval, correlation and conversation indexes have no
                # time suffix. Finish the equality lookup before ordering.
                hits = lookup.offset(0).subquery()
                return (
                    select(hits)
                    .order_by(hits.c.timestamp.desc(), hits.c.id.desc())
                    .limit(limit + 1)
                )
            return lookup.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc()).limit(
                limit + 1
            )

        keys = union(*(matches(predicate) for predicate in names)).subquery()
        return list(
            db.scalars(
                select(AuditLog)
                .join(keys, keys.c.id == AuditLog.id)
                .where(AuditLog.account_id == account_id)
                .order_by(keys.c.timestamp.desc(), keys.c.id.desc())
                .limit(limit + 1)
            )
        )

    def approved_call(
        self, db: Session, *, account_id: Any, request: ApprovalRequest
    ) -> Optional[Row[Any]]:
        """The recorded end of the call one request held, or None.

        The audit row names the request, or carries the correlation id of the
        held call. A correlation id shared by several requests names none of
        them, and a call that was held again or refused did not run.

        Args:
            db: Database session.
            account_id: The caller's account.
            request: An approved request of that account.

        Returns:
            ``status`` and ``timestamp`` of the newest such row, or None.
        """
        own = str(request.id)
        approval_id = AuditLog.details.op("->>")(literal_column("'approval_id'"))
        correlation = AuditLog.details.op("->>")(literal_column("'correlation_id'"))

        def rows(named: Any) -> list[Row[Any]]:
            """Finish one indexed equality lookup before reading the time."""
            return list(
                db.execute(
                    select(
                        AuditLog.action,
                        AuditLog.status,
                        AuditLog.timestamp,
                        approval_id.label("approval_id"),
                    )
                    .where(AuditLog.account_id == account_id, named)
                    .offset(0)
                )
            )

        found = rows(approval_id == own)
        if request.correlation_id:
            call = rows(correlation == request.correlation_id)
            if all(row.approval_id in (None, own) for row in call):
                found += call
        found = [
            row
            for row in found
            if row.action in ("tool_call", "approval_tool_executed")
            and row.status in ENDED_CALL
        ]
        return max(found, key=lambda row: row.timestamp, default=None)

    def users(
        self, db: Session, *, account_id: Any, user_ids: Sequence[Any]
    ) -> dict[str, Any]:
        """Users of the account by id string; ids elsewhere are dropped."""
        from ..models.user import User

        wanted = {value for value in (_uuid(item) for item in user_ids) if value}
        if not wanted:
            return {}
        rows = db.scalars(named_users([account_id]).where(User.id.in_(wanted)))
        return {str(user.id): user for user in rows}

    def run_approvals(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        execution: FlowExecution,
        owner_id: uuid.UUID | None = None,
    ) -> list[Row[Any]]:
        """Resolve recent tool approvals against this attempt's recorded calls.

        Args:
            db: Database session.
            account_id: Authorized account.
            execution: Execution admitted through the run case.
            owner_id: Restrict the underlying session to this member.

        Returns:
            At most five verified requests. Both sources use execution indexes.
            No argument, vote, rule text, summary or result body is loaded.
        """
        from preloop.models.crud.owner_consent import visible_approval

        request = models.ApprovalRequest
        session = models.RuntimeSession
        key = models.ApiKey
        agent = models.ManagedAgent
        run_id = str(execution.id)
        source = request.decision_evidence["rule"]
        # An older or hidden request must still make a gateway reference
        # ambiguous. Check the execution index before visibility and LIMIT.
        in_run = (request.account_id == account_id, request.execution_id == run_id)
        duplicates = (
            select(request.correlation_id)
            .where(*in_run, request.correlation_id.isnot(None))
            .group_by(request.correlation_id)
            .having(func.count() > 1)
        )
        # Hook request ids and gateway correlation UUIDs are distinct namespaces.
        # Both refer to calls, never to the provider's tool-call id.
        gateway_id = request.correlation_id
        eligible = (
            select(
                request.id,
                request.runtime_session_id,
                request.api_key_id,
                request.tool_name,
                request.status,
                request.requested_at,
                request.resolved_at,
                request.expires_at,
                request.approval_scope,
                request.decided_by_ai,
                request.auto_approved_reason.isnot(None).label("automatic"),
                (request.auto_approved_reason == "timeout").label("timed_out"),
                func.jsonb_typeof(request.decision_evidence).label("evidence_type"),
                request.decision_evidence["version"].label("version"),
                source["source"].astext.label("decision_source"),
                source["decision"].astext.label("decision_action"),
                request.rule_context["source"].astext.label("request_source"),
                request.rule_context["decision"].astext.label("request_action"),
                gateway_id.is_(None).label("native"),
                func.coalesce(gateway_id, cast(request.id, String)).label("reference"),
            )
            .join(session, session.id == request.runtime_session_id)
            .outerjoin(key, key.id == request.api_key_id)
            .outerjoin(agent, agent.id == request.managed_agent_id)
            .where(
                *in_run,
                _run_caller_scope(account_id, execution),
                session.id.in_(_owned_sessions(str(account_id), owner_id))
                if owner_id
                else literal(True),
                # Owner consent is a separate resource even when renamed.
                visible_approval(None),
                request.item_kind.is_(None),
                request.tool_name.notin_(("ask_user", "request_approval")),
                request.tool_name.regexp_match(r"^[A-Za-z0-9_.:-]+$"),
                or_(
                    gateway_id.is_(None),
                    and_(
                        gateway_id.regexp_match(
                            r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
                        ),
                        gateway_id.not_in(duplicates),
                    ),
                ),
            )
            .order_by(request.requested_at.desc(), request.id.desc())
            .limit(RUN_EVIDENCE_WINDOW)
            .cte("eligible")
        )

        # Count every occurrence in this attempt, before comparing attributes
        # or limiting results. Labels and timestamps cannot break a tie.
        call = models.RuntimeSessionActivity
        meta = call.metadata_
        native = meta["approval_request_id"].astext
        correlation = meta["correlation_id"].astext
        # A malformed call with both keys cannot verify either namespace,
        # but still counts as a collision for each of its references.
        calls = select(
            call.runtime_session_id,
            call.api_key_id,
            call.tool_name,
            call.status,
            call.timestamp,
            meta["decision"].astext.label("decision"),
        ).where(
            call.account_id == account_id,
            call.flow_execution_id == execution.id,
            call.activity_type == "tool_call",
        )
        origin = meta["origin"].astext
        recorded = (
            calls.add_columns(
                literal(True).label("native"),
                native.label("reference"),
                and_(origin == "native_hook", correlation.is_(None)).label("valid"),
            )
            .where(native.is_not(None))
            .union_all(
                calls.add_columns(
                    literal(False),
                    correlation,
                    and_(origin.is_(None), native.is_(None)),
                ).where(correlation.is_not(None))
            )
            .subquery()
        )
        activity = recorded.c
        candidate = eligible.c
        matches = (
            select(
                eligible,
                activity.status.label("call_status"),
                activity.timestamp.label("called_at"),
                activity.decision,
                func.count().over(partition_by=candidate.id).label("occurrences"),
                and_(
                    activity.valid,
                    activity.runtime_session_id == candidate.runtime_session_id,
                    activity.api_key_id.is_not_distinct_from(candidate.api_key_id),
                    activity.tool_name == candidate.tool_name,
                ).label("bound"),
            )
            .select_from(recorded)
            .join(
                eligible,
                and_(
                    candidate.native == activity.native,
                    candidate.reference == activity.reference,
                ),
            )
            .subquery()
        )
        return list(
            db.execute(
                select(matches)
                .where(matches.c.occurrences == 1, matches.c.bound)
                .order_by(matches.c.requested_at.desc(), matches.c.id.desc())
                .limit(RUN_APPROVAL_LIMIT)
            ).all()
        )

    def session_approvals(
        self,
        db: Session,
        *,
        account_id: Any,
        viewer_id: uuid.UUID | None,
        runtime_session_id: Any = None,
        execution_id: Any = None,
        limit: int = SESSION_RULE_LIMIT,
    ) -> SessionApprovalRows:
        """Held calls raised in one session or hosted run, newest first.

        Counts come from one grouped read; only ``limit`` rows are loaded, so
        a session with thousands of held calls stays one bounded read.

        Args:
            db: Database session.
            account_id: The caller's account.
            viewer_id: Human owner allowed to see private consent requests.
            runtime_session_id: The runtime session, when there is one.
            execution_id: The hosted run, when there is one.
            limit: Most rows to return.

        Returns:
            The newest rows and the count of each status.
        """
        session_uuid = _uuid(runtime_session_id) if runtime_session_id else None
        names: list[Any] = []
        if session_uuid is not None:
            names.append(ApprovalRequest.runtime_session_id == session_uuid)
        if execution_id:
            names.append(ApprovalRequest.execution_id == str(execution_id))
        if not names:
            return SessionApprovalRows(rows=[], counts={})
        from preloop.models.crud.owner_consent import visible_approval

        scope = (
            ApprovalRequest.account_id == account_id,
            visible_approval(viewer_id),
            or_(*names),
        )
        counted = (
            db.query(
                ApprovalRequest.status,
                func.count(ApprovalRequest.id),
                func.count(ApprovalRequest.id).filter(holds_agent_up()),
            )
            .filter(*scope)
            .group_by(ApprovalRequest.status)
            .all()
        )
        counts = {str(status): int(count) for status, count, _ in counted}
        agent_gone = sum(
            count - waiting for status, count, waiting in counted if status == "pending"
        )
        rows = (
            db.query(ApprovalRequest)
            .options(
                load_only(
                    ApprovalRequest.id,
                    ApprovalRequest.tool_name,
                    ApprovalRequest.server_name,
                    ApprovalRequest.status,
                    ApprovalRequest.requested_at,
                    ApprovalRequest.rule_context,
                    ApprovalRequest.item_kind,
                )
            )
            .filter(*scope)
            .order_by(ApprovalRequest.requested_at.desc(), ApprovalRequest.id.desc())
            .limit(limit)
            .all()
        )
        return SessionApprovalRows(rows=rows, counts=counts, agent_gone=agent_gone)

    def session_usage(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any = None,
        execution_id: Any = None,
    ) -> SessionUsageTotals:
        """Metered requests of one session: count, priced, spend and currency.

        Preloop's own requests are apart, as in the list of sessions.

        Args:
            db: Database session.
            account_id: The caller's account.
            runtime_session_id: The runtime session, when there is one.
            execution_id: The hosted run, when there is one.

        Returns:
            Totals; zero requests when nothing was metered.
        """
        from ..models.api_usage import ApiUsage
        from .api_usage import unpriced_execution_condition
        from .runtime_session import _exclude_internal_usage_condition
        from .session_collection import subscription_facts, subscription_values

        session_uuid = _uuid(runtime_session_id) if runtime_session_id else None
        execution_uuid = _uuid(execution_id) if execution_id else None
        names: list[Any] = []
        if session_uuid is not None:
            names.append(ApiUsage.runtime_session_id == session_uuid)
        if execution_uuid is not None:
            names.append(ApiUsage.flow_execution_id == execution_uuid)
        if not names:
            return SessionUsageTotals(0, 0, None, None)
        own = _exclude_internal_usage_condition()
        requests, priced, failed, covered, spend, currency, internal = (
            db.query(
                func.count(ApiUsage.id).filter(own),
                func.count(ApiUsage.id).filter(
                    own, unpriced_execution_condition().is_not(True)
                ),
                func.count(ApiUsage.id).filter(own, ApiUsage.status_code >= 400),
                func.count(ApiUsage.id).filter(
                    own, ApiUsage.cost_source == "subscription"
                ),
                func.sum(ApiUsage.estimated_cost).filter(own),
                func.max(ApiUsage.currency).filter(own),
                func.sum(ApiUsage.estimated_cost).filter(~own),
            )
            .filter(ApiUsage.account_id == account_id, or_(*names))
            .one()
        )
        return SessionUsageTotals(
            int(requests or 0),
            int(priced or 0),
            float(spend) if spend is not None else None,
            currency,
            subscription_facts(
                int(covered or 0),
                subscription_values(db, account_id, [session_uuid]).get(
                    str(session_uuid)
                )
                if covered and session_uuid is not None and execution_uuid is None
                else None,
            ),
            float(internal) if internal else None,
            int(failed or 0),
        )

    def agent_owner(self, db: Session, *, account_id: Any, agent_id: Any) -> Any:
        """The owner id of a managed agent of the account, or None."""
        from ..models.managed_agent import ManagedAgent

        agent_uuid = _uuid(agent_id)
        if agent_uuid is None:
            return None
        return (
            db.query(ManagedAgent.owner_user_id)
            .filter(
                ManagedAgent.account_id == account_id, ManagedAgent.id == agent_uuid
            )
            .scalar()
        )


crud_work_case = CRUDWorkCase()

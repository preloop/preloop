"""Resolve account event references without loading content or making auth decisions."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow, ordinary_session_id
from preloop.models.crud.owner_consent import visible_approval


def execution_scope(db: Session, execution_id: UUID) -> tuple[str, str] | None:
    """Return the owning account and flow ids without loading execution content."""
    flow, run = models.Flow, models.FlowExecution
    row: tuple[UUID, UUID] | None = (
        db.execute(
            select(flow.account_id, flow.id)
            .join(run, run.flow_id == flow.id)
            .where(run.id == execution_id, ordinary_flow())
        )
        .tuples()
        .one_or_none()
    )
    if row is None or row[0] is None:
        return None
    return str(row[0]), str(row[1])


@dataclass
class EventLinks:
    """Collect all asserted identities, so a second link cannot mask the first."""

    flows: set[UUID] = field(default_factory=set)
    executions: set[UUID] = field(default_factory=set)
    sessions: set[UUID] = field(default_factory=set)
    approvals: set[UUID] = field(default_factory=set)
    legacy_names: set[UUID] = field(default_factory=set)
    audits: set[UUID] = field(default_factory=set)
    usages: set[UUID] = field(default_factory=set)
    commands: set[str] = field(default_factory=set)
    parents: dict[UUID, UUID] = field(default_factory=dict)

    def __bool__(self) -> bool:
        """Whether the notice has a relationship to resolve."""
        return bool(
            self.flows
            or self.executions
            or self.sessions
            or self.approvals
            or self.audits
            or self.usages
            or self.commands
        )

    def add(self, fields: Mapping[Any, Any]) -> None:
        """Collect a wire or stored projection. Reject malformed or private links.

        Raises:
            ValueError: A link is malformed, inconsistent or owner-only.
        """
        if (
            fields.get("type") == "owner_consent"
            or fields.get("action") == "owner_consent"
            or fields.get("consent_owner_id") is not None
        ):
            raise ValueError("Owner-only notice")
        if fields.get("tool_name") == "owner_consent":
            # Only a matching, unbound legacy request can explain this name.
            identity = fields.get("approval_request_id") or fields.get("approval_id")
            self.legacy_names.add(UUID(str(identity)))
        for key, target in (
            ("flow_id", self.flows),
            ("execution_id", self.executions),
            ("flow_execution_id", self.executions),
            ("runtime_session_id", self.sessions),
            ("parent_session_id", self.sessions),
            ("root_session_id", self.sessions),
            ("history_session_id", self.sessions),
            ("parent_execution_id", self.executions),
            ("root_execution_id", self.executions),
            ("retry_of_execution_id", self.executions),
            ("resume_execution_id", self.executions),
            ("resume_from_execution_id", self.executions),
            ("resume_root_execution_id", self.executions),
            ("approval_id", self.approvals),
            ("approval_request_id", self.approvals),
            ("audit_log_id", self.audits),
            ("api_usage_id", self.usages),
            ("retry_of_api_usage_id", self.usages),
        ):
            if (value := fields.get(key)) is not None:
                target.add(UUID(str(value)))

        if (flow_ids := fields.get("flow_ids")) is not None:
            if not isinstance(flow_ids, list):
                raise ValueError("Malformed flow list")
            self.flows.update(UUID(str(value)) for value in flow_ids)

        for key in ("execution_id", "flow_execution_id"):
            if fields.get(key) is not None and fields.get("flow_id") is not None:
                run, flow = UUID(str(fields[key])), UUID(str(fields["flow_id"]))
                if self.parents.setdefault(run, flow) != flow:
                    raise ValueError("Conflicting execution parents")

        for key in ("session_source", "runtime_principal", "resource", "subject"):
            kind = fields.get(f"{key}_type")
            value = fields.get(f"{key}_id")
            if kind == "flow_execution":
                # Client, idle and per-run generations suffix the execution UUID.
                source = str(value)
                if source[36:37] in (":", "-"):
                    source = source[:36]
                self.executions.add(UUID(source))
            elif kind == "flow":
                self.flows.add(UUID(str(value)))
            elif key in ("resource", "subject"):
                if kind == "runtime_session":
                    self.sessions.add(UUID(str(value)))
                elif kind == "approval":
                    self.approvals.add(UUID(str(value)))
                elif kind == "model_gateway":
                    self.usages.add(UUID(str(value)))


def can_share(db: Session, account_id: UUID, links: EventLinks) -> bool:
    """Prove every named row exists in this account and is shareable.

    Resolve compact audit, approval and usage references first. Only project
    identity fields. Each query batches one kind of reference for all recipients.
    """

    def follow(ids: set[UUID] | set[str], query: Select[Any]) -> bool:
        """Add the next set of links only if all requested rows were found."""
        rows = db.execute(query).mappings().all()
        if len(rows) != len(ids):
            return False
        for row in rows:
            links.add(row)
        return True

    if links.audits:
        audit = models.AuditLog
        keys = (
            "flow_id",
            "execution_id",
            "flow_execution_id",
            "runtime_session_id",
            "runtime_principal_type",
            "runtime_principal_id",
            "session_source_type",
            "session_source_id",
            "approval_id",
            "approval_request_id",
            "api_usage_id",
            "tool_name",
            "consent_owner_id",
        )
        if not follow(
            links.audits,
            select(
                audit.resource_type,
                audit.resource_id,
                *(audit.details[k].astext.label(k) for k in keys),
            ).where(audit.account_id == account_id, audit.id.in_(links.audits)),
        ):
            return False

    if links.approvals:
        approval = models.ApprovalRequest
        query = select(approval.execution_id, approval.runtime_session_id).where(
            approval.account_id == account_id,
            approval.id.in_(links.approvals),
            visible_approval(None),
        )
        if links.legacy_names:
            query = query.where(
                approval.id.not_in(links.legacy_names)
                | (approval.tool_name == "owner_consent")
            )
        if not follow(links.approvals, query):
            return False

    if links.usages:
        usage = models.ApiUsage
        if not follow(
            links.usages,
            select(
                usage.flow_id,
                usage.flow_execution_id,
                usage.runtime_session_id,
                usage.runtime_principal_type,
                usage.runtime_principal_id,
            ).where(usage.account_id == account_id, usage.id.in_(links.usages)),
        ):
            return False

    if links.commands:
        command = models.AgentControlCommand
        if not follow(
            links.commands,
            select(command.flow_execution_id, command.runtime_session_id).where(
                command.account_id == account_id,
                command.command_id.in_(links.commands),
            ),
        ):
            return False

    if links.sessions:
        session = models.RuntimeSession
        target = next(iter(links.sessions)) if len(links.sessions) == 1 else None
        if not follow(
            links.sessions,
            select(
                session.session_source_type,
                session.session_source_id,
                session.runtime_principal_type,
                session.runtime_principal_id,
            ).where(
                session.account_id == account_id,
                session.id.in_(links.sessions),
                ordinary_session_id(session.id, account_id, target_id=target),
            ),
        ):
            return False

    flow, run = models.Flow, models.FlowExecution
    if links.executions:
        rows = db.execute(
            select(run.id, run.flow_id)
            .join(flow, flow.id == run.flow_id)
            .where(
                run.id.in_(links.executions),
                flow.account_id == account_id,
                ordinary_flow(),
            )
        ).all()
        if len(rows) != len(links.executions):
            return False
        for run_id, flow_id in rows:
            if links.parents.get(run_id, flow_id) != flow_id:
                return False
            links.flows.discard(flow_id)

    if links.flows:
        ids = db.scalars(
            select(flow.id).where(
                flow.id.in_(links.flows), flow.account_id == account_id, ordinary_flow()
            )
        )
        if set(ids) != links.flows:
            return False
    return True

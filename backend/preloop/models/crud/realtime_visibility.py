"""Narrow ownership projections for realtime delivery."""

from contextlib import contextmanager
from typing import Any, Iterator, Sequence
from uuid import UUID

from sqlalchemy import Select, Uuid, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models


def execution_scope(db: Session, execution_id: UUID) -> tuple[UUID, UUID] | None:
    """Return the account and flow of a run eligible for account delivery."""
    run, flow = models.FlowExecution, models.Flow
    row: Sequence[Any] | None = db.execute(
        select(flow.account_id, flow.id)
        .join(run, run.flow_id == flow.id)
        .where(run.id == execution_id, flow.builtin_agent.is_(False))
    ).one_or_none()
    if row is None or row[0] is None:
        return None
    return row[0], row[1]


def retained_completion(
    db: Session, account_id: UUID, execution_id: UUID, flow_id: UUID
) -> bool:
    """Allow a pruned run only when its ordinary parent is still verifiable."""
    run, flow = models.FlowExecution, models.Flow
    return (
        db.scalar(
            select(
                select(flow.id)
                .where(
                    flow.id == flow_id,
                    flow.account_id == account_id,
                    flow.builtin_agent.is_(False),
                    ~select(run.id).where(run.id == execution_id).exists(),
                )
                .exists()
            )
        )
        is True
    )


@contextmanager
def routing_savepoint(db: Session) -> Iterator[None]:
    """Keep an optional subscriber lookup separate from the retirement write."""
    with db.begin_nested():
        yield


def session_pruned(db: Session, session_id: UUID) -> bool:
    """Distinguish a pruned session from one hidden by a visibility filter."""
    session = models.RuntimeSession
    return (
        db.scalar(select(select(session.id).where(session.id == session_id).exists()))
        is False
    )


def _ordinary_run(account_id: UUID, execution_id: Any) -> Any:
    """Check a correlated run without fetching logs or trigger details."""
    run, flow = models.FlowExecution, models.Flow
    return (
        select(run.id)
        .join(flow, flow.id == run.flow_id)
        .where(
            run.id == execution_id,
            flow.account_id == account_id,
            flow.builtin_agent.is_(False),
        )
        .exists()
    )


def runtime_links(db: Session, account_id: UUID, session_id: UUID) -> dict | None:
    """Resolve the runtime's principals and reject private indirect associations."""
    runtime = models.RuntimeSession
    binding, thread = models.SessionBinding, models.FlowConversation
    usage, activity = models.ApiUsage, models.RuntimeSessionActivity
    flow, command = models.Flow, models.AgentControlCommand
    # Guard the UUID cast on historical principal text. Keep the indexed
    # execution id unmodified, even for a source with a generation suffix.
    principal = func.replace(
        func.split_part(usage.runtime_principal_id, ":", 1), "-", ""
    )
    principal_id = case(
        (principal.regexp_match("^[a-fA-F0-9]{32}$"), cast(principal, Uuid))
    )
    # A session may have a non-flow source and still carry governed activity.
    # Check for a single disqualifying link instead of materializing its history.
    unsafe_usage = (
        select(usage.id)
        .where(
            usage.runtime_session_id == session_id,
            or_(
                usage.account_id != account_id,
                and_(
                    usage.flow_id.is_not(None),
                    ~select(flow.id)
                    .where(
                        flow.id == usage.flow_id,
                        flow.account_id == account_id,
                        flow.builtin_agent.is_(False),
                    )
                    .exists(),
                ),
                and_(
                    usage.flow_execution_id.is_not(None),
                    ~_ordinary_run(account_id, usage.flow_execution_id),
                ),
                and_(
                    usage.runtime_principal_type == "flow_execution",
                    ~_ordinary_run(account_id, principal_id),
                ),
            ),
        )
        .exists()
    )
    unsafe_activity = (
        select(activity.id)
        .where(
            activity.runtime_session_id == session_id,
            activity.flow_execution_id.is_not(None),
            or_(
                activity.account_id != account_id,
                ~_ordinary_run(account_id, activity.flow_execution_id),
            ),
        )
        .exists()
    )
    unsafe_command = (
        select(command.id)
        .where(
            command.runtime_session_id == session_id,
            command.flow_execution_id.is_not(None),
            ~_ordinary_run(account_id, command.flow_execution_id),
        )
        .exists()
    )
    row = (
        db.execute(
            select(
                runtime.session_source_type,
                runtime.session_source_id,
                runtime.runtime_principal_type,
                runtime.runtime_principal_id,
                runtime.parent_session_id,
                runtime.root_session_id,
                binding.execution_id,
                thread.flow_id,
            )
            .outerjoin(binding, binding.runtime_session_id == runtime.id)
            .outerjoin(
                thread,
                and_(
                    thread.account_id == account_id,
                    thread.id == binding.conversation_id,
                ),
            )
            .where(
                runtime.id == session_id,
                runtime.account_id == account_id,
                or_(
                    binding.id.is_(None),
                    and_(binding.account_id == account_id, thread.id.is_not(None)),
                ),
                ~unsafe_usage,
                ~unsafe_activity,
                ~unsafe_command,
            )
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


def ordinary_flows(db: Session, account_id: UUID, ids: set[UUID]) -> bool:
    """Require every flow in a shared activity notice to exist in this account."""
    flow = models.Flow
    statement = select(flow.id).where(
        flow.account_id == account_id,
        flow.id.in_(ids),
        flow.builtin_agent.is_(False),
    )
    return set(db.scalars(statement)) == ids


def conversation_flow(db: Session, account_id: UUID, thread_id: UUID) -> UUID | None:
    """Resolve a conversation without loading any turns."""
    thread = models.FlowConversation
    flow_id: UUID | None = db.scalar(
        select(thread.flow_id).where(
            thread.account_id == account_id, thread.id == thread_id
        )
    )
    return flow_id


def audit_links(db: Session, account_id: UUID, audit_id: UUID) -> dict | None:
    """Read only routing identifiers from a stored audit receipt."""
    audit = models.AuditLog
    row = (
        db.execute(
            select(
                audit.resource_type,
                audit.resource_id,
                audit.conversation_id,
                *(
                    audit.details[key].astext.label(key)
                    for key in (
                        "execution_id",
                        "flow_execution_id",
                        "flow_id",
                        "runtime_session_id",
                        "runtime_principal_type",
                        "runtime_principal_id",
                        "session_source_type",
                        "session_source_id",
                        "approval_id",
                        "api_usage_id",
                    )
                ),
            ).where(audit.account_id == account_id, audit.id == audit_id)
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


def approval_links(db: Session, account_id: UUID, approval_id: UUID) -> dict | None:
    """Resolve a linked approval without reading arguments or votes."""
    approval = models.ApprovalRequest
    row = (
        db.execute(
            select(approval.execution_id, approval.runtime_session_id).where(
                approval.account_id == account_id, approval.id == approval_id
            )
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


def usage_links(db: Session, account_id: UUID, usage_id: UUID) -> dict | None:
    """Resolve a model call without reading usage or captured content."""
    usage = models.ApiUsage
    row = (
        db.execute(
            select(
                usage.flow_execution_id,
                usage.flow_id,
                usage.runtime_session_id,
                usage.runtime_principal_type,
                usage.runtime_principal_id,
            ).where(usage.account_id == account_id, usage.id == usage_id)
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


def ordinary_runs(db: Session, account_id: UUID, ids: set[UUID]) -> bool:
    """Check all listed runner assignments in one query."""
    run, flow = models.FlowExecution, models.Flow
    statement: Select[Any] = (
        select(run.id)
        .join(flow, flow.id == run.flow_id)
        .where(
            flow.account_id == account_id,
            run.id.in_(ids),
            flow.builtin_agent.is_(False),
        )
    )
    return set(db.scalars(statement)) == ids

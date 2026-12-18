"""Resource predicates for servers that only understand ordinary flows."""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    SQLColumnExpression,
    Select,
    String,
    and_,
    cast,
    false,
    func,
    or_,
    select,
)
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.flow_execution import AGENT_CONTROL_BINDING_KEY


def _flow_metadata() -> Any:
    """Read the database row shape, independent of the mapped columns."""
    table = models.Flow.__table__
    if not isinstance(table, Table):
        raise TypeError("Expected the flow table")
    return func.to_jsonb(table.table_valued())


def ordinary_flow() -> ColumnElement[bool]:
    """Accept an absent marker on older schemas or an explicit JSON false.

    PostgreSQL resolves the whole row at execution, including columns added
    after this process started. Only a missing key yields SQL NULL. A JSON
    null or an unexpected value must never count as false.
    """
    marker = func.jsonb_extract_path(_flow_metadata(), "builtin_agent")
    default = func.to_jsonb(false())
    return func.coalesce(marker, default) == default


def ordinary_execution() -> ColumnElement[bool]:
    """Scope a standalone execution read without locking its parent flow."""
    return models.FlowExecution.flow_id.in_(
        select(models.Flow.id).where(ordinary_flow())
    )


def unsupported_gateway_source(
    db: Session, *, account_id: UUID | str, context: dict[str, Any]
) -> bool:
    """Detect reserved work before request preparation, independent of auth."""
    flow, run = models.Flow, models.FlowExecution
    principal = context.get("runtime_principal")
    sources = [context.get("flow_execution_id")]
    if isinstance(principal, dict) and principal.get("type") == "flow_execution":
        sources.append(principal.get("id"))
    links: list[ColumnElement[bool]] = []

    # Older callers also use opaque identifiers. They cannot match UUID
    # columns and must not prevent checking another, independently valid link.
    def identifier(value: Any) -> UUID | None:
        try:
            return UUID(str(value))
        except ValueError:
            return None

    if flow_id := identifier(context.get("flow_id")):
        links.append(flow.id == flow_id)
    executions = {key for value in sources if (key := identifier(str(value)[:36]))}
    if executions:
        links.append(flow.id.in_(select(run.flow_id).where(run.id.in_(executions))))
    if not links:
        return False
    reserved = select(flow.id).where(
        flow.account_id == account_id, or_(*links), ~ordinary_flow()
    )
    return bool(db.scalar(select(reserved.exists())))


def ordinary_session_id(
    session_id: Any,
    account_id: UUID | str | None,
    *,
    target_id: Any = None,
    agent_id: Any = None,
    ancestor_ids: Select[tuple[UUID]] | None = None,
) -> ColumnElement[bool]:
    """Exclude reserved runtimes before paging, enrichment or content reads.

    The small set of reserved flows is evaluated once per statement. An
    account with none skips the session and usage probes. Check both source
    and principal (including client and idle suffixes), plus independently
    recorded activity and usage. A conflicting ordinary link cannot grant
    access. Follow descendants without looping on malformed parent cycles.
    A bulk reader checking every ancestor itself can supply that complete set
    to bound direct evidence and skip the second traversal.
    """
    flow = models.Flow
    run = models.FlowExecution
    session = models.RuntimeSession
    usage = models.ApiUsage
    activity = models.RuntimeSessionActivity
    command = models.AgentControlCommand
    hosts = select(flow.id, flow.account_id).where(~ordinary_flow())
    if agent_id is not None:
        # A shared agent's receipt may refer to a consuming account's session.
        consumers = select(command.consuming_account_id).where(
            command.managed_agent_id == agent_id
        )
        owners = select(command.account_id).where(command.managed_agent_id == agent_id)
        hosts = hosts.where(flow.account_id.in_(owners.union_all(consumers)))
    elif account_id is not None:
        hosts = hosts.where(flow.account_id == account_id)
    reserved = hosts.cte()
    flow_ids = select(reserved.c.id)

    def scoped(column: SQLColumnExpression[Any]) -> ColumnElement[bool]:
        """Restrict background scans to accounts with a reserved flow."""
        if account_id is None or agent_id is not None:
            return column.in_(select(reserved.c.account_id))
        return column == account_id

    binding = run.trigger_event_details[AGENT_CONTROL_BINDING_KEY]
    runs = (
        select(
            run.id,
            binding["runtime_session_id"].astext.label("live"),
            binding["history_session_id"].astext.label("history"),
        )
        .where(run.flow_id.in_(flow_ids))
        .cte()
    )
    run_ids = select(runs.c.id)
    sources = select(cast(runs.c.id, String))

    def bound(kind: Any, identity: Any) -> ColumnElement[bool]:
        """Match a typed run, including client, idle and per-run suffixes."""
        return and_(
            kind == "flow_execution",
            func.lower(func.left(identity, 36)).in_(sources),
            func.substr(identity, 37, 1).in_(("", ":", "-")),
        )

    linked = select(usage.runtime_session_id).where(
        scoped(usage.account_id),
        usage.runtime_session_id.is_not(None),
        or_(
            usage.flow_id.in_(flow_ids),
            usage.flow_execution_id.in_(run_ids),
            bound(usage.runtime_principal_type, usage.runtime_principal_id),
        ),
    )
    recorded = select(activity.runtime_session_id).where(
        scoped(activity.account_id), activity.flow_execution_id.in_(run_ids)
    )
    controlled = (
        select(command.runtime_session_id)
        .where(
            or_(scoped(command.account_id), scoped(command.consuming_account_id)),
            command.runtime_session_id.is_not(None),
            command.flow_execution_id.in_(run_ids),
        )
        .correlate(None)
    )
    dispatched = select(runs.c.live).union_all(select(runs.c.history))
    # For single-resource checks follow only the target's ancestors and
    # constrain the history probes to that set. UNION terminates cycles.
    candidates = select(session.id).where(scoped(session.account_id))
    if target_id is not None:
        ancestors = (
            candidates.add_columns(session.parent_session_id, session.root_session_id)
            .where(session.id == target_id)
            .cte(recursive=True)
        )
        ancestors = ancestors.union(
            select(session.id, session.parent_session_id, session.root_session_id)
            .join(
                ancestors,
                or_(
                    session.id == ancestors.c.parent_session_id,
                    session.id == ancestors.c.root_session_id,
                ),
            )
            .where(scoped(session.account_id))
        )
        ancestor_ids = select(ancestors.c.id)
    if ancestor_ids is not None:
        candidates = candidates.where(session.id.in_(ancestor_ids))
        linked = linked.where(usage.runtime_session_id.in_(ancestor_ids))
        recorded = recorded.where(activity.runtime_session_id.in_(ancestor_ids))
        controlled = controlled.where(command.runtime_session_id.in_(ancestor_ids))

    binding_row, thread = models.SessionBinding, models.FlowConversation
    bound_sessions = (
        select(binding_row.runtime_session_id)
        .join(thread, binding_row.conversation_id == thread.id)
        .where(scoped(binding_row.account_id), thread.flow_id.in_(flow_ids))
    )
    if ancestor_ids is not None:
        bound_sessions = bound_sessions.where(
            binding_row.runtime_session_id.in_(ancestor_ids)
        )
    direct = candidates.where(
        or_(
            bound(session.session_source_type, session.session_source_id),
            bound(session.runtime_principal_type, session.runtime_principal_id),
            session.id.in_(linked),
            session.id.in_(recorded),
            session.id.in_(controlled),
            cast(session.id, String).in_(dispatched),
        )
    )
    if target_id is not None:
        return and_(
            session_id == target_id,
            or_(~flow_ids.exists(), ~direct.correlate(None).exists()),
        )
    if ancestor_ids is not None:
        return and_(
            session_id.in_(ancestor_ids),
            or_(~flow_ids.exists(), session_id.not_in(direct.correlate(None))),
        )

    hidden = direct.cte(recursive=True)
    hidden = hidden.union(
        select(session.id)
        .join(
            hidden,
            or_(
                session.parent_session_id == hidden.c.id,
                session.root_session_id == hidden.c.id,
            ),
        )
        .where(scoped(session.account_id))
    )
    return or_(~flow_ids.exists(), session_id.not_in(select(hidden.c.id)))

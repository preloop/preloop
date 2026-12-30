"""Resource predicates for shared flow, session and command readers."""

from collections.abc import Callable, Collection
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    SQLColumnExpression,
    Select,
    SelectBase,
    String,
    and_,
    any_,
    cast,
    func,
    or_,
    select,
    text,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID, array

from preloop.models import models
from preloop.models.models.api_usage import RUN_PRINCIPAL_PREDICATE
from preloop.models.models.flow_execution import AGENT_CONTROL_BINDING_KEY


def among(column: Any, ids: SelectBase | Collection[Any]) -> ColumnElement[bool]:
    """Match an indexed id column by key, also when a subquery finds the ids.

    The planner cannot tell that a recursive walk returns a few rows, and may
    answer ``IN`` over it by reading every session of the account. An array is
    collected first and then looked up in the index.

    Args:
        column: Indexed id column.
        ids: Ids, or a select of one id column. An empty select matches nothing.

    Returns:
        The membership predicate.
    """
    if not isinstance(ids, SelectBase):
        return column.in_(ids)
    found = ids.subquery()
    collected = select(func.array_agg(found.c[0])).scalar_subquery()
    return column == any_(cast(collected, ARRAY(PG_UUID(as_uuid=True))))


def ordinary_flow() -> ColumnElement[bool]:
    """Only explicit ordinary hosts may appear in shared resources."""
    return models.Flow.builtin_agent.is_(False)


def ordinary_execution() -> ColumnElement[bool]:
    """Scope a standalone execution read without locking its parent flow."""
    return models.FlowExecution.flow_id.in_(
        select(models.Flow.id).where(ordinary_flow())
    )


def _reserved_usage_sessions(
    flow_ids: Select[tuple[UUID]],
    run_ids: Select[tuple[UUID]],
    bound: Callable[[Any, Any], ColumnElement[bool]],
    scoped: Callable[[SQLColumnExpression[Any]], ColumnElement[bool]],
) -> Select[tuple[UUID | None]]:
    """Find the sessions named by receipts of reserved flows.

    Start from the few reserved flows and runs and follow one index per kind
    of link, so the work grows with their receipts and not with the account's.
    A single OR over the three links read every receipt of the account.

    Args:
        flow_ids: Reserved flows.
        run_ids: Executions of those flows.
        bound: Matches a typed principal to one of those executions.
        scoped: Restricts a column to the accounts being read.

    Returns:
        Session ids, possibly repeated and never null.
    """
    usage = models.ApiUsage

    def probe(ids: Select[tuple[UUID]], column: Any) -> Select[tuple[UUID]]:
        """Read one key at a time and check its account afterwards.

        Offered both conditions at once, the planner also reads the index of
        all the account's receipts to intersect the two.
        """
        keys = ids.subquery()
        receipts = (
            select(usage.runtime_session_id, usage.account_id)
            .where(column == keys.c.id)
            .correlate(keys)
            .offset(0)
            .lateral()
        )
        return (
            select(receipts.c.runtime_session_id)
            .select_from(keys.join(receipts, true()))
            .where(
                scoped(receipts.c.account_id),
                receipts.c.runtime_session_id.is_not(None),
            )
        )

    # A principal that names the receipt's own execution is found by the probe
    # above. The partial index holds only the few that name another one.
    principals = select(usage.runtime_session_id).where(
        scoped(usage.account_id),
        text(RUN_PRINCIPAL_PREDICATE),
        bound(usage.runtime_principal_type, usage.runtime_principal_id),
    )
    linked = union_all(
        probe(flow_ids, usage.flow_id),
        probe(run_ids, usage.flow_execution_id),
        principals,
    ).subquery()
    return select(linked.c.runtime_session_id)


def ordinary_session_id(
    session_id: Any,
    account_id: UUID | str | None,
    *,
    target_id: Any = None,
    target_ids: SelectBase | Collection[Any] | None = None,
    agent_id: Any = None,
    ancestor_ids: Select[tuple[UUID]] | None = None,
    probe_usage: bool = False,
) -> ColumnElement[bool]:
    """Exclude reserved runtimes before paging, enrichment or content reads.

    The small set of reserved flows is evaluated once per statement. An
    account with none skips the session and usage probes. Check both source
    and principal (including client and idle suffixes), plus independently
    recorded activity and usage. A conflicting ordinary link cannot grant
    access. Follow descendants without looping on malformed parent cycles.
    A bulk reader checking every ancestor itself can supply that complete set
    to bound direct evidence and skip the second traversal.

    Pass ``target_id`` (an id or a scalar subquery) whenever one session is
    read, or ``target_ids`` (ids or a select of them) when the sessions to be
    read are already known. Any other session then does not match. Without
    either, every session and usage row of an account that has a reserved flow
    is evaluated to answer for those few.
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
    node: Any = session
    walked: Any = session
    # Carry the compared columns, so that the checks below read these few
    # rows. Joined back to the session table, the planner ran every check
    # on each of the account's sessions before narrowing to the ancestors.
    links = (
        session.id,
        session.parent_session_id,
        session.root_session_id,
        session.session_source_type,
        session.session_source_id,
        session.runtime_principal_type,
        session.runtime_principal_id,
    )
    if target_ids is not None:
        # The rule of target_id for several sessions: each row says which of
        # them (the origin) reaches this ancestor. UNION terminates cycles.
        lineages = (
            select(session.id.label("origin"), *links)
            .where(scoped(session.account_id), among(session.id, target_ids))
            .cte(recursive=True)
        )
        # Fetch each parent by its key and check the account afterwards.
        # Offered both, the planner reads the account's sessions at each step.
        parent = (
            select(*links, session.account_id)
            .where(
                session.id.in_(
                    [lineages.c.parent_session_id, lineages.c.root_session_id]
                )
            )
            .correlate(lineages)
            .offset(0)
            .lateral()
        )
        lineages = lineages.union(
            select(lineages.c.origin, *(parent.c[link.key] for link in links))
            .select_from(lineages.join(parent, true()))
            .where(scoped(parent.c.account_id))
        )
        # Check an ancestor once, however many of the sessions share it.
        nodes = select(*(lineages.c[link.key] for link in links)).distinct().cte()
        walked, node = nodes, nodes.c
        ancestor_ids = select(nodes.c.id)
        candidates = ancestor_ids
        probe_usage = True
    elif target_id is not None:
        ancestors = (
            select(*links)
            .where(scoped(session.account_id), session.id == target_id)
            .cte(recursive=True)
        )
        ancestors = ancestors.union(
            select(*links)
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
        walked, node = ancestors, ancestors.c
        candidates = ancestor_ids
        probe_usage = True
    elif ancestor_ids is not None:
        candidates = candidates.where(session.id.in_(ancestor_ids))
    if ancestor_ids is not None:
        if not probe_usage:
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
    if ancestor_ids is None:
        linked = _reserved_usage_sessions(flow_ids, run_ids, bound, scoped)
    # For a bounded page, probe historical usage by candidate session.
    # An IN subplan can scan every receipt before checking the ancestor set.
    # Bulk reports retain their set-based lookup.
    has_link = (
        linked.where(usage.runtime_session_id == node.id)
        .correlate(walked)
        .offset(0)
        .exists()
        if probe_usage
        else node.id.in_(linked)
    )
    direct = candidates.where(
        or_(
            bound(node.session_source_type, node.session_source_id),
            bound(node.runtime_principal_type, node.runtime_principal_id),
            has_link,
            node.id.in_(bound_sessions),
            node.id.in_(recorded),
            node.id.in_(controlled),
            cast(node.id, String).in_(dispatched),
        )
    )
    if target_ids is not None:
        hidden_targets = select(lineages.c.origin).where(
            lineages.c.id.in_(direct.correlate(None))
        )
        return and_(
            among(session_id, target_ids),
            or_(~flow_ids.exists(), session_id.not_in(hidden_targets.correlate(None))),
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

    # One equality per ancestor lets each step hash the account's links. An OR
    # of the two compared every session with every hidden one.
    lineage = (
        select(
            session.id,
            func.unnest(
                array([session.parent_session_id, session.root_session_id])
            ).label("ancestor_id"),
        )
        .where(
            scoped(session.account_id),
            or_(
                session.parent_session_id.is_not(None),
                session.root_session_id.is_not(None),
            ),
        )
        .subquery()
    )
    hidden = direct.cte(recursive=True)
    hidden = hidden.union(
        select(lineage.c.id).join(hidden, lineage.c.ancestor_id == hidden.c.id)
    )
    return or_(~flow_ids.exists(), session_id.not_in(select(hidden.c.id)))

"""Account-bound predicates for identifying work in shared reports.

Reporting rights never confer personal history access. Keep the accounting
source intact and require every populated work reference to resolve before
projecting its identity, even when another reference looks ordinary.
"""

from uuid import UUID

from sqlalchemy import (
    SQLColumnExpression,
    Uuid,
    and_,
    cast,
    false,
    func,
    or_,
    outerjoin,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement, Join, Select
from sqlalchemy.sql.selectable import FromClause

from preloop.models import models

# Match the canonical UUID before a runtime suffix. A malformed typed
# reference has no match and cannot reach the UUID cast as invalid input.
_SOURCE = r"^([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})(?:$|[:-])"


def _ordinary_run(
    account_id: UUID | str, reference: SQLColumnExpression[UUID | None]
) -> ColumnElement[bool]:
    """Look up one execution by its indexed id, including its owning account."""
    from .agent_settings import execution_ids

    return (
        execution_ids(account_id, builtin=False)
        .where(models.FlowExecution.id == reference)
        .correlate_except(models.FlowExecution, models.Flow)
        .exists()
    )


def _ordinary_source(
    account_id: UUID | str,
    kind: SQLColumnExpression[str | None],
    key: SQLColumnExpression[str | None],
) -> ColumnElement[bool]:
    """Ignore unrelated principal namespaces even if a label or id matches."""
    return or_(
        kind.is_distinct_from("flow_execution"),
        and_(
            key.is_not(None),
            _ordinary_run(account_id, cast(func.substring(key, _SOURCE), Uuid)),
        ),
    )


def _ordinary_key(
    account_id: UUID | str, usage: type[models.ApiUsage]
) -> ColumnElement[bool]:
    """A runtime key can be the sole surviving reference to a private host."""
    key = models.ApiKey
    return or_(
        usage.api_key_id.is_(None),
        select(key.id)
        .where(
            key.id == usage.api_key_id,
            key.account_id == account_id,
            key.context_data["builtin_agent"].as_string().is_distinct_from("true"),
        )
        .correlate_except(key)
        .exists(),
    )


def _direct(
    account_id: UUID | str, usage: type[models.ApiUsage], *, lookup_key: bool = False
) -> ColumnElement[bool]:
    """Check direct host, execution, key and principal independently."""
    flow = models.Flow
    visible_key: ColumnElement[bool]
    if lookup_key:
        # The flow covering index includes the usage id but not its key.
        # Keep key authorization in this snapshot, as one primary-key probe.
        source = aliased(models.ApiUsage)
        visible_key = (
            select(_ordinary_key(account_id, source))
            .where(source.id == usage.id, source.account_id == account_id)
            .correlate(usage)
            .scalar_subquery()
        )
    else:
        visible_key = _ordinary_key(account_id, usage)
    return and_(
        visible_key,
        or_(
            usage.flow_id.is_(None),
            select(flow.id)
            .where(
                flow.id == usage.flow_id,
                flow.account_id == account_id,
                flow.builtin_agent.is_(False),
            )
            .correlate_except(flow)
            .exists(),
        ),
        or_(
            usage.flow_execution_id.is_(None),
            _ordinary_run(account_id, usage.flow_execution_id),
        ),
        _ordinary_source(
            account_id, usage.runtime_principal_type, usage.runtime_principal_id
        ),
    )


def _has_reference(usage: type[models.ApiUsage]) -> ColumnElement[bool]:
    """Skip only tuples on which all four terms of _direct are tautologies."""
    return or_(
        usage.api_key_id.is_not(None),
        usage.flow_id.is_not(None),
        usage.flow_execution_id.is_not(None),
        usage.runtime_principal_type == "flow_execution",
    )


def _refused_sessions(
    account_id: UUID | str, eligible: Select[tuple[UUID]], *, per_session: bool
) -> Select[tuple[UUID | None]]:
    """Find one veto per eligible node, including receipts from outside the report."""
    usage = models.ApiUsage
    # Keep every input to _direct together. Repeated links have the same
    # verdict in this statement, even when their charges differ.
    references = (
        select(
            usage.runtime_session_id,
            usage.api_key_id,
            usage.flow_id,
            usage.flow_execution_id,
            usage.runtime_principal_type,
            usage.runtime_principal_id,
        )
        .where(
            usage.account_id == account_id,
            _has_reference(usage),
        )
        .distinct()
    )
    links: FromClause
    source: FromClause
    if per_session:
        # Keep distinct links local to each session on a bounded page.
        # The session visibility index supplies all direct references.
        nodes = eligible.subquery()
        links = (
            references.where(usage.runtime_session_id == nodes.c.id)
            .correlate(nodes)
            .lateral()
        )
        source = nodes.join(links, true())
    else:
        links = (
            references.where(usage.runtime_session_id.in_(eligible))
            .correlate(None)
            .subquery()
        )
        source = links
    history = aliased(usage, links)
    return (
        select(history.runtime_session_id)
        .select_from(source)
        .where(~_direct(account_id, history))
        .distinct()
        .correlate(None)
    )


def ordinary_sessions(
    account_id: UUID | str,
    candidates: Select[tuple[UUID | None]],
    *,
    per_request: bool = False,
    scope_history: bool = False,
    report: bool = False,
) -> Select[tuple[UUID]]:
    """Resolve only candidate aliases and ancestors, including older evidence.

    UNION deduplicates common paths and terminates cycles. A binding must agree
    with both its thread and run. A missing or foreign ancestor fails closed.
    For a bounded selection, check each distinct node once and apply the
    result to every origin that reaches it. Reports join all-age refusals
    to the ancestry pairs before grouping by origin. With scope_history,
    a report probes all-age links separately for each eligible session.
    """
    session, binding = models.RuntimeSession, models.SessionBinding
    thread, run, flow = models.FlowConversation, models.FlowExecution, models.Flow
    activity = models.RuntimeSessionActivity
    ids = candidates.subquery()
    origin = ids.c[0]
    tree = (
        select(origin.label("origin"), origin.label("id"))
        .distinct()
        .cte(recursive=True, nesting=per_request)
    )
    step = (
        select(
            tree.c.origin,
            func.unnest(array([session.parent_session_id, session.root_session_id])),
        )
        .join(session, session.id == tree.c.id)
        .where(session.account_id == account_id)
    )
    if report:
        # A leaf can only emit a NULL pair, discarded before grouping.
        step = step.where(
            or_(
                session.parent_session_id.is_not(None),
                session.root_session_id.is_not(None),
            )
        )
    tree = tree.union(step)
    bound = (
        select(thread.id)
        .join(run, run.flow_id == thread.flow_id)
        .join(flow, flow.id == thread.flow_id)
        .where(
            thread.id == binding.conversation_id,
            run.id == binding.execution_id,
            thread.account_id == account_id,
            flow.account_id == account_id,
            flow.builtin_agent.is_(False),
        )
        .correlate(binding)
        .exists()
    )
    from .flow_visibility import ordinary_session_id

    ancestor_ids = None
    if scope_history or report:
        nodes = select(tree.c.id).where(tree.c.id.is_not(None)).distinct().cte()
        ancestor_ids = select(nodes.c.id)
    ordinary = and_(
        session.id.is_not(None),
        ordinary_session_id(
            session.id,
            account_id,
            ancestor_ids=ancestor_ids,
            probe_usage=scope_history and not report,
        ),
        _ordinary_source(
            account_id, session.session_source_type, session.session_source_id
        ),
        _ordinary_source(
            account_id, session.runtime_principal_type, session.runtime_principal_id
        ),
        ~select(binding.id)
        .where(
            binding.account_id == account_id,
            binding.runtime_session_id == session.id,
            ~bound,
        )
        .correlate(session)
        .exists(),
        ~select(activity.id)
        .where(
            activity.account_id == account_id,
            activity.runtime_session_id == session.id,
            activity.flow_execution_id.is_not(None),
            ~_ordinary_run(account_id, activity.flow_execution_id),
        )
        .correlate(session)
        .exists(),
    )
    origins = (
        select(tree.c.origin)
        .where(tree.c.id.is_not(None))
        .group_by(tree.c.origin)
        .correlate(None)
    )
    if not report:
        history = aliased(models.ApiUsage)
        conflict = (
            select(history.id)
            .where(
                history.account_id == account_id,
                history.runtime_session_id == session.id,
                ~_direct(account_id, history),
            )
            .correlate(session)
        )
        if per_request or scope_history:
            # Keep ordered and explicit probes scoped to one session.
            conflict = conflict.offset(0)
        ordinary = and_(ordinary, ~conflict.exists())
    if scope_history or report:
        visible = (
            select(session.id)
            .where(session.account_id == account_id, ordinary)
            .correlate(None)
        )
        if not report:
            # Probe each distinct candidate ancestor before checking its
            # all-age receipts. A flattened semijoin can check the history
            # of every session in the account first.
            authorized = (
                visible.where(session.id == nodes.c.id).correlate(nodes).offset(0)
            )
            approved = select(nodes.c.id).where(authorized.exists())
            return origins.having(func.bool_and(tree.c.id.in_(approved)))

        # Require positive evidence and no veto for each non-null node.
        # Neither lookup depends on the number of paths reaching the node.
        eligible = visible.cte()
        refused = _refused_sessions(
            account_id, select(eligible.c.id), per_session=scope_history
        ).subquery()
        accepted = and_(
            eligible.c.id.is_not(None), refused.c.runtime_session_id.is_(None)
        )
        return (
            origins.outerjoin(eligible, eligible.c.id == tree.c.id)
            .outerjoin(refused, refused.c.runtime_session_id == tree.c.id)
            .having(func.bool_and(accepted))
        )
    return origins.outerjoin(
        session, and_(session.id == tree.c.id, session.account_id == account_id)
    ).having(func.bool_and(ordinary))


def report_sessions(
    account_id: UUID | str, selection: ColumnElement[bool]
) -> Select[tuple[UUID]]:
    """Seed both ancestry paths from exactly the linked report population."""
    usage = models.ApiUsage
    candidates = select(usage.runtime_session_id).where(
        usage.account_id == account_id, usage.runtime_session_id.is_not(None), selection
    )
    return ordinary_sessions(account_id, candidates, report=True)


def report_usage(
    account_id: UUID | str, selection: ColumnElement[bool]
) -> tuple[Join, ColumnElement[bool]]:
    """Return one row and a visibility flag per selected receipt.

    Apply the same selection to the outer read. Every linked receipt is
    already checked in its own session's history. Unlinked receipts can
    only veto themselves. Both joins have unique keys.
    """
    usage = models.ApiUsage
    refused = (
        select(usage.id)
        .where(
            usage.account_id == account_id,
            selection,
            # Tested on the selected row, not probed: the session id index
            # holds every receipt of every tenant, almost all of them null,
            # and ANDing it into this scan read all of it to refuse nothing.
            func.num_nulls(usage.runtime_session_id) == 1,
            _has_reference(usage),
            ~_direct(account_id, usage),
        )
        .correlate(None)
        .subquery()
    )
    sessions = report_sessions(account_id, selection).subquery()
    receipts = outerjoin(usage, refused, refused.c.id == usage.id).outerjoin(
        sessions, sessions.c.origin == usage.runtime_session_id
    )
    return receipts, and_(
        refused.c.id.is_(None),
        or_(usage.runtime_session_id.is_(None), sessions.c.origin.is_not(None)),
    )


def slice_visibility(
    account_id: UUID | str, selection: ColumnElement[bool], slices: FromClause
) -> ColumnElement[bool]:
    """Give the verdict of :func:`report_usage` once per slice of receipts.

    ``slices`` groups the receipts selected by ``selection`` by at least
    ``runtime_session_id``, ``api_key_id``, ``flow_id``,
    ``flow_execution_id``, ``runtime_principal_type`` and
    ``runtime_principal_id``, and exposes those columns by those names.
    These are every input of the receipt verdict, so each receipt of a slice
    has the slice's verdict. A slice stands for many receipts on a large
    account, so the checks run a few thousand times instead of once per
    receipt, and the visible sessions are one hashed set.
    """
    row = aliased(models.ApiUsage, slices)
    refused = and_(
        row.runtime_session_id.is_(None),
        _has_reference(row),
        ~_direct(account_id, row),
    )
    sessions = report_sessions(account_id, selection).subquery()
    shared = row.runtime_session_id.in_(select(sessions.c.origin))
    return and_(
        # Same three-valued outcome as the outer joins of report_usage: an
        # unknown test refuses nothing, and an unmatched session is hidden.
        ~func.coalesce(refused, false()),
        or_(row.runtime_session_id.is_(None), func.coalesce(shared, false())),
    )


def ordinary_interaction(account_id: UUID | str) -> ColumnElement[bool]:
    """Apply the full visibility predicate to one candidate at a time.

    An ordered interaction probe can stop at the lookahead row. Collecting
    session ids from all usage before that probe defeats its index bounds.
    """
    usage = models.ApiUsage
    candidate = select(usage.runtime_session_id).correlate(usage)
    return and_(
        _direct(account_id, usage),
        or_(
            usage.runtime_session_id.is_(None),
            usage.runtime_session_id.in_(
                ordinary_sessions(account_id, candidate, per_request=True)
            ),
        ),
    )


def ordinary_usage(
    account_id: UUID | str,
    selection: ColumnElement[bool],
    *,
    candidates: Select[tuple[UUID | None]] | None = None,
    lookup_key: bool = False,
) -> ColumnElement[bool]:
    """Restrict identifiable rows, resolving each selected session in bulk."""
    usage = models.ApiUsage
    scope_history = candidates is not None
    if candidates is None:
        candidates = select(usage.runtime_session_id).where(
            usage.account_id == account_id,
            usage.runtime_session_id.is_not(None),
            selection,
        )
    return and_(
        _direct(account_id, usage, lookup_key=lookup_key),
        or_(
            usage.runtime_session_id.is_(None),
            usage.runtime_session_id.in_(
                ordinary_sessions(account_id, candidates, scope_history=scope_history)
            ),
        ),
    )

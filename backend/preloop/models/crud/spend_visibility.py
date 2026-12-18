"""Account-bound predicates for identifying work in shared reports.

Reporting rights never confer personal history access. Keep the accounting
source intact and require every populated work reference to resolve before
projecting its identity, even when another reference looks ordinary.
"""

from uuid import UUID

from sqlalchemy import SQLColumnExpression, Uuid, and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement, Select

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


def ordinary_sessions(
    account_id: UUID | str,
    candidates: Select[tuple[UUID | None]],
    *,
    per_request: bool = False,
    scope_history: bool = False,
) -> Select[tuple[UUID]]:
    """Resolve only candidate aliases and ancestors, including older evidence.

    UNION deduplicates common paths and terminates cycles. A binding must agree
    with both its thread and run. A missing or foreign ancestor fails closed.
    For a bounded selection, check each distinct node once and apply the
    result to every origin that reaches it.
    """
    session, binding = models.RuntimeSession, models.SessionBinding
    thread, run, flow = models.FlowConversation, models.FlowExecution, models.Flow
    activity = models.RuntimeSessionActivity
    history = aliased(models.ApiUsage)
    ids = candidates.subquery()
    origin = ids.c[0]
    tree = (
        select(origin.label("origin"), origin.label("id"))
        .distinct()
        .cte(recursive=True, nesting=per_request)
    )
    tree = tree.union(
        select(
            tree.c.origin,
            func.unnest(array([session.parent_session_id, session.root_session_id])),
        )
        .join(session, session.id == tree.c.id)
        .where(session.account_id == account_id)
    )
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
    if scope_history:
        nodes = select(tree.c.id).where(tree.c.id.is_not(None)).distinct().cte()
        ancestor_ids = select(nodes.c.id)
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
        # Keep this a lookup by session, not a hash of the account's history.
        conflict = conflict.offset(0)
    ordinary = and_(
        session.id.is_not(None),
        ordinary_session_id(session.id, account_id, ancestor_ids=ancestor_ids),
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
        ~conflict.exists(),
    )
    origins = (
        select(tree.c.origin)
        .where(tree.c.id.is_not(None))
        .group_by(tree.c.origin)
        .correlate(None)
    )
    if scope_history:
        visible = (
            select(session.id)
            .where(session.account_id == account_id, ordinary)
            .correlate(None)
        )
        return origins.having(func.bool_and(tree.c.id.in_(visible)))
    return origins.outerjoin(
        session, and_(session.id == tree.c.id, session.account_id == account_id)
    ).having(func.bool_and(ordinary))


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

"""One scoped, keyset-paged relation for Sessions, Find and saved views."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    String,
    Uuid,
    and_,
    any_,
    bindparam,
    case,
    cast,
    column,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    union_all,
    values,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import Grouping

from preloop.models.crud.model_alias import (
    alias_renames,
    current_alias,
    equivalent_aliases,
)
from preloop.models import models
from preloop.schemas.session_reader import SessionQuery

from .agent_settings import private_sources
from .api_usage import unpriced_execution_condition
from .console_search import matches_word, normalize_query, normalized
from .flow_runner import _runner_visibility_clause
from .member_display import member_directory
from .runtime_session import CRUDRuntimeSession, _exclude_internal_usage_condition
from .runtime_session_activity import (
    crud_runtime_session_activity,
    prompt_boundary,
    sessions_with_withheld_prompt,
)
from .session_search_document import (
    SessionSearchFilters,
    _reader_content,
    _reader_vector,
)

Runtime = models.RuntimeSession
Agent = models.ManagedAgent
Binding = models.SessionBinding
Thread = models.FlowConversation
Event = models.RuntimeSessionActivity
Document = models.SessionSearchDocument
Usage = models.ApiUsage


#: Lone subagents named one by one. More of them are looked up in the statement.
LONE_CAP = 500


@dataclass(frozen=True)
class ReaderScope:
    """Resolve permissions for each request, never from a saved definition."""

    account: UUID
    user: UUID
    own_only: bool
    agent_ids: list[UUID] | None
    flow_ids: list[UUID] | None
    configured: list[UUID]
    control: bool
    execute: bool
    costs: bool
    search_content: bool
    builtin_flow_id: UUID | None = None
    builtin_available: bool = False


def agent_candidates(db: Session, account: UUID) -> list[models.ManagedAgent]:
    """Return agents for the optional resource authorizer, before paging."""
    return list(db.scalars(select(Agent).where(Agent.account_id == account)))


def control_enrollments(db: Session, account: UUID) -> list[Any]:
    """Batch just the most recent validation per agent and channel."""
    enrollment = models.ManagedAgentEnrollment
    return list(
        db.execute(
            select(
                enrollment.managed_agent_id,
                Agent.agent_kind,
                enrollment.enrollment_type,
                enrollment.validation_result,
                enrollment.status,
            )
            .join(Agent, Agent.id == enrollment.managed_agent_id)
            .where(enrollment.account_id == account, Agent.account_id == account)
            .distinct(enrollment.managed_agent_id, enrollment.enrollment_type)
            .order_by(
                enrollment.managed_agent_id,
                enrollment.enrollment_type,
                enrollment.created_at.desc(),
                enrollment.id.desc(),
            )
        )
    )


def _agent_key(source: Any) -> Any:
    """Managed principals use an id, harness keys use the part before ':'."""
    return func.split_part(source, ":", 1)


def _agent_map(account: UUID) -> Any:
    """Prefer a typed managed id over a colliding source alias."""
    keys = union_all(
        select(
            Agent.id,
            Agent.session_source_type.label("kind"),
            Agent.session_source_id.label("key"),
            literal(1).label("priority"),
        ).where(Agent.account_id == account),
        select(
            Agent.id, literal("managed_agent"), cast(Agent.id, String), literal(0)
        ).where(Agent.account_id == account),
    ).subquery()
    return (
        select(keys)
        .distinct(keys.c.kind, keys.c.key)
        .order_by(keys.c.kind, keys.c.key, keys.c.priority)
        .cte()
    )


def _controllers(account: UUID) -> Any:
    """Only acknowledged actions can establish or release an operator."""
    command = models.AgentControlCommand
    target = func.coalesce(
        command.envelope["payload"]["target_session_id"].astext,
        cast(command.runtime_session_id, String),
    )
    name = command.envelope["name"].astext
    return (
        select(
            target.label("target"),
            command.acked_at,
            command.managed_agent_id,
            case((name == "request_takeover", command.created_by_user_id)).label(
                "holder"
            ),
        )
        .where(
            command.account_id == account,
            command.kind == "command",
            command.status == "acked",
            name.in_(("request_takeover", "release")),
        )
        .distinct(target, command.managed_agent_id)
        .order_by(
            target,
            command.managed_agent_id,
            command.acked_at.desc().nullslast(),
            command.created_at.desc(),
            command.id.desc(),
        )
        .subquery()
    )


def _runtime(scope: ReaderScope, snapshot: datetime, subject: str | None) -> Any:
    """Resolve source first, then principal, as in the owner check."""
    keys = _agent_map(scope.account)
    controllers = _controllers(scope.account)
    # Match the send fence. Only a newer local heartbeat supersedes a claim.
    reclaimed = and_(
        Agent.control_session_mode == "local",
        Agent.control_last_heartbeat_at > controllers.c.acked_at,
    )
    holder = case((reclaimed, None), else_=controllers.c.holder)
    src, principal = keys.alias(), keys.alias()
    last = func.coalesce(Runtime.last_activity_at, Runtime.started_at)
    ended = or_(
        Runtime.ended_at.is_not(None), Runtime.turn_state.is_not_distinct_from("ended")
    )
    state = case(
        (ended, "ended"),
        (
            last >= snapshot - CRUDRuntimeSession.ACTIVE_WINDOW,
            "live",
        ),
        else_="idle",
    )
    location = Runtime.terminal_location
    herdr = location["multiplexer"].astext.is_not_distinct_from("herdr")
    closed = and_(
        herdr,
        or_(
            location["pane_closed_at"].astext.is_not(None),
            location["state"].astext.in_(("closed", "pane_closed")),
        ),
    )
    native = or_(
        Runtime.session_source_type.in_(("claude_code", "codex")),
        and_(Runtime.session_source_type == "custom", Agent.agent_kind == "codex"),
    )
    # Control queues offline prompts only for a verified, addressable channel.
    reachable = or_(
        Agent.control_reachable_session_ids.is_(None),
        Agent.runtime_session_id == Runtime.id,
        Runtime.session_source_id == Agent.session_source_id,
        Agent.control_reachable_session_ids.op("?")(
            func.split_part(Runtime.session_source_id, ":", 2)
        ),
        and_(native, Runtime.control_owned.is_(True)),
    )
    admitted = and_(
        literal(scope.control),
        or_(holder.is_(None), holder == scope.user),
        ~ended,
        Agent.id.in_(scope.configured),
        Agent.lifecycle_state == "active",
        Runtime.parent_session_id.is_(None),
        Runtime.control_owned.is_not(False),
        or_(~native, Runtime.control_owned.is_(True)),
        reachable,
        ~func.coalesce(closed, False),
    )
    query = (
        select(
            cast(Runtime.id, String).label("id"),
            Runtime.id.label("runtime_id"),
            literal(None, type_=Thread.id.type).label("conversation_id"),
            Runtime.started_at.label("started"),
            last.label("activity"),
            Runtime.ended_at.label("ended"),
            state.label("state"),
            Runtime.session_source_type.label("source"),
            Agent.id.label("agent_id"),
            func.coalesce(Agent.agent_kind, Runtime.session_source_type).label("kind"),
            func.coalesce(Agent.display_name, Runtime.runtime_principal_name).label(
                "name"
            ),
            func.coalesce(Runtime.title, Runtime.alias).label("title"),
            case(
                (
                    and_(herdr, func.jsonb_typeof(location["tab_label"]) == "string"),
                    func.left(location["tab_label"].astext, 512),
                )
            ).label("tab"),
            location["workspace_id"].astext.label("workspace"),
            func.coalesce(admitted, False).label("admitted"),
            (Agent.owner_user_id == scope.user).label("owner"),
            holder.label("holder"),
            Runtime.turn_state.label("turn_state"),
            case(
                (Runtime.parent_session_id.is_not(None), "subagent"),
                (closed, "pane_closed"),
                (and_(native, Runtime.control_owned.is_not(True)), "ownership"),
                else_="unreachable",
            ).label("routing_reason"),
            case(
                (Runtime.parent_session_id != Runtime.id, Runtime.parent_session_id)
            ).label("parent"),
            Runtime.subagent_role.label("role"),
            Agent.owner_user_id.label("owner_id"),
            Agent.enrollment_hostname.label("enrolled"),
            Runtime.desktop_endpoint_id.label("endpoint"),
            case(
                (
                    Runtime.session_source_type == "flow_execution",
                    Runtime.session_source_id,
                )
            ).label("run_key"),
        )
        .select_from(Runtime)
        .outerjoin(
            src,
            and_(
                src.c.kind == Runtime.session_source_type,
                src.c.key == _agent_key(Runtime.session_source_id),
            ),
        )
        .outerjoin(
            principal,
            and_(
                principal.c.kind == Runtime.runtime_principal_type,
                principal.c.key == _agent_key(Runtime.runtime_principal_id),
            ),
        )
        .outerjoin(Agent, Agent.id == func.coalesce(src.c.id, principal.c.id))
        .outerjoin(
            controllers,
            and_(
                controllers.c.target == cast(Runtime.id, String),
                controllers.c.managed_agent_id == Agent.id,
            ),
        )
        .where(
            Runtime.account_id == scope.account,
            Runtime.created_at <= snapshot,
            or_(
                Runtime.session_source_type != "flow_execution",
                Runtime.session_source_id.notin_(private_sources(scope.account)),
            ),
            ~select(Binding.id)
            .where(
                Binding.account_id == scope.account,
                Binding.runtime_session_id == Runtime.id,
            )
            .exists(),
        )
    )
    if subject:
        query = query.where(
            literal(False)
            if subject.startswith("thread-")
            else Runtime.id == UUID(subject)
        )
    if scope.flow_ids is not None:
        run = models.FlowExecution
        query = query.where(
            or_(
                Runtime.session_source_type != "flow_execution",
                Runtime.session_source_id.in_(
                    select(cast(run.id, String)).where(run.flow_id.in_(scope.flow_ids))
                ),
            )
        )
    if scope.own_only:
        query = query.where(Agent.owner_user_id == scope.user)
    if scope.agent_ids is not None:
        query = query.where(or_(Agent.id.is_(None), Agent.id.in_(scope.agent_ids)))
    return query


def _hosted(
    scope: ReaderScope,
    snapshot: datetime,
    now: datetime,
    subject: str | None,
    *,
    include_opening: bool,
) -> Any:
    """Collapse all run aliases to the first explicitly bound runtime."""
    flow = models.Flow
    first = (
        select(Binding.conversation_id, Binding.runtime_session_id)
        .where(Binding.account_id == scope.account)
        .distinct(Binding.conversation_id)
        .order_by(Binding.conversation_id, Binding.first_turn, Binding.id)
        .subquery()
    )
    runtime_id = first.c.runtime_session_id
    ended = or_(Thread.end_requested, Thread.state.in_(("ended", "failed")))
    admitted = and_(
        literal(scope.execute),
        or_(flow.builtin_agent.is_(False), literal(scope.builtin_available)),
        Thread.owner_user_id == scope.user,
        ~ended,
        Thread.turns < Thread.max_turns,
        Thread.execution_id.is_not(None),
        or_(
            Thread.state == "stopped",
            and_(
                Thread.state == "waiting",
                or_(Thread.idle_deadline.is_(None), Thread.idle_deadline > now),
            ),
        ),
    )
    query = (
        select(
            func.coalesce(
                cast(runtime_id, String), "thread-" + cast(Thread.id, String)
            ),
            runtime_id,
            Thread.id,
            Thread.created_at,
            Thread.updated_at,
            case((ended, Thread.updated_at)),
            case(
                (ended, "ended"),
                (
                    and_(
                        Thread.state.in_(("starting", "working")),
                        Thread.updated_at
                        >= snapshot - CRUDRuntimeSession.ACTIVE_WINDOW,
                    ),
                    "live",
                ),
                else_="idle",
            ),
            case((flow.builtin_agent, "preloop_agent"), else_="hosted"),
            literal(None, type_=Agent.id.type),
            flow.agent_type,
            flow.name,
            case(
                (
                    flow.builtin_agent,
                    select(func.left(models.FlowConversationMessage.text, 128))
                    .where(
                        models.FlowConversationMessage.conversation_id == Thread.id,
                        models.FlowConversationMessage.turn == 1,
                    )
                    .correlate(Thread)
                    .scalar_subquery(),
                ),
                else_=flow.name,
            )
            if include_opening
            else flow.name,
            literal(None, String),
            literal(None, String),
            admitted,
            Thread.owner_user_id == scope.user,
            literal(None, type_=Thread.owner_user_id.type),
            Thread.state,
            literal("conversation"),
            literal(None, type_=Runtime.id.type),
            literal(None, String),
            Thread.owner_user_id,
            literal(None, String),
            literal(None, String),
            cast(Thread.execution_id, String),
        )
        .select_from(Thread)
        .join(flow, and_(Thread.flow_id == flow.id, flow.account_id == scope.account))
        .outerjoin(first, first.c.conversation_id == Thread.id)
        .where(
            Thread.account_id == scope.account,
            # A workspace nobody has written in is not a session.
            Thread.origin != "workspace",
            Thread.created_at <= snapshot,
            or_(
                flow.builtin_agent.is_(False),
                and_(
                    Thread.owner_user_id == scope.user, flow.id == scope.builtin_flow_id
                ),
            ),
        )
    )
    if subject:
        if subject.startswith("thread-"):
            query = query.where(Thread.id == UUID(subject[7:]))
        else:
            query = query.where(
                Thread.id.in_(
                    select(Binding.conversation_id).where(
                        Binding.account_id == scope.account,
                        Binding.runtime_session_id == UUID(subject),
                    )
                )
            )
    if scope.own_only:
        query = query.where(Thread.owner_user_id == scope.user)
    if scope.flow_ids is not None:
        query = query.where(Thread.flow_id.in_(scope.flow_ids))
    return query


def _routed(account: UUID, runtime_id: Any) -> Any:
    """Join a retained receipt to its runtime or explicitly linked thread."""
    return and_(Binding.account_id == account, Binding.runtime_session_id == runtime_id)


def _identity(runtime_id: Any) -> Any:
    """Aggregate all runs of a hosted thread together."""
    return func.coalesce(
        "thread-" + cast(Binding.conversation_id, String), cast(runtime_id, String)
    )


def _matches(scope: ReaderScope, text: str, snippets: bool) -> Any:
    """Search only the returnable corpus. Never open gateway bodies."""
    target = _identity(Document.runtime_session_id)
    filters = SessionSearchFilters(withhold_gateway_cost=not scope.costs)
    return (
        select(
            target.label("target"),
            Document.source_id.label("match_id"),
            (
                func.left(_reader_content(not scope.costs), 320)
                if snippets
                else literal(None)
            ).label("excerpt"),
        )
        .select_from(Document)
        .outerjoin(Binding, _routed(scope.account, Document.runtime_session_id))
        .where(
            Document.account_id == scope.account,
            Document.redaction_state.in_(("clear", "redacted")),
            _reader_vector(filters).op("@@")(func.websearch_to_tsquery("simple", text)),
        )
        .distinct(target)
        .order_by(target, Document.occurred_at.desc(), Document.id.desc())
        .subquery()
    )


def _one_of(column: Any, ids: list[UUID]) -> Any:
    """Match ``column`` against ``ids`` bound as one array parameter.

    An expanding ``IN`` list binds one parameter per id; an agent with a long
    history would build a very large statement and can pass the server's
    parameter limit.

    Args:
        column: The UUID column to test.
        ids: The accepted values.

    Returns:
        The ``column = ANY(:ids)`` condition.
    """
    return column == any_(bindparam(None, ids, type_=ARRAY(Uuid)))


def _metered(
    scope: ReaderScope,
    runtime_ids: list[UUID] | None = None,
    threads: list[UUID] | None = None,
) -> Any:
    """Map each receipt once, including execution-only usage before binding."""
    message = models.FlowConversationMessage
    run = models.FlowExecution
    # Multiple turns can name one execution. A second thread claiming the
    # same run is different: do not infer an owner from the visible page.
    other, claim = aliased(Thread), aliased(message)
    ambiguous = (
        select(claim.id)
        .join(other, other.id == claim.conversation_id)
        .where(
            other.flow_id == Thread.flow_id,
            other.id != Thread.id,
            claim.execution_id == message.execution_id,
        )
        .exists()
    )
    runs = (
        select(
            message.execution_id,
            message.conversation_id,
            Thread.owner_user_id,
            Thread.flow_id,
        )
        .join(Thread, Thread.id == message.conversation_id)
        .join(run, run.id == message.execution_id)
        .where(
            Thread.account_id == scope.account,
            run.flow_id == Thread.flow_id,
            ~ambiguous,
        )
    )
    if threads is not None:
        runs = runs.where(_one_of(message.conversation_id, threads))
    executions = runs.distinct().subquery()
    # A missing price has no unit to contribute. Older priced receipts
    # without a currency use the same USD default as the session case.
    currency = case(
        (
            Usage.estimated_cost.is_not(None),
            func.upper(func.coalesce(Usage.currency, "USD")),
        )
    ).label("currency")
    fields = (
        Usage.id,
        Usage.timestamp,
        Usage.model_alias,
        Usage.estimated_cost,
        Usage.cost_source,
        Usage.status_code,
        unpriced_execution_condition().label("unpriced"),
        currency,
    )
    criteria = (
        Usage.account_id == scope.account,
        Usage.action_type == "model_gateway",
        _exclude_internal_usage_condition(),
    )
    # Older receipts need not carry every reference. Populated references
    # must agree with the thread, just as they must for binding repair.
    bound = (
        select(Thread.id)
        .join(run, run.flow_id == Thread.flow_id)
        .where(
            Thread.account_id == scope.account,
            Thread.id == Binding.conversation_id,
            run.id == Binding.execution_id,
            or_(Usage.flow_execution_id.is_(None), Usage.flow_execution_id == run.id),
            or_(Usage.flow_id.is_(None), Usage.flow_id == Thread.flow_id),
            or_(Usage.user_id.is_(None), Usage.user_id == Thread.owner_user_id),
        )
        .correlate(Binding, Usage)
        .exists()
    )
    runtime = (
        select(_identity(Usage.runtime_session_id).label("target"), *fields)
        .select_from(Usage)
        .outerjoin(Binding, _routed(scope.account, Usage.runtime_session_id))
        .where(
            *criteria,
            Usage.runtime_session_id.is_not(None),
            or_(Binding.id.is_(None), bound),
        )
    )
    if runtime_ids is not None and threads:
        # Keep long histories in the database. A single set of candidate
        # ids lets the usage lookup probe the runtime index for each id.
        aliases = select(Binding.runtime_session_id).where(
            Binding.account_id == scope.account,
            _one_of(Binding.conversation_id, threads),
        )
        direct = select(Runtime.id).where(
            Runtime.account_id == scope.account, _one_of(Runtime.id, runtime_ids)
        )
        runtime = runtime.where(Usage.runtime_session_id.in_(direct.union_all(aliases)))
    elif runtime_ids is not None:
        runtime = runtime.where(_one_of(Usage.runtime_session_id, runtime_ids))
    hosted = (
        select("thread-" + cast(executions.c.conversation_id, String), *fields)
        .select_from(Usage)
        .join(executions, executions.c.execution_id == Usage.flow_execution_id)
        .where(
            *criteria,
            Usage.runtime_session_id.is_(None),
            or_(Usage.flow_id.is_(None), Usage.flow_id == executions.c.flow_id),
            or_(Usage.user_id.is_(None), Usage.user_id == executions.c.owner_user_id),
        )
    )
    return union_all(runtime, hosted).subquery()


def _filtered_sessions(
    db: Session,
    scope: ReaderScope,
    request: SessionQuery,
    snapshot: datetime,
    now: datetime,
    subject: str | None,
) -> tuple[Any, Any, Any]:
    """Share the exact visibility and criteria predicate with draft previews."""
    filters = request.filters
    # The personal thread title is itself an excerpt from the first message.
    names_only = request.find_scope is not None or not scope.search_content
    sessions = union_all(
        _runtime(scope, snapshot, subject),
        _hosted(
            scope,
            snapshot,
            now,
            subject,
            include_opening=not names_only and request.include_snippet_text,
        ),
    ).subquery()
    s = sessions.c
    target = func.coalesce("thread-" + cast(s.conversation_id, String), s.id)
    query = select(sessions, target.label("target"))
    for field, value in (
        (s.state, filters.state),
        (s.source, filters.source),
        (s.agent_id, filters.agent_id),
        (s.kind, filters.agent_kind),
        (s.workspace, filters.workspace_id),
    ):
        if value is not None:
            query = query.where(field == value)
    if filters.model:
        metered = _metered(scope).c
        query = query.where(
            target.in_(
                select(metered.target).where(
                    metered.model_alias.in_(
                        equivalent_aliases(db, scope.account, filters.model)
                    )
                )
            )
        )
    if filters.can_continue:
        query = query.where(s.admitted)
    start = filters.start_date
    if filters.relative_minutes:
        start = snapshot - timedelta(minutes=filters.relative_minutes)
    if start:
        query = query.where(s.activity >= start)
    if filters.end_date:
        query = query.where(s.activity < filters.end_date)
    if filters.has_artifacts:
        artifact = models.RuntimeSessionArtifact
        holders = (
            select(_identity(artifact.runtime_session_id))
            .select_from(artifact)
            .outerjoin(Binding, _routed(scope.account, artifact.runtime_session_id))
            .where(
                artifact.account_id == scope.account,
                artifact.availability == "available",
                or_(artifact.expires_at.is_(None), artifact.expires_at > now),
            )
        )
        if filters.has_artifacts != "any":
            holders = holders.where(artifact.kind == filters.has_artifacts)
        query = query.where(target.in_(holders))
    text = request.query.strip()
    if request.find_scope is not None and text:
        # Keep transcript hits out of Find, including before the page limit.
        labels = (normalized(s.title), normalized(s.name), normalized(s.tab))
        query = query.where(
            *(
                or_(*(matches_word(label, word) for label in labels))
                for word in normalize_query(text).split()
            )
        )
        return query, sessions, target
    if text and not names_only and filters.source == "preloop_agent":
        message = models.FlowConversationMessage
        query = query.where(
            select(message.id)
            .where(
                message.conversation_id == s.conversation_id,
                or_(
                    message.text.icontains(text, autoescape=True),
                    message.answer.icontains(text, autoescape=True),
                ),
            )
            .exists()
        )
    elif text:
        matches = [
            column.icontains(text, autoescape=True)
            for column in (s.title, s.name, s.tab)
        ]
        if not names_only:
            hits = _matches(scope, text, request.include_snippet_text)
            query = query.outerjoin(hits, hits.c.target == target).add_columns(
                hits.c.match_id, hits.c.excerpt
            )
            matches.append(hits.c.target.is_not(None))
        query = query.where(or_(*matches))
    return query, sessions, target


def preview_target(
    db: Session,
    scope: ReaderScope,
    viewer: ReaderScope,
    request: SessionQuery,
    now: datetime,
) -> str | None:
    """Prefer recent examples and the edge of the member's visibility.

    Only the author's matches are candidates. The second scope orders them,
    without applying the author's search words to the member's work.
    """
    query, sessions, target = _filtered_sessions(db, scope, request, now, now, None)
    s = sessions.c
    message = models.FlowConversationMessage
    hosted = select(message.id).where(message.conversation_id == s.conversation_id)
    runtime = select(Event.id).where(
        Event.account_id == scope.account,
        Event.runtime_session_id == s.runtime_id,
        prompt_boundary(),
    )
    order = [(s.activity >= now - timedelta(days=30)).desc()]
    if viewer.own_only or viewer.agent_ids is not None or viewer.flow_ids is not None:
        visible, _, identity = _filtered_sessions(
            db, viewer, SessionQuery.model_validate({}), now, now, None
        )
        order.append(target.in_(visible.with_only_columns(identity)).asc())
    result = db.scalar(
        query.with_only_columns(target)
        .where(
            or_(
                hosted.exists(),
                and_(s.conversation_id.is_(None), runtime.exists()),
            )
        )
        .order_by(*order, s.activity.desc(), s.id.desc())
        .limit(1)
    )
    return str(result) if result is not None else None


def visible_target(db: Session, scope: ReaderScope, target: str, now: datetime) -> bool:
    """Resolve that exact turn route under a fresh reader's resource scope."""
    query, _, identity = _filtered_sessions(
        db, scope, SessionQuery.model_validate({}), now, now, target
    )
    return bool(db.scalar(select(query.where(identity == target).exists())))


def agent_sessions(
    db: Session, scope: ReaderScope, agent_id: UUID, snapshot: datetime
) -> Any:
    """Select the same visible identities as the agent's All sessions link.

    The caller applies the range separately to session activity and individual
    events. A session can have calls in a historical range and newer activity.
    """
    request = SessionQuery.model_validate({"filters": {"agent_id": agent_id}})
    query, _, _ = _filtered_sessions(db, scope, request, snapshot, snapshot, None)
    return query.subquery()


def _single_currency_total(receipts: Any) -> Any:
    """Return no amount when the priced receipts use different currencies."""
    return case(
        (
            func.min(receipts.currency) == func.max(receipts.currency),
            func.sum(receipts.estimated_cost),
        )
    )


def agent_range_cost(
    db: Session, scope: ReaderScope, agent_id: UUID, since: datetime, until: datetime
) -> float | None:
    """Sum only visible receipts and leave missing or partial prices unknown."""
    if not scope.costs:
        return None
    visible = agent_sessions(db, scope, agent_id, datetime.now(UTC))
    sessions = db.execute(
        select(visible.c.target, visible.c.runtime_id, visible.c.conversation_id)
    ).all()
    if not sessions:
        return None
    # Probe usage by the agent's own runs, as page_facts does. Mapping every
    # receipt of the account first read about 400 thousand rows a month on a
    # large account to keep the few belonging to this agent.
    receipts = _metered(
        scope,
        [row.runtime_id for row in sessions if row.runtime_id],
        [row.conversation_id for row in sessions if row.conversation_id],
    ).c
    row = db.execute(
        select(
            _single_currency_total(receipts),
            func.count().filter(receipts.estimated_cost.is_(None)),
        ).where(
            receipts.target.in_(select(visible.c.target)),
            receipts.timestamp >= since,
            receipts.timestamp < until,
        )
    ).one()
    return float(row[0]) if row[0] is not None and not row[1] else None


def collection(
    db: Session,
    scope: ReaderScope,
    request: SessionQuery,
    snapshot: datetime,
    now: datetime,
    position: tuple[int, float, str] | None,
    subject: str | None,
) -> tuple[list[Any], int, int]:
    """Use one predicate for count and page, including rechecks on continuation.

    Returns the rows, their number, and how many matching subagents ``nest``
    left out because their parent matches too.
    """
    filters = request.filters
    query, sessions, target = _filtered_sessions(
        db, scope, request, snapshot, now, subject
    )
    s = sessions.c
    if request.parent_id:
        query = query.where(s.parent == request.parent_id)
    nested = 0
    if request.nest:
        matched = query.cte("matched").c
        listed = select(matched.runtime_id).where(matched.runtime_id.is_not(None))
        lone = and_(matched.parent.is_not(None), matched.parent.notin_(listed))
        ids = func.array_agg(matched.runtime_id, type_=ARRAY(Runtime.id.type))
        total, everything, alone = db.execute(
            select(
                func.count().filter(or_(matched.parent.is_(None), lone)),
                func.count(),
                Grouping(ids.filter(lone))[1 : LONE_CAP + 1],
            )
        ).one()
        nested = everything - total
        if nested and len(alone or ()) <= LONE_CAP:
            # Naming the few subagents whose parent is not listed spares the
            # page a second look at every session.
            query = query.where(
                or_(s.parent.is_(None), _one_of(s.runtime_id, alone or []))
            )
        elif nested:
            query = query.where(or_(s.parent.is_(None), s.parent.notin_(listed)))
    else:
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    if not total or request.count_only:
        return [], total, nested
    if filters.sort in {"cost", "requests"}:
        receipts = _metered(scope).c
        usage = (
            select(
                receipts.target,
                func.count().label("requests"),
                _single_currency_total(receipts).label("cost"),
            )
            .group_by(receipts.target)
            .subquery()
        )
        query = query.outerjoin(usage, usage.c.target == target)
    exchange = (
        select(func.max(Event.timestamp))
        .where(
            Event.account_id == scope.account,
            Event.runtime_session_id == s.runtime_id,
            Event.activity_type.in_(
                ("user_prompt", "transcript_message", "agent_control_message")
            ),
            Event.metadata_["kind"].astext.is_distinct_from("interrupt"),
            Event.metadata_["source"].astext.is_distinct_from("agent_control_progress"),
        )
        .correlate(sessions)
        .scalar_subquery()
    )
    query = query.add_columns(exchange.label("exchange"))
    rank = (
        case((s.state == "live", 1), else_=0) if filters.sort == "live" else literal(0)
    )
    if request.find_scope is not None and request.query.strip():
        text = normalize_query(request.query)
        rank = case(
            (normalized(s.title) == text, 3),
            (normalized(s.tab) == text, 2),
            (normalized(s.name) == text, 1),
            else_=0,
        )
    key: Any = func.extract("epoch", s.activity)
    if filters.sort == "live" and filters.can_continue:
        key = func.extract("epoch", func.coalesce(exchange, s.activity))
    elif filters.sort == "started":
        key = func.extract("epoch", s.started)
    elif filters.sort == "cost":
        key = func.coalesce(usage.c.cost, -1.0)
    elif filters.sort == "requests":
        key = func.coalesce(usage.c.requests, 0)
    if position:
        query = query.where(
            tuple_(rank, key, s.id) < tuple_(*(literal(value) for value in position))
        )
    # Order by the selected labels. A driver that inlines a constant rank
    # would otherwise produce ORDER BY 0, an invalid PostgreSQL column index.
    rank_column = rank.label("rank")
    sort_column = key.label("sort_key")
    page = (
        query.add_columns(rank_column, sort_column)
        .order_by(rank_column.desc(), sort_column.desc(), s.id.desc())
        .limit(request.limit + 1)
    )
    return list(db.execute(page)), total, nested


def lineage(
    db: Session, scope: ReaderScope, rows: list[Any], snapshot: datetime
) -> tuple[dict[UUID, Any], dict[UUID, dict[str, int]]]:
    """Read the parents of a page and count what runs below each of its rows.

    Three statements for the whole page, whatever its size or the depth. Only
    sessions this reader may see are named or counted.

    Returns:
        Visible parents by runtime id, and counts by runtime id.
    """
    own = [row.runtime_id for row in rows if row.runtime_id]
    parents = {row.parent for row in rows if row.parent}
    tree = (
        select(Runtime.id, Runtime.parent_session_id)
        .where(
            Runtime.account_id == scope.account, _one_of(Runtime.parent_session_id, own)
        )
        .cte("below", recursive=True)
    )
    child = aliased(Runtime)
    # UNION, not UNION ALL: a damaged lineage that loops still ends.
    tree = tree.union(
        select(child.id, child.parent_session_id).where(
            child.account_id == scope.account, child.parent_session_id == tree.c.id
        )
    )
    below: dict[UUID, UUID] = {
        row.id: row.parent_session_id for row in db.execute(select(tree))
    }
    if not below and not parents:
        return {}, {}
    seen = union_all(
        _runtime(scope, snapshot, None).where(
            _one_of(Runtime.id, list(parents | below.keys()))
        ),
        _hosted(scope, snapshot, snapshot, None, include_opening=False).where(
            Thread.id.in_(
                select(Binding.conversation_id).where(
                    Binding.account_id == scope.account,
                    _one_of(Binding.runtime_session_id, list(parents)),
                )
            )
        ),
    ).subquery()
    visible = {row.runtime_id: row for row in db.execute(select(seen))}
    counts: dict[UUID, dict[str, int]] = {}
    roots = set(own)
    for session_id in below:
        row = visible.get(session_id)
        if row is None:
            continue
        done = row.state == "ended" or row.turn_state == "your_turn"
        passed = {session_id}
        parent = below.get(session_id)
        while parent is not None and parent not in passed:
            if parent in roots:
                count = counts.setdefault(
                    parent, {"total": 0, "running": 0, "finished": 0}
                )
                count["total"] += 1
                count["finished"] += done
                count["running"] += not done and row.state == "live"
            passed.add(parent)
            # A subagent below a hidden one cannot be reached from here.
            parent = below.get(parent) if parent in visible else None
    return visible, counts


def subscription_values(
    db: Session, account: UUID, runtime_ids: list[UUID]
) -> dict[str, tuple[int, float]]:
    """Read the list price of covered requests from the stored counters.

    Summing it from the requests would open every stored request body.

    Args:
        db: Database session.
        account: The reader's account.
        runtime_ids: Sessions to read.

    Returns:
        ``{session id: (requests with a list price, their total in USD)}``.
        Empty until the counters hold all earlier requests.
    """
    from preloop.models.crud.managed_agent import _stored_totals_ready

    if not runtime_ids or not _stored_totals_ready(db):
        return {}
    total = models.AgentUsageTotal
    return {
        str(session): (int(covered), float(value))
        for session, covered, value in db.execute(
            select(
                total.session_id,
                func.sum(total.sub_covered),
                func.sum(total.sub_equivalent),
            )
            .where(total.account_id == account, _one_of(total.session_id, runtime_ids))
            .group_by(total.session_id)
        )
    }


def _covered_values(
    db: Session, scope: ReaderScope, rows: list[Any]
) -> dict[str, tuple[int, float]]:
    """Read ``subscription_values`` per row; a thread adds up all its runs."""
    targets = {row.runtime_id: row.target for row in rows if row.runtime_id}
    threads = [row.conversation_id for row in rows if row.conversation_id]
    if threads:
        bound = select(Binding.runtime_session_id, Binding.conversation_id).where(
            Binding.account_id == scope.account,
            _one_of(Binding.conversation_id, threads),
        )
        for runtime_id, thread in db.execute(bound):
            targets[runtime_id] = f"thread-{thread}"
    values = subscription_values(db, scope.account, list(targets))
    totals: dict[str, tuple[int, float]] = {}
    for runtime_id, target in targets.items():
        if value := values.get(str(runtime_id)):
            covered, price = totals.get(target, (0, 0.0))
            totals[target] = (covered + value[0], price + value[1])
    return totals


def subscription_facts(
    requests: int, value: tuple[int, float] | None
) -> dict[str, Any] | None:
    """Describe covered requests, or nothing when there are none."""
    if not requests:
        return None
    return dict(
        request_count=requests,
        covered_requests=value[0] if value else None,
        api_equivalent_cost=value[1] if value else None,
    )


def page_facts(
    db: Session,
    scope: ReaderScope,
    rows: list[Any],
    *,
    captured_since: datetime | None,
    snapshot: datetime,
    include_opening: bool = True,
) -> dict[str, dict[str, Any]]:
    """Load facts only for visible page ids, in a fixed number of queries.

    ``captured_since`` is the account's history cutoff, the same one the turns
    of a session are read with.
    """
    runtime_ids = [row.runtime_id for row in rows if row.runtime_id]
    threads = [row.conversation_id for row in rows if row.conversation_id]
    agents = [row.agent_id for row in rows if row.agent_id]
    facts: dict[str, dict[str, Any]] = {row.target: {} for row in rows}
    if agents:
        by_id = {
            agent.id: agent
            for agent in db.scalars(
                select(Agent).where(
                    Agent.account_id == scope.account, Agent.id.in_(agents)
                )
            )
        }
        for row in rows:
            facts[row.target]["agent"] = by_id.get(row.agent_id)
    if threads:
        for thread in db.scalars(
            select(Thread).where(
                Thread.account_id == scope.account, Thread.id.in_(threads)
            )
        ):
            facts[f"thread-{thread.id}"]["thread"] = thread
    if not rows:
        return facts
    # Only the cost and request sorts aggregate an entire account. Everything
    # else, including a direct deep link, probes usage by the page's run ids.
    receipts = _metered(scope, runtime_ids, threads).c
    latest = (
        select(
            receipts.target,
            receipts.model_alias,
            func.count().over(partition_by=receipts.target).label("requests"),
            # The rule of Gateway traffic and Spend: a covered request and one
            # that used no tokens, such as a refused one, miss no price.
            func.count()
            .filter(receipts.unpriced.is_not(True))
            .over(partition_by=receipts.target),
            func.count()
            .filter(receipts.status_code >= 400)
            .over(partition_by=receipts.target),
            func.count()
            .filter(receipts.cost_source == "subscription")
            .over(partition_by=receipts.target),
            func.min(receipts.currency).over(partition_by=receipts.target),
            func.max(receipts.currency).over(partition_by=receipts.target),
            func.sum(receipts.estimated_cost)
            .over(partition_by=receipts.target)
            .label("cost"),
        )
        .where(receipts.target.in_(list(facts)))
        .distinct(receipts.target)
        .order_by(receipts.target, receipts.timestamp.desc(), receipts.id.desc())
    )
    values = _covered_values(db, scope, rows) if scope.costs else {}
    renames = alias_renames(db, scope.account)
    for key, model, requests, priced, failed, covered, low, high, cost in db.execute(
        latest
    ):
        facts[key].update(
            subscription=subscription_facts(covered, values.get(key)),
            model=current_alias(renames, model),
            requests=requests,
            priced=priced,
            failed=failed,
            currency=low if low == high else "MIXED",
            cost=cost if low == high else None,
        )
    untitled = [row.runtime_id for row in rows if row.runtime_id and not row.title]
    if untitled and include_opening and scope.search_content:
        opening = (
            select(
                Document.runtime_session_id,
                func.left(_reader_content(not scope.costs), 120),
            )
            .where(
                Document.account_id == scope.account,
                Document.runtime_session_id.in_(untitled),
                Document.role == "user",
                Document.redaction_state.in_(("clear", "redacted")),
                Document.runtime_session_id.notin_(
                    sessions_with_withheld_prompt(untitled)
                ),
            )
            .distinct(Document.runtime_session_id)
            .order_by(
                Document.runtime_session_id,
                Document.occurred_at,
                Document.chunk_index,
                Document.id,
            )
        )
        for runtime_id, prompt in db.execute(opening):
            if str(runtime_id) in facts:
                facts[str(runtime_id)]["prompt"] = prompt.strip().split("\n", 1)[0]
        # A subagent has no hook of its own. Its task is in its first request.
        unnamed = [
            id
            for id in untitled
            if str(id) in facts
            and (facts[str(id)].get("prompt") or "<").startswith("<")
        ]
        if unnamed:
            for runtime_id, prompt in crud_runtime_session_activity.opening_prompts(
                db,
                account_id=scope.account,
                session_ids=unnamed,
                captured_since=captured_since,
            ).items():
                facts[str(runtime_id)]["prompt"] = prompt.split("\n", 1)[0][:120]
    visible, below = lineage(db, scope, rows, snapshot)
    for row in rows:
        facts[row.target]["parent"] = visible.get(row.parent)
        facts[row.target]["below"] = below.get(row.runtime_id)
    command = models.AgentControlCommand
    queues = (
        select(command.runtime_session_id, func.count())
        .where(
            command.account_id == scope.account,
            command.runtime_session_id.in_(runtime_ids),
            command.kind == "command",
            command.status == "pending",
            command.envelope["name"].astext == "send_message",
        )
        .group_by(command.runtime_session_id)
    )
    for runtime_id, count in db.execute(queues):
        if str(runtime_id) in facts:
            facts[str(runtime_id)]["queued"] = count
    prompts = func.count().filter(prompt_boundary())
    counts = (
        select(
            Event.runtime_session_id,
            prompts,
            func.count().filter(Event.activity_type == "model_gateway_call"),
        )
        .where(
            Event.account_id == scope.account, Event.runtime_session_id.in_(runtime_ids)
        )
        .group_by(Event.runtime_session_id)
    )
    for runtime_id, turns, calls in db.execute(counts):
        if str(runtime_id) in facts:
            facts[str(runtime_id)]["turns"] = turns or calls
    return facts


def _identifier(key: str | None) -> UUID | None:
    """Parse external keys before lookup so indexes stay on UUID columns."""
    try:
        return UUID(key) if key else None
    except ValueError:
        return None


def session_labels(
    db: Session,
    scope: ReaderScope,
    rows: list[Any],
    *,
    members: bool,
    agents: bool,
    desktops: bool,
    flows: bool,
) -> list[Any]:
    """Look up only visible page rows and their visible immediate parents."""
    page = values(
        column("key", String),
        column("owner_id", Uuid),
        column("holder", Uuid),
        column("runtime_id", Uuid),
        column("endpoint", String),
        column("endpoint_pk", Uuid),
        column("agent_id", Uuid),
        column("run_id", Uuid),
        name="session_labels",
    ).data(
        [
            (
                row.id,
                row.owner_id if members else None,
                row.holder if members else None,
                row.runtime_id if agents and not row.run_key else None,
                row.endpoint if desktops else None,
                _identifier(row.endpoint) if desktops else None,
                row.agent_id,
                _identifier(row.run_key) if flows else None,
            )
            for row in rows
        ]
    )
    # A VALUES column containing only NULLs has type text in PostgreSQL.
    c = page.c

    def member(key: Any) -> Any:
        """Probe a single membership without account-wide name ranking."""
        directory = member_directory([scope.account], email=False)
        label = (
            select(directory.c.display_name)
            .where(directory.c.id == cast(key, Uuid))
            .correlate(page)
            .scalar_subquery()
        )
        return case((key.is_not(None), label))

    spawn = models.SessionSpawn
    worker = (
        select(spawn.host)
        .where(
            spawn.account_id == scope.account,
            spawn.runtime_session_id == cast(c.runtime_id, Uuid),
        )
        .order_by(spawn.created_at.desc(), spawn.id.desc())
        .limit(1)
        .correlate(page)
        .scalar_subquery()
    )
    endpoint = models.DesktopEndpoint
    desktop = (
        select(endpoint.hostname)
        .where(
            endpoint.account_id == scope.account,
            endpoint.runner_id.is_(None),
            or_(
                endpoint.managed_agent_id.is_(None),
                endpoint.managed_agent_id == cast(c.agent_id, Uuid),
            ),
            or_(
                endpoint.id == cast(c.endpoint_pk, Uuid),
                endpoint.endpoint_id == c.endpoint,
            ),
        )
        .order_by((endpoint.id == cast(c.endpoint_pk, Uuid)).desc())
        .limit(1)
        .correlate(page)
        .scalar_subquery()
    )
    run, flow, runner = models.FlowExecution, models.Flow, models.FlowRunner
    has_runs = flows and any(row.run_key for row in rows)
    allowed = (
        _runner_visibility_clause(db, scope.account) if has_runs else literal(False)
    )
    # Keep execution lookups on the primary key even on a mixed page.
    execution = (
        select(run.flow_id, run.runner_id, run.agent_session_reference)
        .join(flow, flow.id == run.flow_id)
        .where(
            literal(has_runs),
            c.run_id.is_not(None),
            run.id == cast(c.run_id, Uuid),
            flow.account_id == scope.account,
        )
        .limit(1)
        .correlate(page)
        .lateral()
    )
    # Older leases only stored runner:<uuid>:<execution>. Guard the cast:
    # queued and malformed references must neither fail nor name a runner.
    reference = execution.c.agent_session_reference
    lease_id = case(
        (
            reference.regexp_match(
                r"^runner:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32}):"
            ),
            cast(func.split_part(reference, ":", 2), Uuid),
        )
    )
    assigned = func.coalesce(execution.c.runner_id, lease_id)
    # A normal outer join can hash the whole runner fleet for 50 rows.
    visible = (
        select(runner)
        .where(runner.id == assigned, allowed)
        .limit(1)
        .correlate(execution)
        .lateral()
    )
    visible_runner = aliased(runner, visible, name="visible_runner")
    query = (
        select(
            c.key,
            member(c.owner_id).label("owner"),
            member(c.holder).label("holder"),
            case((c.runtime_id.is_not(None), worker)).label("worker"),
            case((c.endpoint.is_not(None), desktop)).label("desktop"),
            execution.c.flow_id,
            execution.c.runner_id,
            execution.c.agent_session_reference,
            visible_runner,
        )
        .select_from(page)
        .outerjoin(execution, true())
        .outerjoin(visible, true())
    )
    return list(db.execute(query))

"""Shared predicates for the timeline, exact counts and frozen evidence."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Float,
    String,
    and_,
    any_,
    case,
    cast,
    func,
    false,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.dialects.postgresql import aggregate_order_by, array_agg
from sqlalchemy.orm import Session, aliased, joinedload

from preloop.models.crud.member_display import member_directory
from preloop.models import models
from preloop.models.crud.action_receipt import undo_id
from preloop.models.crud.approval_request import crud_approval_request

Log = models.AuditLog
Approval = models.ApprovalRequest
Vote = models.ApprovalEvent


#: Only a canonical lowercase UUID can equal ``approval_request.id::text``.
_UUID_TEXT = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"

#: Runtime identities that are a person, a bare key or an outside client. Every
#: other kind is an agent: an enrolled agent's key carries the kind of its own
#: runtime, such as ``claude_code``, so agent kinds cannot be listed here.
OTHER_PRINCIPALS = ("user", "api_key", "mcp_oauth")
SIGNED_IN = ", signed in as "

#: Counts stop here and the page says "more than" instead. Reading this many
#: unlinked rows takes well under the count budget on a large account.
COUNT_CAP = 10_000


def _key(table: Any, name: str) -> Any:
    """Read one JSON key with a literal name, as the expression indexes do.

    A bound key is a parameter in a generic prepared plan, and PostgreSQL
    cannot match it to ``details ->> 'approval_id'`` and the other indexes.
    """
    return table.details.op("->>", return_type=String)(literal_column(f"'{name}'"))


def _text(name: str) -> Any:
    """Match the json expression used by the audit lookup indexes."""
    return _key(Log, name)


def client_actor(recorded: Any, person: str | None) -> str | None:
    """Refresh only the member part of a recorded client label."""
    if not isinstance(recorded, str) or not recorded.strip():
        return None
    client = recorded.partition(SIGNED_IN)[0]
    if person and client.strip():
        return f"{client}{SIGNED_IN}{person}"
    return recorded


def oauth_label() -> Any:
    """Return a recorded OAuth label independently of enrolled agents."""
    return case(
        (
            _text("runtime_principal_type") == "mcp_oauth",
            func.nullif(func.trim(_text("runtime_principal_name")), ""),
        ),
    )


def approval_client() -> Any:
    """Approvals store the composite caller in the name field without an agent."""
    return and_(
        Approval.managed_agent_id.is_(None),
        Approval.managed_agent_name.contains(SIGNED_IN),
    )


def requester_id() -> Any:
    """Read the recorded requester, ignoring malformed or missing ids."""
    uid = Approval.rule_context["requester_user_id"].astext
    return case(
        (uid.op("~")(literal_column(_UUID_TEXT)), cast(uid, PG_UUID(as_uuid=True)))
    )


def stored_agent(details: dict[str, Any] | None) -> str | None:
    """Name the agent recorded with an event, or None when none was.

    Governed calls store the runtime identity that made them. That name is
    evidence: it stays as it was when the agent is renamed or removed, and it
    is never derived from a credential's label or any other text.

    Args:
        details: The stored details of one audit row.

    Returns:
        The recorded agent name, or None for a person, a key or the system.
    """
    details = details if isinstance(details, dict) else {}
    name = details.get("managed_agent_name") or details.get("agent_name")
    if not name and (
        details.get("runtime_principal_type") not in OTHER_PRINCIPALS
        if details.get("runtime_principal_type")
        else details.get("managed_agent_id")
    ):
        name = details.get("runtime_principal_name")
    return name if isinstance(name, str) and name.strip() else None


def _agent_principal() -> Any:
    """Whether the recorded runtime identity is an agent.

    A refusal by a tool set names the agent by id and carries no type.
    """
    kind = func.nullif(_text("runtime_principal_type"), "")
    return or_(
        kind.not_in(OTHER_PRINCIPALS),
        and_(kind.is_(None), _text("managed_agent_id").is_not(None)),
    )


def _agent_name() -> Any:
    """:func:`stored_agent` in SQL, so a search finds what the page names."""
    return func.coalesce(
        func.nullif(_text("managed_agent_name"), ""),
        func.nullif(_text("agent_name"), ""),
        case((_agent_principal(), func.nullif(_text("runtime_principal_name"), ""))),
    )


def _names_agent(agent: str) -> Any:
    """Match an agent by its recorded name or by one of its recorded ids."""
    return or_(
        _contains(_agent_name(), agent),
        _text("agent_id") == agent,
        _text("managed_agent_id") == agent,
        and_(_agent_principal(), _text("runtime_principal_id") == agent),
        Log.acting_agent_id == agent,
    )


def _in_id(q: str) -> bool:
    """Whether text can be part of a UUID, so that comparing ids can match."""
    return set(q.lower()) <= set("0123456789abcdef-")


def _people(account_id: UUID, term: str, member: Any = Log.user_id) -> Any:
    """Resolve matching directory ids once for the selection."""
    actor = member_directory([account_id])
    people = select(actor.c.id).where(
        actor.c.account_id == account_id, _contains(actor.c.display_name, term)
    )
    return member == any_(func.array(people.scalar_subquery()))


def _mentions(account_id: UUID, q: str) -> Any:
    """Match free text in an unlinked row, by what the page shows of it.

    The same columns as the search in :func:`_events`, less those of an
    approval, which an unlinked row never has. People are looked up once by
    name instead of being joined to every row.
    """
    columns = [
        Log.action,
        Log.resource_id,
        Log.resource_type,
        _text("tool_name"),
        _agent_name(),
        oauth_label(),
    ]
    if _in_id(q):
        columns.append(cast(Log.id, String))
    # One comparison per row, not one per column. The separator is a control
    # character, so a match cannot run from one column into the next.
    return or_(
        _contains(func.concat_ws(literal_column("chr(31)"), *columns), q),
        _people(account_id, q),
    )


def _group() -> Any:
    """A completed mutation is always its own line, even in a shared plan."""
    return case(
        (Log.change_id.is_not(None), "change:" + cast(Log.change_id, String)),
        else_=func.coalesce(
            "call:" + func.nullif(_text("correlation_id"), ""),
            "approval:" + func.nullif(_text("approval_id"), ""),
            "event:" + cast(Log.id, String),
        ),
    )


def _legacy_correlation(account_id: UUID, approval_id: Any) -> Any:
    """Older lifecycle children only point to the approval creation event.

    An aggregate, not ORDER BY ... LIMIT 1: with a row limit PostgreSQL walks
    the account's whole time index backwards looking for the parent, once
    per child, instead of probing the approval id index. The action and the
    empty correlation are tested in the aggregate's FILTER so that the action
    index, which holds hundreds of thousands of creations, is never ANDed in.
    """
    parent = aliased(Log)
    corr = _key(parent, "correlation_id")
    latest = array_agg(
        aggregate_order_by(corr, parent.timestamp.desc(), parent.id.desc())
    ).filter(and_(parent.action == "approval_created", corr != ""))
    return (
        select(latest[1])
        .where(
            parent.account_id == account_id,
            _key(parent, "approval_id") == approval_id,
        )
        .scalar_subquery()
    )


def _approval_group() -> Any:
    return func.coalesce(
        "call:" + func.nullif(Approval.correlation_id, ""),
        "approval:" + cast(Approval.id, String),
    )


def _decisions(account_id: UUID) -> Any:
    """Use a recorded voter or resolver, never the person who requested the call."""
    actor = member_directory([account_id])
    return (
        select(
            Vote.approval_request_id.label("approval_id"),
            actor.c.id.label("decider_id"),
            actor.c.display_name.label("decider"),
        )
        .join(
            actor, and_(actor.c.id == Vote.actor_id, actor.c.account_id == account_id)
        )
        .where(
            Vote.account_id == account_id,
            Vote.event_type.in_(
                ("vote_received", "approval_complete", "approved", "declined")
            ),
        )
        .distinct(Vote.approval_request_id)
        .order_by(Vote.approval_request_id, Vote.timestamp.desc(), Vote.id.desc())
        .subquery()
    )


def _contains(column: Any, value: str) -> Any:
    return cast(column, String).icontains(value, autoescape=True)


def _state(halt_cutoff: datetime | None) -> Any:
    """An approval's state as the list shows it, before a sweep writes it.

    Args:
        halt_cutoff: Result of ``crud_approval_request.stale_pending_cutoff``.
    """
    now = datetime.now(UTC).replace(tzinfo=None)
    return case(
        (crud_approval_request._stale_pending(now, halt_cutoff), "expired"),
        else_=cast(Approval.status, String),
    )


def _events(
    account_id: UUID,
    filters: dict[str, Any],
    group: str | None = None,
    *,
    linked_only: bool = False,
    halt_cutoff: datetime | None = None,
) -> Any:
    """Return one normalized key per matching audit row or decision."""
    actor = member_directory([account_id])
    vote = _decisions(account_id)
    state = _state(halt_cutoff)
    aid = _text("approval_id")
    corr = _text("correlation_id")
    key = _group()
    # Resolve a lifecycle child carrying only an approval id to its tool call.
    linked = case(
        (
            and_(
                Log.change_id.is_(None),
                aid.is_not(None),
                func.nullif(corr, "").is_(None),
            ),
            func.coalesce(
                "call:" + func.nullif(Approval.correlation_id, ""),
                "call:" + _legacy_correlation(account_id, aid),
                key,
            ),
        ),
        else_=key,
    )
    agent = func.coalesce(_agent_name(), Approval.managed_agent_name)
    person = actor.c.display_name
    # A row names its approval by id, or else by its call's correlation. Join
    # each form on its own column: the id through the primary key, the
    # correlation through the few approvals that have one. A single key built
    # from either form had to be computed for every approval of the account.
    by_id = case(
        (aid.op("~")(literal_column(_UUID_TEXT)), cast(aid, PG_UUID(as_uuid=True)))
    )
    calls = (
        select(Approval.correlation_id.label("corr"), Approval.id.label("id"))
        .where(Approval.account_id == account_id, Approval.correlation_id != "")
        .distinct(Approval.correlation_id)
        .order_by(
            Approval.correlation_id, Approval.requested_at.desc(), Approval.id.desc()
        )
        .subquery()
    )
    outcome = func.coalesce(
        _text("outcome"),
        _text("policy_action"),
        _text("decision"),
        case(
            (Log.action == "approval_approved", "approved"),
            (Log.action == "approval_denied", "declined"),
            (Log.action == "approval_expired", "expired"),
            (Log.action == "policy_require_approval", "require_approval"),
            (Log.action == "policy_deny", "deny"),
            (Log.status.in_(("denied", "blocked")), "deny"),
            (Log.status.in_(("failure", "error")), "failed"),
            (Log.action == "tool_call", "allow"),
            else_=Log.status,
        ),
    )
    query = select(
        Log.id,
        Log.timestamp.label("stamp"),
        linked.label("group_id"),
        literal(False).label("approval"),
        case((Log.action == "tool_call", 0), else_=1).label("priority"),
        outcome.label("outcome"),
        state.label("decision"),
        Log.status.label("status"),
    )
    query = (
        query.select_from(Log)
        .where(Log.account_id == account_id)
        .outerjoin(calls, and_(aid.is_(None), calls.c.corr == corr))
        .outerjoin(
            Approval,
            and_(
                Approval.account_id == account_id,
                Approval.id == func.coalesce(by_id, calls.c.id),
            ),
        )
    )
    # An unlinked row has no approval, so it never has a decider or decision.
    if linked_only or filters.get("decider") or filters.get("decision"):
        query = query.where(_linked())
    requested = and_(Log.action == "approval_created", approval_client())
    client = func.coalesce(
        oauth_label(), case((requested, Approval.managed_agent_name))
    )
    if filters.get("q") or filters.get("actor") or filters.get("agent"):
        member = func.coalesce(Log.user_id, case((requested, requester_id())))
        query = query.outerjoin(
            actor, and_(actor.c.id == member, actor.c.account_id == account_id)
        )
    if filters.get("q"):
        query = query.outerjoin(vote, vote.c.approval_id == Approval.id)
    decision_stamp = (
        Approval.requested_at if filters.get("period") else Approval.resolved_at
    )
    decisions = select(
        Approval.id,
        decision_stamp.label("stamp"),
        _approval_group().label("group_id"),
        literal(True).label("approval"),
        literal(2).label("priority"),
        cast(Approval.status, String).label("outcome"),
        state.label("decision"),
        cast(Approval.status, String).label("status"),
    ).where(Approval.account_id == account_id, decision_stamp.is_not(None))
    if filters.get("q"):
        decisions = decisions.outerjoin(vote, vote.c.approval_id == Approval.id)
    if job_id := filters.get("exclude_job"):
        query = query.where(
            ~and_(Log.action == "evidence_export_created", Log.resource_id == job_id)
        )
    if reference := filters.get("reference"):
        query = query.where(cast(Log.id, String) == reference)
        decisions = decisions.where(cast(Approval.id, String) == reference)
    if group := group or filters.get("group_id"):
        if group.startswith("event:") or group.startswith("change:"):
            try:
                identifier = UUID(group.split(":", 1)[1])
            except ValueError:
                query = query.where(false())
            else:
                column = Log.id if group.startswith("event:") else Log.change_id
                query = query.where(column == identifier)
        elif group.startswith("call:"):
            query = query.where(
                or_(
                    corr == group[5:],
                    and_(func.nullif(corr, "").is_(None), aid.is_not(None)),
                )
            )
        query = query.where(linked == group)
        decisions = decisions.where(_approval_group() == group)
    for boundary, comparison in (("start", "__ge__"), ("end", "__lt__")):
        if stamp := filters.get(boundary):
            stamp = stamp.astimezone(UTC).replace(tzinfo=None)
            query = query.where(getattr(Log.timestamp, comparison)(stamp))
            decisions = decisions.where(getattr(decision_stamp, comparison)(stamp))

    def requester_matches(term: str) -> Any:
        """A retained approval may be the only row left for a call."""
        return and_(approval_client(), _people(account_id, term, requester_id()))

    if q := filters.get("q"):
        query = query.where(
            or_(
                *[
                    _contains(col, q)
                    for col in (
                        Log.action,
                        Log.resource_id,
                        Log.resource_type,
                        *([cast(Log.id, String)] if _in_id(q) else []),
                        agent,
                        client,
                        person,
                        vote.c.decider,
                        Approval.status,
                        corr,
                        aid,
                        _text("tool_name"),
                    )
                ]
            )
        )
        decisions = decisions.where(
            or_(
                requester_matches(q),
                *[
                    _contains(col, q)
                    for col in (
                        Approval.tool_name,
                        Approval.managed_agent_name,
                        Approval.status,
                        vote.c.decider,
                        *([cast(Approval.id, String)] if _in_id(q) else []),
                    )
                ],
            )
        )
    for name, col in (
        ("decision", state),
        ("session_id", Approval.runtime_session_id),
    ):
        if value := filters.get(name):
            query = query.where(
                or_(col == value, _text("runtime_session_id") == str(value))
                if name == "session_id"
                else col == value
            )
            decisions = decisions.where(col == value)
    if approval_id := filters.get("approval_id"):
        query = query.where(
            or_(
                Approval.id == approval_id,
                aid == str(approval_id),
                and_(
                    Log.resource_type.in_(("approval", "approval_request")),
                    Log.resource_id == str(approval_id),
                ),
            )
        )
        decisions = decisions.where(Approval.id == approval_id)
    if run_id := filters.get("flow_execution_id"):
        run = str(run_id)
        query = query.where(
            or_(
                Approval.execution_id == run,
                _text("flow_execution_id") == run,
                _text("execution_id") == run,
                and_(
                    Log.resource_type.in_(("flow_execution", "execution")),
                    Log.resource_id == run,
                ),
            )
        )
        decisions = decisions.where(Approval.execution_id == run)
    if decider := filters.get("decider"):
        # An array of approval ids, built once as an InitPlan. As a semijoin,
        # PostgreSQL estimated the deciders subquery at one row and re-ran it
        # once per candidate approval inside a nested loop.
        chosen = Approval.id == any_(
            func.array(
                select(vote.c.approval_id)
                .where(
                    or_(
                        _contains(vote.c.decider, decider),
                        cast(vote.c.decider_id, String) == decider,
                    )
                )
                .scalar_subquery()
            )
        )
        query, decisions = query.where(chosen), decisions.where(chosen)
    if agent_filter := filters.get("agent"):
        matches = or_(
            _contains(Approval.managed_agent_name, agent_filter),
            cast(Approval.managed_agent_id, String) == agent_filter,
        )
        query = query.where(
            or_(
                matches,
                _names_agent(agent_filter),
                _contains(client, agent_filter),
                and_(client.is_not(None), _contains(person, agent_filter)),
            )
        )
        decisions = decisions.where(or_(matches, requester_matches(agent_filter)))
    for name, col in (
        ("user_id", Log.user_id),
        ("conversation_id", Log.conversation_id),
    ):
        if value := filters.get(name):
            query, decisions = query.where(col == value), decisions.where(false())
    if who := filters.get("actor"):
        # Without a person to name, the page names the agent as the actor.
        acting = or_(
            _contains(person, who),
            _contains(client, who),
            and_(actor.c.id.is_(None), _contains(_agent_name(), who)),
        )
        query = query.where(acting)
        decisions = decisions.where(
            or_(
                requester_matches(who),
                and_(approval_client(), _contains(Approval.managed_agent_name, who)),
            )
        )
    if filters.get("via_agent"):
        query, decisions = (
            query.where(Log.acting_agent_id.is_not(None)),
            decisions.where(false()),
        )
    if tool := filters.get("tool_name"):
        query = query.where(_contains(Log.resource_id, tool))
        decisions = decisions.where(_contains(Approval.tool_name, tool))
    if tools := filters.get("tool"):
        query = query.where(Log.resource_id.in_(tools))
        decisions = decisions.where(Approval.tool_name.in_(tools))
    if actions := filters.get("event_type"):
        subtypes = [a.split(":", 1)[1] for a in actions if a.startswith("config:")]
        query = query.where(
            or_(
                Log.action.in_(actions),
                and_(
                    Log.action == "configuration_change",
                    _text("config_type").in_(subtypes),
                ),
            )
        )
        decisions = decisions.where(
            cast(Approval.status, String).in_(
                [
                    {"approval_denied": "declined"}.get(a, a.removeprefix("approval_"))
                    for a in actions
                    if a.startswith("approval_")
                ]
            )
        )
    if states := filters.get("outcome"):
        # A call can require approval, receive it, and then fail. Match the
        # whole scoped lifecycle, even if a different child carries each state.
        history = _events(
            account_id,
            {k: filters.get(k) for k in ("start", "end")},
            group,
            halt_cutoff=halt_cutoff,
        )
        combine = or_ if filters.get("outcome_match") == "any" else and_
        matching = (
            select(history.c.group_id)
            .group_by(history.c.group_id)
            .having(
                combine(
                    *(
                        func.bool_or(
                            or_(
                                history.c.outcome == wanted,
                                history.c.decision == wanted,
                                history.c.status == wanted,
                            )
                        )
                        for wanted in set(states)
                    )
                )
            )
            .cte()
        )
        query = query.join(matching, matching.c.group_id == linked)
        decisions = decisions.join(matching, matching.c.group_id == _approval_group())
    cost = _text("estimated_cost")
    amount = case((cost.op("~")(r"^[0-9]+([.][0-9]+)?$"), cast(cost, Float)), else_=0)
    for name in ("min_cost", "max_cost"):
        if (bound := filters.get(name)) is not None:
            query = query.where(
                amount >= bound if name == "min_cost" else amount <= bound
            )
            decisions = decisions.where(false())
    return union_all(query, decisions).subquery()


def _standalone() -> Any:
    """These keys are unique and cannot have a higher-priority sibling."""
    return and_(
        Log.change_id.is_(None),
        _text("approval_id").is_(None),
        _text("correlation_id").is_(None),
    )


def _linked() -> Any:
    """The complement of :func:`_standalone`, as ``ix_audit_log_linked_time``.

    Spelled exactly as the partial index predicate, so PostgreSQL reads only
    these rows from the index instead of every row of the window.
    """
    return or_(
        Log.change_id.is_not(None),
        _text("approval_id").is_not(None),
        _text("correlation_id").is_not(None),
    )


def _window(filters: dict[str, Any]) -> list[Any]:
    """Return the timestamp bounds of a selection as naive UTC conditions."""
    bounds = []
    if start := filters.get("start"):
        bounds.append(Log.timestamp >= start.astimezone(UTC).replace(tzinfo=None))
    if end := filters.get("end"):
        bounds.append(Log.timestamp < end.astimezone(UTC).replace(tzinfo=None))
    return bounds


def _singletons(account_id: UUID, filters: dict[str, Any]) -> Any:
    """Read unlinked rows in index order for the common timeline filters."""
    query = select(
        Log.id,
        Log.timestamp.label("stamp"),
        _group().label("group_id"),
        literal(False).label("approval"),
    ).where(Log.account_id == account_id, _standalone())
    if start := filters.get("start"):
        query = query.where(Log.timestamp >= start.astimezone(UTC).replace(tzinfo=None))
    if end := filters.get("end"):
        query = query.where(Log.timestamp < end.astimezone(UTC).replace(tzinfo=None))
    if agent := filters.get("agent"):
        query = query.where(
            or_(
                _names_agent(agent),
                _contains(oauth_label(), agent),
                and_(oauth_label().is_not(None), _people(account_id, agent)),
            )
        )
    if q := filters.get("q"):
        query = query.where(_mentions(account_id, q))
    return query.subquery()


def _splits(filters: dict[str, Any]) -> bool:
    """Whether unlinked rows can be read on their own, in index order."""
    return (
        all(
            key in {"start", "end", "order", "agent", "q", "outcome_match"} or not value
            for key, value in filters.items()
        )
        and filters.get("min_cost") is None
        and filters.get("max_cost") is None
    )


def count_groups(
    db: Session,
    account_id: UUID,
    filters: dict[str, Any],
    *,
    cap: int | None = None,
    halt_cutoff: datetime | None = None,
) -> tuple[int, bool]:
    """Count the timeline lines of a selection.

    Unlinked rows are each their own line. Without filters on their JSON they
    are counted exactly, as every row of the window less the linked ones, from
    two indexes. Otherwise each part stops after ``cap`` rows.

    Args:
        db: Database session.
        account_id: Account whose audit rows are read.
        filters: The selection, as for :func:`read`.
        cap: Most rows a bounded part reads, or None for no bound.
        halt_cutoff: Halt that freezes the deadline of undecided requests.

    Returns:
        The count and whether a bounded part stopped at ``cap``. When it did,
        the count is ``cap`` and the selection holds more.
    """
    split = _splits(filters)
    rest = None
    if split and (filters.get("agent") or filters.get("q")):
        # These match text in each row, partly in its JSON: read at most a cap.
        # They come first, because the linked rows need joins, and a selection
        # already past the cap does not have to read them.
        singles = _singletons(account_id, filters)
        unlinked = select(singles.c.id)
        if cap is not None:
            unlinked = unlinked.limit(cap + 1)
        rest = db.scalar(select(func.count()).select_from(unlinked.subquery())) or 0
        if cap is not None and rest > cap:
            return cap, True
    events = _events(account_id, filters, linked_only=split, halt_cutoff=halt_cutoff)
    groups = select(events.c.group_id).distinct()
    if cap is not None:
        groups = groups.limit(cap + 1)
    lines = db.scalar(select(func.count()).select_from(groups.subquery())) or 0
    if cap is not None and lines > cap:
        return cap, True
    if not split:
        return lines, False
    if rest is not None:
        return lines + rest, False
    # Every row of the window less the linked ones, from the time index and
    # the linked index, without reading the JSON of any row.
    scope = [Log.account_id == account_id, *_window(filters)]
    every = db.scalar(select(func.count()).where(*scope)) or 0
    linked = db.scalar(select(func.count()).where(*scope, _linked())) or 0
    return lines + every - linked, False


def read(
    db: Session,
    account_id: UUID,
    filters: dict[str, Any],
    *,
    limit: int = 50,
    before: tuple[datetime, UUID] | None = None,
    group: str | None = None,
    count: bool = False,
    cap: int | None = None,
    export: bool = False,
    halt_cutoff: datetime | None = None,
) -> Any:
    """Select identifiers before hydrating rows. A cursor never splits a group.

    With ``count``, return the number of groups, as :func:`count_groups`.
    ``halt_cutoff`` is the halt that freezes the deadline of undecided requests.
    """
    split = not group and not export and _splits(filters)
    events = _events(
        account_id, filters, group, linked_only=split, halt_cutoff=halt_cutoff
    )
    singles = _singletons(account_id, filters) if split else None
    if count:
        if group:
            # One group is never split: count its own lines.
            lines = select(events.c.group_id).distinct().subquery()
            return db.scalar(select(func.count()).select_from(lines)) or 0
        return count_groups(db, account_id, filters, cap=cap, halt_cutoff=halt_cutoff)[
            0
        ]
    rows = events
    if not group and not export:
        rows = (
            select(events.c.id, events.c.stamp, events.c.group_id, events.c.approval)
            .distinct(events.c.group_id)
            .order_by(
                events.c.group_id,
                events.c.priority,
                events.c.stamp.desc(),
                events.c.id.desc(),
            )
            .subquery()
        )
    ascending = filters.get("order") == "oldest"

    def page_of(source: Any) -> Any:
        """Apply the cursor only after selecting each group's representative."""
        stmt = select(source)
        if before:
            pair = tuple_(source.c.stamp, source.c.id)
            stmt = stmt.where(pair > before if ascending else pair < before)
        ordered = [
            col.asc() if ascending else col.desc()
            for col in (source.c.stamp, source.c.id)
        ]
        return stmt.order_by(*ordered).limit(limit)

    if singles is not None:
        rows = union_all(page_of(rows), page_of(singles)).subquery()
    page = db.execute(page_of(rows)).all()
    return hydrate(db, account_id, list(page))


def _recorded_agent(details: dict[str, Any]) -> tuple[Any, ...] | None:
    """The key an event recorded for its agent: a row id, or a kind and source."""
    kind = details.get("runtime_principal_type")
    if kind == "mcp_oauth":
        return None
    recorded = details.get("managed_agent_id") or (
        details.get("runtime_principal_id") if kind == "managed_agent" else None
    )
    if recorded:
        try:
            return (UUID(str(recorded)),)
        except ValueError:
            return None
    source = details.get("runtime_principal_id")
    if kind and source and kind not in (*OTHER_PRINCIPALS, "flow_execution"):
        return (str(kind), str(source))
    return None


def _owners(
    db: Session, account_id: UUID, keys: set[tuple[Any, ...]]
) -> dict[tuple[Any, ...], str]:
    """Name the people who own the agents of one page, in one read."""
    if not keys:
        return {}
    agent, person = models.ManagedAgent, member_directory([account_id])
    owners = {}
    for id_, kind, source, name in db.execute(
        select(
            agent.id,
            agent.session_source_type,
            agent.session_source_id,
            person.c.display_name,
        )
        .join(
            person,
            and_(person.c.id == agent.owner_user_id, person.c.account_id == account_id),
        )
        .where(
            agent.account_id == account_id,
            or_(
                agent.id.in_([key[0] for key in keys if len(key) == 1]),
                tuple_(agent.session_source_type, agent.session_source_id).in_(
                    [key for key in keys if len(key) == 2]
                ),
            ),
        )
    ):
        owners[(id_,)] = owners[(kind, source)] = name
    return owners


def hydrate(db: Session, account_id: UUID, page: list[Any]) -> list[tuple[Any, ...]]:
    """Batch actor, owner and decider reads for the selected page only."""
    if not page:
        return []
    ids = [r.id for r in page if not r.approval]
    user = member_directory([account_id])
    logs = {
        row.id: (row, name)
        for row, name in db.execute(
            select(Log, user.c.display_name)
            .outerjoin(
                user, and_(user.c.id == Log.user_id, user.c.account_id == account_id)
            )
            .where(Log.account_id == account_id, Log.id.in_(ids))
        )
    }
    # An Undo can be outside the filters, date range or page of its change.
    # Look up only the indexed receipt ids for this page, in a single batch.
    originals = {
        undo_id(log.change_id): log
        for log, _ in logs.values()
        if log.change_id and log.action == "management_change" and log.acting_agent_id
    }
    undone = set()
    if originals:
        for reversal in db.scalars(
            select(Log).where(
                Log.account_id == account_id,
                Log.change_id.in_(originals.keys()),
                Log.action == "management_undo",
                Log.status == "success",
            )
        ):
            if reversal.change_id is None:
                continue
            original = originals[reversal.change_id]
            if (
                reversal.user_id == original.user_id
                and reversal.conversation_id == original.conversation_id
                and (reversal.details or {}).get("undo_of") == str(original.change_id)
                and (reversal.details or {}).get("undo_of_audit_id") == str(original.id)
            ):
                undone.add(original.id)
    aids = {r.id for r in page if r.approval}
    correlations = set()
    for log, _ in logs.values():
        details = log.details or {}
        if corr := details.get("correlation_id"):
            correlations.add(str(corr))
        if aid := details.get("approval_id"):
            try:
                aids.add(UUID(str(aid)))
            except ValueError:
                pass
    decisions: dict[Any, Any] = {}
    if aids or correlations:
        vote = _decisions(account_id)
        for approval, decider, consent, requester in db.execute(
            select(Approval, vote.c.decider, models.OwnerConsent, user.c.display_name)
            .select_from(Approval)
            .outerjoin(user, and_(approval_client(), user.c.id == requester_id()))
            .options(
                joinedload(
                    Approval.approval_workflow.and_(
                        models.ApprovalWorkflow.account_id == account_id
                    )
                )
            )
            .outerjoin(
                models.OwnerConsent,
                models.OwnerConsent.approval_request_id == Approval.id,
            )
            .outerjoin(vote, vote.c.approval_id == Approval.id)
            .where(
                Approval.account_id == account_id,
                or_(Approval.id.in_(aids), Approval.correlation_id.in_(correlations)),
            )
            .order_by(Approval.requested_at, Approval.id)
        ):
            decisions[str(approval.id)] = (approval, decider, consent, requester)
            if approval.correlation_id:
                decisions[approval.correlation_id] = decisions[str(approval.id)]
    agents = {
        log.id: _recorded_agent(log.details or {})
        for log, name in logs.values()
        if not name
    }
    owners = _owners(db, account_id, {key for key in agents.values() if key})
    result = []
    for r in page:
        row, name = logs.get(r.id, (None, None))
        details = row.details or {} if row else {}
        lookup = (
            str(r.id)
            if r.approval
            else details.get("approval_id") or details.get("correlation_id")
        )
        approval, decider, consent, requester = decisions.get(str(lookup), (None,) * 4)
        if row or approval:
            owner = owners.get(agents.get(r.id) or ())
            result.append(
                (
                    r,
                    row,
                    name,
                    approval,
                    decider,
                    consent,
                    r.id in undone,
                    owner,
                    requester,
                )
            )
    return result


def locate(
    db: Session, account_id: UUID, reference: str
) -> tuple[str, datetime] | None:
    """Look up a child, approval or correlation directly, independent of filters."""
    try:
        uid = UUID(reference)
    except ValueError:
        uid = None
    row = db.execute(
        select(_group(), Log.timestamp, _text("approval_id"))
        .where(
            Log.account_id == account_id,
            Log.id == uid if uid else _text("correlation_id") == reference,
        )
        .limit(1)
    ).first()
    if not row:
        row = db.execute(
            select(_group(), Log.timestamp, _text("approval_id"))
            .where(Log.account_id == account_id, _text("correlation_id") == reference)
            .limit(1)
        ).first()
    aid = row[2] if row and row[0].startswith("approval:") else reference
    if not row or row[0].startswith("approval:"):
        found = db.execute(
            select(_approval_group(), Approval.resolved_at).where(
                Approval.account_id == account_id, cast(Approval.id, String) == aid
            )
        ).first()
        if row and (not found or found[0].startswith("approval:")):
            corr = db.scalar(select(_legacy_correlation(account_id, aid)))
            if corr:
                return "call:" + corr, row[1]
        if found and (row or found[1]):
            return found[0], row[1] if row else found[1]
    return (row[0], row[1]) if row else None


def last_check(db: Session, account_id: UUID) -> models.AuditLog | None:
    """Only a successful check of a nonempty interval counts."""
    return db.scalar(
        select(Log)
        .where(
            Log.account_id == account_id,
            Log.action == "audit_chain_verified",
            _text("chain_status") == "ok",
            _text("checkpoint_failures") == "0",
        )
        .order_by(Log.timestamp.desc(), Log.id.desc())
        .limit(1)
    )


#: Audit rows that keep what a call was asked to do, the fullest first.
ARGUMENT_ACTIONS = (
    "tool_call",
    "policy_require_approval",
    "policy_deny",
    "policy_allow",
)


def call_arguments(
    db: Session,
    account_id: UUID,
    session_id: str,
    call_ids: set[str],
    *,
    start: datetime,
    end: datetime,
) -> dict[str, tuple[UUID, dict[str, Any]]]:
    """Find what the audit log kept of a session's calls, in one read.

    Args:
        db: Database session.
        account_id: Account whose audit rows are read.
        session_id: Runtime session that made the calls.
        call_ids: The ids the timeline and the audit log share for a call.
        start: Earliest event to read.
        end: Latest event to read.

    Returns:
        Per call id, the audit event and its stored arguments. A call whose
        arguments were not audited is left out.
    """
    if not call_ids:
        return {}
    call = func.coalesce(_text("call_id"), _text("correlation_id"))
    kept = func.coalesce(
        Log.details.op("->", return_type=JSONB)(literal_column("'tool_args'")),
        Log.details.op("->", return_type=JSONB)(literal_column("'arguments'")),
    )
    found: dict[str, tuple[int, UUID, dict[str, Any]]] = {}
    for id_, action, key, arguments in db.execute(
        select(Log.id, Log.action, call, kept).where(
            Log.account_id == account_id,
            _text("runtime_session_id") == session_id,
            Log.timestamp >= start.astimezone(UTC).replace(tzinfo=None),
            Log.timestamp <= end.astimezone(UTC).replace(tzinfo=None),
            Log.action.in_(ARGUMENT_ACTIONS),
            call.in_(call_ids),
        )
    ):
        if not isinstance(arguments, dict) or not arguments:
            continue
        rank = ARGUMENT_ACTIONS.index(action)
        if key not in found or rank < found[key][0]:
            found[key] = (rank, id_, arguments)
    return {key: (id_, arguments) for key, (_, id_, arguments) in found.items()}

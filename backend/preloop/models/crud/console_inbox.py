"""One routed queue for the console Inbox and the Needs you rows on Home.

Every source is authorized and routed before it is sorted, counted or paged,
so the Inbox, Home and the navigation badge read the same items and the same
numbers. Approvals and questions page in SQL with a keyset; the grouped
sources (discoveries, failures, limits) are bounded and merged in memory.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Iterable, Sequence, TypeVar
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Text,
    and_,
    case,
    cast,
    exists,
    false,
    func,
    literal,
    not_,
    or_,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Query, Session, aliased

from preloop.models.crud.member_display import member_name, member_label, names_for_ids
from preloop.utils.approval_closure import closed_by, closed_reason
from preloop.utils.approval_origin import recorded_tool_source
from preloop.models import models
from preloop.models.crud.approval_workflow import workflow_label
from preloop.models.crud import (
    budget_notice,
    owner_consent,
    policy_proposal,
    price_gap,
    server_request,
)
from preloop.models.crud.approval_request import crud_approval_request, seeds_rule
from preloop.models.crud.attention_dismissal import crud_attention_dismissal
from preloop.models.crud.budget import (
    budget_basis,
    budget_crossing,
    get_period_end,
    get_period_start,
    plain_budget_subject,
)
from preloop.models.crud.console_inbox_notices import (
    InboxCoverage,
    agent_entries,
    bounded,
    fold_sign_in_failures,
    notice_entries,
)
from preloop.models.crud.console_inbox_usage import (
    ZERO_PRICE_ID,
    accepted_in_classic,
    visible_agents,
    visible_flows,
)
from preloop.models.crud import discovery_facts
from preloop.models.crud.discovered_extension import crud_discovered_extension
from preloop.models.crud.discovery_facts import order_id, ranked_group
from preloop.models.crud.extension_risk_check import (
    crud_extension_risk_check,
    rank_of,
)
from preloop.models.models.access_values import BUDGET_BASIS_ESTIMATE
from preloop.models.models.budget import BudgetPeriod
from preloop.models.schemas.approval_request import (
    approval_question_context,
    names_danger,
)

logger = logging.getLogger(__name__)

_Part = TypeVar("_Part")

WAITING = "waiting"
DECIDED = "decided"
KINDS = (
    "approvals",
    "questions",
    "access",
    "steps",
    "discoveries",
    "failures",
    "limits",
    "assignments",
)
# Urgency first: a held call blocks an agent now, a hard stop blocks spend.
# Requests a person asked for (approvals, questions, access and plan steps
# handed over) come before every notice, so an approver lands on what needs their decision (#3355).
# Extension reviews follow hard stops and budget limits, ahead of advisory
# failures so the Home page can offer a review before filling with notices.
PRIORITY = {
    "approvals": 0,
    "questions": 0,
    "access": 1,
    "steps": 1,
    "limits_hard": 2,
    "limits": 3,
    "discoveries": 4,
    "failures": 5,
    "setup": 6,
    "assignments": 7,
    "mine": 9,
}
FAR_FUTURE = datetime(9999, 12, 31, tzinfo=UTC)
# Sorts a caller that waits without a deadline after every deadline and before
# everything nobody waits for.
NO_DEADLINE = datetime(9999, 12, 30, tzinfo=UTC)
#: Seconds since the last read of a question by the process that asked it.
#: The process reads it every 15 seconds while it waits.
POLLING_WINDOW = timedelta(seconds=60)
# Kinds a person asked for and someone must decide. Everything else in the
# Inbox is a notice: discoveries, failures, limits and assignments.
DECISION_KINDS = ("approvals", "questions", "access")
# Two places on the Inbox: what a person must decide, and what went wrong or
# needs someone to act. New discoveries are a choice as well, so they stay
# with the requests, after all of them and counted on their own. A plan step
# somebody handed to this person is a request as well.
REQUESTS = "requests"
PROBLEMS = "problems"
EARLIER = "earlier"
GROUPS = {
    REQUESTS: (*DECISION_KINDS, "steps", "discoveries"),
    PROBLEMS: ("failures", "limits", "assignments"),
    # What no longer needs a person. A settled row is in no other group.
    EARLIER: ("questions", "failures"),
}
# Grouped sources are one aggregate row per decision identity, flow and
# cause, or budget, so counts stay exact well past large accounts; the bound
# only guards a runaway account.
GROUP_LIMIT = 5000
FAILURE_WINDOW = timedelta(days=7)
#: Notices about things that keep happening: a failure that stopped a week ago
#: must not lead one that grows.
GROWING_KINDS = ("limits", "failures")
COUNT_CAP = 10**6
DECIDED_STATES = ("approved", "declined", "expired", "cancelled")
URGENCY_PRIORITY = {"now": 0, "today": 0, "whenever": 1}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass
class InboxEntry:
    """One routed row with its stable sort key and caller projection."""

    id: str
    kind: str
    priority: int
    deadline: datetime | None
    requested: datetime
    revision: str
    eligible: bool
    title: str
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)
    case_id: str | None = None
    fingerprint: str | None = None
    decided_at: datetime | None = None
    state: str = WAITING
    # A snooze hides later fingerprints of the same item until it ends.
    snooze_any: bool = False
    # When it last happened and how often, for a notice that groups events.
    # ``requested`` is when it began.
    latest: datetime | None = None
    count: int = 0
    # What a decision on this item does next, for the reader: the default
    # action and its alternatives (services/continuation.Plan). None when a
    # decision continues nothing by itself, and on every row that is not a
    # waiting approval or question.
    if_decided: dict[str, Any] | None = None
    # Who asked: state, session_id and since. None when nobody waits for it.
    asker: dict[str, Any] | None = None
    # Why the row no longer needs a person: reason and text.
    settled: dict[str, str] | None = None
    # Whether this caller may close it without deciding.
    can_dismiss: bool = False
    # Alike discoveries stay together, at the place of the newest of them.
    group: str | None = None
    group_since: datetime | None = None
    # A checked risk places a discovery before its date does: negative first.
    rank: int = 0

    @property
    def live(self) -> bool:
        """Whether a process is held up until somebody decides."""
        return bool(self.asker and self.asker["state"] == "waiting")

    def key(self, state: str) -> tuple[Any, ...]:
        """Return the stable order key for the tab this row belongs to."""
        if state == DECIDED:
            stamp = self.decided_at or self.requested
            return (-_epoch(stamp), self.id)
        since = _epoch(self.requested)
        deadline = self.deadline or FAR_FUTURE
        if self.kind in DECISION_KINDS:
            # Whoever waits comes first, by deadline. Then the newest.
            deadline = self.deadline or NO_DEADLINE
            if not self.live:
                deadline, since = FAR_FUTURE, -since
        elif self.kind in GROWING_KINDS:
            # Newest hour first and the most frequent first within it, so the
            # order does not change with every new event.
            hours = _epoch(self.latest or self.requested) // 3_600_000_000
            since = -(hours * COUNT_CAP + min(self.count, COUNT_CAP - 1))
        elif self.group:
            return (
                self.priority,
                _epoch(deadline) + self.rank,
                -_epoch(self.group_since or self.requested),
                order_id(self.group, since, self.id),
            )
        else:
            # Nobody waits for it right now, so the newest comes first.
            since = -since
        return (
            self.priority,
            _epoch(deadline),
            since,
            self.id,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the API without credential material."""
        return {
            "id": self.id,
            "kind": self.kind,
            "priority": self.priority,
            "deadline": _iso(self.deadline),
            "requested_at": _iso(self.requested),
            "latest_at": _iso(self.latest or self.requested),
            "decided_at": _iso(self.decided_at),
            "revision": self.revision,
            "eligible": self.eligible,
            "title": self.title,
            "detail": self.detail,
            "evidence": self.evidence,
            "case_id": self.case_id,
            "fingerprint": self.fingerprint,
            "state": self.state,
            "if_decided": self.if_decided,
            "asker": self.asker,
            "settled": self.settled,
            "can_dismiss": self.can_dismiss,
        }


@dataclass(frozen=True)
class InboxAccess:
    """The caller's rights per source, resolved once by the endpoint."""

    view_approvals: bool = False
    decide_approvals: bool = False
    manage_agents: bool = False
    view_agents: bool = False
    manage_own_agents: bool = False
    view_sessions: bool = False
    view_flows: bool = False
    view_projects: bool = False
    view_cost: bool = False
    manage_budgets: bool = False
    manage_models: bool = False
    view_policies: bool = False
    private_approvals: bool = True
    view_owner_consent: bool = False
    decide_owner_consent: bool = False
    view_mcp_findings: bool = False
    connect_servers: bool = False
    answer_workers: bool = False
    # Under the own-work rule nobody else is named, as on the approval case.
    name_people: bool = False


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _naive(value: datetime) -> datetime:
    """Approval timestamps are stored as naive UTC."""
    aware = _aware(value)
    assert aware is not None
    return aware.astimezone(UTC).replace(tzinfo=None)


def _epoch(value: datetime | None) -> int:
    """Whole microseconds since the epoch, exact in both directions."""
    aware = _aware(value)
    return (aware - EPOCH) // timedelta(microseconds=1) if aware else 0


def _from_epoch(value: int) -> datetime:
    return EPOCH + timedelta(microseconds=int(value))


def _iso(value: datetime | None) -> str | None:
    aware = _aware(value)
    return aware.isoformat() if aware else None


def encode_cursor(key: Sequence[Any]) -> str:
    """Encode an order key as an opaque URL-safe cursor."""
    raw = json.dumps(list(key), separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None, state: str) -> tuple[Any, ...] | None:
    """Decode a cursor, rejecting any shape that is not this tab's key.

    Raises:
        ValueError: When the cursor is malformed or belongs to another tab.
    """
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, TypeError) as error:
        raise ValueError("Invalid cursor") from error
    size = 2 if state == DECIDED else 4
    if not isinstance(values, list) or len(values) != size:
        raise ValueError("Invalid cursor")
    if not isinstance(values[-1], str):
        raise ValueError("Invalid cursor")
    if not all(type(v) is int for v in values[:-1]):
        raise ValueError("Invalid cursor")
    return tuple(values)


# --------------------------------------------------------------------------
# Approvals and questions
# --------------------------------------------------------------------------


def _team_ids(db: Session, user: models.User) -> list[UUID]:
    """The person's teams on this account only."""
    return list(
        db.scalars(
            select(models.TeamMembership.team_id)
            .join(models.Team, models.Team.id == models.TeamMembership.team_id)
            .where(
                models.TeamMembership.user_id == user.id,
                models.Team.account_id == user.account_id,
            )
        )
    )


def _routed(db: Session, user: models.User) -> Any:
    """The SQL twin of ``crud_chat.eligible_approver`` for a page of requests.

    Escalation adds recipients to a named route only after it has fired.
    Desktop denial is always available to deciders. Approval additionally
    requires a valid binding to another member's view.
    """
    workflow = models.ApprovalWorkflow
    request = models.ApprovalRequest
    ids = ARRAY(PG_UUID(as_uuid=True))
    people = cast([user.id], ids)
    teams = cast(_team_ids(db, user), ids)
    unnamed = and_(
        func.coalesce(func.cardinality(workflow.approver_user_ids), 0) == 0,
        func.coalesce(func.cardinality(workflow.approver_team_ids), 0) == 0,
    )
    note_owner = workflow.approval_config["note_caller_user_id"].as_string()
    workflow_route = (
        select(workflow.id)
        .where(
            workflow.account_id == user.account_id,
            workflow.id == request.approval_workflow_id,
            or_(
                request.tool_name != "send_note",
                note_owner.is_(None),
                note_owner == str(user.id),
            ),
            or_(
                unnamed,
                workflow.approver_user_ids.contains(people),
                workflow.approver_team_ids.overlap(teams),
                and_(
                    request.escalation_triggered_at.is_not(None),
                    or_(
                        workflow.escalation_user_ids.contains(people),
                        workflow.escalation_team_ids.overlap(teams),
                    ),
                ),
            ),
        )
        .exists()
    )
    return or_(workflow_route, request.tool_name == "desktop_control")


def _named_route(db: Session, user: models.User) -> Any:
    """Requests whose rule names this person or one of their teams.

    The narrower twin of ``_routed``: a workflow that names no approvers
    reaches every decider on the account and is not "routed to me". An
    escalation counts once it has fired. Private owner consent always names
    its owner, so the caller adds it separately.
    """
    workflow = models.ApprovalWorkflow
    request = models.ApprovalRequest
    ids = ARRAY(PG_UUID(as_uuid=True))
    people = cast([user.id], ids)
    teams = cast(_team_ids(db, user), ids)
    return (
        select(workflow.id)
        .where(
            workflow.account_id == user.account_id,
            workflow.id == request.approval_workflow_id,
            or_(
                workflow.approver_user_ids.contains(people),
                workflow.approver_team_ids.overlap(teams),
                and_(
                    request.escalation_triggered_at.is_not(None),
                    or_(
                        workflow.escalation_user_ids.contains(people),
                        workflow.escalation_team_ids.overlap(teams),
                    ),
                ),
            ),
        )
        .exists()
    )


def _routed_to_me(db: Session, user: models.User) -> Any:
    """Named routes plus the caller's own private consent requests."""
    private, owner = owner_consent.approval_scope(user.id)
    return or_(and_(private, owner), _named_route(db, user))


def _own_key(user: models.User) -> Any:
    """Check the referenced key without building a set of all historical keys."""
    row = models.ApprovalRequest
    # Credentials may expire long before a request leaves history. Match
    # only its issuing key, including revoked keys, within this account.
    return (
        select(models.ApiKey.id)
        .where(
            models.ApiKey.id == row.api_key_id,
            models.ApiKey.account_id == user.account_id,
            models.ApiKey.user_id == user.id,
        )
        .correlate(row)
        .limit(1)
        .scalar_subquery()
        .is_not(None)
    )


def _approval_access(
    db: Session, user: models.User, access: InboxAccess
) -> tuple[Any, Any, Any]:
    """Build the same visibility, decision and requester flags for page and count."""
    row = models.ApprovalRequest
    private, owner = owner_consent.approval_scope(user.id)
    visible = case(
        (
            private,
            and_(
                owner,
                literal(access.private_approvals),
                literal(access.view_owner_consent or access.view_approvals),
            ),
        ),
        else_=literal(access.view_approvals),
    )
    routed = case(
        (
            private,
            and_(
                owner, literal(access.decide_owner_consent or access.decide_approvals)
            ),
        ),
        else_=_routed(db, user) if access.decide_approvals else literal(False),
    )
    own_key = and_(row.api_key_id.is_not(None), _own_key(user))
    key = vars(user).get("_auth_api_key")
    digest = vars(user).get("_auth_session_digest")
    same = (
        row.requester_session_digest.is_not_distinct_from(digest)
        if digest
        else literal(False)
    )
    started = (vars(user).get("_auth_context") or {}).get("auth_time")
    if key is not None:
        same = row.api_key_id.is_not_distinct_from(key.id)
        started = key.created_at.replace(tzinfo=UTC).timestamp()
    legacy = and_(
        row.api_key_id.is_(None),
        row.requester_session_digest.is_not_distinct_from(row.UNKNOWN_LEGACY_REQUESTER),
        row.requested_at >= datetime.fromtimestamp(started, UTC).replace(tzinfo=None)
        if isinstance(started, (float, int))
        else literal(True),
    )
    # A verified browser session is distinct from a personal API key.
    # A requester without that separate sign-in can only follow the request.
    eligible = and_(
        routed,
        ~same,
        ~legacy,
        or_(row.rule_context["agent_plan"].as_string().is_(None), ~own_key),
        literal(True) if digest or key is not None else ~own_key,
    )
    return visible, eligible, or_(own_key, same)


def _desktop_approvable(user: models.User) -> Any:
    """Match the server-owned desktop view without casting untrusted JSON to UUID."""
    row = models.ApprovalRequest
    binding = row.rule_context["desktop_control"]
    view = models.DesktopView
    return or_(
        row.tool_name != "desktop_control",
        select(view.id)
        .where(
            view.account_id == user.account_id,
            view.user_id != user.id,
            cast(view.id, Text) == binding["view_id"].as_string(),
            cast(view.user_id, Text) == binding["requester_id"].as_string(),
        )
        .exists(),
    )


def _voted(user: models.User) -> Any:
    return models.ApprovalRequest.responses.contains([{"user_id": str(user.id)}])


def _is_question() -> Any:
    """Questions and handed items, as the approvals list classifies them."""
    model = models.ApprovalRequest
    return or_(model.item_kind.is_not(None), crud_approval_request.asks_question())


def waiting_recipient(db: Session, user: models.User, access: InboxAccess) -> Any:
    """Apply the same member, private delivery and requester rules to the preview."""
    visible, routed, _ = _approval_access(db, user, access)
    return and_(visible, routed, _desktop_approvable(user))


def _decision_time(expired: Any) -> Any:
    """Use one effective timestamp for the range, ordering and cursor."""
    model = models.ApprovalRequest
    return func.coalesce(
        model.resolved_at,
        case((expired, model.expires_at)),
        model.requested_at,
    )


def _history_filter(
    query: Query[models.ApprovalRequest],
    status: str | None,
    tool: str | None,
    expired: Any,
) -> Query[models.ApprovalRequest]:
    """Filter only an already routed history, including incomplete quorum votes."""
    model = models.ApprovalRequest
    if tool:
        query = query.filter(model.tool_name == tool)
    if status:
        effective = case((expired, "expired"), else_=cast(model.status, Text))
        query = query.filter(effective == status)
    return query


def _approvals_query(
    db: Session,
    user: models.User,
    access: InboxAccess,
    *,
    state: str,
    kind: str | None,
    search: str | None,
    since: datetime | None,
    now: datetime,
    history_status: str | None = None,
    tool: str | None = None,
    routed_to_me: bool = False,
    for_others: bool = False,
) -> tuple[Query[models.ApprovalRequest], Any, Any] | None:
    """Return authorized rows with the requester and effective expiry predicates.

    With ``routed_to_me`` only requests whose rule names the caller (or one of
    their teams), and their own private consent requests, remain. The
    authorization above is unchanged: this only narrows it.

    With ``for_others`` the opposite part of the same visible requests remains:
    those this person neither decides, asked for nor voted on. Someone limited
    to their own work gets none, not even a count.
    """
    if not (access.view_approvals or access.view_owner_consent) or not user.is_active:
        return None
    if for_others and not (access.view_approvals and access.name_people):
        return None
    model = models.ApprovalRequest
    status = "pending" if state == WAITING else None
    cutoff = crud_approval_request.stale_pending_cutoff(db, account_id=user.account_id)
    visible, routed, requester = _approval_access(db, user, access)
    named = _named_request(search)
    expired = crud_approval_request._stale_pending(_naive(now), cutoff)
    query = crud_approval_request._account_query(
        db,
        visibility=visible,
        account_id=str(user.account_id),
        status=status,
        search=None if named else search,
        now=None,
        halt_cutoff=cutoff if status else None,
    )
    if named:
        query = query.filter(model.id == named)
    mine = and_(requester, ~routed)
    not_voted = or_(model.responses.is_(None), ~_voted(user))
    involved = or_(routed, requester)
    if for_others:
        # A private request is visible only to its owner, who is never "others".
        query = query.filter(~involved, not_voted)
        involved = literal(True)
    if state == WAITING:
        query = query.filter(
            or_(model.expires_at.is_(None), model.expires_at > _naive(now)),
            involved,
            not_voted,
        )
    else:
        decided = or_(
            model.status.in_(DECIDED_STATES),
            expired,
        )
        query = query.filter(or_(and_(decided, involved), _voted(user)))
        if since is not None:
            query = query.filter(_decision_time(expired) >= _naive(since))
        query = _history_filter(query, history_status, tool, expired)
    if kind == "approvals":
        query = query.filter(~_is_question())
    elif kind == "questions":
        query = query.filter(_is_question())
    if routed_to_me:
        query = query.filter(routed, _routed_to_me(db, user))
    return query, mine, expired


def _named_request(search: str | None) -> UUID | None:
    """The request a search names by its exact Inbox id."""
    kind, _, key = (search or "").strip().partition(":")
    if kind != "approval":
        return None
    try:
        return UUID(key)
    except ValueError:
        return None


def _open_session() -> Any:
    """Whether the session a request was raised in is still open."""
    session, row = models.RuntimeSession, models.ApprovalRequest
    return (
        select(session.id)
        .where(session.id == row.runtime_session_id, session.ended_at.is_(None))
        .correlate(row)
        .exists()
    )


def _caller_waits(now: datetime) -> Any:
    """Whether a process is held up by this pending request.

    A flow run waits, held or parked, for as long as it lives: its end cancels
    the request. Any other caller must not have hung up or been told to ask
    again, its session must be open, and a filed question must have been read
    a moment ago. A question whose call stopped waiting stays open with
    nobody held up (``wait_ended_at``, see services/continuation.caller_waits,
    which is this rule for one row).
    """
    row = models.ApprovalRequest
    return and_(
        row.status == "pending",
        row.rule_context["caller_stopped_at"].as_string().is_(None),
        row.rule_context["wait_ended_at"].as_string().is_(None),
        row.rule_context["caller_left_at"].as_string().is_(None),
        or_(
            row.execution_id.is_not(None),
            and_(
                func.coalesce(row.rule_context["mcp_execution"].as_string(), "")
                != "poll",
                or_(row.runtime_session_id.is_(None), _open_session()),
                or_(
                    row.item_kind.is_(None),
                    func.coalesce(
                        row.last_polled_at >= _naive(now - POLLING_WINDOW), false()
                    ),
                ),
            ),
        ),
    )


def _asker(
    row: models.ApprovalRequest, waits: bool, ended: dict[UUID, datetime | None]
) -> dict[str, Any]:
    """Say whether the caller of a pending request can still use a decision.

    Args:
        row: The pending request.
        waits: Whether its caller is held up, from :func:`_caller_waits`.
        ended: When each known session of the page ended; None while open.

    Returns:
        The state of the caller, its session and since when.
    """
    session = row.runtime_session_id
    context = row.rule_context or {}
    stopped = context.get("caller_stopped_at") or context.get("wait_ended_at")
    # A caller that only disconnected can still collect the call.
    left = context.get("caller_left_at")
    state, since = "unknown", None
    if waits:
        state, since = "waiting", _iso(row.requested_at)
    elif session in ended and ended[session] is not None:
        state, since = "ended", _iso(ended[session])
    elif session in ended:
        state, since = "running", stopped or left
    elif stopped:
        state, since = "ended", stopped
    elif left:
        since = left
    return {
        "state": state,
        "session_id": str(session) if session else None,
        "since": since,
    }


def request_revision(row: models.ApprovalRequest) -> str:
    """What a person has seen of a request; it changes with every vote."""
    revision = (
        f"{row.status}:{len([v for v in row.responses or [] if isinstance(v, dict)])}"
        f":{_epoch(row.resolved_at or row.requested_at)}"
    )
    stopped = not _asks(row) and (row.rule_context or {}).get("caller_stopped_at")
    if stopped and row.status == "pending":
        # The choice on show changed: approving no longer runs the call.
        revision += ":stopped"
    if row.awaiting_poll and row.status == "pending":
        # Approving no longer runs the call at once.
        revision += ":later"
    if row.awaiting_poll and row.status == "approved":
        # The row reads differently once the call has run.
        revision += ":poll"
    if row.argument_edits:
        # Other arguments than the ones a person saw.
        revision += f":edit{len(row.argument_edits)}"
    return revision


def _asks(row: models.ApprovalRequest) -> bool:
    """Whether the Inbox shows a request as a question."""
    return bool(
        row.item_kind
        or approval_question_context(
            row.tool_name, row.tool_args or {}, row.rule_context
        )["is_question"]
    )


def waiting_decisions(
    db: Session, user: models.User, access: InboxAccess, *, limit: int
) -> int | None:
    """Count the approvals and questions only this person can move, bounded.

    Args:
        db: Session to read with.
        user: The person whose decisions are counted.
        access: Their rights, resolved by the caller.
        limit: Counting stops here.

    Returns:
        The count, or None when they may not see approvals at all.
    """
    found = _approvals_query(
        db,
        user,
        access,
        state=WAITING,
        kind=None,
        search=None,
        since=None,
        now=datetime.now(UTC),
    )
    if found is None:
        return None
    query, mine, _ = found
    rows = query.with_entities(models.ApprovalRequest.id).filter(mine.isnot(True))
    return len(rows.limit(limit).all())


def _requesters(
    db: Session, user: models.User, rows: Sequence[models.ApprovalRequest]
) -> dict[UUID, str]:
    """Name the person behind each request's credential, in one read.

    Only members of the caller's account are named; a key without a person
    (an agent's own credential) names nobody.
    """
    keys = {row.api_key_id for row in rows if row.api_key_id is not None}
    if not keys:
        return {}
    found = db.execute(
        select(models.ApiKey.id, member_label(models.User))
        .join(models.User, models.User.id == models.ApiKey.user_id)
        .where(
            models.ApiKey.id.in_(keys),
            models.User.account_id == user.account_id,
        )
    ).all()
    return {key: name for key, name in found if name}


def _session_ends(
    db: Session, user: models.User, rows: Sequence[models.ApprovalRequest]
) -> dict[UUID, datetime | None]:
    """When the sessions behind these requests ended; None while one is open."""
    ids = {row.runtime_session_id for row in rows if row.runtime_session_id}
    if not ids:
        return {}
    session = models.RuntimeSession
    found = db.execute(
        select(session.id, session.ended_at).where(
            session.id.in_(ids), session.account_id == user.account_id
        )
    )
    return {key: ended for key, ended in found}


def _voters(
    db: Session, user: models.User, rows: Sequence[models.ApprovalRequest]
) -> dict[str, str]:
    """Name the members who voted on these requests, in one read.

    A vote stores only the voter's id. Ids that are no member of the caller's
    account ("anonymous", someone who moved on) name nobody.
    """
    wanted: set[UUID] = set()
    for row in rows:
        if requester := (row.rule_context or {}).get("requester_user_id"):
            try:
                wanted.add(UUID(str(requester)))
            except ValueError:
                pass
        for vote in row.responses or []:
            try:
                wanted.add(UUID(str(vote.get("user_id"))))
            except (AttributeError, ValueError):
                continue
        if by := closed_by(row):
            wanted.add(UUID(by))
    return member_names(db, user, wanted)


def member_names(
    db: Session, user: models.User, wanted: Iterable[UUID]
) -> dict[str, str]:
    """Name these members of the caller's account, by id."""
    wanted = set(wanted)
    if not wanted:
        return {}
    return {
        str(key): name
        for key, name in names_for_ids(db, [user.account_id], wanted).items()
    }


def request_askers(
    db: Session,
    user: models.User,
    access: InboxAccess,
    rows: Sequence[models.ApprovalRequest],
) -> dict[UUID, str]:
    """Name the agent, flow or key behind each request that stored no name.

    A request can carry only ids. The agent is found by its id, else by the
    session the call was made in, else the flow whose run made it is named.
    Being allowed to decide a request does not show who made it: a name is
    returned only when this person may open that agent or flow. A call with
    neither was made with a plain API key, which is named instead. Reads
    nothing when every request already has a name.
    """
    bare = [row for row in rows if not (row.managed_agent_name or "").strip()]
    if not bare:
        return {}
    agents: dict[str, str] = {}
    acting: dict[UUID, str] = {}
    session = models.RuntimeSession
    sessions = {row.runtime_session_id for row in bare if row.runtime_session_id}
    if sessions:
        acting = {
            found: principal
            for found, principal in db.execute(
                select(session.id, session.runtime_principal_id).where(
                    session.id.in_(sessions),
                    session.account_id == user.account_id,
                    session.runtime_principal_type == "managed_agent",
                )
            )
            if principal
        }
    if access.view_agents:
        wanted = {str(row.managed_agent_id) for row in bare if row.managed_agent_id}
        wanted |= set(acting.values())
        if wanted:
            agents = {
                uid: name.strip()
                for uid, name in visible_agents(
                    db, user, {("managed_agent", uid) for uid in wanted}
                ).values()
                if (name or "").strip()
            }
    names: dict[UUID, str] = {}
    runs: dict[UUID, UUID] = {}
    for row in bare:
        name = agents.get(str(row.managed_agent_id)) or (
            agents.get(acting.get(row.runtime_session_id, ""))
            if row.runtime_session_id
            else None
        )
        if name:
            names[row.id] = name
            continue
        try:
            runs[row.id] = UUID(str(row.execution_id))
        except ValueError:
            continue
    flow_of: dict[UUID, UUID] = {}
    if runs:
        from preloop.models.crud import crud_flow_execution

        found = crud_flow_execution.get_for_attribution(
            db, ids=list(set(runs.values())), account_ids=[user.account_id]
        )
        flow_of = {run_id: flow.id for run_id, (_, flow) in found.items() if flow}
    if flow_of and access.view_flows:
        flows = visible_flows(db, user, set(flow_of.values()))
        for request_id, run_id in runs.items():
            if run_id in flow_of:
                label = (flows.get(flow_of[run_id]) or "").strip()
                if label:
                    names[request_id] = label
    # An agent or run that stays unnamed must not show through its key's name.
    names.update(
        _key_names(
            db,
            user,
            [
                row
                for row in bare
                if row.id not in names
                and not row.managed_agent_id
                and runs.get(row.id) not in flow_of
                and row.runtime_session_id not in acting
            ],
        )
    )
    return names


def _key_names(
    db: Session, user: models.User, rows: Sequence[models.ApprovalRequest]
) -> dict[UUID, str]:
    """Name the plain API key behind each request, in one read."""
    keys = {row.api_key_id for row in rows if row.api_key_id}
    if not keys:
        return {}
    found = {
        key: name
        for key, name, context in db.execute(
            select(
                models.ApiKey.id, models.ApiKey.name, models.ApiKey.context_data
            ).where(
                models.ApiKey.id.in_(keys),
                models.ApiKey.account_id == user.account_id,
            )
        )
        if not {"managed_agent_id", "flow_execution_id"} & set(context or {})
    }
    return {
        row.id: f"API key {found[row.api_key_id]}"
        for row in rows
        if row.api_key_id in found
    }


def rule_text(context: dict[str, Any] | None) -> str | None:
    """A rule in its author's words, else its name. The Inbox and the case use it."""
    context = context or {}
    return (
        context.get("rule_description")
        or context.get("description")
        or context.get("rule_name")
    )


def _approval_vote(vote: dict[str, Any]) -> bool | None:
    """Read both current decision receipts and older boolean votes."""
    if vote.get("decision") in ("approved", "declined"):
        return bool(vote["decision"] == "approved")
    value = vote.get("approved")
    return value if isinstance(value, bool) else None


def _line(text: Any, size: int = 300) -> str:
    """Collapse text to one bounded line."""
    line = " ".join(str(text or "").split())
    return line if len(line) <= size else line[: size - 1].rstrip() + "…"


def _project(row: models.ApprovalRequest) -> str:
    """The repository a question was filed from, by its short name."""
    return (row.repo_key or "").rstrip("/").rpartition("/")[2]


def _dismisser(
    row: models.ApprovalRequest, user: models.User, voters: dict[str, str] | None
) -> str | None:
    """Name who dismissed a request, as far as the caller may see people."""
    by = closed_by(row)
    if by == str(user.id):
        return member_name(user)
    return (voters or {}).get(by) if by else None


def _approval_entry(
    row: models.ApprovalRequest,
    user: models.User,
    *,
    own: bool,
    can_approve: bool,
    expired: bool,
    state: str,
    now: datetime,
    requester: str | None = None,
    asker: str | None = None,
    tool_source: str | None = None,
    destructive: bool = False,
    voters: dict[str, str] | None = None,
    for_others: bool = False,
    caller: dict[str, Any] | None = None,
    routed_to_me: bool = False,
) -> InboxEntry:
    """Project one request with complete arguments for the decision view.

    ``requester`` names the person whose credential made the call, so a row
    can say who asked as well as which agent. ``asker`` names the agent or
    flow when the request itself stored no name. ``destructive`` is what the
    tool's own server says about it. ``voters`` names members by id; ``None``
    when the caller may not see other people. ``for_others`` marks a request
    that somebody else decides: it is shown, and never offered to this person.
    ``caller`` is what became of the process that asked.
    """
    votes = [v for v in (row.responses or []) if isinstance(v, dict)]
    mine = next((v for v in votes if v.get("user_id") == str(user.id)), None)
    from preloop.services.sensitive_data.reference import (
        is_reference_record,
        strip_sealed_original,
    )

    arguments, sealed = strip_sealed_original(row.tool_args or {})
    asked = approval_question_context(row.tool_name, arguments, row.rule_context)
    from preloop.services.question_defaults import has_timeout_default

    question = bool(row.item_kind) or asked["is_question"]
    kind = "questions" if question else "approvals"
    expires = _aware(row.expires_at)
    status = "expired" if expired else row.status
    from preloop.services.approval_attribution import (
        console_summary,
        notification_caller,
        shared_caller,
    )

    recorded = row.managed_agent_name
    requester_id = (row.rule_context or {}).get("requester_user_id")
    if requester_id and (not requester or (recorded and ", signed in as " in recorded)):
        requester = (
            member_name(user)
            if str(requester_id) == str(user.id) and voters is None
            else (voters or {}).get(str(requester_id))
        )
    if voters is None and str(requester_id) != str(user.id):
        if requester and "@" in requester:
            requester = None
        recorded = notification_caller(recorded)
    elif requester:
        recorded = notification_caller(recorded, requester)
    else:
        recorded = shared_caller(recorded)
    agent = (recorded or "").strip() or asker or "An agent"
    saved_summary = console_summary(row, agent)
    who = requester if requester and agent == "An agent" else agent
    summary = saved_summary or f"{who} asks to run {row.tool_name}"
    workflow: models.ApprovalWorkflow | None = row.approval_workflow
    if workflow is not None and workflow.account_id != user.account_id:
        workflow = None
    rule_context = row.rule_context or {}
    label = workflow_label(workflow) if workflow is not None else None
    if rule_context.get("member_decision"):
        label = "Member decides their own call"
    priority = PRIORITY["mine"] if own else PRIORITY[kind]
    if row.urgency in URGENCY_PRIORITY and not own:
        priority += URGENCY_PRIORITY[row.urgency]
    stopped = kind == "approvals" and bool(rule_context.get("caller_stopped_at"))
    awaiting_poll = kind == "approvals" and row.awaiting_poll
    evidence: dict[str, Any] = {
        "request_id": str(row.id),
        "caller_stopped": stopped,
        "caller_left": awaiting_poll and bool(rule_context.get("caller_left_at")),
        "did_not_run": row.did_not_run,
        "awaiting_poll": awaiting_poll,
        "auto_approved_reason": row.auto_approved_reason,
        "agent": agent,
        "requester": requester,
        "tool": row.tool_name,
        "tool_source": tool_source,
        "server": row.server_name,
        "arguments": arguments,
        # Which arguments these are, and how they differ from the agent's.
        "arguments_version": row.arguments_version,
        "argument_changes": row.argument_changes,
        "argument_history": [
            {
                **edit,
                "by": edit["by"] if voters is not None else None,
                "by_name": edit["by_name"] if voters is not None else None,
            }
            for edit in row.argument_history
        ],
        "can_edit": can_approve and not for_others and row.can_edit_arguments,
        "edit_refusal": row.edit_refusal,
        "can_approve": can_approve and not for_others,
        "for_others": for_others,
        "high_risk": destructive or names_danger(row.tool_name, arguments),
        "reasoning": row.agent_reasoning,
        "rule": rule_text(rule_context),
        "rule_name": rule_context.get("rule_name"),
        "why": rule_context.get("explanation"),
        "compared": rule_context.get("matched_conditions")
        or rule_context.get("conditions"),
        "workflow": label,
        "timeout_decision": row.timeout_decision,
        # A question only: what the agent does when nobody answers in time.
        "default_notice": row.timeout_approval_notice
        if question and has_timeout_default(row)
        else None,
        "require_reason": bool(getattr(workflow, "require_reason", False)),
        "approvals_required": getattr(workflow, "approvals_required", None),
        "votes": [
            {
                "user_id": v.get("user_id"),
                "username": None
                if voters is None and v is not mine
                else (voters or {}).get(str(v.get("user_id"))) or v.get("username"),
                "mine": v is mine,
                "hidden": voters is None and v is not mine,
                "approved": _approval_vote(v),
                "at": v.get("timestamp") or v.get("at") or v.get("responded_at"),
            }
            for v in votes
        ],
        "my_vote": None if mine is None else _approval_vote(mine),
        "status": status,
        "reason": closed_reason(row),
        "dismissed_by": _dismisser(row, user, voters),
        # What the decision did next (services/continuation.Receipt), once it
        # is known. A claim that is still being carried out has no action.
        "continuation": receipt
        if isinstance(receipt := rule_context.get("continuation"), dict)
        and receipt.get("action")
        else None,
        "seeds_rule": seeds_rule(row, now),
        "asked_locally_on_expiry": rule_context.get("asked_locally_on_expiry") is True,
        # Names the agent only for a prompt Claude Code raised itself, so the
        # row can link to the setting that decides about such prompts.
        "prompt_agent_id": str(row.managed_agent_id)
        if row.managed_agent_id
        and rule_context.get("asked_locally_on_expiry") is True
        and not rule_context.get("asked_locally_by")
        else None,
        "asked_locally_by": rule_context.get("asked_locally_by"),
        "local_run": rule_context.get("local_run"),
        "item_kind": row.item_kind,
        "question": (asked["question"] or saved_summary) if question else None,
        "options": asked["question_options"],
        "allow_free_text": asked["allow_free_text"],
        "question_schema": asked["question_schema"],
        "question_items": asked["question_items"],
        "has_answer_form": asked["has_answer_form"],
        "comment": row.approver_comment,
        "decided_by_ai": row.decided_by_ai,
        "runtime_session_id": str(row.runtime_session_id)
        if row.runtime_session_id
        else None,
        "execution_id": row.execution_id,
        "own": own,
        "routed_to_me": routed_to_me and not own,
    }
    inspection = rule_context.get("sql_inspection") or rule_context.get(
        "code_inspection"
    )
    reference = is_reference_record(arguments) or rule_context.get("reference_only")
    evidence["arguments_complete"] = isinstance(row.tool_args, dict) and not (
        sealed or reference or rule_context.get("tool_args_redacted")
    )
    # A redacted input can still carry visible batch amounts. Reference records
    # and held output metadata describe something other than the tool inputs.
    evidence["has_tool_arguments"] = isinstance(arguments, dict) and not (
        question
        or reference
        or rule_context.get("runner_flow")
        or rule_context.get("source") == "model_io_rule"
        or (
            rule_context.get("source") == "sensitive_data_rule"
            and rule_context.get("target", arguments.get("target")) == "tool.result"
        )
    )
    if isinstance(inspection, dict) and arguments and evidence["arguments_complete"]:
        evidence["inspection"] = inspection
    eligible = (
        state == WAITING
        and not own
        and not for_others
        and mine is None
        and row.status == "pending"
        and not expired
    )
    return InboxEntry(
        id=f"approval:{row.id}",
        kind=kind,
        priority=priority,
        deadline=expires,
        requested=_aware(row.requested_at) or now,
        revision=request_revision(row),
        eligible=eligible,
        can_dismiss=eligible and _dismissable_here(row, user),
        asker=caller if state == WAITING else None,
        title=_line(evidence["question"]) or summary if question else summary,
        detail=" · ".join(part for part in (agent, _project(row)) if part)
        if question
        else evidence["rule"] or label or "",
        evidence=evidence,
        case_id=str(row.id),
        decided_at=_aware(row.resolved_at)
        or (_aware(row.expires_at) if expired else None),
        state=state,
    )


def _approval_rows(
    query: Query[models.ApprovalRequest],
    mine: Any,
    expired: Any,
    user: models.User,
    *,
    state: str,
    after: tuple[Any, ...] | None,
    limit: int,
    now: datetime,
    named: Any,
) -> list[tuple[models.ApprovalRequest, bool, bool, bool, bool, bool]]:
    """Page by the same composite key used to merge all the Inbox sources."""
    model = models.ApprovalRequest
    identifier = func.concat("approval:", cast(model.id, Text))
    waits = _caller_waits(now)
    order: tuple[Any, ...]
    if state == DECIDED:
        query = _approval_after(query, state, after, expired)
        order = (
            _decision_time(expired).desc(),
            identifier,
        )
    else:
        priority = case(
            (mine, PRIORITY["mine"]),
            (model.urgency == "whenever", URGENCY_PRIORITY["whenever"]),
            else_=PRIORITY["approvals"],
        )
        # The SQL twin of ``InboxEntry.key``.
        asked = cast(func.extract("epoch", model.requested_at) * 1_000_000, BigInteger)
        order = (
            priority,
            case(
                (waits, func.coalesce(model.expires_at, _naive(NO_DEADLINE))),
                else_=_naive(FAR_FUTURE),
            ),
            case((waits, asked), else_=-asked),
            identifier,
        )
        if after is not None:
            query = query.filter(
                tuple_(*order)
                > tuple_(
                    after[0],
                    _naive(_from_epoch(after[1])),
                    cast(after[2], BigInteger),
                    after[3],
                )
            )
    rows = (
        query.add_columns(
            mine.label("mine"),
            _desktop_approvable(user),
            expired.label("expired"),
            waits.label("waits"),
            named.label("routed_to_me"),
        )
        .order_by(*order)
        .limit(limit)
        .all()
    )
    return [
        (row, bool(own), bool(approve), bool(stale), bool(held), bool(personal))
        for row, own, approve, stale, held, personal in rows
    ]


# --------------------------------------------------------------------------
# Grouped sources
# --------------------------------------------------------------------------


def _discovery_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Undecided or changed extensions, one row per decision identity."""
    if not access.manage_agents:
        return []
    from . import discovery_rule

    if discovery_rule.get(db, user.account_id) is not None:
        return []
    items, cursor = crud_discovered_extension.list_for_account(
        db,
        account_id=user.account_id,
        group="identity",
        verdict="needs_decision",
        limit=GROUP_LIMIT,
    )
    if cursor and coverage is not None:
        coverage.partial = True
    found = discovery_facts.read(db, user.account_id) if items else {}
    entries = []
    for item in items:
        key = (item["agent_kind"], item["extension_kind"], item["extension_id"])
        identity = ":".join(key)
        facts = found.get(key) or {
            "open": [],
            "changed_at": None,
            "decided_at": None,
            "revision": 0,
            "baseline": None,
        }
        hashes = item.get("content_hashes") or []
        revision = ",".join(
            sorted(str(h.get("content_hash")) for h in hashes if isinstance(h, dict))
        ) or str(item.get("effective_state"))
        details = item.get("details") or {}
        name = details.get("name") or item["extension_id"]
        change = discovery_facts.change_of(item.get("effective_state"))
        devices = int(item.get("device_count") or 0)
        seen = _aware(item.get("last_seen_at")) or now
        first = _aware(item.get("first_seen_at")) or seen
        # Only one open version can be approved in one step.
        content = facts["open"][0] if len(facts["open"]) == 1 else None
        group = discovery_facts.group_of(
            item["extension_kind"], item["extension_id"], details, content, identity
        )
        entries.append(
            InboxEntry(
                id=f"discovery:{identity}",
                kind="discoveries",
                priority=PRIORITY["discoveries"],
                deadline=None,
                requested=discovery_facts.since_of(
                    change, first, facts["changed_at"], facts["decided_at"]
                )
                or seen,
                revision=revision,
                eligible=True,
                group=group["key"],
                title=discovery_facts.title_of(change, item["extension_kind"], name),
                detail=" · ".join(
                    (
                        _agent_label(item["agent_kind"]),
                        f"{devices} device{'s' if devices != 1 else ''}",
                    )
                ),
                evidence={
                    "agent_kind": item["agent_kind"],
                    "extension_kind": item["extension_kind"],
                    "extension_id": item["extension_id"],
                    "name": name,
                    "description": details.get("description") or None,
                    "versions": item.get("versions") or [],
                    "sources": item.get("source_kinds") or [],
                    "devices": devices,
                    "device_refs": item.get("device_refs") or [],
                    "people": item.get("people_count") or 0,
                    "approval_state": item.get("approval_state"),
                    "effective_state": item.get("effective_state"),
                    "pin_count": item.get("pin_count") or 0,
                    "content_hashes": hashes,
                    "capabilities": item.get("capabilities") or [],
                    "last_seen_at": _iso(seen),
                    "change": change,
                    "changed_at": _iso(facts["changed_at"]),
                    "decided_at": _iso(facts["decided_at"]),
                    "first_seen_at": _iso(first),
                    "decision_revision": facts["revision"],
                    "content_hash": content,
                    "open_versions": len(facts["open"]),
                    "baseline_hash": facts["baseline"],
                    "group": group,
                },
            )
        )
    discovery_facts.add_text(db, user.account_id, [e.evidence for e in entries])
    crud_extension_risk_check.add_checks(
        db, user.account_id, [e.evidence for e in entries]
    )
    for entry in entries:
        entry.rank = rank_of(entry.evidence["check"])
    _set_groups(entries)
    for decision in _pending_agent_kinds(db, user, coverage):
        entries.append(decision)
    return entries


def _set_groups(entries: Sequence[InboxEntry]) -> None:
    """Place each group at its newest item and count its members.

    Items of one source with another risk are another group: they are not
    decided together.
    """
    newest: dict[str, datetime] = {}
    count: dict[str, int] = {}
    for entry in entries:
        entry.group = ranked_group(entry.group or "", entry.rank)
        group = entry.group
        count[group] = count.get(group, 0) + 1
        newest[group] = max(newest.get(group, entry.requested), entry.requested)
    for entry in entries:
        group = entry.group or ""
        entry.group_since = newest[group]
        entry.evidence["group"] = {
            **entry.evidence["group"],
            "key": group,
            "count": count[group],
        }


def _agent_label(kind: str) -> str:
    label = kind.replace("_", " ").replace("-", " ").title()
    return label.replace(" Cli", " CLI")


def _pending_agent_kinds(
    db: Session, user: models.User, coverage: InboxCoverage | None
) -> list[InboxEntry]:
    """Agent types reported on devices that nobody has decided on yet."""
    from preloop.models.crud.agent_approval import crud_agent_approval

    decided = {
        row.agent_kind: row
        for row in crud_agent_approval.list_for_account(db, account_id=user.account_id)
    }
    model = models.DiscoveredExtension
    rows = db.execute(
        select(
            model.agent_kind,
            func.count(func.distinct(model.workstation_fingerprint)),
            func.min(model.first_seen_at),
            func.max(model.last_seen_at),
        )
        .where(model.account_id == user.account_id, model.present.is_(True))
        .group_by(model.agent_kind)
        .limit(GROUP_LIMIT + 1)
    ).all()
    entries = []
    for kind, devices, first, last in bounded(rows, GROUP_LIMIT, coverage):
        row = decided.get(kind)
        if row is not None and row.approval_state != "unknown":
            continue
        entries.append(
            InboxEntry(
                id=f"agent:{kind}",
                kind="discoveries",
                priority=PRIORITY["discoveries"],
                deadline=None,
                requested=_aware(first) or datetime.now(UTC),
                revision=f"agent:{kind}:{_epoch(last)}",
                eligible=True,
                title=discovery_facts.title_of("new", "agent", _agent_label(kind)),
                detail=f"{devices} device{'s' if devices != 1 else ''}",
                evidence={
                    "agent_kind": kind,
                    "extension_kind": "agent",
                    "devices": int(devices),
                    "last_seen_at": _iso(last),
                    "approval_state": "unknown",
                    "change": "new",
                    "first_seen_at": _iso(first),
                    "decision_revision": row.revision if row is not None else 0,
                },
            )
        )
    return entries


def _settled_failure(account_id: Any, since: datetime) -> Any:
    """Match a failed run that needs nobody any more.

    Either a retry of it succeeded, or the flow runs without an event and has
    succeeded since. A flow that reviews many pull requests keeps the failure
    of one of them when another succeeds, and so does one that answers chat
    questions. Of the runs only indexed columns are read: the Inbox count runs
    on every page.
    """
    run = models.FlowExecution
    good, parent, later = aliased(run), aliased(run), aliased(run)
    retried = (
        select(good.retry_of_execution_id.label("id"))
        .join(models.Flow, models.Flow.id == good.flow_id)
        .where(
            models.Flow.account_id == account_id,
            good.status == "SUCCEEDED",
            good.retry_of_execution_id.is_not(None),
            good.start_time >= since,
        )
        .cte("settled_failure", recursive=True)
    )
    retried = retried.union(
        select(parent.retry_of_execution_id)
        .join(retried, parent.id == retried.c.id)
        .where(parent.retry_of_execution_id.is_not(None))
    )
    source = func.coalesce(models.Flow.trigger_event_source, "")
    events = models.Flow.trigger_event_types
    without_event = or_(
        source.in_(("manual", "schedule")),
        # Older manual flows store no source. With event types, no source means
        # events of every tracker.
        and_(source == "", func.coalesce(func.cardinality(events), 0) == 0),
    )
    return or_(
        run.id.in_(select(retried.c.id)),
        and_(
            without_event,
            exists().where(
                later.flow_id == run.flow_id,
                later.status == "SUCCEEDED",
                later.start_time > run.start_time,
            ),
        ),
    )


def _failing_reports(
    db: Session, user: models.User, allowed: Sequence[Any]
) -> list[dict[str, Any]]:
    """Enabled, visible report flows whose latest scheduled runs failed."""
    from preloop.models.crud import crud_flow_execution

    streaks = crud_flow_execution.report_scheduled_failure_streaks(
        db, account_id=str(user.account_id), threshold=1
    )
    if not streaks:
        return []
    flow = models.Flow
    visible = set(
        db.scalars(
            select(flow.id).where(
                *allowed,
                flow.id.in_([entry["flow_id"] for entry in streaks]),
                flow.is_enabled.is_(True),
            )
        )
    )
    return [entry for entry in streaks if entry["flow_id"] in visible]


def _failing_report_entry(entry: dict[str, Any], access: InboxAccess) -> InboxEntry:
    """One row for a scheduled report's whole run of failures.

    The id is the flow's, so consecutive failures never add a row. The newest
    failure is in the fingerprint, so a dismissed row returns with the next.
    """
    from preloop.services.delivery_report_failure import failure_reason

    count, newest = entry["consecutive_failures"], entry["latest_failed_at"]
    times = "its scheduled run" if count == 1 else f"{count} scheduled runs in a row"
    return InboxEntry(
        id=f"failure:{entry['flow_id']}:scheduled_report",
        kind="failures",
        priority=PRIORITY["failures"],
        deadline=None,
        requested=_aware(entry["first_failed_at"]) or datetime.now(UTC),
        latest=_aware(newest),
        count=count,
        revision=f"{count}:{_epoch(newest)}",
        eligible=True,
        title=f"{entry['flow_name']} failed {times}",
        detail=failure_reason(
            entry["latest_failure_category"], entry["latest_error_message"]
        ),
        evidence={
            "flow_id": str(entry["flow_id"]),
            "flow": entry["flow_name"],
            "cause": entry["latest_failure_category"],
            "count": count,
            "scheduled_streak": count,
            "first_at": _iso(entry["first_failed_at"]),
            "newest_at": _iso(newest),
            "execution_id": str(entry["latest_execution_id"]),
            "builtin": False,
            "limit": None,
            "can_edit_limits": access.view_cost and access.manage_budgets,
        },
        fingerprint=f"scheduled_report:{_epoch(newest)}",
    )


def _failure_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Failed runs of the last week by flow and cause, while one needs someone.

    The count covers the whole week, like the list the entry links to.
    Scheduled Delivery Report runs are one row per flow instead, whatever the
    causes and however old the first failure: a weekly report that stopped
    working must stay visible until a scheduled run succeeds. A streak that
    ended leaves no row.
    """
    if not access.view_flows:
        return []
    from preloop.plugins import account_hooks
    from preloop.models.crud.flow_execution import (
        failure_cause_expression,
        scheduled_run_expression,
    )
    from preloop.models.crud.flow_visibility import ordinary_flow
    from preloop.services.flow_failure_category import FAILURE_STATUSES
    from preloop.services.member_scope import own_work_user_id
    from preloop.services.run_limits import cause_label, describe_limit

    run, flow = models.FlowExecution, models.Flow
    since = (now - FAILURE_WINDOW).replace(tzinfo=None)
    # The key the grouped runs view filters on, so the link shows this group.
    cause: Any = failure_cause_expression()
    started: Any = run.start_time
    owner = own_work_user_id(db, user)
    allowed = [flow.account_id == user.account_id]
    if owner is not None:
        allowed.append(flow.created_by_user_id == owner)
    if account_hooks.get_authorizer() is not None:
        from preloop.models.crud import crud_flow

        candidates = crud_flow.get_multi(
            db, account_id=str(user.account_id), limit=None, lightweight=True
        )
        visible = account_hooks.filter_viewable(
            db, user, account_hooks.VISIBLE_FLOW, candidates
        )
        allowed.append(flow.id.in_([item.id for item in visible]))
    reports = _failing_reports(db, user, allowed)
    ranked = (
        select(
            run.id,
            run.flow_id,
            flow.name,
            flow.builtin_agent,
            cause.label("cause"),
            run.start_time,
            _settled_failure(user.account_id, since).label("settled"),
            func.row_number()
            .over(
                partition_by=(run.flow_id, cause),
                order_by=(run.start_time.desc(), run.id.desc()),
            )
            .label("position"),
        )
        .join(flow, flow.id == run.flow_id)
        .where(
            *allowed,
            run.status.in_(FAILURE_STATUSES),
            started >= since,
            not_(
                and_(
                    ordinary_flow(),
                    func.coalesce(
                        flow.agent_config["report_kind"].as_string(), literal("")
                    )
                    == "delivery_report",
                    func.coalesce(scheduled_run_expression(), False),
                )
            ),
        )
        .subquery()
    ).c
    rows = db.execute(
        select(
            ranked.flow_id,
            ranked.name,
            ranked.cause,
            func.count(),
            func.max(ranked.start_time),
            func.min(ranked.start_time),
            func.array_agg(ranked.id).filter(ranked.position == 1)[1],
            ranked.builtin_agent,
        )
        .group_by(ranked.flow_id, ranked.name, ranked.cause, ranked.builtin_agent)
        .having(func.bool_or(not_(ranked.settled)))
        .order_by(func.max(ranked.start_time).desc())
        .limit(GROUP_LIMIT + 1)
    ).all()
    # The value of the limit is only in the newest run's own message.
    stopped = {
        row.id: describe_limit(row.failure_category, row.error_message)
        for row in db.execute(
            select(run.id, run.failure_category, run.error_message).where(
                run.id.in_([row[6] for row in rows]),
                or_(
                    run.failure_category == "timeout",
                    cause.like("limit!_%", escape="!"),
                    cause == "provider_rate_limit",
                ),
            )
        )
    }
    entries = [_failing_report_entry(entry, access) for entry in reports]
    for row in bounded(rows, GROUP_LIMIT, coverage):
        flow_id, name, category, count, newest, oldest, newest_run, builtin = row
        label = cause_label(category)
        entries.append(
            InboxEntry(
                id=f"failure:{flow_id}:{category}",
                kind="failures",
                priority=PRIORITY["failures"],
                deadline=None,
                requested=_aware(oldest) or now,
                latest=_aware(newest),
                count=int(count),
                revision=f"{count}:{_epoch(newest)}",
                eligible=True,
                title=f"{name} failed once"
                if count == 1
                else f"{name} failed {count} times",
                detail=label,
                evidence={
                    "flow_id": str(flow_id),
                    "flow": name,
                    "cause": category,
                    "count": int(count),
                    "first_at": _iso(oldest),
                    "newest_at": _iso(newest),
                    "execution_id": str(newest_run),
                    # Runs leaves the built-in agents out, so a link to that
                    # list would show none of these.
                    "builtin": bool(builtin),
                    "limit": stopped.get(newest_run),
                    "can_edit_limits": access.view_cost and access.manage_budgets,
                },
                # The newest failure changes the fingerprint: a new failure of
                # the same cause restores a dismissed group.
                fingerprint=f"{category}:{_epoch(newest)}",
            )
        )
    return entries


STEP_TITLES = {
    "team": "Bring the team",
    "agents": "Onboard agents",
    "review": "First flow, code review",
    "presets": "More flows from presets",
    "controls": "Controls",
    "reports": "Reports",
}


def _assignment_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Rollout steps handed to this person, and hand-offs that did not land.

    Derived from the step's owner, so routing is idempotent: handing the
    same step twice still yields exactly one row, and reassigning moves it.
    A handed step leaves once it is verified, skipped or the plan stops,
    and comes back if it stops being verified. Nothing is stored.
    """
    from preloop.models.crud import console_outcome, console_plan
    from preloop.models.crud import console_setup as setup

    chosen = console_outcome.list_outcomes(db, user.account_id)
    if not console_plan.plan_active(db, user.account_id, chosen):
        return []
    outcomes = {row.choice: row.targets for row in chosen}
    entries = []
    can = None
    for step in console_plan.assigned_to(db, user):
        sender = db.get(models.User, step.assigned_by_id)
        name = member_name(sender) if sender else "Someone"
        state: str | None = None
        sentence: str | None = None
        try:
            with db.begin_nested():
                can = can or setup.caller_can(db, user)
                derived = setup.plan_step(db, user, step.step_key, outcomes, can)
            state, sentence = derived.state, derived.evidence
        except SQLAlchemyError:
            # The row stays without its state part; it is never hidden.
            state = sentence = None
        if state == setup.DONE:
            continue
        last = (step.history or [{}])[-1]
        back = last.get("action") == "handed_back"
        title = STEP_TITLES[step.step_key]
        entries.append(
            InboxEntry(
                id=f"assignment:{step.step_key}",
                kind="steps",
                priority=PRIORITY["steps"],
                deadline=None,
                requested=_aware(step.updated_at) or now,
                revision=f"step:{step.step_key}:{step.revision}",
                eligible=True,
                title=f"{name} handed back {title}"
                if back
                else f"{name} handed you {title}",
                detail=last.get("reason") or "" if back else "",
                evidence={
                    "step": step.step_key,
                    "number": console_plan.STEP_KEYS.index(step.step_key) + 1,
                    "sender": name,
                    "state": state,
                    "sentence": sentence,
                    "back": back,
                    "reason": last.get("reason") if back else None,
                    "revision": step.revision,
                    "can_hand_back": console_plan.can_hand_back(step, user),
                    "href": f"/console/plan#{step.step_key}",
                },
            )
        )
    entries.extend(_handoff_notices(db, user, now))
    return entries


def _handoff_notices(db: Session, user: models.User, now: datetime) -> list[InboxEntry]:
    """Tell the editor who bound an invitation when the hand-off did not land.

    Dismissible: the fingerprint is the invitation, so a later invitation
    that fails shows a new row.
    """
    from preloop.models.crud import console_plan

    entries = []
    for step, invitation, kind in console_plan.failed_handoffs(db, user):
        owner = db.get(models.User, step.owner_id) if step.owner_id else None
        holder = (
            member_name(owner) if owner is not None and owner.is_active else "nobody"
        )
        title = STEP_TITLES[step.step_key]
        if kind == "expired":
            headline = f"The invitation for {invitation.email} expired."
        else:
            joined = (
                db.get(models.User, invitation.accepted_by)
                if invitation.accepted_by
                else None
            )
            who = member_name(joined) if joined else invitation.email
            headline = f"{who} joined without the access {title} needs."
        entries.append(
            InboxEntry(
                id=f"plan-{'invite' if kind == 'expired' else 'access'}:"
                f"{step.step_key}",
                kind="assignments",
                priority=PRIORITY["assignments"],
                deadline=None,
                requested=_aware(step.updated_at) or now,
                revision=f"step:{step.step_key}:{step.revision}",
                eligible=True,
                title=headline,
                detail=f"{title} is still with {holder}.",
                evidence={
                    "step": step.step_key,
                    "number": console_plan.STEP_KEYS.index(step.step_key) + 1,
                    "email": invitation.email,
                    "notice": kind,
                    "href": f"/console/plan#{step.step_key}",
                },
                fingerprint=str(invitation.id),
            )
        )
    return entries


def _limit_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
    *,
    include_price_gaps: bool = True,
) -> list[InboxEntry]:
    """Budgets past their soft warning or hard stop in the current period."""
    if not access.view_cost:
        return []
    # Project actual threshold states in SQL. A refused attempt can be well
    # below the warning in recorded spend and is visible only to its recipients.
    notice = models.BudgetNotice
    p = models.BudgetPolicy
    mine = select(notice.policy_id).where(
        notice.account_id == user.account_id,
        notice.user_id == user.id,
        or_(
            notice.period_start.is_(None),
            notice.period_start >= get_period_start(now, BudgetPeriod.yearly),
        ),
    )
    query = budget_notice.policy_query(db, user.account_id, now)
    state = query.column_descriptions[3]["expr"]
    rows = list(
        bounded(
            query.filter(or_(state.in_(["Warning", "At limit"]), p.id.in_(mine)))
            .order_by(p.id)
            .limit(GROUP_LIMIT + 1)
            .all(),
            GROUP_LIMIT,
            coverage,
        )
    )
    notices = budget_notice.current(
        db,
        account_id=user.account_id,
        policies=[r[0] for r in rows],
        now=now,
        user_id=user.id,
    )
    entries = []
    for policy, scope, spent, status, *_ in rows:
        kind = BudgetPeriod(policy.period)
        start = get_period_start(now, kind)
        period = kind.value
        personal = notices.get(policy.id, [])
        actual = status in ("Warning", "At limit")
        for receipt in personal:
            if not receipt.kind.startswith("test:"):
                continue
            entries.append(
                InboxEntry(
                    id=f"limit-test:{receipt.id}",
                    kind="limits",
                    priority=PRIORITY["limits"],
                    deadline=None,
                    requested=_aware(receipt.created_at) or now,
                    revision=str(receipt.id),
                    eligible=True,
                    title="Test budget warning",
                    detail=f"{scope} · test only",
                    evidence={
                        "test": True,
                        "scope": scope,
                        "policy_id": str(policy.id),
                        "spent_usd": spent,
                        "period": period,
                    },
                    fingerprint=str(receipt.id),
                )
            )
        crossings = [r for r in personal if r.kind in ("refusal", "warning")]
        if not actual and not crossings:
            continue
        hard = status == "At limit"
        crossing = next(
            (r for r in crossings if r.kind == "refusal"), next(iter(crossings), None)
        )
        refused = bool(crossing and crossing.refused)
        state_word = (
            "refused a priced call"
            if refused
            else "reached its limit"
            if hard
            else "reached its warning"
            if actual
            else "has a projected warning"
        )
        estimate = budget_basis(policy.subject_type) == BUDGET_BASIS_ESTIMATE
        event = budget_crossing(policy, spent, start)
        if crossing and (not event or (refused and not hard)):
            level = "hard" if crossing.kind == "refusal" else "soft"
            revision = f"{level}:{start}:{crossing.threshold}"
        elif event:
            revision = event[0]
        else:
            continue
        entries.append(
            InboxEntry(
                id=f"limit:{policy.id}",
                kind="limits",
                priority=PRIORITY["limits_hard" if hard or refused else "limits"],
                deadline=None,
                requested=(_aware(crossing.created_at) if crossing else _aware(start))
                or now,
                revision=revision,
                eligible=True,
                title=(
                    f"The {period.replace('_', ' ')} {scope} estimated usage "
                    f"budget {state_word}"
                    if estimate
                    else f"The {period.replace('_', ' ')} {scope} budget {state_word}"
                ),
                detail=(
                    f"${spent:,.2f} estimated at API prices this period, not a bill"
                    if estimate
                    else f"${spent:,.2f} est. this period"
                ),
                evidence={
                    "policy_id": str(policy.id),
                    "scope": scope,
                    "subject_type": plain_budget_subject(policy.subject_type),
                    "basis": budget_basis(policy.subject_type),
                    "period": period,
                    "spent_usd": spent,
                    "soft_limit_usd": policy.soft_limit_usd,
                    "hard_limit_usd": policy.hard_limit_usd,
                    "stopped": hard,
                    "refused": refused,
                    "projected": crossing.projected if crossing else None,
                    "reset": _iso(get_period_end(now, kind)),
                    "can_edit": access.manage_budgets,
                },
                fingerprint=revision,
            )
        )
    # Price gaps use personal dismissals, outside the shared Restore list.
    if include_price_gaps:
        entries.extend(price_gap_entries(db, user, access, coverage=coverage))
    return entries


def price_gap_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    aliases: list[str] | None = None,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Aliases with unpriced past requests this person has not dismissed.

    ``aliases`` reads only those exact aliases, wherever they rank among the
    account's gaps (see :func:`_linked_price_gap`). Without them the read
    stops at :data:`price_gap.GAP_LIMIT` aliases and marks ``coverage``
    partial when more exist, so the Inbox never presents its count as
    complete.

    A missing rate survives a period change and cannot be snoozed. A
    zero-priced request already has a rate and never enters this list. The
    dismissal is the person's own (``price_gap_dismissal``), so the row has
    no account-wide ``fingerprint``; its scoped digest travels in the
    evidence instead and a new unpriced request or a changed cause shows the
    row again.
    """
    if not access.view_cost:
        return []
    from preloop.services.price_gap_access import (
        model_access,
        price_overrides_available,
    )

    # Name a model only when this person could open it on Models.
    seen = model_access(db, user)
    read = price_gap.diagnosed_gaps(
        db,
        account_id=user.account_id,
        readable=seen.readable,
        editable=seen.editable,
        aliases=aliases,
        limit=price_gap.GAP_LIMIT + 1,
    )
    if aliases is None:
        read = list(bounded(read, price_gap.GAP_LIMIT, coverage))
    gaps = price_gap.visible_gaps(
        db, account_id=user.account_id, user_id=user.id, gaps=read
    )
    overrides = any(gap.editable for gap in gaps) and price_overrides_available(
        db, user
    )
    return [
        InboxEntry(
            id=gap.item_id,
            kind="limits",
            priority=PRIORITY["limits"],
            deadline=None,
            requested=gap.first_at,
            latest=gap.last_at,
            count=gap.requests,
            revision=str(gap.requests),
            eligible=True,
            title=f"{gap.alias} needs a price",
            detail=f"{gap.requests:,} request"
            f"{'' if gap.requests == 1 else 's'} without a price",
            evidence={
                "price_gap": True,
                "model": gap.alias,
                "requests": gap.requests,
                "ai_model_id": gap.ai_model_id,
                "first_at": _iso(gap.first_at),
                "last_at": _iso(gap.last_at),
                "can_edit": access.manage_budgets,
                "cause": gap.cause,
                "providers": gap.providers,
                "model_name": gap.model_name,
                "current_alias": gap.current_alias,
                "can_edit_model": gap.editable and overrides,
                # Past requests can carry a historical price only for the
                # account's own model, named by id in every request, all
                # sent through one named provider.
                "past_price_target": gap.account_owned
                and gap.attributed
                and gap.provider is not None,
                "gap_fingerprint": gap.fingerprint,
            },
        )
        for gap in gaps
    ]


def _without_dismissed(
    db: Session, user: models.User, entries: Iterable[InboxEntry], now: datetime
) -> list[InboxEntry]:
    """Drop advisory rows whose dismissal still matches their fingerprint."""
    active = {
        row.item_id: row
        for row in crud_attention_dismissal.get_active_for_account(
            db, account_id=user.account_id, now=now
        )
    }
    accepted = _classic_zero_prices(active.get(ZERO_PRICE_ID))
    return [
        entry
        for entry in entries
        if not _hidden(entry, active.get(entry.id))
        and not _accepted_zero(entry, accepted)
    ]


def _classic_zero_prices(row: Any) -> set[str]:
    """Models accepted at $0 by one Classic answer for the whole set."""
    return accepted_in_classic(row.fingerprint) if row is not None else set()


def _accepted_zero(entry: InboxEntry, accepted: set[str]) -> bool:
    return (
        entry.evidence.get("source") == "zero_price"
        and entry.evidence["model"] in accepted
    )


#: Hide an item whatever changes: "do not tell me again".
ANY_FINGERPRINT = "*"


def _hidden(entry: InboxEntry, row: Any) -> bool:
    """Whether an active dismissal still hides this advisory row."""
    if row is None or entry.fingerprint is None:
        return False
    if row.fingerprint in (entry.fingerprint, ANY_FINGERPRINT):
        return True
    # "I fixed it" names the newest event the person saw. Nothing newer is
    # still the same problem, even after a source stops counting some events.
    newest = entry.evidence.get("newest_at")
    if row.fingerprint.startswith("last:") and newest:
        try:
            until = datetime.fromisoformat(row.fingerprint.removeprefix("last:"))
        except ValueError:
            return False
        return _epoch(datetime.fromisoformat(newest)) <= _epoch(until)
    return bool(entry.snooze_any and row.reason == "snoozed" and row.snooze_until)


def _is_named(entry: InboxEntry, search: str | None) -> bool:
    """Whether a search is the exact id of this row."""
    return (search or "").strip().lower() == entry.id.lower()


def _matches(entry: InboxEntry, search: str | None) -> bool:
    if not search or not search.strip():
        return True
    needle = search.strip().lower()
    return _is_named(entry, search) or needle in f"{entry.title} {entry.detail}".lower()


def _governor_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Route one overdue live hold per visible flow, never a draft check."""
    from preloop.models.crud.flow_governor_policy import (
        crud_flow_governor_policy,
        hold_details,
        hold_fingerprint,
        participants,
    )

    if not access.view_flows:
        return []
    policy = crud_flow_governor_policy.get_for_account(db, account_id=user.account_id)
    if not policy or not policy.enabled or not policy.escalate_after_hours:
        return []
    entries = []
    rows = participants(db, user, held=True, limit=GROUP_LIMIT + 1)
    for row in bounded(rows, GROUP_LIMIT, coverage):
        hold = hold_details(row, policy.escalate_after_hours, now)
        if not hold["inbox_id"]:
            continue
        rule = hold["governor"].get("held_by") or "a condition"
        entries.append(
            InboxEntry(
                id=hold["inbox_id"],
                fingerprint=hold_fingerprint(row),
                kind="limits",
                priority=PRIORITY["limits"],
                deadline=None,
                requested=hold["held_since"],
                revision=f"{row.execution_id}:{policy.revision}",
                eligible=True,
                title=f"{row.name} is waiting",
                detail=f"The flow governor matched {rule}. The hold reached the Inbox delay of {policy.escalate_after_hours} hours.",
                evidence={
                    "source": "governor",
                    "flow_id": str(row.id),
                    "execution_id": str(row.execution_id),
                    "held_since": hold["held_since"].isoformat(),
                    "policy_revision": policy.revision,
                },
            )
        )
    return entries


def _report_entries(
    db: Session, user: models.User, access: InboxAccess, now: datetime
) -> list[InboxEntry]:
    """Route this week's actual deliveries to their named recipient only."""
    if not access.view_flows or not access.view_projects:
        return []
    from preloop.services.delivery_schedule import can_receive, project_scope

    receipt, schedule = models.DeliveryReceipt, models.DeliverySchedule
    rows = db.execute(
        select(receipt, schedule)
        .join(schedule)
        .where(
            schedule.account_id == user.account_id,
            receipt.recipient_id == user.id,
            receipt.status == "delivered",
            receipt.execution_id.isnot(None),
            receipt.due_at >= now - timedelta(days=7),
        )
    )
    visible: dict[str, bool] = {}

    def permitted(name: str) -> bool:
        """A delivered report does not grant lasting access to the project."""
        if name not in visible:
            project = project_scope(db, user.account_id, name)
            visible[name] = bool(project and can_receive(db, user, project))
        return visible[name]

    return [
        InboxEntry(
            id=f"report:{r.id}",
            kind="assignments",
            priority=PRIORITY["assignments"],
            deadline=None,
            requested=r.due_at,
            revision=str(r.id),
            eligible=False,
            title="Weekly delivery report",
            detail=s.settings["project"],
            evidence={"report_id": str(r.execution_id)},
        )
        for r, s in rows
        if permitted(s.settings["project"])
    ]


def _grouped(
    db: Session,
    user: models.User,
    access: InboxAccess,
    *,
    kind: str | None,
    search: str | None,
    now: datetime,
    coverage: InboxCoverage | None = None,
    reuse_usage: bool = False,
) -> list[InboxEntry]:
    sources = {
        "discoveries": _discovery_entries,
        "failures": _failure_entries,
        "limits": _limit_entries,
    }
    entries: list[InboxEntry] = []
    for name, read in sources.items():
        if kind is None or kind == name:
            entries.extend(read(db, user, access, now, coverage))
    if kind in (None, "steps", "assignments"):
        entries.extend(
            entry
            for entry in _assignment_entries(db, user, access, now, coverage)
            if kind is None or entry.kind == kind
        )
    if kind in (None, "failures"):
        entries.extend(agent_entries(db, user, access, now, coverage))
    if kind in (None, "assignments"):
        from preloop.services.contribution_status import inbox_entries

        entries.extend(_report_entries(db, user, access, now))
        entries.extend(inbox_entries(db, user, access, coverage))
    if kind in (None, "limits"):
        entries.extend(_governor_entries(db, user, access, now, coverage))
    if kind in (None, "failures", "limits"):
        entries.extend(
            entry
            for entry in notice_entries(
                db, user, access, now, coverage, reuse_usage=reuse_usage
            )
            if kind is None or entry.kind == kind
        )
    if kind in (None, "limits"):
        entries.extend(_linked_price_gap(db, user, access, search, entries))
    # Before dismissals: hiding the login must not bring its failures back.
    entries = fold_sign_in_failures(db, user, entries)
    entries = _without_dismissed(db, user, entries, now)
    for entry in entries:
        entry.can_dismiss = _dismissable_notice(entry, access)
    return [entry for entry in entries if _matches(entry, search)]


#: Longest item id a dismissal can store.
DISMISSAL_ID_LIMIT = 255


def _dismissable_notice(entry: InboxEntry, access: InboxAccess) -> bool:
    """Whether an advisory row can be hidden until it changes."""
    return (
        access.manage_agents
        and entry.fingerprint is not None
        and len(entry.id) <= DISMISSAL_ID_LIMIT
    )


def _linked_price_gap(
    db: Session,
    user: models.User,
    access: InboxAccess,
    search: str | None,
    entries: list[InboxEntry],
) -> list[InboxEntry]:
    """The one price notice a search names by its exact item id.

    The Inbox lists the account's top price gaps only. A link to one gap
    ranked beyond that bound searches for its item id; this reads that one
    alias so the link reaches its notice instead of an empty Inbox. The same
    access and personal dismissal rules apply as for every price notice.
    """
    needle = (search or "").strip()
    if not needle.startswith("price:") or len(needle) <= len("price:"):
        return []
    if any(entry.id == needle for entry in entries):
        return []
    return price_gap_entries(db, user, access, aliases=[needle[len("price:") :]])


# --------------------------------------------------------------------------
# Public reads
# --------------------------------------------------------------------------


def can_read_access_requests(
    db: Session,
    user: models.User,
    access: InboxAccess,
    state: str,
    *,
    in_console: bool = False,
) -> bool:
    """Use the same personal and routed request scopes for Inbox and pins.

    ``in_console`` asks for the person instead of their API key. Only
    :func:`web_only_counts` sets it, because the rows stay in the console.
    """
    from preloop.models.crud import tool_sets
    from preloop.services.member_scope import can_view_others_work

    if not user.is_active or (
        vars(user).get("_auth_api_key") is not None and not in_console
    ):
        return False
    return state == DECIDED or (
        state == WAITING
        and access.view_approvals
        and access.private_approvals
        and tool_sets.can_manage(db, user)
        and can_view_others_work(db, user)
    )


def _access_query(
    db: Session,
    user: models.User,
    access: InboxAccess,
    state: str,
    search: str | None,
    since: datetime | None,
    *,
    in_console: bool = False,
) -> Any:
    """Read the current outbox event under today's reviewer authority."""
    from preloop.services import builtin_conversation as agent

    if not can_read_access_requests(db, user, access, state, in_console=in_console):
        return None
    r, n, u = models.AccessRequest, models.AccessNotice, models.User
    person = models.Person
    display = member_label(u)
    query = (
        db.query(r, display)
        .join(n, and_(n.request_id == r.id, n.revision == r.revision))
        .join(u, and_(u.id == r.requester_id, u.account_id == r.account_id))
        .join(person, person.id == u.person_id)
        .filter(r.account_id == user.account_id)
    )
    if (
        not agent.instance_enabled()
        or not (in_console or agent.personal(user))
        or not agent.new_console(db, user)
    ):
        query = query.filter(r.agent_access.is_(False))
    if state == WAITING:
        query = query.filter(
            r.state.in_(("pending", "proposed")),
            r.requester_id != user.id,
            u.is_active.is_(True),
        )
    else:
        query = query.filter(
            r.requester_id == user.id, r.state.not_in(("pending", "proposed"))
        )
        if since:
            query = query.filter(r.updated_at >= _naive(since))
    if search:
        query = query.filter(
            or_(
                r.tool_name.icontains(search, autoescape=True),
                display.icontains(search, autoescape=True),
            )
        )
    return query


def _access_rows(
    query: Any, state: str, after: tuple[Any, ...] | None, limit: int
) -> list[InboxEntry]:
    """Use the same keyset as the merged queue, including tied timestamps."""
    r = models.AccessRequest
    key = func.concat("access:", cast(r.id, Text))
    waiting = state == WAITING
    asked = cast(func.extract("epoch", r.created_at) * 1_000_000, BigInteger)
    if waiting:
        if after:
            query = query.filter(
                tuple_(
                    literal(PRIORITY["access"]),
                    literal(_naive(FAR_FUTURE)),
                    -asked,
                    key,
                )
                > tuple_(
                    after[0],
                    _naive(_from_epoch(after[1])),
                    cast(after[2], BigInteger),
                    after[3],
                )
            )
        query = query.order_by(r.created_at.desc(), key)
    else:
        if after:
            boundary = _naive(_from_epoch(-int(after[0])))
            query = query.filter(
                or_(
                    r.updated_at < boundary,
                    and_(r.updated_at == boundary, key > after[1]),
                )
            )
        query = query.order_by(r.updated_at.desc(), key)
    entries = []
    for row, name in query.limit(limit):
        proposal = row.state in ("proposed", "proposal_reviewed", "proposal_withdrawn")
        result = {
            "proposal_reviewed": "Rule proposal reviewed",
            "proposal_withdrawn": "Rule proposal withdrawn",
            "granted": "Access given",
            "declined": "Request declined",
            "withdrawn": "Request withdrawn",
            "sign_in_required": "Sign-in still needed",
        }.get(row.state, "Waiting for review")
        entries.append(
            InboxEntry(
                id=f"access:{row.id}",
                kind="access",
                priority=PRIORITY["access"],
                deadline=None,
                requested=row.created_at,
                revision=str(row.revision),
                eligible=waiting,
                state=state,
                decided_at=None if waiting else row.updated_at,
                title=(
                    f"{name} proposes a rule for {row.tool_name}"
                    if proposal
                    else f"{name} asks for {row.tool_name}"
                )
                if waiting
                else result,
                detail=(
                    "Review future calls. The original decision stays unchanged."
                    if proposal
                    else "Review access to the Preloop agent."
                    if row.agent_access
                    else "Review the original refusal."
                )
                if waiting
                else "Open your request for details.",
                evidence=dict(
                    request_id=str(row.id),
                    person=name if waiting else "You",
                    requested=row.tool_name if waiting else None,
                    reason=row.reason if waiting else None,
                    agent_access=row.agent_access,
                    refused_case_id=None if row.agent_access else str(row.case_id),
                    **({"proposal": True} if proposal else {}),
                    state=row.state,
                ),
            )
        )
    return entries


def _server_requests(
    db: Session,
    user: models.User,
    access: InboxAccess,
    state: str,
    search: str | None,
    since: datetime | None,
) -> list[InboxEntry]:
    """Servers members ask for, one row per server, and the caller's answers."""
    entries: list[InboxEntry] = []
    if not user.is_active or vars(user).get("_auth_api_key") is not None:
        return entries
    if state == WAITING:
        if not access.connect_servers:
            return entries
        for group in server_request.waiting(db, user.account_id):
            row, first = group[0]
            others = len(group) - 1
            who = first if not others else f"{first} and {others} more"
            entries.append(
                InboxEntry(
                    id=f"server-request:{row.id}",
                    kind="access",
                    priority=PRIORITY["access"],
                    deadline=None,
                    requested=row.created_at,
                    revision=str(len(group)),
                    eligible=True,
                    title=f"{who} {'ask' if others else 'asks'} for {row.name}",
                    detail="Connect the server, or decline with a reason.",
                    evidence=dict(
                        server_request=True,
                        request_id=str(row.id),
                        person=who,
                        requested=row.name,
                        url=row.url,
                        catalog_id=row.catalog_id,
                        reasons=[
                            dict(person=name, reason=found.reason)
                            for found, name in group[:20]
                        ],
                    ),
                )
            )
    else:
        for row in server_request.answered(db, user, since):
            connected = row.state == "connected"
            entries.append(
                InboxEntry(
                    id=f"server-request:{row.id}",
                    kind="access",
                    priority=PRIORITY["access"],
                    deadline=None,
                    requested=row.created_at,
                    revision=row.state,
                    eligible=False,
                    state=DECIDED,
                    decided_at=row.updated_at,
                    title=f"{row.name} is connected"
                    if connected
                    else f"{row.name} was declined",
                    detail="You asked for this server."
                    if connected
                    else row.decision_reason or "",
                    evidence=dict(
                        server_request=True,
                        request_id=str(row.id),
                        person="You",
                        requested=row.name,
                        reason=row.reason,
                        decision_reason=row.decision_reason,
                        server_id=str(row.server_id) if row.server_id else None,
                        state=row.state,
                    ),
                )
            )
    return [entry for entry in entries if _matches(entry, search)]


def _workers(
    db: Session,
    user: models.User,
    access: InboxAccess,
    state: str,
    *,
    kind: str | None,
    search: str | None,
    since: datetime | None,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Questions and failures of supervised workers, and answered questions."""
    from preloop.services import worker_inbox

    if kind not in (None, "questions", "failures"):
        return []
    if state == DECIDED:
        entries = (
            []
            if kind == "failures"
            else worker_inbox.answered_entries(db, user, access, since, now, coverage)
        )
    else:
        entries = worker_inbox.waiting_entries(
            db, user, access, now, kind=kind, coverage=coverage
        )
        if entries:
            entries = _without_dismissed(db, user, entries, now)
    return [entry for entry in entries if _matches(entry, search)]


def waiting_workers(
    db: Session, user: models.User, access: InboxAccess, spawn_ids: Sequence[UUID]
) -> set[str]:
    """Which of these invocations wait in the caller's Inbox, by item id."""
    from preloop.services import worker_inbox

    if not spawn_ids:
        return set()
    now = datetime.now(UTC)
    entries = worker_inbox.waiting_entries(db, user, access, now, spawn_ids=spawn_ids)
    return {entry.id for entry in _without_dismissed(db, user, entries, now)}


def requests_to_dismiss(
    db: Session,
    user: models.User,
    access: InboxAccess,
    ids: Iterable[UUID],
    *,
    fresh: bool = False,
) -> dict[UUID, tuple[models.ApprovalRequest, bool]]:
    """Read the named requests this person may see, with their right to close.

    Args:
        db: Active session.
        user: The caller.
        access: The caller's rights per source.
        ids: The requests, at most one Inbox selection.
        fresh: Read over what the session already holds.

    Returns:
        The visible requests by id, each with whether the caller may decide
        it. A request that does not exist or is hidden is absent.
    """
    ids = list(ids)
    if not ids or not user.is_active:
        return {}
    model = models.ApprovalRequest
    visible, eligible, _ = _approval_access(db, user, access)
    query = (
        db.query(model, eligible)
        .filter(model.account_id == user.account_id, model.id.in_(ids), visible)
        .execution_options(populate_existing=fresh)
    )
    return {row.id: (row, bool(may)) for row, may in query}


def may_dismiss(
    db: Session,
    user: models.User,
    access: InboxAccess,
    row: models.ApprovalRequest,
    now: datetime | None = None,
) -> bool:
    """Whether the caller may close this pending request without deciding."""
    moment = now or datetime.now(UTC)
    query = _approvals_query(
        db,
        user,
        access,
        state=WAITING,
        kind=None,
        search=f"approval:{row.id}",
        since=None,
        now=moment,
    )
    if query is None or not _dismissable_here(row, user):
        return False
    requests, mine, _ = query
    return requests.filter(~mine).count() > 0


def _dismissable_here(row: models.ApprovalRequest, user: models.User) -> bool:
    """A plan is reviewed in the signed-in console only."""
    planned = (row.rule_context or {}).get("agent_plan")
    return not (planned and vars(user).get("_auth_api_key") is not None)


def dismissed_by(
    db: Session, user: models.User, access: InboxAccess, row: models.ApprovalRequest
) -> str | None:
    """Name who dismissed a request, as far as the caller may see people."""
    return _dismisser(
        row, user, _voters(db, user, [row]) if access.name_people else None
    )


def closed_by_whom(row: models.ApprovalRequest) -> str | None:
    """The id of the person whose decision or dismissal ended a request."""
    if by := closed_by(row):
        return by
    if row.decided_by_ai or row.status not in {"approved", "declined"}:
        return None
    for vote in reversed(row.responses or []):
        if isinstance(vote, dict) and vote.get("decision") == row.status:
            return str(vote.get("user_id") or "") or None
    return None


def advisory_rows(
    db: Session,
    user: models.User,
    access: InboxAccess,
    ids: Iterable[str],
    now: datetime | None = None,
) -> dict[str, InboxEntry]:
    """The named worker and advisory rows as the caller's Inbox has them.

    Args:
        db: Active session.
        user: The caller.
        access: The caller's rights per source.
        ids: Item ids, without requests.
        now: Current time.

    Returns:
        The rows that are there now, by id. Dismissed rows are absent.
    """
    from preloop.services import worker_inbox

    moment = now or datetime.now(UTC)
    wanted = set(ids)
    spawns = []
    for item in wanted:
        try:
            if item.startswith(worker_inbox.ITEM_PREFIX):
                spawns.append(UUID(item.removeprefix(worker_inbox.ITEM_PREFIX)))
        except ValueError:
            continue
    entries: list[InboxEntry] = []
    if spawns:
        found = worker_inbox.waiting_entries(db, user, access, moment, spawn_ids=spawns)
        entries.extend(_without_dismissed(db, user, found, moment))
    if any(not item.startswith(worker_inbox.ITEM_PREFIX) for item in wanted):
        entries.extend(_grouped(db, user, access, kind=None, search=None, now=moment))
    return {entry.id: entry for entry in entries if entry.id in wanted}


def read_page(
    db: Session,
    user: models.User,
    access: InboxAccess,
    *,
    state: str = WAITING,
    kind: str | None = None,
    search: str | None = None,
    since: datetime | None = None,
    status: str | None = None,
    tool: str | None = None,
    cursor_scope: str = "",
    period: str = "",
    cursor: str | None = None,
    limit: int = 50,
    now: datetime | None = None,
    routed_to_me: bool = False,
    group: str | None = None,
    for_others: bool = False,
    grouped: Sequence[InboxEntry] | None = None,
    workers: Sequence[InboxEntry] | None = None,
    clear: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    """Return one page of the routed queue in tab order and the next cursor.

    Args:
        db: Active session.
        user: The caller; every source is filtered to their routing.
        access: The caller's rights per source.
        state: ``waiting`` or ``decided``.
        kind: Optional kind filter from ``KINDS``.
        search: Optional plain-text search.
        since: Lower bound for decided rows.
        status: Effective approval status on Decided.
        tool: Exact tool name on Decided.
        cursor_scope: Membership and operator identity.
        period: Relative range, independent of the current clock.
        cursor: Opaque cursor from a previous page.
        limit: Page size.
        now: Clock for tests.
        routed_to_me: Only requests whose rule names the caller, and their
            own private consent requests. Other kinds are not routed to a
            named person and are left out.
        group: Only the kinds of one place, a key of ``GROUPS``.
        for_others: Only approvals and questions that other people decide, as
            far as the caller may see them.
        grouped: Notices already read for this caller, search and moment, so
            that several answers of one request share one evaluation.
        workers: The waiting worker rows, read in the same way.
        clear: Only waiting discoveries whose whole text was checked without
            finding a risk.

    Returns:
        Serialized rows and the cursor of the next page, or ``None``.

    Raises:
        ValueError: On an unknown state or kind or a malformed cursor.
    """
    if state not in (WAITING, DECIDED):
        raise ValueError("Unknown state")
    if kind is not None and kind not in KINDS:
        raise ValueError("Unknown kind")
    if group is not None and group not in GROUPS:
        raise ValueError("Unknown group")
    kinds = tuple(
        name for name in GROUPS.get(group or "", KINDS) if kind is None or kind == name
    )
    if clear:
        kinds = ("discoveries",)
        kind = "discoveries"
    moment = now or datetime.now(UTC)
    binding = hashlib.sha256(
        json.dumps(
            [
                str(user.account_id),
                str(user.id),
                cursor_scope,
                vars(access),
                state,
                kind,
                search,
                period,
                status,
                tool,
                routed_to_me,
                *([group] if group else []),
                *(["others"] if for_others else []),
                *(["clear"] if clear else []),
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()[:24]
    if cursor:
        prefix, _, cursor = cursor.partition(".")
        if prefix != binding or not cursor:
            raise ValueError("Invalid cursor")
    after = decode_cursor(cursor, state)
    history_filter = state == DECIDED and bool(status or tool)
    candidates: list[InboxEntry] = []
    if group != EARLIER and ("approvals" in kinds or "questions" in kinds):
        query = _approvals_query(
            db,
            user,
            access,
            state=state,
            kind=kind,
            search=search,
            since=since,
            now=moment,
            history_status=status,
            tool=tool,
            routed_to_me=routed_to_me,
            for_others=for_others,
        )
        if query is not None:
            rows = _approval_rows(
                *query,
                user,
                state=state,
                after=after,
                limit=limit + 1,
                now=moment,
                named=_routed_to_me(db, user)
                if state == WAITING and not for_others
                else literal(False),
            )
            requests = [row for row, *_ in rows]
            names = _requesters(db, user, requests)
            voters = _voters(db, user, requests) if access.name_people else None
            askers = request_askers(db, user, access, requests)
            sources = crud_approval_request.tool_sources(db, user.account_id, requests)
            destructive = crud_approval_request.marked_destructive(
                db, user.account_id, requests
            )
            ended = _session_ends(db, user, requests) if state == WAITING else {}
            for row, own, can_approve, expired, waits, personal in rows:
                candidates.append(
                    _approval_entry(
                        row,
                        user,
                        own=own,
                        routed_to_me=personal,
                        can_approve=can_approve,
                        expired=expired,
                        state=state,
                        now=moment,
                        tool_source=recorded_tool_source(row.rule_context)
                        or (
                            sources.get(row.tool_configuration_id)
                            if row.tool_configuration_id
                            else None
                        ),
                        requester=names.get(row.api_key_id) if row.api_key_id else None,
                        asker=askers.get(row.id),
                        destructive=row.id in destructive,
                        voters=voters,
                        for_others=for_others,
                        caller=_asker(row, waits, ended),
                    )
                )
    # Only approvals and questions have a route.
    routed_to_me = routed_to_me or for_others
    worker_kinds = [name for name in ("questions", "failures") if name in kinds]
    if not routed_to_me and not history_filter and worker_kinds:
        if workers is None:
            workers = _workers(
                db,
                user,
                access,
                state,
                kind=worker_kinds[0] if len(worker_kinds) == 1 else None,
                search=search,
                since=since,
                now=moment,
            )
        candidates.extend(
            entry
            for entry in workers
            if entry.kind in worker_kinds
            and (
                state == DECIDED
                or bool(entry.settled) == (group == EARLIER)
                # A link to one item opens it wherever it went.
                or _is_named(entry, search)
            )
        )
    if not routed_to_me and not history_filter and "access" in kinds:
        access_query = _access_query(db, user, access, state, search, since)
        if access_query is not None:
            candidates.extend(_access_rows(access_query, state, after, limit + 1))
        candidates.extend(_server_requests(db, user, access, state, search, since))
    if (
        not routed_to_me
        and state == WAITING
        and group != EARLIER
        and set(kinds) - set(DECISION_KINDS)
    ):
        if grouped is None:
            grouped = _grouped(db, user, access, kind=kind, search=search, now=moment)
        candidates.extend(
            entry
            for entry in grouped
            if entry.kind in kinds
            and (not clear or entry.evidence.get("check", {}).get("clear"))
        )
    if not routed_to_me and not history_filter and "discoveries" in kinds:
        from . import discovery_review

        candidates.extend(
            discovery_review.inbox(
                db,
                user,
                access,
                state=state,
                search=search,
                since=since,
                after=after,
                limit=limit + 1,
                clear=clear,
            )
        )
    candidates.sort(key=lambda entry: entry.key(state))
    if after is not None:
        candidates = [e for e in candidates if tuple(e.key(state)) > tuple(after)]
    page = candidates[:limit]
    if state == WAITING:
        from preloop.services import worker_inbox

        worker_inbox.mark_delivery(db, user, page)
        worker_inbox.add_last_step(db, user, page, search)
        # After the delivery marks: the plan decides what an answer does.
        from preloop.services import continuation, continuation_workers

        # Only for a reader who may decide: the plan is what their decision
        # does, and it never widens what they may answer.
        continuation.mark_if_decided(db, user, page)
        if access.answer_workers:
            continuation_workers.mark_if_decided(db, user, page)
    more = len(candidates) > limit
    next_cursor = (
        binding + "." + encode_cursor(page[-1].key(state)) if more and page else None
    )
    return [entry.to_dict() for entry in page], next_cursor


def _approval_after(
    query: Query[models.ApprovalRequest],
    state: str,
    after: tuple[Any, ...] | None,
    expired: Any,
) -> Query[models.ApprovalRequest]:
    """Apply the decided tab's reverse chronological keyset."""
    if after is None or state != DECIDED:
        return query
    model = models.ApprovalRequest
    stamp = _decision_time(expired)
    boundary = _naive(_from_epoch(-int(after[0])))
    request_id = str(after[1])
    return query.filter(
        or_(
            stamp < boundary,
            and_(
                stamp == boundary,
                func.concat("approval:", cast(model.id, Text)) > request_id,
            ),
        )
    )


def _outcomes(query: Query[models.ApprovalRequest], expired: Any) -> dict[str, Any]:
    """How the listed requests ended, in the scope and range of the list."""
    model = models.ApprovalRequest
    status = case((expired, "expired"), else_=cast(model.status, Text))
    person = crud_approval_request.decided_by_person()
    human = and_(status.in_(("approved", "declined")), person)
    counted = func.count(model.id)
    row = query.with_entities(
        counted,
        *(counted.filter(status == name) for name in ("pending", *DECIDED_STATES)),
        counted.filter(crud_approval_request.did_not_run()),
        counted.filter(human),
        counted.filter(model.auto_approved_reason.is_not(None)),
        func.avg(func.extract("epoch", model.resolved_at - model.requested_at)).filter(
            human
        ),
    ).one()
    names = ("total", "pending", *DECIDED_STATES, "did_not_run", "by_person", "auto")
    return {
        **{name: int(value) for name, value in zip(names, row, strict=False)},
        "avg_response_minutes": None if row[-1] is None else round(float(row[-1]) / 60),
    }


def read_counts(
    db: Session,
    user: models.User,
    access: InboxAccess,
    *,
    search: str | None = None,
    since: datetime | None = None,
    kind: str | None = None,
    status: str | None = None,
    tool: str | None = None,
    history: bool = False,
    now: datetime | None = None,
    grouped: tuple[Sequence[InboxEntry], InboxCoverage] | None = None,
    workers: Sequence[InboxEntry] | None = None,
) -> dict[str, Any]:
    """Count routed items independently of paging.

    ``waiting`` counts only items this person can act on: their own requests
    waiting on others are listed but never counted. ``decisions`` is the part
    of ``waiting`` that a person asked for (approvals, questions and access
    requests), so a page can count it apart from notices. ``routed_to_me`` is
    the part of the waiting approvals and questions whose rule names the
    caller or one of their teams. ``outcomes`` splits the approvals and
    questions within ``decided``, counts the answered workers beside them, and
    is read only with ``history``.
    ``for_others`` counts what other people decide, in the state asked for, and
    is never part of the other numbers. ``earlier`` counts the settled worker
    rows, which are in no other number either. ``grouped`` holds the notices and their
    coverage when the same request has read them already, and ``workers`` the
    waiting worker rows.
    """
    moment = now or datetime.now(UTC)
    by_kind: dict[str, int] = {kind: 0 for kind in KINDS}
    waiting_query = _approvals_query(
        db,
        user,
        access,
        state=WAITING,
        kind=None,
        search=search,
        since=None,
        now=moment,
    )
    decided = 0
    mine = 0
    next_expiry = None
    preview_count = 0
    tools: list[str] = []
    outcomes: dict[str, Any] = {}
    mine_by_kind: dict[str, int] = {}
    routed_to_me = 0
    if waiting_query is not None:
        model = models.ApprovalRequest
        approvals, mine_flag, _ = waiting_query
        rows = (
            approvals.with_entities(
                _is_question().label("question"),
                mine_flag.label("own"),
                func.min(model.expires_at),
                func.count(model.id).filter(_desktop_approvable(user)),
                func.count(model.id),
            )
            .group_by("question", "own")
            .all()
        )
        for is_question, own, expiry, preview, count in rows:
            if own:
                mine += int(count)
                mine_by_kind["questions" if is_question else "approvals"] = int(count)
            else:
                # Refusal-only desktop controls stay in Inbox, outside quick approval.
                preview_count += int(preview)
                deadline = _aware(expiry)
                if deadline and (next_expiry is None or deadline < next_expiry):
                    next_expiry = deadline
                by_kind["questions" if is_question else "approvals"] += int(count)
        named = _approvals_query(
            db,
            user,
            access,
            state=WAITING,
            kind=None,
            search=search,
            since=None,
            now=moment,
            routed_to_me=True,
        )
        if named is not None:
            named_query, named_own, _ = named
            routed_to_me = int(
                named_query.filter(~named_own)
                .with_entities(func.count(model.id))
                .scalar()
                or 0
            )
        decided_query = _approvals_query(
            db,
            user,
            access,
            state=DECIDED,
            kind=kind,
            search=search,
            since=since,
            now=moment,
        )
        if decided_query is not None and kind in (None, "approvals", "questions"):
            authorized, _, expired = decided_query
            if history:
                tools = [
                    name
                    for (name,) in authorized.with_entities(model.tool_name)
                    .distinct()
                    .order_by(model.tool_name)
                ]
            authorized = _history_filter(authorized, status, tool, expired)
            if history:
                outcomes = _outcomes(authorized, expired)
                decided = outcomes.pop("total")
            else:
                decided = int(
                    authorized.with_entities(func.count(model.id)).scalar() or 0
                )
    others = 0
    if kind in (None, "approvals", "questions"):
        elsewhere = _approvals_query(
            db,
            user,
            access,
            state=DECIDED if history else WAITING,
            kind=kind,
            search=search,
            since=since if history else None,
            now=moment,
            history_status=status if history else None,
            tool=tool,
            for_others=True,
        )
        if elsewhere is not None:
            others = int(
                elsewhere[0]
                .with_entities(func.count(models.ApprovalRequest.id))
                .scalar()
                or 0
            )
    if grouped is None:
        coverage = InboxCoverage()
        notices: Sequence[InboxEntry] = _grouped(
            db,
            user,
            access,
            kind=None,
            search=search,
            now=moment,
            coverage=coverage,
            reuse_usage=now is None and not search,
        )
    else:
        notices, coverage = grouped
    for entry in notices:
        by_kind[entry.kind] += 1
    if workers is None:
        workers = _workers(
            db,
            user,
            access,
            WAITING,
            kind=None,
            search=search,
            since=None,
            now=moment,
            coverage=coverage,
        )
    for entry in workers:
        if entry.settled is None:
            by_kind[entry.kind] += 1
    if not status and not tool:
        answered = len(
            _workers(
                db,
                user,
                access,
                DECIDED,
                kind=kind,
                search=search,
                since=since,
                now=moment,
                coverage=coverage,
            )
        )
        decided += answered
        if history:
            outcomes["worker_answers"] = answered
    for tab in (WAITING, DECIDED):
        if tab == DECIDED and (kind not in (None, "access") or status or tool):
            continue
        queue = _access_query(db, user, access, tab, search, since)
        if queue is not None:
            count = int(
                queue.with_entities(func.count(models.AccessRequest.id)).scalar() or 0
            )
            if tab == WAITING:
                by_kind["access"] = count
            else:
                decided += count
        asked = len(_server_requests(db, user, access, tab, search, since))
        if tab == WAITING:
            by_kind["access"] += asked
        else:
            decided += asked
    from . import discovery_review

    by_kind["discoveries"] += discovery_review.inbox(
        db, user, access, state=WAITING, search=search, since=None, count=True
    )
    if kind in (None, "discoveries") and not status and not tool:
        decided += discovery_review.inbox(
            db, user, access, state=DECIDED, search=search, since=since, count=True
        )
    waiting = sum(by_kind.values())
    return {
        "waiting": waiting,
        "decisions": sum(by_kind[k] for k in DECISION_KINDS),
        "routed_to_me": routed_to_me,
        "for_others": others,
        "count": preview_count,
        "next_expiry": next_expiry,
        "partial": coverage.partial,
        "decided": decided,
        "mine": mine,
        "mine_by_kind": mine_by_kind,
        "tools": tools,
        "outcomes": outcomes,
        "by_kind": by_kind,
        "earlier": sum(1 for entry in workers if entry.settled),
    }


def web_only_counts(
    db: Session,
    user: models.User,
    access: InboxAccess,
    *,
    connect_servers: bool,
    review_rules: bool,
) -> dict[str, int]:
    """Count what waits for this person in the web console only.

    An API key gets no access request, server request or rule review, so that
    no agent can read or settle one in a person's name. A paired phone still
    has to say how many wait. These are numbers alone: no name, title or id is
    returned, and no search is applied, because a search could be used to
    guess the names.

    Args:
        db: Active session.
        user: The owner of the pairing key.
        access: The owner's rights per source.
        connect_servers: Whether the owner may answer server requests.
        review_rules: Whether the owner may review rule proposals.

    Returns:
        ``access``, ``server_requests`` and ``rule_reviews``. A source the
        person may not see in the console counts as zero.
    """
    query = _access_query(db, user, access, WAITING, None, None, in_console=True)
    return {
        "access": 0
        if query is None
        else int(
            query.with_entities(func.count(models.AccessRequest.id)).scalar() or 0
        ),
        "server_requests": len(server_request.waiting(db, user.account_id))
        if user.is_active and connect_servers
        else 0,
        "rule_reviews": policy_proposal.count_waiting(db, user.account_id, user.id)
        if user.is_active and review_rules
        else 0,
    }


@dataclass
class HomeInbox:
    """What Home shows of the waiting queue. A part that failed is ``None``."""

    items: list[dict[str, Any]] | None = None
    next_cursor: str | None = None
    #: The first notices of each kind that ``items`` may not reach.
    behind: dict[str, list[dict[str, Any]]] | None = None
    counts: dict[str, Any] | None = None
    #: The parts that failed: ``notices``, ``workers``, ``items`` or ``counts``.
    failed: list[str] = field(default_factory=list)


#: Notice kinds that Home names even when many requests come first.
HOME_BEHIND = ("limits", "failures")


def read_home(
    db: Session,
    user: models.User,
    access: InboxAccess,
    *,
    since: datetime | None,
    cursor_scope: str,
    period: str,
    limit: int,
    behind_limit: int,
    now: datetime | None = None,
) -> HomeInbox:
    """Read the first waiting rows, the notices behind them and the counts.

    The three answers are those of ``read_page`` and ``read_counts``, for one
    moment and with one evaluation of the notices, so they agree with each
    other and with the Inbox page. Each part runs in its own savepoint: a part
    that fails is named and does not take the others with it.

    Args:
        db: Active session.
        user: The caller; every source is filtered to their routing.
        access: The caller's rights per source.
        since: Lower bound for the decided count.
        cursor_scope: Membership and operator identity.
        period: Relative range the cursor is bound to.
        limit: Rows of the first page.
        behind_limit: Rows per notice kind behind it.
        now: Clock for tests.

    Returns:
        The parts that could be read.
    """
    moment = now or datetime.now(UTC)
    result = HomeInbox()

    def part(name: str, read: Callable[[], _Part]) -> _Part | None:
        try:
            with db.begin_nested():
                return read()
        except Exception as exc:
            logger.error(
                "Could not read the %s of the Home inbox: %s", name, type(exc).__name__
            )
            result.failed.append(name)
            return None

    coverage = InboxCoverage()

    def read_notices() -> tuple[list[InboxEntry], InboxCoverage]:
        return (
            _grouped(
                db, user, access, kind=None, search=None, now=moment, coverage=coverage
            ),
            coverage,
        )

    def read_workers() -> list[InboxEntry]:
        return _workers(
            db,
            user,
            access,
            WAITING,
            kind=None,
            search=None,
            since=None,
            now=moment,
            coverage=coverage,
        )

    notices = part("notices", read_notices)
    workers = part("workers", read_workers)
    page = part(
        "items",
        lambda: read_page(
            db,
            user,
            access,
            since=since,
            cursor_scope=cursor_scope,
            period=period,
            limit=limit,
            now=moment,
            # Requests still show when the notices could not be read.
            grouped=notices[0] if notices else (),
            workers=workers or (),
        ),
    )
    if page is not None:
        result.items, result.next_cursor = page
    if notices is None:
        # Without the notices a total would be too low, and look exact.
        result.failed.append("counts")
        return result
    result.behind = {
        kind: [
            entry.to_dict()
            for entry in sorted(
                (
                    entry
                    for entry in [*notices[0], *(workers or ())]
                    if entry.kind == kind and entry.settled is None
                ),
                key=lambda entry: entry.key(WAITING),
            )[:behind_limit]
        ]
        for kind in HOME_BEHIND
    }
    if workers is None:
        result.failed.append("counts")
        return result
    result.counts = part(
        "counts",
        lambda: read_counts(
            db, user, access, since=since, now=moment, grouped=notices, workers=workers
        ),
    )
    return result


def read_dismissed(
    db: Session, user: models.User, access: InboxAccess, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Advisory rows hidden by a dismissal that still matches, for Restore."""
    moment = now or datetime.now(UTC)
    dismissals = crud_attention_dismissal.get_active_for_account(
        db, account_id=user.account_id, now=moment
    )
    if not dismissals:
        return []
    entries: list[InboxEntry] = []
    prefixes = {row.item_id.partition(":")[0] for row in dismissals}
    if access.manage_agents and "agent" in prefixes:
        entries.extend(agent_entries(db, user, access, moment))
    if "failure" in prefixes:
        entries.extend(_failure_entries(db, user, access, moment))
    if prefixes & {"limit", "limit-test"}:
        entries.extend(
            _limit_entries(db, user, access, moment, include_price_gaps=False)
        )
    if "governor-hold" in prefixes:
        entries.extend(_governor_entries(db, user, access, moment))
    if "worker" in prefixes:
        from preloop.services import worker_inbox

        entries.extend(worker_inbox.waiting_entries(db, user, access, moment))
    entries.extend(notice_entries(db, user, access, moment, prefixes=prefixes))
    by_id = {entry.id: entry for entry in entries}
    hidden = []
    for row in dismissals:
        if row.item_id == ZERO_PRICE_ID:
            entry = _classic_zero_row(entries, row)
        else:
            entry = by_id.get(row.item_id)
        if entry is None or not _hidden(entry, row):
            continue
        hidden.append(
            {
                **entry.to_dict(),
                "reason": row.reason,
                "snooze_until": _iso(row.snooze_until),
                "dismissed_by_user_id": str(row.dismissed_by_user_id)
                if row.dismissed_by_user_id
                else None,
                "dismissed_at": _iso(row.created_at),
            }
        )
    return hidden


def _classic_zero_row(entries: list[InboxEntry], row: Any) -> InboxEntry | None:
    """One Restore row for a Classic answer that accepted several models."""
    models_ = [e for e in entries if _accepted_zero(e, _classic_zero_prices(row))]
    if not models_:
        return None
    count = len(models_)
    return replace(
        models_[0],
        id=ZERO_PRICE_ID,
        title=f"{count} model{'s' if count != 1 else ''} accepted at $0",
        detail=", ".join(entry.evidence["model"] for entry in models_[:3]),
        fingerprint=row.fingerprint,
    )


__all__ = [
    "DECIDED",
    "InboxAccess",
    "InboxEntry",
    "KINDS",
    "WAITING",
    "decode_cursor",
    "advisory_rows",
    "encode_cursor",
    "read_counts",
    "read_dismissed",
    "read_page",
]


def can_act(
    db: Session, user: models.User, rights: InboxAccess, item: str, phase: str
) -> bool:
    """Recheck a new request with the Inbox's own current authorization predicates."""
    from . import discovery_review, human_items
    from .console_inbox_notices import sign_in_entries
    from preloop.services import worker_inbox

    prefix, _, key = item.partition(":")
    now = datetime.now(UTC)
    if prefix == "delivery_report":
        from . import crud_flow_execution
        from preloop.services.delivery_report_views import report_attention
        from preloop.utils.permissions import user_holds_permission

        if not rights.view_flows:
            return False
        execution = crud_flow_execution.get_delivery_report(
            db, execution_id=UUID(key), account_id=str(user.account_id)
        )
        if not execution:
            return False
        attention = report_attention(
            db, account_id=user.account_id, execution=execution
        )
        return bool(
            attention
            and any(
                user_holds_permission(db, user, "edit_issues")
                or (
                    p.kind == "follow_up"
                    and user_holds_permission(db, user, "create_issues")
                )
                for p in attention.proposals
            )
        )
    if prefix == "pricing":
        from .console_inbox_usage import zero_price_entries

        return any(
            e.id == item
            and (e.evidence.get("can_accept") or e.evidence.get("can_set_price"))
            for e in _without_dismissed(
                db, user, zero_price_entries(db, user, rights, now), now
            )
        )
    if prefix == "price":
        from .api_usage import (
            exclude_customer_overhead_condition,
            gateway_action_condition,
            unpriced_execution_condition,
        )
        from preloop.services.price_gap_access import (
            model_access,
            price_overrides_available,
        )

        if not rights.view_cost:
            return False
        usage = models.ApiUsage
        dismissal = models.PriceGapDismissal
        after = db.scalar(
            select(dismissal.dismissed_through)
            .where(
                dismissal.account_id == user.account_id,
                dismissal.user_id == user.id,
                dismissal.item_id == item,
            )
            .limit(1)
        )
        start = now - timedelta(days=7)
        if after:
            start = max(start, _aware(after))
        latest = db.scalar(
            select(usage)
            .where(
                usage.account_id == user.account_id,
                usage.timestamp > start.replace(tzinfo=None),
                usage.timestamp <= now.replace(tzinfo=None),
                func.coalesce(usage.model_alias, "unknown") == key,
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                unpriced_execution_condition(),
            )
            .order_by(usage.timestamp.desc())
            .limit(1)
        )
        if not latest:
            return False
        model = (
            db.get(models.AIModel, latest.ai_model_id) if latest.ai_model_id else None
        )
        return bool(
            (
                model
                and model.account_id == user.account_id
                and model_access(db, user).editable(model)
            )
            or (rights.manage_budgets and price_overrides_available(db, user))
        )
    if prefix == "access" and phase.startswith("sign_in:"):
        r = models.AccessRequest
        return bool(
            db.scalar(
                select(r.id).where(
                    r.account_id == user.account_id,
                    r.id == UUID(key),
                    r.requester_id == user.id,
                    r.state == "sign_in_required",
                    r.revision == int(phase.split(":")[1]),
                )
            )
        )
    if prefix == "access":
        query = _access_query(db, user, rights, WAITING, None, None)
        if query is None:
            return False
        result = query.filter(models.AccessRequest.id == UUID(key)).first()
        return bool(result and str(result[0].revision) == phase)
    if prefix == "server-request":
        r = models.ServerRequest
        return bool(
            rights.connect_servers
            and db.scalar(
                select(r.id).where(
                    r.id == UUID(key),
                    r.account_id == user.account_id,
                    r.state == server_request.PENDING,
                    r.requester_id != user.id,
                )
            )
        )
    if prefix == "review":
        return bool(
            discovery_review.inbox(
                db,
                user,
                rights,
                state=WAITING,
                search=None,
                since=None,
                review_id=UUID(key),
                count=True,
            )
        )
    if prefix == "worker":
        if not rights.answer_workers:
            return False
        from . import crud_runtime_session

        spawn = db.get(models.SessionSpawn, UUID(key))
        if not spawn or spawn.account_id != user.account_id:
            return False
        for session_id in (spawn.parent_session_id, spawn.runtime_session_id):
            if session_id:
                _, owner = crud_runtime_session.owner_user_id_for(
                    db, account_id=user.account_id, session_id=session_id
                )
                if owner:
                    if owner != user.id:
                        return False
                    break
        entries = worker_inbox.waiting_entries(
            db, user, rights, now, spawn_ids=[UUID(key)]
        )
        if phase.startswith("lost:"):
            from .session_supervision import worker_answers

            answer = worker_answers(db, str(user.account_id), item_ids=[item]).get(item)
            if (
                not answer
                or not answer.note
                or phase != f"lost:{answer.outcome_id}:{answer.note.id}"
            ):
                return False
            return any(
                e.id == item
                and e.evidence.get("undelivered_answer")
                and e.evidence.get("can_answer")
                and not e.settled
                for e in entries
            )
        return any(
            e.id == item
            and e.revision == phase
            and e.evidence.get("can_answer")
            and not e.settled
            for e in _without_dismissed(db, user, entries, now)
        )
    if prefix in {"plan-access", "plan-invite"}:
        return any(
            e.id == item and e.revision == phase
            for e in _handoff_notices(db, user, now)
        )
    if prefix in {"discovery", "agent"}:
        from . import discovery_rule
        from .agent_approval import crud_agent_approval

        if not rights.manage_agents or discovery_rule.get(db, user.account_id):
            return False
        if prefix == "agent":
            decision = crud_agent_approval.get(
                db, account_id=user.account_id, agent_kind=key
            )
            model = models.DiscoveredExtension
            return bool(
                (not decision or decision.approval_state == "unknown")
                and db.scalar(
                    select(model.id)
                    .where(
                        model.account_id == user.account_id,
                        model.present.is_(True),
                        model.agent_kind == key,
                    )
                    .limit(1)
                )
            )
        agent, kind, identity = key.split(":", 2)
        entries, _ = crud_discovered_extension.list_for_account(
            db,
            account_id=user.account_id,
            agent_kind=agent,
            extension_kind=kind,
            extension_id=identity,
            group="identity",
            verdict="needs_decision",
            limit=1,
        )
        return bool(
            entries
            and (
                phase == "unknown"
                or any(
                    row.get("content_hash") == phase
                    for row in entries[0].get("content_hashes") or ()
                )
            )
        )
    if prefix == "assignment":
        return any(
            e.id == item and e.revision == phase
            for e in _assignment_entries(db, user, rights, now)
        )
    if prefix == "pickup":
        row = human_items.get_item(db, request_id=UUID(key), account_id=user.account_id)
        return bool(
            row
            and row.picked_up_at is None
            and row.delivery_stale_at is None
            and row.status in {"approved", "declined"}
            and human_items.item_user_id(db, row) == user.id
        )
    if prefix == "sign_in":
        return any(e.id == item for e in sign_in_entries(db, user, rights, now))
    if prefix == "governor-hold":
        from .flow_governor_policy import (
            participants,
            hold_details,
            crud_flow_governor_policy,
        )

        policy = crud_flow_governor_policy.get_for_account(
            db, account_id=user.account_id
        )
        if not rights.view_flows or not policy or not policy.enabled:
            return False
        return any(
            str(row.execution_id) == phase
            and hold_details(row, policy.escalate_after_hours, now).get("inbox_id")
            == item
            for row in participants(
                db, user, flow_id=UUID(key), execute=True, held=True, limit=1
            )
        )
    return False

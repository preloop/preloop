"""Bounded reads behind the Overview's Fleet activity, Delivery and Compliance.

Every read is scoped to one account and one half-open UTC window
``[since, until)`` and is served by an existing index:

* Fleet activity per bucket: the partial covering index
  ``ix_audit_log_tool_call_account_ts`` (account, timestamp) INCLUDE (status,
  resource_id) WHERE action = 'tool_call'. A window is one index range read
  from the index alone. Fleet activity is the account's tool calls, the
  Audit page's ``tool_call`` rows: model gateway calls are the Usage card's,
  and console sign-ins and configuration changes are people, not the fleet.
* Policy blocks and redactions: ``ix_audit_log_account_action_status_ts_ip``,
  actions ``policy_deny`` and
  ``redaction_applied`` (one row per stored-row redaction batch; its
  ``details.changed`` is the number of records the batch rewrote).
* Agent outputs from classified tool calls: the partial
  ``ix_runtime_session_activity_work_ref`` (account, timestamp) index.
* Pull requests published by flow runs: ``ix_flow_execution_start_time_id``
  joined to the account's flows.
* Published session files: ``ix_runtime_session_artifact_account_kind_created``.
* Account-defined outcomes: ``ix_outcome_event_account_occurred``.
* Spend behind the outputs: ``ix_api_usage_customer_session_keys``, one
  grouped read over the window's gateway rows limited to the sessions and
  runs the outputs name.

Each source read is capped at ``SOURCE_ROW_LIMIT`` rows; a capped read sets
``truncated`` so the caller can say the figure is a floor.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import exclude_replay_usage_condition
from preloop.models.crud.fleet_map import WORK_REF_STATUSES
from preloop.models.crud.outcome import crud_outcome_definition, crud_outcome_event
from preloop.services.audit_chain import ACTION_REDACTION_APPLIED
from preloop.services.fleet_work_refs import work_key, work_url

Granularity = Literal["hour", "day", "month"]
OutputKind = Literal["pull_request", "merge_request", "issue", "artifact", "outcome"]
#: The kinds Preloop counts without a definition.
BUILTIN_KINDS: tuple[OutputKind, ...] = (
    "pull_request",
    "merge_request",
    "issue",
    "artifact",
)

#: Most buckets one request may ask for (a year of days, with room).
MAX_BUCKETS = 400
#: Most rows read from each output source.
SOURCE_ROW_LIMIT = 2000
#: Most output rows returned for the drill-down.
ITEM_LIMIT = 30

#: The audit action Fleet activity counts: one row per governed tool call,
#: one row of the Audit page's timeline.
TOOL_CALL_ACTION = "tool_call"
#: Failures, refusals and expired approvals share the Errors filter in Audit.
ERROR_STATUSES = ("failed", "upstream_error", "declined", "expired")
#: The status of a call that ran.
RAN_STATUSES = ("executed",)
#: Tools whose successful call hands over an object: a pull or merge request,
#: an issue, or a published file. A call of one that ran is "work".
WORK_TOOLS = (
    "create_pull_request",
    "create_merge_request",
    "merge_pull_request",
    "merge_merge_request",
    "update_pull_request",
    "update_merge_request",
    "create_issue",
    "update_issue",
    "deposit_artifact",
)
POLICY_BLOCK_ACTION = "policy_deny"
REDACTION_ACTION = ACTION_REDACTION_APPLIED
#: Session artifact kinds that are a deliverable rather than an observation
#: record (screenshots, recordings and traces are evidence, not output).
PUBLISHED_ARTIFACT_KINDS = ("document", "generated_file")
#: Path of a pull or merge request URL on GitHub, GitLab or Bitbucket.
_PR_PATH = re.compile(
    r"^/(?P<repo>.+?)/(?:-/)?(?P<type>pull|pulls|merge_requests|pull-requests)"
    r"/(?P<n>[0-9]+)/?$"
)
#: Work actions that produce or change an object.
OUTPUT_ACTIONS = {
    "pull_request": ("opened", "merged", "pull_request_updated"),
    "issue": ("issue_opened", "issue_updated"),
}


def naive_utc(value: datetime) -> datetime:
    """Naive UTC, the form the timestamp columns read here store."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _floor(at: datetime, granularity: Granularity) -> datetime:
    """Start of the UTC bucket holding ``at``."""
    at = at.replace(minute=0, second=0, microsecond=0)
    if granularity == "hour":
        return at
    at = at.replace(hour=0)
    if granularity == "day":
        return at
    return at.replace(day=1)


def _next(at: datetime, granularity: Granularity) -> datetime:
    """Start of the bucket after the one starting at ``at``."""
    if granularity == "hour":
        return at + timedelta(hours=1)
    if granularity == "day":
        return at + timedelta(days=1)
    return (at.replace(day=28) + timedelta(days=4)).replace(day=1)


@dataclass(frozen=True)
class Window:
    """A resolved window and its bucket starts (naive UTC)."""

    since: datetime
    until: datetime
    granularity: Granularity
    starts: tuple[datetime, ...]

    @property
    def since_utc(self) -> datetime:
        """``since`` as aware UTC, for ``timestamptz`` columns."""
        return self.since.replace(tzinfo=UTC)

    @property
    def until_utc(self) -> datetime:
        """``until`` as aware UTC, for ``timestamptz`` columns."""
        return self.until.replace(tzinfo=UTC)

    def index(self, at: datetime) -> Optional[int]:
        """Bucket of ``at``, or None when it falls outside the window.

        ``at`` may be a bucket start from ``date_trunc``: the first bucket
        starts before ``since`` when the window starts mid-bucket (a local
        midnight is mid-day in UTC), and its rows are still in the window.
        """
        at = naive_utc(at)
        if at >= self.until or not self.starts:
            return None
        start = _floor(at, self.granularity)
        if start < self.starts[0]:
            return None
        lo, hi = 0, len(self.starts) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if self.starts[mid] == start:
                return mid
            if self.starts[mid] < start:
                lo = mid + 1
            else:
                hi = mid - 1
        return None


def resolve_window(
    since: datetime, until: datetime, granularity: Granularity
) -> Window:
    """Bucket ``[since, until)`` by UTC hour, day or month.

    Args:
        since: Window start.
        until: Window end, exclusive; later than ``since``.
        granularity: Bucket size.

    Returns:
        The window. The first bucket starts at the bucket holding ``since``.

    Raises:
        ValueError: The window is empty or needs more than ``MAX_BUCKETS``.
    """
    start, end = naive_utc(since), naive_utc(until)
    if end <= start:
        raise ValueError("The window must end after it starts")
    starts: list[datetime] = []
    at = _floor(start, granularity)
    while at < end:
        starts.append(at)
        if len(starts) > MAX_BUCKETS:
            raise ValueError(f"The window needs more than {MAX_BUCKETS} buckets")
        at = _next(at, granularity)
    return Window(since=start, until=end, granularity=granularity, starts=tuple(starts))


@dataclass
class ActivityCounts:
    """Tool calls per bucket in three disjoint series."""

    activity: list[int]
    errors: list[int]
    work: list[int]


def activity_buckets(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> ActivityCounts:
    """Count the account's tool calls per bucket: work, errors and the rest.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        Three series as long as the window, disjoint and adding up to every
        tool call: calls that failed or were refused (``ERROR_STATUSES``),
        calls of a ``WORK_TOOLS`` tool that ran (``RAN_STATUSES``), and every
        other call.
    """
    a = models.AuditLog
    bucket = func.date_trunc(window.granularity, a.timestamp).label("bucket")
    failed = a.status.in_(ERROR_STATUSES)
    work = a.status.in_(RAN_STATUSES) & a.resource_id.in_(WORK_TOOLS)
    rows = db.execute(
        select(
            bucket,
            func.count().label("total"),
            func.count().filter(failed).label("errors"),
            func.count().filter(work).label("work"),
        )
        .where(
            a.account_id == account_id,
            a.action == TOOL_CALL_ACTION,
            a.timestamp >= window.since,
            a.timestamp < window.until,
        )
        .group_by(bucket)
    ).all()
    activity = [0] * len(window.starts)
    errors = [0] * len(window.starts)
    works = [0] * len(window.starts)
    for row in rows:
        index = window.index(row.bucket)
        if index is None:
            continue
        errors[index] += int(row.errors)
        works[index] += int(row.work)
        activity[index] += int(row.total) - int(row.errors) - int(row.work)
    # A call held for approval keeps ``pending_approval`` on its own row;
    # what became of it is on its approval chain. Audit lists the call by
    # that outcome, so it is counted by it too.
    for at, outcome, tool in _held_call_outcomes(
        db, account_id=account_id, window=window
    ):
        index = window.index(at)
        if index is None:
            continue
        if outcome in ERROR_STATUSES:
            activity[index] -= 1
            errors[index] += 1
        elif outcome in RAN_STATUSES and tool in WORK_TOOLS:
            activity[index] -= 1
            works[index] += 1
    return ActivityCounts(activity=activity, errors=errors, work=works)


#: Status of a tool call waiting on an approver.
HELD_STATUS = "pending_approval"
#: Approval chain rows that say what became of a held call.
_APPROVAL_RESULT_ACTIONS = (
    "approval_tool_executed",
    "approval_denied",
    "approval_expired",
)


def _held_call_outcomes(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> list[tuple[datetime, Optional[str], Optional[str]]]:
    """What became of each held tool call in the window, as Audit says it.

    Mirrors the grouped timeline: the chain is the rows sharing the call's
    ``correlation_id``, plus the rows naming an ``approval_id`` created in
    that chain or referenced directly by the call. The last ``approval_tool_executed`` status is the outcome
    (``executed``, ``failed`` or ``upstream_error``); without one, an
    refusal or expiry counts as an error.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        ``(timestamp, outcome or None, tool)`` per held call.
    """
    a = models.AuditLog
    cid = a.details["correlation_id"].astext
    approval = a.details["approval_id"].astext
    held = db.execute(
        select(
            a.timestamp, a.resource_id, cid.label("cid"), approval.label("aid")
        ).where(
            a.account_id == account_id,
            a.action == TOOL_CALL_ACTION,
            a.status == HELD_STATUS,
            a.timestamp >= window.since,
            a.timestamp < window.until,
        )
    ).all()
    cids = {row.cid for row in held if row.cid}
    if not cids:
        return [(row.timestamp, None, row.resource_id) for row in held]
    chain = db.execute(
        select(a.action, a.status, a.timestamp, cid.label("cid"), approval.label("aid"))
        .where(
            a.account_id == account_id,
            a.action.in_(("approval_created", *_APPROVAL_RESULT_ACTIONS)),
            cid.in_(cids),
        )
        .order_by(a.timestamp)
    ).all()
    by_approval: dict[str, set[str]] = {}
    for r in chain:
        if r.action == "approval_created" and r.aid:
            by_approval.setdefault(r.aid, set()).add(r.cid)
    for r in held:
        if r.aid and r.cid:
            by_approval.setdefault(r.aid, set()).add(r.cid)
    linked = []
    if by_approval:
        linked = db.execute(
            select(a.action, a.status, a.timestamp, approval.label("aid"))
            .where(
                a.account_id == account_id,
                a.action.in_(_APPROVAL_RESULT_ACTIONS),
                approval.in_(list(by_approval)),
            )
            .order_by(a.timestamp)
        ).all()
    results: dict[str, list[tuple[datetime, str, str]]] = {}
    for r in chain:
        if r.action in _APPROVAL_RESULT_ACTIONS:
            results.setdefault(r.cid, []).append((r.timestamp, r.action, r.status))
    for r in linked:
        for key in by_approval[r.aid]:
            results.setdefault(key, []).append((r.timestamp, r.action, r.status))
    outcomes = []
    for row in held:
        steps = sorted(set(results.get(row.cid, [])))
        executed = [
            status for _, action, status in steps if action == "approval_tool_executed"
        ]
        if executed:
            outcome: Optional[str] = executed[-1]
        elif any(action == "approval_denied" for _, action, _ in steps):
            outcome = "declined"
        elif any(action == "approval_expired" for _, action, _ in steps):
            outcome = "expired"
        else:
            outcome = None
        outcomes.append((row.timestamp, outcome, row.resource_id))
    return outcomes


@dataclass
class GovernanceCounts:
    """Policy decisions in the window that a compliance reader asks about."""

    policy_blocks: int
    redactions: int


def governance_counts(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> GovernanceCounts:
    """Count policy blocks and redactions in the window.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        Policy blocks (one per ``policy_deny`` row) and redactions (records
        rewritten: the sum of ``details.changed`` over ``redaction_applied``
        batches).
    """
    a = models.AuditLog
    row = db.execute(
        select(
            func.count().filter(a.action == POLICY_BLOCK_ACTION).label("blocks"),
            func.coalesce(
                func.sum(func.coalesce(a.details["changed"].as_integer(), 0)).filter(
                    a.action == REDACTION_ACTION
                ),
                0,
            ).label("redactions"),
        ).where(
            a.account_id == account_id,
            a.action.in_((POLICY_BLOCK_ACTION, REDACTION_ACTION)),
            a.timestamp >= window.since,
            a.timestamp < window.until,
        )
    ).one()
    return GovernanceCounts(
        policy_blocks=int(row.blocks or 0), redactions=int(row.redactions or 0)
    )


@dataclass
class Output:
    """One agent output: a PR or MR, an issue, a published file or an outcome."""

    kind: OutputKind
    key: str
    subject: str
    action: str
    at: datetime
    agent: Optional[str] = None
    url: Optional[str] = None
    session_id: Optional[str] = None
    sources: list[str] = field(default_factory=list)
    #: The flow run that produced it, when known: its spend key.
    execution_id: Optional[str] = None
    #: The outcome definition met (``kind == "outcome"`` only).
    definition_id: Optional[str] = None
    #: An agent reported it and no approval stood behind the report.
    self_reported: bool = False


def _pr_kind(key: str, work_ref: dict[str, Any]) -> OutputKind:
    """A GitLab object (``!N`` or a GitLab caller) is a merge request."""
    gitlab = (
        "!" in key
        or work_ref.get("via") == "gitlab_mcp"
        or work_ref.get("tool") == "glab"
        or "gitlab" in str(work_ref.get("host") or "")
    )
    return "merge_request" if gitlab else "pull_request"


def _tool_call_outputs(
    db: Session, *, account_id: uuid.UUID, window: Window, scope: Any = True
) -> tuple[list[Output], bool]:
    """Outputs named by successful classified tool calls.

    A call that names its object (``owner/repo#N``) is keyed by that object.
    A create call that has no number yet is keyed by the call itself: it is
    still one output, and the same caller naming the new object later in the
    window is folded into it when the repository matches.
    """
    a, s = models.RuntimeSessionActivity, models.RuntimeSession
    rows = db.execute(
        select(
            a.id,
            a.timestamp,
            a.metadata_["work_ref"].label("work_ref"),
            a.flow_execution_id,
            s.id.label("session_id"),
            s.title.label("session_title"),
            s.runtime_principal_name.label("agent"),
            s.runtime_principal_type.label("principal_type"),
            s.runtime_principal_id.label("principal_id"),
        )
        .join(s, and_(s.id == a.runtime_session_id, s.account_id == account_id))
        .where(
            a.account_id == account_id,
            scope,
            a.activity_type == "tool_call",
            a.metadata_.has_key("work_ref"),
            a.status.in_(WORK_REF_STATUSES),
            a.timestamp >= window.since_utc,
            a.timestamp < window.until_utc,
        )
        .order_by(a.timestamp.desc(), a.id.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    # The cap keeps the newest rows; the create-call fold reads them oldest
    # first.
    rows = list(reversed(rows))
    outputs: list[Output] = []
    pending: dict[tuple[str, str, str], Output] = {}
    for row in rows:
        ref = row.work_ref if isinstance(row.work_ref, dict) else {}
        ref_kind, action = ref.get("kind"), ref.get("action")
        if action not in OUTPUT_ACTIONS.get(str(ref_kind), ()):
            continue
        found = work_key(ref)
        caller = (
            f"{row.principal_type or ''}:{row.principal_id or ''}",
            str(ref.get("repo") or "").lower(),
            str(ref_kind),
        )
        kind: OutputKind = (
            "issue" if ref_kind == "issue" else _pr_kind(found[1] if found else "", ref)
        )
        if found is None:
            output = Output(
                kind=kind,
                key=f"call:{row.id}",
                subject=(
                    f"New {'issue' if kind == 'issue' else 'pull request'}"
                    + (f" in {ref['repo']}" if ref.get("repo") else "")
                ),
                action=str(action),
                at=row.timestamp,
                agent=row.agent,
                session_id=str(row.session_id),
                sources=["tool_call"],
                execution_id=(
                    str(row.flow_execution_id) if row.flow_execution_id else None
                ),
            )
            outputs.append(output)
            if action in ("opened", "issue_opened") and caller[1]:
                pending[caller] = output
            continue
        key = f"{found[0]}:{found[1].lower()}"
        reference = found[1]
        earlier = pending.pop(caller, None)
        if earlier is not None and earlier.key.startswith("call:"):
            # The create call's own object, named by its next call.
            earlier.key = key
            earlier.subject = reference
            earlier.url = work_url(ref)
            if action not in ("opened", "issue_opened"):
                earlier.action = f"{earlier.action}+{action}"
            continue
        outputs.append(
            Output(
                kind=kind,
                key=key,
                subject=reference,
                action=str(action),
                at=row.timestamp,
                agent=row.agent,
                url=work_url(ref),
                session_id=str(row.session_id),
                sources=["tool_call"],
                execution_id=(
                    str(row.flow_execution_id) if row.flow_execution_id else None
                ),
            )
        )
    return outputs, len(rows) >= SOURCE_ROW_LIMIT


def _flow_outputs(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> tuple[list[Output], bool]:
    """Pull requests a flow run reported publishing."""
    e, f = models.FlowExecution, models.Flow
    pr_url = e.result["pr_url"].as_string()
    rows = db.execute(
        select(e.id, e.start_time, pr_url.label("pr_url"), f.name.label("flow"))
        .join(f, and_(f.id == e.flow_id, f.account_id == account_id))
        .where(
            pr_url.is_not(None),
            e.start_time >= window.since,
            e.start_time < window.until,
        )
        .order_by(e.start_time.desc(), e.id.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    outputs = []
    for row in rows:
        url = str(row.pr_url)
        key = _url_key(url)
        if key is None:
            continue
        outputs.append(
            Output(
                kind="merge_request" if "!" in key else "pull_request",
                key=f"pull_request:{key}",
                subject=key,
                action="opened",
                at=row.start_time,
                agent=row.flow,
                url=url if url.startswith("https://") else None,
                sources=["flow_run"],
                execution_id=str(row.id),
            )
        )
    return outputs, len(rows) >= SOURCE_ROW_LIMIT


def _url_key(url: str) -> Optional[str]:
    """``owner/repo#N`` (``!N`` for a merge request) of a forge object URL."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = _PR_PATH.fullmatch(path)
    if not match:
        return None
    mark = "!" if match["type"] == "merge_requests" else "#"
    return f"{match['repo'].lower()}{mark}{int(match['n'])}"


def _artifact_outputs(
    db: Session, *, account_id: uuid.UUID, window: Window, scope: Any = True
) -> tuple[list[Output], bool]:
    """Documents and generated files agents published to their sessions."""
    x, s = models.RuntimeSessionArtifact, models.RuntimeSession
    rows = db.execute(
        select(
            x.id,
            x.created_at,
            x.kind,
            x.name,
            s.id.label("session_id"),
            s.runtime_principal_name.label("agent"),
        )
        .join(s, and_(s.id == x.runtime_session_id, s.account_id == account_id))
        .where(
            x.account_id == account_id,
            scope,
            x.kind.in_(PUBLISHED_ARTIFACT_KINDS),
            x.created_at >= window.since_utc,
            x.created_at < window.until_utc,
        )
        .order_by(x.created_at.desc(), x.id.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    return [
        Output(
            kind="artifact",
            key=f"artifact:{row.id}",
            subject=row.name or str(row.kind).replace("_", " "),
            action="published",
            at=row.created_at,
            agent=row.agent,
            url=f"/console/runtime-sessions?sessionId={row.session_id}",
            session_id=str(row.session_id),
            sources=["session_artifact"],
        )
        for row in rows
    ], len(rows) >= SOURCE_ROW_LIMIT


def _outcome_outputs(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> tuple[list[Output], bool]:
    """Events of the account's enabled outcome definitions.

    Tool-call and reported events are audit ``tool_call`` actions, so they
    stay inside ``call_buckets``; flow-result events are not.
    """
    rows = crud_outcome_event.window_rows(
        db,
        account_id=account_id,
        since=window.since_utc,
        until=window.until_utc,
        limit=SOURCE_ROW_LIMIT,
    )
    outputs = []
    for row in rows:
        session_id = str(row.runtime_session_id) if row.runtime_session_id else None
        outputs.append(
            Output(
                kind="outcome",
                key=f"outcome:{row.definition_id}:{row.object_key}",
                subject=row.subject,
                action="reported" if row.matcher_type == "reported" else "delivered",
                at=row.occurred_at,
                agent=row.agent_name,
                url=(
                    f"/console/runtime-sessions?sessionId={session_id}"
                    if session_id
                    else None
                ),
                session_id=session_id,
                sources=(
                    ["flow_run"] if row.matcher_type == "flow_result" else ["tool_call"]
                ),
                execution_id=(
                    str(row.flow_execution_id) if row.flow_execution_id else None
                ),
                definition_id=str(row.definition_id),
                self_reported=bool(row.self_reported),
            )
        )
    return outputs, len(rows) >= SOURCE_ROW_LIMIT


def merge_outputs(outputs: list[Output]) -> list[Output]:
    """One output per object, oldest action first, newest output first.

    A PR opened and then merged in the window is one output. So is a PR seen
    both as a tool call and as a flow run's publication: the tool call's
    session attribution and the first known URL are kept.

    Args:
        outputs: Outputs from every source, in any order.

    Returns:
        Distinct outputs, newest first.
    """
    merged: dict[str, Output] = {}
    for output in sorted(outputs, key=lambda o: naive_utc(o.at)):
        current = merged.get(output.key)
        if current is None:
            merged[output.key] = output
            continue
        for source in output.sources:
            if source not in current.sources:
                current.sources.append(source)
        if output.action not in current.action.split("+"):
            current.action = f"{current.action}+{output.action}"
        current.url = current.url or output.url
        current.session_id = current.session_id or output.session_id
        current.execution_id = current.execution_id or output.execution_id
        if current.agent is None or "flow_run" not in output.sources:
            current.agent = current.agent or output.agent
    return sorted(merged.values(), key=lambda o: naive_utc(o.at), reverse=True)


@dataclass
class Delivery:
    """Distinct agent outputs in the window."""

    outputs: list[Output]
    buckets: list[int]
    #: Per bucket, outputs a classified tool call produced. Those calls are
    #: also audit ``tool_call`` actions; flow-run PRs and session files are not.
    call_buckets: list[int]
    counts: Counter[str]
    truncated: bool
    #: Distinct outputs per outcome definition id.
    outcome_counts: Counter[str] = field(default_factory=Counter)
    #: The account's enabled definitions, for names, labels and values.
    definitions: list[Any] = field(default_factory=list)


def delivery(db: Session, *, account_id: uuid.UUID, window: Window) -> Delivery:
    """Read every output source once and count each object once.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        Distinct outputs (newest first), their count per bucket (by the first
        time each was seen) and per kind, and whether a source was capped.
    """
    collected: list[Output] = []
    truncated = False
    for reader in (
        _tool_call_outputs,
        _flow_outputs,
        _artifact_outputs,
        _outcome_outputs,
    ):
        items, capped = reader(db, account_id=account_id, window=window)
        collected.extend(items)
        truncated = truncated or capped
    outputs = merge_outputs(collected)
    buckets = [0] * len(window.starts)
    call_buckets = [0] * len(window.starts)
    for output in outputs:
        index = window.index(output.at)
        if index is not None:
            buckets[index] += 1
            if "tool_call" in output.sources:
                call_buckets[index] += 1
    return Delivery(
        outputs=outputs,
        buckets=buckets,
        call_buckets=call_buckets,
        counts=Counter(output.kind for output in outputs),
        truncated=truncated,
        outcome_counts=Counter(
            output.definition_id for output in outputs if output.definition_id
        ),
        definitions=crud_outcome_definition.enabled_for_account(db, account_id),
    )


@dataclass
class Cost:
    """Estimated spend per output for one group of outputs."""

    per_outcome_usd: Optional[float]
    attributed: int
    total: int


@dataclass
class SpendAttribution:
    """Each output's share of the spend traced to its session or flow run."""

    #: Output key -> USD share, for outputs whose spend key is known.
    shares: dict[str, float]

    def cost(self, outputs: list[Output]) -> Cost:
        """Average known share over ``outputs``.

        Args:
            outputs: One group (a kind, a definition, or all).

        Returns:
            The mean of the known shares (4 places; None with none known),
            how many outputs had a known share, and how many there were.
        """
        known = [self.shares[o.key] for o in outputs if o.key in self.shares]
        return Cost(
            per_outcome_usd=round(sum(known) / len(known), 4) if known else None,
            attributed=len(known),
            total=len(outputs),
        )


def spend_key(output: Output) -> Optional[str]:
    """``execution:<id>``, else ``session:<id>``, else None (cost unknown)."""
    if output.execution_id:
        return f"execution:{output.execution_id}"
    if output.session_id:
        return f"session:{output.session_id}"
    return None


def attributed_spend(
    db: Session, *, account_id: uuid.UUID, window: Window, outputs: list[Output]
) -> SpendAttribution:
    """Split each session's or run's window spend evenly over its outputs.

    Same rule as an execution's cost (``model_gateway`` rows, replay and
    governance usage excluded). A key is known only when it has at least
    one row in the window and none of them is unpriced. Spend in another
    currency than USD stays out.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.
        outputs: Every distinct output in the window (built-in and defined).

    Returns:
        The share of each output whose spend key is known.
    """
    produced: Counter[str] = Counter()
    for output in outputs:
        key = spend_key(output)
        if key is not None:
            produced[key] += 1
    executions = {k.split(":", 1)[1] for k in produced if k.startswith("execution:")}
    sessions = {k.split(":", 1)[1] for k in produced if k.startswith("session:")}
    if not executions and not sessions:
        return SpendAttribution(shares={})
    u = models.ApiUsage
    scopes: list[Any] = []
    if executions:
        scopes.append(u.flow_execution_id.in_([uuid.UUID(e) for e in executions]))
    if sessions:
        scopes.append(
            and_(
                u.flow_execution_id.is_(None),
                u.runtime_session_id.in_([uuid.UUID(s) for s in sessions]),
            )
        )
    rows = db.execute(
        select(
            u.flow_execution_id,
            u.runtime_session_id,
            func.sum(u.estimated_cost).label("cost"),
            func.count().label("rows"),
            func.count().filter(u.estimated_cost.is_(None)).label("unpriced"),
        )
        .where(
            u.account_id == account_id,
            u.timestamp >= window.since,
            u.timestamp < window.until,
            u.action_type == "model_gateway",
            exclude_replay_usage_condition(),
            or_(u.currency.is_(None), u.currency == "USD"),
            or_(*scopes),
        )
        .group_by(u.flow_execution_id, u.runtime_session_id)
    ).all()
    spend: dict[str, list[float]] = {}
    for row in rows:
        if row.flow_execution_id is not None:
            key = f"execution:{row.flow_execution_id}"
        else:
            key = f"session:{row.runtime_session_id}"
        if key not in produced:
            continue
        total = spend.setdefault(key, [0.0, 0.0, 0.0])
        total[0] += float(row.cost or 0)
        total[1] += int(row.rows)
        total[2] += int(row.unpriced)
    shares: dict[str, float] = {}
    for output in outputs:
        key = spend_key(output)
        found = spend.get(key) if key else None
        if key is None or found is None or found[1] == 0 or found[2] > 0:
            continue
        shares[output.key] = found[0] / produced[key]
    return SpendAttribution(shares=shares)


def aware(value: datetime) -> datetime:
    """Aware UTC for a response."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


__all__ = [
    "BUILTIN_KINDS",
    "Cost",
    "ERROR_STATUSES",
    "ITEM_LIMIT",
    "MAX_BUCKETS",
    "RAN_STATUSES",
    "TOOL_CALL_ACTION",
    "WORK_TOOLS",
    "ActivityCounts",
    "Delivery",
    "GovernanceCounts",
    "Output",
    "Window",
    "SpendAttribution",
    "activity_buckets",
    "attributed_spend",
    "aware",
    "delivery",
    "governance_counts",
    "merge_outputs",
    "resolve_window",
]

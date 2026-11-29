"""Bounded reads behind the Overview's Pulse and Work delivered bands.

Every read is scoped to one account and one window, capped by a row limit
and served by an existing index:

* Pulse buckets: ``ix_audit_log_account_action_time`` (account, action,
  timestamp) over the grouped timeline's anchor actions.
* New error types: ``ix_audit_log_account_error_code`` and
  ``ix_audit_log_account_reason_code`` for the "seen before?" probe.
* Classified tool calls: ``ix_runtime_session_activity_work_ref``.
* Forge pull requests: ``uq_issue_cost_pull_request`` (account prefix).
* Tracker issues: ``ix_issue_tracker_updated_external``.
* Session artifacts: ``ix_runtime_session_artifact_account_created``.

All windows are half-open UTC ``[since, until)`` on naive UTC columns.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.audit_log import _GROUP_ANCHOR_ACTIONS

#: Window name -> (span, bucket width). Each gives 20 to 30 bars.
WINDOWS: dict[str, tuple[timedelta, timedelta]] = {
    "10m": (timedelta(minutes=10), timedelta(seconds=30)),
    "1h": (timedelta(hours=1), timedelta(minutes=2)),
    "1d": (timedelta(days=1), timedelta(hours=1)),
    "7d": (timedelta(days=7), timedelta(hours=6)),
}
#: Audit statuses the Failures/denials series counts.
FAILURE_STATUSES = ("failure", "denied")
#: Statuses under which a classified tool call did its work.
WORK_REF_STATUSES = ("succeeded", "allowed", "approved")
#: Most rows read per source; a full read sets ``truncated``.
SOURCE_ROW_LIMIT = 2000
#: Most new-source markers returned per dimension.
MARKER_LIMIT = 10
#: Latest work items returned.
ITEM_LIMIT = 25

#: Built-in rules: (key, kind, source, match, label). The migration
#: ``20270107_work_rule`` seeds the same rows; a test keeps them equal.
BUILTIN_WORK_RULES: tuple[tuple[str, str, str, dict[str, Any], str], ...] = (
    (
        "builtin.pull_request_opened.tool_call",
        "pull_request_opened",
        "tool_call",
        {"work_ref": {"kind": "pull_request", "actions": ["opened"]}},
        "PRs opened",
    ),
    (
        "builtin.pull_request_opened.forge",
        "pull_request_opened",
        "forge",
        {"event": "opened"},
        "PRs opened",
    ),
    (
        "builtin.pull_request_merged.tool_call",
        "pull_request_merged",
        "tool_call",
        {"work_ref": {"kind": "pull_request", "actions": ["merged"]}},
        "PRs merged",
    ),
    (
        "builtin.pull_request_merged.forge",
        "pull_request_merged",
        "forge",
        {"event": "merged"},
        "PRs merged",
    ),
    (
        "builtin.issue.tool_call",
        "issue",
        "tool_call",
        {"work_ref": {"kind": "issue", "actions": ["issue_opened", "issue_updated"]}},
        "Issues",
    ),
    (
        "builtin.issue.tracker",
        "issue",
        "tracker",
        {"events": ["created", "updated"]},
        "Issues",
    ),
    (
        "builtin.artifact.session_artifact",
        "artifact",
        "session_artifact",
        {"kinds": []},
        "Artifacts",
    ),
)


def _naive(value: datetime) -> datetime:
    """Naive UTC, the form every column read here stores."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def aware_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Aware UTC for the response."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Window:
    """One resolved window: its bounds, its bucket width and bucket count."""

    name: str
    since: datetime
    until: datetime
    step: timedelta

    @property
    def buckets(self) -> int:
        """Number of bars."""
        return int((self.until - self.since) / self.step)

    def index(self, at: datetime) -> Optional[int]:
        """Bucket of ``at``, or None outside the window."""
        at = _naive(at)
        if at < self.since or at >= self.until:
            return None
        return int((at - self.since) / self.step)

    def starts(self) -> list[datetime]:
        """Aware start of each bucket."""
        return [
            self.since.replace(tzinfo=timezone.utc) + self.step * i
            for i in range(self.buckets)
        ]


def resolve_window(name: str, now: Optional[datetime] = None) -> Window:
    """Align a named window to its bucket width, ending after ``now``.

    Args:
        name: One of ``WINDOWS``.
        now: Reference time; defaults to the current time.

    Returns:
        The window, whose last bucket holds ``now``.

    Raises:
        KeyError: The name is not a known window.
    """
    span, step = WINDOWS[name]
    current = _naive(now or datetime.now(timezone.utc))
    epoch = datetime(1970, 1, 1)
    until = epoch + step * (int((current - epoch) / step) + 1)
    return Window(name=name, since=until - span, until=until, step=step)


# ---------------------------------------------------------------- Pulse


def pulse_buckets(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> list[tuple[int, int, int]]:
    """Activity and failure counts per bucket.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        ``(bucket, activity, failures)`` rows for non-empty buckets.
    """
    a = models.AuditLog
    seconds = window.step.total_seconds()
    bucket = func.floor(
        func.extract("epoch", a.timestamp - literal(window.since)) / seconds
    ).label("bucket")
    rows = db.execute(
        select(
            bucket,
            func.count().label("activity"),
            func.count().filter(a.status.in_(FAILURE_STATUSES)).label("failures"),
        )
        .where(
            a.account_id == account_id,
            a.action.in_(_GROUP_ANCHOR_ACTIONS),
            a.timestamp >= window.since,
            a.timestamp < window.until,
        )
        .group_by(bucket)
    ).all()
    return [(int(row.bucket), int(row.activity), int(row.failures)) for row in rows]


@dataclass
class Marker:
    """Something seen for the first time inside the window."""

    dimension: str
    key: str
    label: str
    at: datetime
    href: Optional[str] = None


def _new_error_types(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> list[Marker]:
    a = models.AuditLog
    markers: list[Marker] = []
    for field_name in ("error_code", "reason_code"):
        code = a.details[field_name].astext
        first = db.execute(
            select(code.label("code"), func.min(a.timestamp).label("at"))
            .where(
                a.account_id == account_id,
                a.action.in_(_GROUP_ANCHOR_ACTIONS),
                a.status.in_(FAILURE_STATUSES),
                code.is_not(None),
                a.timestamp >= window.since,
                a.timestamp < window.until,
            )
            .group_by(code)
            .order_by(func.min(a.timestamp))
            .limit(MARKER_LIMIT * 2)
        ).all()
        if not first:
            continue
        seen = set(
            db.scalars(
                select(code)
                .where(
                    a.account_id == account_id,
                    code.in_([row.code for row in first]),
                    a.timestamp < window.since,
                )
                .distinct()
            )
        )
        markers.extend(
            Marker(
                dimension="error_type",
                key=row.code,
                label=row.code.replace("_", " "),
                at=row.at,
                href="/console/audit?outcome=failed&outcome=deny&outcome_match=any",
            )
            for row in first
            if row.code not in seen
        )
    return markers


def _new_agents_and_devices(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> list[Marker]:
    c = models.DiscoveredAgentCandidate
    markers: list[Marker] = []
    agents = db.execute(
        select(c.agent_kind, func.min(c.first_seen_at).label("at"))
        .where(c.account_id == account_id)
        .group_by(c.agent_kind)
        .having(
            func.min(c.first_seen_at) >= window.since,
            func.min(c.first_seen_at) < window.until,
        )
        .limit(MARKER_LIMIT)
    ).all()
    markers.extend(
        Marker(
            dimension="agent",
            key=row.agent_kind,
            label=row.agent_kind.replace("_", " "),
            at=row.at,
            href="/console/settings/compliance",
        )
        for row in agents
    )
    agent = models.ManagedAgent
    managed = db.execute(
        select(agent.id, agent.display_name, agent.created_at)
        .where(
            agent.account_id == account_id,
            agent.created_at >= window.since,
            agent.created_at < window.until,
        )
        .order_by(agent.created_at)
        .limit(MARKER_LIMIT)
    ).all()
    markers.extend(
        Marker(
            dimension="agent",
            key=str(row.id),
            label=row.display_name,
            at=row.created_at,
            href=f"/console/agents/{row.id}",
        )
        for row in managed
    )
    devices = db.execute(
        select(
            c.workstation_fingerprint,
            func.min(c.first_seen_at).label("at"),
        )
        .where(c.account_id == account_id)
        .group_by(c.workstation_fingerprint)
        .having(
            func.min(c.first_seen_at) >= window.since,
            func.min(c.first_seen_at) < window.until,
        )
        .limit(MARKER_LIMIT)
    ).all()
    markers.extend(
        Marker(
            dimension="device",
            key=row.workstation_fingerprint,
            label=f"Device {row.workstation_fingerprint[:8]}",
            at=row.at,
            href="/console/settings/compliance",
        )
        for row in devices
    )
    return markers


def _new_flows(db: Session, *, account_id: uuid.UUID, window: Window) -> list[Marker]:
    f = models.Flow
    rows = db.execute(
        select(f.id, f.name, f.created_at)
        .where(
            f.account_id == account_id,
            f.created_at >= window.since,
            f.created_at < window.until,
        )
        .order_by(f.created_at)
        .limit(MARKER_LIMIT)
    ).all()
    return [
        Marker(
            dimension="flow",
            key=str(row.id),
            label=row.name,
            at=row.created_at,
            href=f"/console/flows/{row.id}",
        )
        for row in rows
    ]


def new_sources(db: Session, *, account_id: uuid.UUID, window: Window) -> list[Marker]:
    """First-seen error types, agents, devices and flows in the window.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        Markers, oldest first, at most ``MARKER_LIMIT`` per dimension.
    """
    markers = [
        *_new_error_types(db, account_id=account_id, window=window),
        *_new_agents_and_devices(db, account_id=account_id, window=window),
        *_new_flows(db, account_id=account_id, window=window),
    ]
    markers.sort(key=lambda m: m.at)
    kept: list[Marker] = []
    counts: dict[str, int] = {}
    for marker in markers:
        if counts.get(marker.dimension, 0) >= MARKER_LIMIT:
            continue
        counts[marker.dimension] = counts.get(marker.dimension, 0) + 1
        kept.append(marker)
    return kept


# --------------------------------------------------------- Work delivered


@dataclass(frozen=True)
class Rule:
    """A resolved work rule."""

    key: str
    kind: str
    source: str
    match: dict[str, Any]
    label: str


def work_rules(db: Session, *, account_id: uuid.UUID) -> list[Rule]:
    """Enabled rules for an account: built-ins, overridden by account rules.

    Args:
        db: Request database session.
        account_id: Selected account.

    Returns:
        The rules in effect, in a stable order. Falls back to
        ``BUILTIN_WORK_RULES`` when the table holds no built-in rows.
    """
    r = models.WorkRule
    rows = list(
        db.scalars(
            select(r).where(or_(r.account_id.is_(None), r.account_id == account_id))
        )
    )
    by_key: dict[str, Any] = {}
    if not any(row.account_id is None for row in rows):
        for key, kind, source, match, label in BUILTIN_WORK_RULES:
            by_key[key] = Rule(key, kind, source, match, label)
    for row in sorted(rows, key=lambda row: row.account_id is not None):
        by_key[row.key] = (
            Rule(row.key, row.kind, row.source, dict(row.match or {}), row.label)
            if row.enabled
            else None
        )
    return [rule for _, rule in sorted(by_key.items()) if rule is not None]


@dataclass
class WorkItem:
    """One piece of delivered work."""

    kind: str
    label: str
    at: datetime
    source: str
    title: str
    url: Optional[str] = None
    ref: Optional[str] = None
    session_id: Optional[str] = None
    session_title: Optional[str] = None
    actor: Optional[str] = None
    #: ``owner/repo`` (lower case) when known, for matching a create call
    #: that has no object number yet to the row its forge reports.
    repo: Optional[str] = None
    sources: list[str] = field(default_factory=list)


_OBJECT_PATH = re.compile(
    r"^/(?P<repo>.+?)/(?:-/)?(?P<type>issues|pull|pulls|merge_requests|"
    r"pull-requests)/(?P<n>[0-9]+)(?:/.*)?$"
)


def _url_key(url: Optional[str]) -> Optional[str]:
    """``owner/repo#N`` (or ``!N``) for a forge object URL."""
    if not url:
        return None
    match = _OBJECT_PATH.match(urlsplit(url).path)
    if not match:
        return None
    mark = "!" if match["type"] == "merge_requests" else "#"
    return f"{match['repo'].lower()}{mark}{match['n']}"


def _work_ref_url(ref: dict[str, Any]) -> Optional[str]:
    """Web URL of a classified reference, or None when it cannot be known.

    GitLab (a ``!N`` reference, the GitLab MCP server, a ``glab`` command or a
    GitLab host) needs
    its host: without one the instance may be self-hosted, so no link is
    guessed. GitHub defaults to ``github.com``.
    """
    repo, number = ref.get("repo"), str(ref.get("ref") or "")
    if not repo or len(number) < 2 or not number[1:].isdigit():
        return None
    host = ref.get("host")
    gitlab = (
        number.startswith("!")
        or ref.get("via") == "gitlab_mcp"
        or ref.get("tool") == "glab"
        or "gitlab" in str(host or "")
    )
    if gitlab:
        if not host:
            return None
        path = "merge_requests" if number.startswith("!") else "issues"
        return f"https://{host}/{repo}/-/{path}/{number[1:]}"
    path = "pull" if ref.get("kind") == "pull_request" else "issues"
    return f"https://{host or 'github.com'}/{repo}/{path}/{number[1:]}"


def _rule_items(
    db: Session, *, account_id: uuid.UUID, window: Window, rule: Rule
) -> tuple[list[WorkItem], bool]:
    """Read one rule's items in the window.

    Returns:
        The items and whether the source hit ``SOURCE_ROW_LIMIT``.
    """
    reader = _READERS.get(rule.source)
    if reader is None:
        return [], False
    rows = reader(db, account_id=account_id, window=window, rule=rule)
    return rows, len(rows) >= SOURCE_ROW_LIMIT


def _tool_call_items(
    db: Session, *, account_id: uuid.UUID, window: Window, rule: Rule
) -> list[WorkItem]:
    a, s = models.RuntimeSessionActivity, models.RuntimeSession
    conditions = [
        a.account_id == account_id,
        a.activity_type == "tool_call",
        a.timestamp >= window.since,
        a.timestamp < window.until,
    ]
    work_ref = rule.match.get("work_ref")
    tool_names = rule.match.get("tool_names")
    if isinstance(work_ref, dict):
        conditions += [a.metadata_.has_key("work_ref"), a.status.in_(WORK_REF_STATUSES)]
        if work_ref.get("kind"):
            conditions.append(
                a.metadata_["work_ref"]["kind"].astext == str(work_ref["kind"])
            )
        if work_ref.get("actions"):
            conditions.append(
                a.metadata_["work_ref"]["action"].astext.in_(
                    [str(v) for v in work_ref["actions"]]
                )
            )
    elif isinstance(tool_names, list) and tool_names:
        conditions += [
            a.tool_name.in_([str(v) for v in tool_names]),
            a.status.in_(WORK_REF_STATUSES),
        ]
    else:
        return []
    rows = db.execute(
        select(
            a.timestamp,
            a.tool_name,
            a.metadata_["work_ref"].label("work_ref"),
            s.id.label("session_id"),
            s.title.label("session_title"),
            s.runtime_principal_name.label("actor"),
        )
        .join(s, and_(s.id == a.runtime_session_id, s.account_id == account_id))
        .where(*conditions)
        .order_by(a.timestamp.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    items = []
    for row in rows:
        ref = row.work_ref if isinstance(row.work_ref, dict) else {}
        reference = (
            f"{ref['repo']}{ref['ref']}" if ref.get("repo") and ref.get("ref") else None
        )
        items.append(
            WorkItem(
                kind=rule.kind,
                label=rule.label,
                at=row.timestamp,
                source="tool_call",
                title=reference
                or (f"{rule.label} in {ref['repo']}" if ref.get("repo") else None)
                or row.tool_name
                or rule.label,
                url=_work_ref_url(ref) if ref else None,
                ref=reference.lower() if reference else None,
                session_id=str(row.session_id),
                session_title=row.session_title,
                actor=row.actor,
                repo=str(ref["repo"]).lower() if ref.get("repo") else None,
            )
        )
    return items


def _forge_items(
    db: Session, *, account_id: uuid.UUID, window: Window, rule: Rule
) -> list[WorkItem]:
    p = models.IssueCostPullRequest
    column = p.merged_at if rule.match.get("event") == "merged" else p.opened_at
    rows = db.execute(
        select(column.label("at"), p.pr_key, p.title, p.author_login)
        .where(
            p.account_id == account_id,
            column >= window.since,
            column < window.until,
        )
        .order_by(column.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    return [
        WorkItem(
            kind=rule.kind,
            label=rule.label,
            at=row.at,
            source="forge",
            title=row.title or row.pr_key,
            url=row.pr_key if row.pr_key.startswith("http") else None,
            ref=_url_key(row.pr_key),
            actor=row.author_login,
        )
        for row in rows
    ]


def _external_created(meta: Any) -> Optional[datetime]:
    value = (meta or {}).get("external_created_at") if isinstance(meta, dict) else None
    if not isinstance(value, str):
        return None
    try:
        return _naive(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def _tracker_items(
    db: Session, *, account_id: uuid.UUID, window: Window, rule: Rule
) -> list[WorkItem]:
    i, t = models.Issue, models.Tracker
    events = set(rule.match.get("events") or ["created", "updated"])
    rows = db.execute(
        select(
            i.last_updated_external.label("at"),
            i.title,
            i.key,
            i.external_url,
            i.meta_data,
        )
        .join(t, t.id == i.tracker_id)
        .where(
            t.account_id == account_id,
            t.is_deleted.is_(False),
            i.last_updated_external >= window.since,
            i.last_updated_external < window.until,
        )
        .order_by(i.last_updated_external.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    items = []
    for row in rows:
        created = _external_created(row.meta_data)
        event = (
            "created" if created and window.index(created) is not None else "updated"
        )
        if event not in events:
            continue
        items.append(
            WorkItem(
                kind=rule.kind,
                label=rule.label,
                at=created if event == "created" and created else row.at,
                source="tracker",
                title=row.title,
                url=row.external_url,
                ref=_url_key(row.external_url),
            )
        )
    return items


def _artifact_items(
    db: Session, *, account_id: uuid.UUID, window: Window, rule: Rule
) -> list[WorkItem]:
    x, s = models.RuntimeSessionArtifact, models.RuntimeSession
    kinds = [str(k) for k in rule.match.get("kinds") or []]
    rows = db.execute(
        select(
            x.created_at,
            x.kind,
            x.name,
            s.id.label("session_id"),
            s.title.label("session_title"),
            s.runtime_principal_name.label("actor"),
        )
        .join(s, and_(s.id == x.runtime_session_id, s.account_id == account_id))
        .where(
            x.account_id == account_id,
            x.created_at >= window.since,
            x.created_at < window.until,
            *([x.kind.in_(kinds)] if kinds else []),
        )
        .order_by(x.created_at.desc())
        .limit(SOURCE_ROW_LIMIT)
    ).all()
    return [
        WorkItem(
            kind=rule.kind,
            label=rule.label,
            at=row.created_at,
            source="session_artifact",
            title=row.name or row.kind.replace("_", " "),
            url=f"/console/runtime-sessions/{row.session_id}",
            session_id=str(row.session_id),
            session_title=row.session_title,
            actor=row.actor,
        )
        for row in rows
    ]


_READERS = {
    "tool_call": _tool_call_items,
    "forge": _forge_items,
    "tracker": _tracker_items,
    "session_artifact": _artifact_items,
}


#: How far apart a create call and the forge row it produced may be.
CREATE_MATCH_WINDOW = timedelta(hours=1)


def _ref_repo(ref: Optional[str]) -> Optional[str]:
    """``owner/repo`` of an ``owner/repo#N`` key."""
    if not ref:
        return None
    return re.split(r"[#!]", ref, maxsplit=1)[0] or None


def merge_items(items: Iterable[WorkItem]) -> list[WorkItem]:
    """One item per (kind, forge object) across sources, newest first.

    A PR opened by an agent is seen both as a classified tool call and as a
    forge row. The merged item keeps the forge title and URL and the tool
    call's session attribution. A create call usually has no object number
    yet; it is matched to the closest unattributed forge or tracker row of
    the same kind and repository within ``CREATE_MATCH_WINDOW``. Items with
    no reference and no match stay as they are.
    """
    merged: dict[tuple[str, str], WorkItem] = {}
    rest: list[WorkItem] = []
    for item in items:
        if not item.ref:
            item.sources = [item.source]
            rest.append(item)
            continue
        key = (item.kind, item.ref)
        current = merged.get(key)
        if current is None:
            item.sources = [item.source]
            merged[key] = item
            continue
        _absorb(current, item)
    unmatched: list[WorkItem] = []
    taken: set[int] = set()
    for item in rest:
        target = _create_match(item, merged.values(), taken)
        if target is None:
            unmatched.append(item)
        else:
            taken.add(id(target))
            _absorb(target, item)
    out = [*merged.values(), *unmatched]
    out.sort(key=lambda item: _naive(item.at), reverse=True)
    return out


def _absorb(current: WorkItem, item: WorkItem) -> None:
    """Fold ``item`` into ``current``: forge text, tool-call attribution."""
    if item.source not in current.sources:
        current.sources.append(item.source)
    if item.source != "tool_call" and current.source == "tool_call":
        current.title, current.url = item.title, item.url or current.url
        current.source = item.source
    if item.session_id and not current.session_id:
        current.session_id = item.session_id
        current.session_title = item.session_title
    current.actor = current.actor or item.actor
    current.at = min(_naive(current.at), _naive(item.at))


def _create_match(
    item: WorkItem, candidates: Iterable[WorkItem], taken: set[int]
) -> Optional[WorkItem]:
    """The forge or tracker row a ref-less create call most likely produced.

    A candidate must come from a forge or tracker (a later update call on the
    same object may already have joined it) and must not have taken another
    create call.
    """
    if item.source != "tool_call" or not item.repo:
        return None
    best: Optional[WorkItem] = None
    best_gap: Optional[timedelta] = None
    for candidate in candidates:
        if (
            candidate.kind != item.kind
            or candidate.source == "tool_call"
            or id(candidate) in taken
            or _ref_repo(candidate.ref) != item.repo
        ):
            continue
        gap = abs(_naive(candidate.at) - _naive(item.at))
        if gap <= CREATE_MATCH_WINDOW and (best_gap is None or gap < best_gap):
            best, best_gap = candidate, gap
    return best


@dataclass
class WorkDelivered:
    """The band's whole read."""

    rules: list[Rule]
    items: list[WorkItem]
    truncated: bool


def work_delivered(
    db: Session, *, account_id: uuid.UUID, window: Window
) -> WorkDelivered:
    """Every enabled rule's items in the window, merged across sources.

    Args:
        db: Request database session.
        account_id: Selected account.
        window: Resolved window.

    Returns:
        The rules applied, all merged items (newest first) and whether any
        source hit its row cap.
    """
    rules = work_rules(db, account_id=account_id)
    collected: list[WorkItem] = []
    truncated = False
    for rule in rules:
        items, capped = _rule_items(db, account_id=account_id, window=window, rule=rule)
        collected.extend(items)
        truncated = truncated or capped
    return WorkDelivered(rules=rules, items=merge_items(collected), truncated=truncated)


__all__ = [
    "BUILTIN_WORK_RULES",
    "ITEM_LIMIT",
    "WINDOWS",
    "Marker",
    "Rule",
    "Window",
    "WorkDelivered",
    "WorkItem",
    "merge_items",
    "new_sources",
    "pulse_buckets",
    "resolve_window",
    "work_delivered",
    "work_rules",
    "aware_utc",
]

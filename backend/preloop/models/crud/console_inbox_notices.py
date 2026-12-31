"""Notice sources of the console Inbox: policy, spend, models and reports.

These were derived in the browser by the classic Attention page from many
reads. Here each is one bounded server read, authorized before it is
counted, and keyed by the same item ids and fingerprints the classic page
used, so a dismissal written on either surface hides the row on both.

Plugins (for example MCP server findings) add sources through
:func:`register_inbox_source`; the core Inbox never imports them.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable, Sequence, TypeVar
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models import models
from preloop.models.crud.console_inbox_usage import (
    GROUPS_PER_MODEL,
    failure_groups,
    is_over,
    zero_price_entries,
)

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxAccess, InboxEntry

NOTICE_WINDOW = timedelta(days=7)
SOURCE_LIMIT = 500

T = TypeVar("T")


@dataclass
class InboxCoverage:
    """Track a clipped source independently of matching and dismissals."""

    partial: bool = False


def bounded(
    rows: Sequence[T], limit: int, coverage: InboxCoverage | None
) -> Sequence[T]:
    """Record overflow before trimming the extra row used to detect it."""
    if coverage is not None and len(rows) > limit:
        coverage.partial = True
    return rows[:limit]


@dataclass(frozen=True)
class InboxSourcePage:
    """A bounded plugin read whose result may be incomplete before filtering."""

    items: list[InboxEntry]
    possibly_truncated: bool


InboxSource = Callable[
    [Session, models.User, "InboxAccess", datetime],
    "list[InboxEntry] | InboxSourcePage",
]


@dataclass(frozen=True)
class _Registered:
    name: str
    read: InboxSource


_SOURCES: list[_Registered] = []


def register_inbox_source(name: str, read: InboxSource) -> None:
    """Add a grouped Inbox source, replacing one registered under ``name``.

    The reader receives the caller and their resolved rights and must return
    only rows that caller may see. Rows use the ``failures`` or ``limits``
    kinds so the Inbox filters and counts them without a new kind.

    Args:
        name: Stable source name, for replacement on plugin reload.
        read: Reader returning :class:`InboxEntry` rows or an
            :class:`InboxSourcePage` when the source has a limit.
    """
    _SOURCES[:] = [source for source in _SOURCES if source.name != name]
    _SOURCES.append(_Registered(name, read))


def unregister_inbox_source(name: str) -> None:
    """Remove a registered source; unknown names are ignored."""
    _SOURCES[:] = [source for source in _SOURCES if source.name != name]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _aware(value: datetime | None, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def policy_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Notify rules that matched in the last week, one row per rule."""
    if not access.view_policies:
        return []
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.services.policy_notices import summarize_policy_notice_groups

    summary = summarize_policy_notice_groups(
        db, user.account_id, now=now, window=NOTICE_WINDOW, group_by="rule"
    )
    entries = []
    for rule in bounded(summary.rules, SOURCE_LIMIT, coverage):
        if not rule.rule_id or rule.count <= 0:
            continue
        times = "once" if rule.count == 1 else f"{rule.count} times"
        last = _aware(rule.last_hit_at, now)
        entries.append(
            InboxEntry(
                id=f"policy:{rule.rule_id}",
                kind="failures",
                priority=PRIORITY["failures"],
                deadline=None,
                requested=last,
                count=rule.count,
                revision=str(rule.last_hit_id),
                eligible=True,
                title=rule.rule_description or rule.rule_id,
                detail=f"Notify rule matched {times} in the last 7 days",
                evidence={
                    "source": "policy",
                    "rule_id": rule.rule_id,
                    "target": rule.target,
                    "count": rule.count,
                    "last_at": _iso(rule.last_hit_at),
                    "last_excerpt": rule.last_excerpt,
                    "last_username": rule.last_username,
                    "last_display_name": rule.last_display_name,
                    "last_latency_ms": rule.last_latency_ms,
                    "last_cache_hit": rule.last_cache_hit,
                    "newest_at": _iso(rule.last_hit_at),
                },
                fingerprint=f"{rule.rule_id}|{rule.last_hit_id}",
            )
        )
    return entries


def spend_outlier_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Open spend outliers: unusual daily spend, model mix or session cost."""
    if not access.view_cost:
        return []
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.services.spend_outliers import list_open_findings

    entries = []
    for finding in bounded(
        list_open_findings(db, user.account_id, now=now), SOURCE_LIMIT, coverage
    ):
        detected = finding.get("detected_at")
        at = (
            datetime.fromisoformat(detected)
            if isinstance(detected, str)
            else detected
            if isinstance(detected, datetime)
            else None
        )
        entries.append(
            InboxEntry(
                id=str(finding["item_id"]),
                kind="limits",
                priority=PRIORITY["limits"],
                deadline=None,
                requested=_aware(at, now),
                revision=str(finding.get("fingerprint")),
                eligible=True,
                title=f"{finding.get('user_name')} · {finding.get('rule_label')}",
                detail=f"Unusual spend on {finding.get('day')} (UTC)",
                evidence={
                    "source": "spend_outlier",
                    "rule": finding.get("rule"),
                    "rule_label": finding.get("rule_label"),
                    "user_name": finding.get("user_name"),
                    "day": str(finding.get("day")),
                    "details": finding.get("details") or {},
                    "session_id": (
                        str(finding["runtime_session_id"])
                        if finding.get("runtime_session_id")
                        else None
                    ),
                    "session_title": finding.get("session_title"),
                    "can_edit": access.manage_budgets,
                    "newest_at": _iso(at),
                },
                fingerprint=str(finding.get("fingerprint")),
                # A snooze hides later findings of the same rule and person
                # until it ends, as on the classic page.
                snooze_any=True,
            )
        )
    return entries


def report_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Delivery reports whose proposals wait for a person."""
    if not access.view_flows:
        return []
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.services.delivery_report_views import list_report_attention

    entries = []
    for report in list_report_attention(db, account_id=user.account_id):
        if not report.proposals:
            continue
        count = len(report.proposals)
        started = _aware(report.started_at, now)
        entries.append(
            InboxEntry(
                id=f"delivery_report:{report.id}",
                kind="failures",
                priority=PRIORITY["failures"],
                deadline=None,
                requested=started,
                revision=report.fingerprint,
                eligible=True,
                title=", ".join(report.projects) or "Delivery report",
                detail=(
                    f"{count} proposal{'s need' if count != 1 else ' needs'} a decision"
                ),
                evidence={
                    "source": "delivery_report",
                    "report_id": str(report.id),
                    "proposals": [p.model_dump() for p in report.proposals],
                    "newest_at": _iso(report.started_at),
                },
                fingerprint=report.fingerprint,
            )
        )
    return entries


def _failure_line(count: int, groups: list[dict[str, Any]]) -> str:
    """Count the failures, and name the error and caller when all share them."""
    line = f"{count:,} failed request{'s' if count != 1 else ''}"
    statuses = {group["status_code"] for group in groups}
    if len(statuses) == 1:
        line += f", error {statuses.pop()}"
    callers = {
        caller["name"]
        for group in groups
        for caller in group["callers"]
        if caller["name"] and caller["count"] == group["count"]
    }
    if len(callers) == 1 and all(len(group["callers"]) == 1 for group in groups):
        line += f", from {callers.pop()}"
    return line


def model_failure_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Failed gateway requests of the last week, one row per model."""
    if not access.view_cost:
        return []
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry

    ranked = [
        (key, groups)
        for key, groups in failure_groups(db, user, access, now).items()
        if not is_over(groups, now)
    ]
    entries = []
    for key, groups in bounded(ranked, SOURCE_LIMIT, coverage):
        count = sum(group["count"] for group in groups)
        last = groups[0]["at"]
        entries.append(
            InboxEntry(
                id=f"model:{key}",
                kind="failures",
                priority=PRIORITY["failures"],
                deadline=None,
                requested=datetime.fromisoformat(
                    min(group["first_at"] for group in groups)
                ),
                latest=datetime.fromisoformat(last),
                count=count,
                revision=f"{count}:{last}",
                eligible=True,
                title=f"Requests to {key} failed",
                detail=_failure_line(count, groups),
                evidence={
                    "source": "model",
                    "model": key,
                    "count": count,
                    "ai_model_id": next(
                        (g["ai_model_id"] for g in groups if g["ai_model_id"]), None
                    ),
                    "newest_at": last,
                    "failures": groups[:GROUPS_PER_MODEL],
                },
                # Same fingerprint as the classic page: a newer failure
                # brings a dismissed model back.
                fingerprint=f"last:{last}",
            )
        )
    return entries


def sign_in_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """One row per Codex login that ended and only a sign-in can restore.

    Read from the login itself, so a repair from any side removes the row. A
    later lapse has a new fingerprint and shows again after a dismissal.
    """
    if not access.manage_models:
        return []
    from preloop.models.crud import crud_flow_execution
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.models.crud.secret_reference import crud_secret_reference
    from preloop.services.model_credential_alerts import codex_sign_in_title
    from preloop.services.secret_service import (
        OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
        SecretService,
    )

    ended = [
        (secret, since)
        for secret in crud_secret_reference.logins_in_use(
            db,
            credential_type=OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
            account_id=user.account_id,
        )
        if (since := SecretService.sign_in_required_since(secret)) is not None
    ]
    if not ended:
        return []
    waiting = (
        crud_flow_execution.flows_waiting_for_sign_in(
            db, account_id=user.account_id, agent_type="codex"
        )
        if access.view_flows
        else 0
    )
    entries = []
    for secret, since in bounded(ended, SOURCE_LIMIT, coverage):
        used_by = [m for m in secret.ai_models if m.account_id == user.account_id]
        fingerprint = f"ended:{int(since.timestamp() * 1000)}"
        entries.append(
            InboxEntry(
                id=f"sign_in:{secret.id}",
                kind="failures",
                priority=PRIORITY["failures"],
                deadline=None,
                requested=since,
                revision=f"{fingerprint}:{waiting}",
                eligible=True,
                title=codex_sign_in_title(waiting),
                detail=(
                    "Codex models cannot run until somebody signs in to ChatGPT again."
                ),
                evidence={
                    "source": "sign_in",
                    "login_id": str(secret.id),
                    "ai_model_ids": sorted(str(m.id) for m in used_by),
                    "models": sorted({m.name for m in used_by}),
                    "waiting_flows": waiting,
                    "failed_runs": 0,
                    "failed_requests": 0,
                    "newest_at": since.isoformat(),
                },
                fingerprint=fingerprint,
            )
        )
    return entries


def fold_sign_in_failures(
    db: Session, user: models.User, entries: list[InboxEntry]
) -> list[InboxEntry]:
    """Leave out failures that an expired Codex login on the list explains.

    Only a group that began with the lapse and records nothing but the ended
    login is folded; its number moves to the login's own row. Any other
    failure of the same model or flow stays.

    Args:
        db: Database session.
        user: The person asking.
        entries: Every row this person may see, before dismissals.

    Returns:
        The rows without the folded ones.
    """
    logins = [e for e in entries if e.evidence.get("source") == "sign_in"]
    if not logins:
        return entries
    from preloop.models.crud import crud_api_usage

    by_model = {
        model_id: login
        for login in logins
        for model_id in login.evidence["ai_model_ids"]
    }
    runs = [e for e in entries if e.id.startswith("failure:")]
    failed_by: dict[str, str] = {}
    execution_ids = [
        UUID(str(e.evidence["execution_id"]))
        for e in runs
        if e.evidence.get("execution_id")
    ]
    if execution_ids:
        failed_by = crud_api_usage.runs_failed_by_login(
            db,
            account_id=user.account_id,
            since=min(login.requested for login in logins),
            ai_model_ids=[UUID(model_id) for model_id in by_model],
            execution_ids=execution_ids,
        )
    kept = []
    for entry in entries:
        login, counter = None, "failed_runs"
        if entry.evidence.get("source") == "model":
            groups = entry.evidence["failures"]
            if len(groups) < GROUPS_PER_MODEL and all(
                group["cause"] == "sign_in" for group in groups
            ):
                login = by_model.get(str(entry.evidence.get("ai_model_id")))
                counter = "failed_requests"
        elif entry.id.startswith("failure:"):
            model_id = failed_by.get(str(entry.evidence.get("execution_id")))
            login = by_model.get(model_id or "")
        # A run starts moments before the request that finds the login ended.
        if login is None or entry.requested < login.requested - timedelta(hours=1):
            kept.append(entry)
            continue
        login.evidence[counter] += entry.count
        login.count += entry.count
    return kept


def session_summary_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """One row while failures keep the account's session summaries off.

    It is read from the setting, so however many attempts failed there is one
    row, and turning summaries on removes it. A later switch-off has a new
    fingerprint and shows again after a dismissal.
    """
    if not access.manage_models:
        return []
    from preloop.models.crud import crud_session_summary_setting
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.services.runtime_session_summary import off_reason_text

    setting = crud_session_summary_setting.get_for_account(
        db, account_id=user.account_id
    )
    if setting is None or setting.enabled or not setting.auto_disabled:
        return []
    since = _aware(setting.disabled_at, now)
    # Milliseconds: what a browser can derive from the same time.
    seconds = int(since.replace(microsecond=0).timestamp())
    fingerprint = f"off:{seconds * 1000 + since.microsecond // 1000}"
    reason = off_reason_text(setting) or ""
    return [
        InboxEntry(
            id="session_summaries:off",
            kind="failures",
            priority=PRIORITY["failures"],
            deadline=None,
            requested=since,
            count=setting.consecutive_failures,
            revision=fingerprint,
            eligible=True,
            title="Session summaries turned themselves off",
            detail=reason[:1].upper() + reason[1:],
            evidence={
                "source": "session_summaries",
                "model": setting.last_failure_model,
                "off_since": since.isoformat(),
                "newest_at": since.isoformat(),
            },
            fingerprint=fingerprint,
        )
    ]


def _latest_sessions(
    db: Session, user: models.User, agent_ids: list[UUID], now: datetime
) -> dict[UUID, Any]:
    """Count requests only on the latest visible session per visible agent."""
    from preloop.models.crud import session_collection
    from preloop.models.crud.runtime_session import _exclude_internal_usage_condition
    from preloop.services.session_reader import reader_scope

    sessions = session_collection._runtime(reader_scope(db, user), now, None).subquery()
    latest = (
        select(
            sessions.c.agent_id,
            sessions.c.runtime_id,
            sessions.c.started,
            sessions.c.activity,
        )
        .where(sessions.c.agent_id.in_(agent_ids))
        .distinct(sessions.c.agent_id)
        .order_by(
            sessions.c.agent_id, sessions.c.activity.desc(), sessions.c.runtime_id
        )
        .subquery()
    )
    usage = models.ApiUsage
    rows = db.execute(
        select(
            latest,
            func.count(usage.id).label("total"),
            func.count(usage.id).filter(usage.status_code >= 400).label("failed"),
            func.max(usage.timestamp)
            .filter(usage.status_code >= 400)
            .label("last_failed_at"),
        )
        .outerjoin(
            usage,
            (usage.runtime_session_id == latest.c.runtime_id)
            & (usage.account_id == user.account_id)
            & _exclude_internal_usage_condition(),
        )
        .group_by(*latest.c)
    )
    return {row.agent_id: row for row in rows}


def agent_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Route active connection problems using the directory's enrollment checks."""
    if not (
        user.is_active
        and access.view_agents
        and (access.manage_agents or access.manage_own_agents)
    ):
        return []
    from preloop.models.crud import agent_access
    from preloop.models.crud.console_inbox import GROUP_LIMIT, PRIORITY, InboxEntry
    from preloop.models.crud.managed_agent_enrollment import (
        crud_managed_agent_enrollment as enrollments,
    )
    from preloop.plugins import account_hooks
    from preloop.services.agent_connection_state import (
        _managed_agent_live_validation_state,
        _managed_agent_onboarding_flags,
        onboarding_with_calls,
    )

    model = models.ManagedAgent
    query = (
        select(model)
        .options(
            lazyload("*"),
            load_only(
                model.id,
                model.owner_user_id,
                model.account_id,
                model.display_name,
                model.agent_kind,
                model.session_source_type,
                model.last_seen_at,
                model.lifecycle_state,
            ),
        )
        .where(
            model.account_id == user.account_id,
            model.lifecycle_state.notin_(("suspended", "decommissioned")),
        )
        .order_by(model.id)
    )
    if not access.manage_agents:
        query = query.where(model.owner_user_id == user.id)
    agents: list[models.ManagedAgent] = []
    for batch in db.scalars(
        query.execution_options(yield_per=SOURCE_LIMIT)
    ).partitions():
        agents.extend(
            account_hooks.filter_viewable(
                db, user, account_hooks.VISIBLE_MANAGED_AGENT, batch
            )
        )
        if len(agents) > GROUP_LIMIT:
            break
    if not agents:
        return []
    visible = bounded(agents, GROUP_LIMIT, coverage)
    account = str(user.account_id)
    picks = enrollments.list_latest_by_agents(
        db, account_id=account, agent_ids=[str(agent.id) for agent in visible]
    )
    latest = {
        key: group.get("cli_managed_config")
        or group.get("runtime_plugin_control")
        or group.get("any")
        for key, group in picks.items()
    }
    verified = enrollments.gateway_verified_enrollments(
        db,
        account_id=account,
        enrollment_ids=[str(row.id) for row in latest.values() if row is not None],
    )
    sessions = (
        _latest_sessions(db, user, [agent.id for agent in visible], now)
        if access.view_sessions
        else {}
    )
    own_key = agent_access.key_agents(
        db, user.account_id, [agent.id for agent in visible]
    )
    summaries = {
        key: enrollments._to_summary(row) if row is not None else None
        for key, row in latest.items()
    }
    onboarding = {
        str(agent.id): _managed_agent_onboarding_flags(
            summaries.get(str(agent.id)),
            session_source_type=agent.session_source_type,
            gateway_traffic_verified=(row := latest.get(str(agent.id))) is not None
            and str(row.id) in verified,
        )
        for agent in visible
    }
    routes = enrollments.recorded_routes(
        db,
        account_id=account,
        agent_ids=[
            key for key, flags in onboarding.items() if flags[2] == "incomplete"
        ],
    )
    entries = []
    for agent in visible:
        aid = str(agent.id)
        summary = summaries.get(aid)
        _, _, state = onboarding_with_calls(onboarding[aid], routes.get(aid))
        if state == "incomplete" and agent.id in own_key:
            state = "own_key"
        _, _, live, checked = _managed_agent_live_validation_state(summary)
        session = sessions.get(agent.id)
        failed = session.failed if session else 0
        reasons = []
        # Only setup is left to do: nothing this agent did has failed.
        setup = state == "incomplete" and live != "failed" and not failed
        if live == "failed":
            reasons.append("Live check failed")
        if state == "incomplete":
            reasons.append("Setup incomplete")
        if failed:
            reasons.append(
                f"{failed} failed request{'s' if failed != 1 else ''} in last session"
            )
        if not reasons:
            continue
        session_id = str(session.runtime_id) if session else "none"
        timestamp = checked.isoformat().replace("+00:00", "Z") if checked else ""
        fingerprint = f"{state}|{live}|{timestamp}|{session_id}:{failed}"
        evidence: dict[str, Any] = {
            "source": "agent",
            "agent_id": aid,
            "agent_kind": agent.agent_kind or agent.session_source_type,
            "onboarding_state": state,
            "live_validation_status": live,
            "last_validated_at": _iso(checked),
            "can_manage": access.manage_agents,
            "setup": setup,
        }
        if failed and session is not None:
            evidence.update(
                session_id=session_id,
                failed=failed,
                total=session.total,
                started_at=_iso(session.started),
                last_failed_at=_iso(session.last_failed_at),
            )
        entries.append(
            InboxEntry(
                id=f"agent:{aid}",
                kind="failures",
                priority=PRIORITY["setup" if setup else "failures"],
                deadline=None,
                requested=_aware(
                    session.activity if session else agent.last_seen_at, now
                ),
                # A later call that worked does not make the failure newer.
                latest=_aware(session.last_failed_at, now)
                if failed and session is not None and session.last_failed_at
                else None,
                count=failed,
                revision=fingerprint,
                eligible=True,
                title=agent.display_name or aid,
                detail=" · ".join(reasons),
                fingerprint=fingerprint,
                evidence=evidence,
            )
        )
    return entries


CORE_READERS = dict(
    (
        ("policy", policy_entries),
        ("spend", spend_outlier_entries),
        ("delivery_report", report_entries),
        ("model", model_failure_entries),
        ("sign_in", sign_in_entries),
        ("session_summaries", session_summary_entries),
        ("pricing", zero_price_entries),
    )
)


# Only unfiltered badge reads reuse these two week-long usage summaries.
# Keep the cache before login folding and dismissals, and never serve its
# rows to a page or an action. A new receipt or window change can take ten
# seconds to reach the badge. No approval or plugin result enters the cache.
_USAGE_TTL = 10.0
_USAGE_LIMIT = 32
_usage_lock = Lock()
_usage_cache: dict[
    tuple[UUID, UUID, InboxAccess], tuple[float, list[InboxEntry], bool]
] = {}


def _usage_for_count(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage,
) -> list[InboxEntry]:
    """Reuse bounded model notices for the same membership and rights."""
    key = (user.account_id, user.id, access)
    started = monotonic()
    with _usage_lock:
        cached = _usage_cache.get(key)
    if cached and started < cached[0]:
        coverage.partial |= cached[2]
        return deepcopy(cached[1])

    local = InboxCoverage()
    # Caller names cannot affect a count or a dismissal.
    unnamed = replace(access, view_agents=False, view_flows=False)
    rows = model_failure_entries(db, user, unnamed, now, local)
    rows.extend(zero_price_entries(db, user, access, now, local))
    coverage.partial |= local.partial
    snapshot = deepcopy(rows)
    with _usage_lock:
        if len(_usage_cache) >= _USAGE_LIMIT:
            del _usage_cache[min(_usage_cache, key=lambda k: _usage_cache[k][0])]
        _usage_cache[key] = (started + _USAGE_TTL, snapshot, local.partial)
    return rows


def notice_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
    *,
    prefixes: set[str] | None = None,
    reuse_usage: bool = False,
) -> list[InboxEntry]:
    """Read relevant core notices and all plugins, whose IDs are open-ended."""
    entries: list[InboxEntry] = []
    for prefix, read in CORE_READERS.items():
        if (
            reuse_usage
            and prefixes is None
            and coverage is not None
            and prefix in ("model", "pricing")
        ):
            if prefix == "model" and access.view_cost:
                entries.extend(_usage_for_count(db, user, access, now, coverage))
            continue
        if prefixes is None or prefix in prefixes:
            entries.extend(read(db, user, access, now, coverage))
    if not _SOURCES:
        return entries
    seen = {entry.id for entry in entries}
    for source in list(_SOURCES):
        if source.name == "mcp_findings" and not access.view_mcp_findings:
            continue
        result = source.read(db, user, access, now)
        if isinstance(result, InboxSourcePage):
            if coverage is not None and result.possibly_truncated:
                coverage.partial = True
            result = result.items
        for entry in result:
            if entry.evidence.get("source") == "mcp" and not access.view_mcp_findings:
                continue
            if entry.id in seen:
                continue
            seen.add(entry.id)
            entries.append(entry)
    return entries


__all__ = [
    "InboxSource",
    "InboxSourcePage",
    "fold_sign_in_failures",
    "model_failure_entries",
    "notice_entries",
    "policy_entries",
    "register_inbox_source",
    "report_entries",
    "session_summary_entries",
    "sign_in_entries",
    "spend_outlier_entries",
    "unregister_inbox_source",
]

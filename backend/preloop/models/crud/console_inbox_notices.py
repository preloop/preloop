"""Notice sources of the console Inbox: policy, spend, models and reports.

These were derived in the browser by the classic Attention page from many
reads. Here each is one bounded server read, authorized before it is
counted, and keyed by the same item ids and fingerprints the classic page
used, so a dismissal written on either surface hides the row on both.

Plugins (for example MCP server findings) add sources through
:func:`register_inbox_source`; the core Inbox never imports them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable, Sequence, TypeVar
from uuid import UUID

from sqlalchemy import Text, cast, func, literal_column, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models import models

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxAccess, InboxEntry

NOTICE_WINDOW = timedelta(days=7)
MODEL_FAILURE_SAMPLES = 5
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

    usage = models.ApiUsage
    since = (now - NOTICE_WINDOW).replace(tzinfo=None)
    model_key: Any = func.coalesce(usage.model_alias, usage.provider_name)
    # Rank once across the authorized week. Filtering the sample aggregates
    # keeps their size bounded without dropping old failures from the totals.
    ranked = (
        select(
            model_key.label("model_key"),
            usage.timestamp,
            usage.status_code,
            usage.error_class,
            usage.provider_name,
            usage.ai_model_id,
            func.row_number()
            .over(
                partition_by=model_key,
                order_by=(usage.timestamp.desc(), usage.id.desc()),
            )
            .label("position"),
        )
        .where(
            usage.account_id == user.account_id,
            usage.timestamp >= since,
            usage.status_code >= literal_column("400"),
            model_key.isnot(None),
        )
        .subquery()
    ).c

    def sample(column: Any) -> Any:
        return func.array_agg(aggregate_order_by(column, ranked.position)).filter(
            ranked.position <= MODEL_FAILURE_SAMPLES
        )

    groups = db.execute(
        select(
            ranked.model_key,
            func.count(),
            func.max(ranked.timestamp),
            func.min(ranked.timestamp),
            func.max(cast(ranked.ai_model_id, Text)),
            sample(ranked.timestamp),
            sample(ranked.status_code),
            sample(ranked.error_class),
            sample(ranked.provider_name),
        )
        .group_by(ranked.model_key)
        .order_by(func.max(ranked.timestamp).desc(), ranked.model_key)
        .limit(SOURCE_LIMIT + 1)
    ).all()
    entries = []
    for row in bounded(groups, SOURCE_LIMIT, coverage):
        key, count, newest, oldest, model_id, times, codes, errors, providers = row
        samples = zip(times, codes, errors, providers, strict=True)
        last = _iso(newest)
        entries.append(
            InboxEntry(
                id=f"model:{key}",
                kind="failures",
                priority=PRIORITY["failures"],
                deadline=None,
                requested=_aware(oldest, now),
                revision=f"{count}:{last}",
                eligible=True,
                title=f"Requests to {key} failed",
                detail=f"{count} failed request{'s' if count != 1 else ''}",
                evidence={
                    "source": "model",
                    "model": key,
                    "count": int(count),
                    "ai_model_id": model_id,
                    "newest_at": last,
                    "failures": [
                        {
                            "at": _iso(at),
                            "status_code": status,
                            "error_class": error,
                            "provider": provider,
                        }
                        for at, status, error, provider in samples
                    ],
                },
                # Same fingerprint as the classic page: a newer failure
                # brings a dismissed model back.
                fingerprint=f"last:{last or ''}",
            )
        )
    return entries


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
    from preloop.models.crud.console_inbox import GROUP_LIMIT, PRIORITY, InboxEntry
    from preloop.models.crud.managed_agent_enrollment import (
        crud_managed_agent_enrollment as enrollments,
    )
    from preloop.plugins import account_hooks
    from preloop.services.agent_connection_state import (
        _managed_agent_live_validation_state,
        _managed_agent_onboarding_flags,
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
    entries = []
    for agent in visible:
        aid = str(agent.id)
        row = latest.get(aid)
        summary = enrollments._to_summary(row) if row is not None else None
        _, _, state = _managed_agent_onboarding_flags(
            summary,
            session_source_type=agent.session_source_type,
            gateway_traffic_verified=row is not None and str(row.id) in verified,
        )
        _, _, live, checked = _managed_agent_live_validation_state(summary)
        session = sessions.get(agent.id)
        failed = session.failed if session else 0
        reasons = []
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
                priority=PRIORITY["failures"],
                deadline=None,
                requested=_aware(
                    session.activity if session else agent.last_seen_at, now
                ),
                revision=fingerprint,
                eligible=True,
                title=agent.display_name or aid,
                detail=" · ".join(reasons),
                fingerprint=fingerprint,
                evidence=evidence,
            )
        )
    return entries


def notice_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
    *,
    prefixes: set[str] | None = None,
) -> list[InboxEntry]:
    """Read relevant core notices and all plugins, whose IDs are open-ended."""
    entries: list[InboxEntry] = []
    for prefix, read in (
        ("policy", policy_entries),
        ("spend", spend_outlier_entries),
        ("delivery_report", report_entries),
        ("model", model_failure_entries),
    ):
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
    "model_failure_entries",
    "notice_entries",
    "policy_entries",
    "register_inbox_source",
    "report_entries",
    "spend_outlier_entries",
    "unregister_inbox_source",
]

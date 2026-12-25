"""What a runner change would touch, read before the change is applied.

The Runners page previews four runner changes (retire, pause, consent and
concurrency) and one account change (the default pool) before it applies
them. Each preview names the enabled flows the change reaches, the work
already held or waiting, live sessions and the heartbeat, and carries the
runner revision so that apply can refuse a change made after the preview.

Only flows the viewer may see are named; the others are counted, so a
member's narrower view never hides that a change reaches more work.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, cast

from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_account,
    crud_flow_execution,
    crud_flow_runner,
    crud_runner_remote_session,
)
from preloop.models.crud import runner_flow_grant as crud_grant
from preloop.models.crud.flow_runner import runner_capacity, runner_matches_pool
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.services.console_groups import _pool_key, crud_flow, runner_online

#: Changes a runner impact preview describes.
RUNNER_CHANGES = ("retire", "pause", "consent", "concurrency")
#: Consent values, as stored on the runner.
CONSENT_VALUES = ("always", "ask_me", "never")
#: A heartbeat older than this is reported as lost rather than recent.
LOST_HEARTBEAT_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class RunnerChange:
    """One proposed runner change.

    Attributes:
        kind: One of ``RUNNER_CHANGES``.
        consent: New consent for ``consent``.
        concurrency: New slot ceiling for ``concurrency``.
    """

    kind: str
    consent: Optional[str] = None
    concurrency: Optional[int] = None


def heartbeat_state(runner: Any, now: Optional[datetime] = None) -> str:
    """``recent``, ``lost`` or ``never``: how much to trust availability.

    Args:
        runner: The runner.
        now: Current time (tests pass a fixed one).

    Returns:
        The heartbeat state.
    """
    beat = getattr(runner, "last_heartbeat", None)
    if not isinstance(beat, datetime):
        return "never"
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return "recent" if current - beat <= LOST_HEARTBEAT_AFTER else "lost"


def _alternatives(db: Session, runner: Any) -> List[Any]:
    """Other unretired, user-enrolled runners of the account."""
    return [
        row
        for row in crud_flow_runner.list_for_account(
            db, account_id=runner.account_id, limit=None
        )
        if row.retired_at is None
        and str(row.id) != str(runner.id)
        and row.enrollment_source == "user"
    ]


def _accepting(row: Any) -> bool:
    """Could take new work now: online, not paused, not refusing every flow."""
    return (
        runner_online(row)
        and not row.paused
        and (row.flow_execution_consent or "ask_me") != "never"
    )


def _flow_effect(
    change: RunnerChange,
    runner: Any,
    *,
    others: int,
    granted: bool,
) -> str:
    """What happens to one routed flow under the change.

    Returns:
        ``moves`` (another runner takes it), ``waits`` (no other runner can
        take it now, the run waits), ``stranded`` (no other runner at all),
        ``allowed``, ``asks`` (the owner is asked per run), ``refused`` or
        ``unchanged``.
    """
    if change.kind in ("retire", "pause"):
        if others == 0:
            return "stranded" if change.kind == "retire" else "waits"
        return "moves"
    if change.kind == "consent":
        if change.consent == "always":
            return "allowed"
        if change.consent == "never":
            return "refused" if others == 0 else "moves"
        return "allowed" if granted else "asks"
    return "unchanged"


def runner_change_impact(
    db: Session, user: Any, runner: Any, change: RunnerChange
) -> Dict[str, Any]:
    """Preview one change to one runner.

    Args:
        db: Database session.
        user: The viewer; only flows they may see are named.
        runner: The runner (already checked visible to the viewer).
        change: The proposed change.

    Returns:
        Fields of ``RunnerImpact``.
    """
    account = crud_account.get(db, id=runner.account_id)
    default_pool = getattr(account, "default_runner_pool", None)
    others = _alternatives(db, runner)
    routed: List[Dict[str, Any]] = []
    for flow in crud_flow.grouping_rows(db, account_id=runner.account_id):
        if flow.is_preset or not flow.is_enabled or flow.retired_at is not None:
            continue
        pool, _ = _pool_key(cast(str | None, flow.runner_pool), default_pool)
        if pool in ("auto", "server") or not runner_matches_pool(runner, pool):
            continue
        routed.append({"flow": flow, "pool": pool})
    visible_ids = {
        str(row.id)
        for row in filter_viewable(
            db, user, VISIBLE_FLOW, [entry["flow"] for entry in routed]
        )
    }
    owner_id = runner.registered_by_user_id
    grants = (
        crud_grant.list_active(db, owner_user_id=owner_id, runner_id=runner.id)
        if owner_id is not None
        else []
    )
    granted_flows = {str(grant.flow_id) for grant in grants}
    waiting = crud_flow_execution.count_waiting_by_flow(
        db, flow_ids=[entry["flow"].id for entry in routed]
    )
    flows: List[Dict[str, Any]] = []
    hidden = 0
    stranded = 0
    queued_hidden = 0
    for entry in routed:
        flow, pool = entry["flow"], entry["pool"]
        eligible = [row for row in others if runner_matches_pool(row, pool)]
        accepting = sum(1 for row in eligible if _accepting(row))
        effect = _flow_effect(
            change,
            runner,
            others=len(eligible),
            granted=str(flow.id) in granted_flows,
        )
        if not eligible:
            stranded += 1
        if str(flow.id) not in visible_ids:
            hidden += 1
            queued_hidden += waiting.get(str(flow.id), 0)
            continue
        flows.append(
            {
                "id": flow.id,
                "name": flow.name,
                "pool": pool,
                "other_eligible_runners": len(eligible),
                "other_accepting_runners": accepting,
                "queued": waiting.get(str(flow.id), 0),
                "always_allowed": str(flow.id) in granted_flows,
                "effect": effect,
            }
        )
    flows.sort(key=lambda row: (row["effect"] != "stranded", row["name"].lower()))
    configured = int(runner.concurrency or 1)
    effective = runner_capacity(runner)
    proposed = None
    if change.kind == "concurrency" and change.concurrency is not None:
        reported = runner.reported_concurrency
        proposed = (
            min(change.concurrency, int(reported))
            if reported is not None
            else change.concurrency
        )
    running = len(runner.running_execution_ids)
    sessions = len(
        crud_runner_remote_session.list_live_for_runner(db, runner_id=runner.id)
    )
    blockers: List[str] = []
    warnings: List[str] = []
    if change.kind == "retire" and stranded:
        blockers.append("last_eligible_runner")
    if change.kind in ("retire", "pause"):
        if running:
            warnings.append("running_work")
        if sessions:
            warnings.append("active_sessions")
    if any(row["queued"] for row in flows) or queued_hidden:
        warnings.append("queued_work")
    beat = heartbeat_state(runner)
    if beat != "recent":
        warnings.append("heartbeat_" + beat)
    if (
        change.kind == "concurrency"
        and proposed is not None
        and change.concurrency is not None
        and proposed < change.concurrency
    ):
        warnings.append("reported_below_limit")
    if change.kind == "consent" and change.consent == "never" and grants:
        warnings.append("grants_unused")
    return {
        "runner_id": runner.id,
        "revision": int(runner.revision or 1),
        "change": change.kind,
        "flows": flows,
        "hidden_flows": hidden,
        "only_runner_for": stranded,
        "running": running,
        "queued": sum(row["queued"] for row in flows) + queued_hidden,
        "active_sessions": sessions,
        "heartbeat": beat,
        "last_heartbeat": runner.last_heartbeat,
        "capacity": {
            "configured": configured,
            "reported": runner.reported_concurrency,
            "effective": effective,
            "proposed": change.concurrency if change.kind == "concurrency" else None,
            "proposed_effective": proposed,
        },
        "consent": {
            "current": runner.flow_execution_consent or "ask_me",
            "proposed": change.consent if change.kind == "consent" else None,
            "always_allowed": len(grants),
        },
        "blockers": blockers,
        "warnings": warnings,
    }


def default_pool_impact(db: Session, user: Any, pool: Optional[str]) -> Dict[str, Any]:
    """Preview changing the account's default runner pool.

    Flows that name no pool inherit the default; those are the flows the
    change moves.

    Args:
        db: Database session.
        user: The viewer.
        pool: Proposed default, or None (or ``auto``) for any runner.

    Returns:
        Fields of ``DefaultPoolImpact``.
    """
    account = crud_account.get(db, id=user.account_id)
    current = getattr(account, "default_runner_pool", None)
    proposed_key, proposed_label = _pool_key(pool, None)
    current_key, current_label = _pool_key(current, None)
    inheriting = [
        flow
        for flow in crud_flow.grouping_rows(db, account_id=user.account_id)
        if not flow.is_preset
        and flow.is_enabled
        and flow.retired_at is None
        and not (flow.runner_pool or "").strip()
    ]
    visible = filter_viewable(db, user, VISIBLE_FLOW, inheriting)
    runners = [
        row
        for row in crud_flow_runner.list_for_account(
            db, account_id=user.account_id, limit=None
        )
        if row.retired_at is None and row.enrollment_source == "user"
    ]
    if proposed_key in ("auto", "server"):
        serving: List[Any] = []
    else:
        serving = [row for row in runners if runner_matches_pool(row, proposed_key)]
    waiting = crud_flow_execution.count_waiting_by_flow(
        db, flow_ids=[flow.id for flow in inheriting]
    )
    warnings: List[str] = []
    if proposed_key not in ("auto", "server") and not serving:
        warnings.append("no_runner_in_pool")
    elif serving and not any(_accepting(row) for row in serving):
        warnings.append("no_runner_accepting")
    if any(waiting.values()):
        warnings.append("queued_work")
    return {
        "current": current_key,
        "current_label": current_label,
        "proposed": proposed_key,
        "proposed_label": proposed_label,
        "flows": sorted(
            (
                {
                    "id": flow.id,
                    "name": flow.name,
                    "queued": waiting.get(str(flow.id), 0),
                }
                for flow in visible
            ),
            key=lambda row: row["name"].lower(),
        ),
        "hidden_flows": len(inheriting) - len(visible),
        "runners": len(serving),
        "accepting_runners": sum(1 for row in serving if _accepting(row)),
        "queued": sum(waiting.values()),
        "warnings": warnings,
        "unchanged": proposed_key == current_key,
    }

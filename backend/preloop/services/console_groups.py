"""Grouping logic shared by the grouped console reads and work selections.

Runs are grouped in SQL (``CRUDFlowExecution.run_groups``): there can be tens
of thousands. Flows and runners are per-account catalogues of hundreds, read
once with a narrow projection and grouped here, with run statistics from one
aggregate statement.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple, cast
from uuid import UUID

from preloop.api.auth.permissions import has_permission
from preloop.models import crud, models
from preloop.models.crud import crud_account, crud_flow_execution, crud_flow_runner
from preloop.models.crud.flow import CRUDFlow
from preloop.models.crud.flow_execution import (
    RUN_FILTER_STATES,
    RUN_GROUP_DIMENSIONS,
    RUN_OUTCOME_ORDER,
    RunGroupFilter,
)
from preloop.models.crud.flow_list import FlowListQuery
from preloop.models.crud.flow_runner import ONLINE_HEARTBEAT_TTL, runner_labels
from preloop.models.schemas.flow import flow_schedule_state
from preloop.plugins.account_hooks import (
    VISIBLE_FLOW,
    VISIBLE_RUNNER,
    filter_viewable,
    get_authorizer,
)
from preloop.services.member_scope import own_work_user_id
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

crud_flow = CRUDFlow()

FLOW_GROUP_DIMENSIONS = ("preset", "tracker", "pool", "state")
RUNNER_GROUP_DIMENSIONS = ("pool", "owner")


def naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Convert to naive UTC, the storage form of ``flow_execution.start_time``."""
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def build_run_filter(
    db: Session,
    user: Any,
    *,
    as_of: Optional[datetime],
    search: Optional[str] = None,
    flow_id: UUID | str | None = None,
    runner_id: Any = None,
    tracker_id: Optional[str] = None,
    status: Optional[List[str]] = None,
    exact_status: str | None = None,
    cause: str | None = None,
    active_only: bool = False,
    include_skipped: bool = True,
    started_after: Optional[datetime] = None,
    started_before: Optional[datetime] = None,
) -> RunGroupFilter:
    """Build the shared run filter, scoped to what the caller may see.

    Args:
        db: Database session.
        user: The caller.
        as_of: Snapshot bound; now when None.
        search: Flow name or subject text.
        flow_id: Flow filter from a case or catalogue link.
        runner_id: Runner filter.
        tracker_id: Tracker filter.
        exact_status: Optional narrower run status.
        cause: Stored cause key from a failure link.
        active_only: Select only work which can still be stopped.
        status: Outcome buckets (repeatable or comma separated).
        include_skipped: Keep pre-check skips.
        started_after: Lower bound on start.
        started_before: Upper bound on start.

    Returns:
        The filter.

    Raises:
        ValueError: An unknown outcome bucket.
    """
    outcomes: List[str] = []
    for item in status or []:
        outcomes.extend(p.strip().lower() for p in item.split(",") if p.strip())
    unknown = [value for value in outcomes if value not in RUN_OUTCOME_ORDER]
    if unknown:
        raise ValueError(f"Unknown status {unknown[0]!r}")
    if exact_status and exact_status not in RUN_FILTER_STATES:
        raise ValueError("Invalid run status")
    visible: Optional[Tuple[Any, ...]] = None
    if get_authorizer() is not None:
        flows = crud_flow.get_multi(
            db,
            account_id=user.account_id,
            limit=None,
            lightweight=True,
            include_retired=True,
        )
        visible = tuple(
            row.id for row in filter_viewable(db, user, VISIBLE_FLOW, flows)
        )
    snapshot = naive_utc(as_of) or naive_utc(datetime.now(timezone.utc))
    assert snapshot is not None
    return RunGroupFilter(
        account_id=user.account_id,
        as_of=snapshot,
        owner_user_id=own_work_user_id(db, user),
        visible_flow_ids=visible,
        search=(search or "").strip() or None,
        flow_id=UUID(str(flow_id)) if flow_id is not None else None,
        runner_id=UUID(str(runner_id)) if runner_id is not None else None,
        tracker_id=tracker_id or None,
        outcomes=tuple(dict.fromkeys(outcomes)),
        exact_status=exact_status,
        cause=cause,
        active_only=active_only,
        include_skipped=include_skipped,
        started_after=naive_utc(started_after),
        started_before=naive_utc(started_before),
    )


def check_run_dimension(by: str) -> None:
    """Raise ValueError for an unknown run grouping."""
    if by not in RUN_GROUP_DIMENSIONS:
        raise ValueError(f"Unknown grouping {by!r}")


# -- Flows -----------------------------------------------------------------


def _trigger_labels(db: Session, user: models.User) -> dict[UUID, str]:
    """Match the visible trigger wording, including humanized events and schedules."""
    names = {}
    if has_permission(user, "view_trackers", db):
        names = {
            str(t.id): str(t.name)
            for t in crud.crud_tracker.get_for_account(
                db, account_id=str(user.account_id)
            )
        }
    labels = {}
    for row in crud_flow.get_multi(
        db,
        account_id=str(user.account_id),
        include_shared=True,
        lookup="trigger",
        limit=None,
    ):
        labels[row.id] = trigger_label(row, names)
    return labels


def trigger_label(row: models.Flow, names: dict[str, str]) -> str:
    """Describe the trigger using only tracker names readable by the caller."""
    source = cast(str | None, row.trigger_event_source)
    if source == "schedule":
        schedule = flow_schedule_state(
            source, cast(dict[str, Any] | None, row.schedule_config), False
        )
        label = schedule["description"] if schedule else "Schedule"
    elif not source or source == "manual":
        label = "Manual"
    else:
        events = ", ".join(
            event.replace("_", " ").replace("-", " ").strip()
            for event in cast(list[str] | None, row.trigger_event_types) or []
            if event.lower() != source.lower()
        )
        name = "Webhook" if source == "webhook" else names.get(source)
        label = " · ".join(filter(None, (name, events))) or "Tracker"
    return label


FlowStatus = Literal["enabled", "paused", "draft", "failing", "retired", "scheduled"]
FlowState = Literal["enabled", "paused", "draft", "retired"]
FlowType = UUID | Literal["custom"]


def _preset_names(db: Session, user: models.User) -> dict[UUID, str]:
    """Resolve labels only from presets the viewer can read."""
    rows = crud_flow.catalogue_presets(db, account_id=user.account_id)
    return {
        row.id: str(row.name) for row in filter_viewable(db, user, VISIBLE_FLOW, rows)
    }


def flow_catalogue(
    db: Session,
    user: models.User,
    search: str,
    types: Sequence[FlowType],
    statuses: Sequence[FlowStatus],
    since: datetime | None,
    sort: list[str],
) -> FlowListQuery | None:
    """Build the same predicate for table, grouped reads and selection preview."""
    search = search.strip()
    if not (search or types or statuses or sort):
        return None
    triggers = {}
    if search or any(key.lstrip("-") == "trigger" for key in sort):
        triggers = _trigger_labels(db, user)
    return FlowListQuery(
        account_id=user.account_id,
        owner_user_id=own_work_user_id(db, user),
        since=naive_utc(since)
        or datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=30),
        search=search,
        types=[str(value) for value in types],
        statuses=list(statuses),
        sort=sort,
        triggers=triggers,
        presets=_preset_names(db, user) if search else {},
    )


class FlowFilter(BaseModel):
    """Flow list filters. Unknown selection predicates must never widen a write."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    type: list[FlowType] = Field(default_factory=list)
    status: list[FlowStatus] = Field(default_factory=list)
    stats_since: datetime | None = None

    search: Optional[str] = None
    state: FlowState | None = None
    tracker_id: Optional[str] = None
    pool: Optional[str] = None
    last_run_before: Optional[datetime] = None
    never_run: Optional[bool] = None
    include_retired: bool = False


@dataclass
class FlowEntry:
    """One flow with its group keys and run statistics."""

    flow: Any
    keys: Dict[str, Tuple[str, str, Optional[str]]]
    run: Optional[Dict[str, Any]]
    trigger: str
    shared: bool
    visible_runs: bool


def visible_run_flow_ids(
    rows: Sequence[Any], account_id: UUID, owner_user_id: UUID | None
) -> list[UUID]:
    """Return local definitions within the execution reader's creator scope."""
    return [
        row.id
        for row in rows
        if row.account_id == account_id
        and (owner_user_id is None or row.created_by_user_id == owner_user_id)
    ]


def flow_state(flow: Any, has_run: bool | None) -> FlowState:
    """Match the catalogue state, using lifetime history even for short ranges."""
    if flow.retired_at is not None:
        return "retired"
    if not flow.is_enabled:
        return "paused"
    if not flow.trigger_event_source and has_run is False:
        return "draft"
    return "enabled"


def _tracker_key(flow: Any, trackers: Dict[str, str]) -> Tuple[str, str, Optional[str]]:
    """Tracker group of a flow: one repository, ``multiple`` or ``unassigned``."""
    config = flow.git_clone_config if isinstance(flow.git_clone_config, dict) else {}
    pairs = []
    for repo in config.get("repositories") or []:
        if not isinstance(repo, dict) or not repo.get("tracker_id"):
            continue
        repository = str(
            repo.get("project_id") or repo.get("repository_url") or ""
        ).strip()
        pairs.append((str(repo["tracker_id"]), repository))
    if not pairs and flow.trigger_event_source in trackers:
        pairs.append((str(flow.trigger_event_source), ""))
    unique = list(dict.fromkeys(pairs))
    if not unique:
        return ("unassigned", "No tracker", None)
    if len(unique) > 1:
        return ("multiple", "Several repositories", None)
    tracker_id, repository = unique[0]
    name = trackers.get(tracker_id, "Tracker")
    key = f"{tracker_id}:{repository}" if repository else tracker_id
    return (key, f"{name} / {repository}" if repository else name, repository or None)


def _pool_key(pool: Optional[str], default_pool: Optional[str]) -> Tuple[str, str]:
    """Effective runner pool of a flow and its label."""
    value = (pool or default_pool or "").strip()
    if not value or value.lower() == "auto":
        return ("auto", "Any runner")
    if value.lower() == "server":
        return ("server", "Preloop server")
    return (value, value)


def flow_entries(
    db: Session, user: Any, flow_filter: FlowFilter, *, ids: list[Any] | None = None
) -> Tuple[List[FlowEntry], int]:
    """Visible flows that match the filter, with keys and run stats.

    Args:
        db: Database session.
        user: The caller.
        flow_filter: Filters.
        ids: Bound a recheck to the current batch of frozen targets.

    Returns:
        ``(matching entries ordered by name, total in the default scope)``.
    """
    from preloop.models.crud import crud_tracker

    rows = crud_flow.grouping_rows(
        db, account_id=user.account_id, include_shared=True, ids=ids
    )
    if get_authorizer() is not None:
        rows = filter_viewable(db, user, VISIBLE_FLOW, rows)
    total = sum(1 for row in rows if row.retired_at is None)
    if not (
        flow_filter.include_retired
        or flow_filter.state == "retired"
        or "retired" in flow_filter.status
    ):
        rows = [row for row in rows if row.retired_at is None]
    catalogue = flow_catalogue(
        db,
        user,
        flow_filter.search or "",
        flow_filter.type,
        flow_filter.status,
        flow_filter.stats_since,
        [],
    )
    if catalogue:
        matched = set(catalogue.matching_ids(db, visible=[row.id for row in rows]))
        rows = [row for row in rows if row.id in matched]
    trackers = (
        {
            str(row.id): str(row.name)
            for row in crud_tracker.get_for_account(
                db, account_id=str(user.account_id), limit=1000
            )
        }
        if has_permission(user, "view_trackers", db)
        else {}
    )
    account = crud_account.get(db, id=user.account_id)
    default_pool = getattr(account, "default_runner_pool", None)
    presets = catalogue.presets if catalogue and catalogue.search else None
    if presets is None:
        presets = (
            _preset_names(db, user) if any(row.source_preset_id for row in rows) else {}
        )
    owner = catalogue.owner_user_id if catalogue else own_work_user_id(db, user)
    flow_ids = visible_run_flow_ids(rows, user.account_id, owner)
    visible = set(flow_ids)
    runs = (
        crud_flow_execution.flow_run_summary(
            db, flow_ids=flow_ids, since=naive_utc(flow_filter.stats_since)
        )
        if flow_ids
        else {}
    )
    entries: List[FlowEntry] = []
    for row in rows:
        shared = row.account_id != user.account_id
        visible_runs = row.id in visible
        if not visible_runs and (
            flow_filter.never_run is not None or flow_filter.last_run_before
        ):
            continue
        run = runs.get(str(row.id)) if visible_runs else None
        state = flow_state(row, run is not None if visible_runs else None)
        if flow_filter.state and state != flow_filter.state:
            continue
        # A share exposes catalogue metadata, not the owner's routing or runs.
        tracker: tuple[str, str, str | None]
        if shared:
            tracker = ("shared", "Shared", None)
            pool_key, pool_label = "shared", "Shared"
        else:
            tracker = _tracker_key(row, trackers)
            pool_key, pool_label = _pool_key(
                cast(str | None, row.runner_pool), default_pool
            )
        if flow_filter.tracker_id and not (
            tracker[0] == flow_filter.tracker_id
            or tracker[0].startswith(f"{flow_filter.tracker_id}:")
        ):
            continue
        if flow_filter.pool and pool_key != flow_filter.pool:
            continue
        if flow_filter.never_run is True and run is not None:
            continue
        if flow_filter.never_run is False and run is None:
            continue
        if flow_filter.last_run_before is not None:
            bound = naive_utc(flow_filter.last_run_before)
            if run is not None and run["start_time"] >= bound:
                continue
        source_id = cast(UUID | None, row.source_preset_id)
        preset = (
            (str(source_id), presets.get(source_id, "Preset"), None)
            if source_id
            else ("none", "No preset", None)
        )
        entries.append(
            FlowEntry(
                flow=row,
                keys={
                    "preset": preset,
                    "tracker": tracker,
                    "pool": (pool_key, pool_label, None),
                    "state": (state, state.capitalize(), None),
                },
                run=run,
                trigger=trigger_label(row, trackers),
                shared=shared,
                visible_runs=visible_runs,
            )
        )
    return entries, total


def flow_groups(entries: List[FlowEntry], by: str) -> List[Dict[str, Any]]:
    """Fold entries into one group per key, largest first, then label and key.

    The order is stable for the same data, so a cursor over groups never
    repeats or skips one.
    """
    groups: Dict[str, Dict[str, Any]] = {}
    triggers: dict[str, set[str]] = {}
    for entry in entries:
        key, label, detail = entry.keys[by]
        group = groups.setdefault(
            key,
            {
                "key": key,
                "label": label,
                "detail": detail,
                "flows": 0,
                "paused": 0,
                "retired": 0,
                "has_shared": False,
                "has_unavailable_runs": False,
                "latest_status": None,
                "latest_run_at": None,
            },
        )
        group["flows"] += 1
        group["has_shared"] |= entry.shared
        group["has_unavailable_runs"] |= not entry.visible_runs
        if by == "preset":
            triggers.setdefault(key, set()).add(entry.trigger)
        state = entry.keys["state"][0]
        group["paused"] += int(state == "paused")
        group["retired"] += int(state == "retired")
        if entry.run and (
            group["latest_run_at"] is None
            or entry.run["start_time"] > group["latest_run_at"]
        ):
            group["latest_run_at"] = entry.run["start_time"]
            group["latest_status"] = entry.run["status"]
    for key, labels in triggers.items():
        first = min(labels)
        groups[key]["detail"] = (
            first if len(labels) == 1 else f"{first} +{len(labels) - 1} more"
        )
    return sorted(
        groups.values(),
        key=lambda g: (-int(g["flows"]), str(g["label"]).lower(), g["key"]),
    )


def flow_member(entry: FlowEntry) -> Dict[str, Any]:
    """The member row of one flow."""
    flow = entry.flow
    run = entry.run
    return {
        "id": flow.id,
        "name": flow.name,
        "agent_type": flow.agent_type,
        "is_enabled": bool(flow.is_enabled),
        "is_preset": bool(flow.is_preset),
        "is_shared": entry.shared,
        "retired_at": flow.retired_at,
        "config_revision": int(flow.config_revision or 1),
        "trigger_event_source": flow.trigger_event_source,
        "trigger_event_types": flow.trigger_event_types,
        "schedule_state": flow_schedule_state(
            flow.trigger_event_source, flow.schedule_config, bool(flow.is_enabled)
        ),
        "last_run": (
            {"id": run["id"], "status": run["status"], "start_time": run["start_time"]}
            if run
            else None
        ),
        "total_runs": int(run["total_runs"])
        if run
        else (0 if entry.visible_runs else None),
    }


# -- Runners ---------------------------------------------------------------


@dataclass(frozen=True)
class RunnerFilter:
    """Runner list filters."""

    search: Optional[str] = None
    state: Optional[str] = None
    pool: Optional[str] = None
    owner_id: Optional[str] = None
    include_retired: bool = False
    #: ``available`` (online with a free slot, not paused), ``busy`` (online,
    #: every slot taken) or ``unknown`` (no recent heartbeat).
    availability: Optional[str] = None


def runner_online(runner: Any) -> bool:
    """Connected with a fresh heartbeat."""
    beat: datetime | None = runner.last_heartbeat
    if beat is None or runner.status not in ("online", "busy"):
        return False
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    return beat >= datetime.now(timezone.utc) - ONLINE_HEARTBEAT_TTL


def runner_state(runner: Any) -> str:
    """``retired``, ``paused``, ``online`` or ``offline``."""
    if runner.retired_at is not None:
        return "retired"
    if runner.paused:
        return "paused"
    return "online" if runner_online(runner) else "offline"


def runner_availability(runner: Any) -> str:
    """``available``, ``busy``, ``paused``, ``retired`` or ``unknown``."""
    if runner.retired_at is not None:
        return "retired"
    if not runner_online(runner):
        return "unknown"
    if runner.paused:
        return "paused"
    return "available" if runner.free_slots > 0 else "busy"


def flows_by_pool(db: Session, account_id: Any) -> Dict[str, int]:
    """Enabled, unretired flows per effective pool key."""
    account = crud_account.get(db, id=account_id)
    default_pool = getattr(account, "default_runner_pool", None)
    counts: Dict[str, int] = {}
    for flow in crud_flow.grouping_rows(db, account_id=account_id):
        if flow.is_preset or not flow.is_enabled or flow.retired_at is not None:
            continue
        key, _ = _pool_key(cast(str | None, flow.runner_pool), default_pool)
        counts[key] = counts.get(key, 0) + 1
    return counts


def runner_pool_key(runner: Any) -> str:
    """The runner's first label (sorted), or ``unlabelled``."""
    labels = runner_labels(runner)
    return labels[0] if labels else "unlabelled"


def runner_entries(
    db: Session, user: Any, runner_filter: RunnerFilter
) -> Tuple[List[Any], int, Dict[str, Any]]:
    """Visible runners that match the filter.

    Returns:
        ``(runners ordered by name, total unretired visible, owners by id)``.
    """
    rows = crud_flow_runner.list_for_account(db, account_id=user.account_id, limit=None)
    rows = filter_viewable(db, user, VISIBLE_RUNNER, rows)
    total = sum(1 for row in rows if row.retired_at is None)
    owners = crud_flow_runner.owner_names(
        db, user_ids=[row.registered_by_user_id for row in rows]
    )
    search = (runner_filter.search or "").strip().lower()
    matched = []
    for row in rows:
        state = runner_state(row)
        if state == "retired" and not (
            runner_filter.include_retired or runner_filter.state == "retired"
        ):
            continue
        if runner_filter.state and state != runner_filter.state:
            continue
        if runner_filter.pool and runner_pool_key(row) != runner_filter.pool:
            continue
        if runner_filter.owner_id and str(row.registered_by_user_id) != str(
            runner_filter.owner_id
        ):
            continue
        if runner_filter.availability and (
            runner_availability(row) != runner_filter.availability
        ):
            continue
        owner = owners.get(str(row.registered_by_user_id))
        if search and not any(
            search in (text or "").lower()
            for text in (
                row.name,
                getattr(owner, "full_name", None),
                getattr(owner, "email", None),
            )
        ):
            continue
        matched.append(row)
    matched.sort(key=lambda r: ((r.name or "").lower(), str(r.id)))
    return matched, total, owners


def runner_group_key(runner: Any, by: str, owners: Dict[str, Any]) -> Tuple[str, str]:
    """Group key and label of a runner."""
    if by == "pool":
        key = runner_pool_key(runner)
        return key, ("No label" if key == "unlabelled" else key)
    owner = owners.get(str(runner.registered_by_user_id))
    if owner is None:
        return "none", "No owner"
    return str(owner.id), str(owner.full_name or owner.username or owner.email)


def runner_groups(
    runners: List[Any],
    by: str,
    owners: Dict[str, Any],
    flow_pools: Optional[Dict[str, int]] = None,
) -> List[Dict[str, Any]]:
    """One group per key with state counts, ordered by label then key.

    Args:
        runners: Matching runners.
        by: ``pool`` or ``owner``.
        owners: Owner users by id.
        flow_pools: Enabled flows per pool key, for the pool grouping.
    """
    groups: Dict[str, Dict[str, Any]] = {}
    owner_sets: Dict[str, set[str]] = {}
    for row in runners:
        key, label = runner_group_key(row, by, owners)
        group = groups.setdefault(
            key,
            {
                "key": key,
                "label": label,
                "detail": None,
                "runners": 0,
                "online": 0,
                "busy": 0,
                "paused": 0,
                "available": 0,
                "retired": 0,
                "flows": (flow_pools or {}).get(key, 0) if by == "pool" else 0,
                "owners": 0,
            },
        )
        owner_sets.setdefault(key, set()).add(str(row.registered_by_user_id))
        group["owners"] = len(owner_sets[key])
        if by == "owner" and key != "none":
            group["detail"] = getattr(owners.get(key), "email", None)
        group["runners"] += 1
        retired = row.retired_at is not None
        online = runner_online(row) and not retired
        group["retired"] += int(retired)
        group["paused"] += int(bool(row.paused) and not retired)
        group["online"] += int(online)
        group["busy"] += int(online and row.free_slots == 0)
        group["available"] += int(online and not row.paused and row.free_slots > 0)
    return sorted(groups.values(), key=lambda g: (str(g["label"]).lower(), g["key"]))


def runner_member(row: Any, user: Any, owners: Dict[str, Any]) -> Dict[str, Any]:
    """The member row of one runner."""
    owner = owners.get(str(row.registered_by_user_id))
    return {
        "id": row.id,
        "name": row.name,
        "owner_name": (
            (owner.full_name or owner.username or owner.email) if owner else None
        ),
        "owner_id": row.registered_by_user_id,
        "status": row.status,
        "paused": bool(row.paused),
        "retired_at": row.retired_at,
        "capacity": row.capacity,
        "concurrency": row.concurrency,
        "reported_concurrency": row.reported_concurrency,
        "running": row.running_count,
        "last_heartbeat": row.last_heartbeat,
        "flow_execution_consent": row.flow_execution_consent,
        "labels": runner_labels(row),
        "is_owner": str(row.registered_by_user_id) == str(user.id),
        "revision": int(row.revision or 1),
    }


def flows_routed_to(
    db: Session, runner: Any, *, excluded_runner_ids: set[str]
) -> List[Dict[str, Any]]:
    """Enabled flows whose explicit pool this runner serves.

    A flow with no pool (``auto``) or the ``server`` pool does not depend on
    any one runner and is not listed.

    Args:
        db: Database session.
        runner: The runner.
        excluded_runner_ids: Runners not counted as alternatives (the runner
            itself and the rest of a selection being retired).

    Returns:
        ``{flow, pool, other_eligible_runners}`` per flow.
    """
    from preloop.models.crud.flow_runner import runner_matches_pool

    account = crud_account.get(db, id=runner.account_id)
    default_pool = getattr(account, "default_runner_pool", None)
    others = [
        row
        for row in crud_flow_runner.list_for_account(
            db, account_id=runner.account_id, limit=None
        )
        if row.retired_at is None
        and str(row.id) not in excluded_runner_ids
        and row.enrollment_source == "user"
    ]
    result: list[dict[str, Any]] = []
    for flow in crud_flow.grouping_rows(db, account_id=runner.account_id):
        if flow.is_preset or not flow.is_enabled or flow.retired_at is not None:
            continue
        pool, _ = _pool_key(cast(str | None, flow.runner_pool), default_pool)
        if pool in ("auto", "server") or not runner_matches_pool(runner, pool):
            continue
        alternatives = sum(1 for row in others if runner_matches_pool(row, pool))
        result.append(
            {"flow": flow, "pool": pool, "other_eligible_runners": alternatives}
        )
    return result


def default_window() -> datetime:
    """Thirty days back, the console's default run window."""
    return datetime.now(timezone.utc) - timedelta(days=30)

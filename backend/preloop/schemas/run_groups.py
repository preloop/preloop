"""Grouped console reads for runs, flows and runners (console work-02).

Every list read pages with an opaque string ``cursor`` and returns
``{items, next_cursor}``; counts come from separate count reads.
"""

import base64
import json
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from preloop.models.schemas.flow_execution import (
    ExecutionModelProjection,
    ExecutionRetryKind,
    ExecutionRunnerSummary,
)
from preloop.models.schemas.flow_runner import RunnerResponse


def encode_cursor(value: Dict[str, Any]) -> str:
    """Encode a page position as an opaque URL-safe string.

    Args:
        value: JSON-serialisable position.

    Returns:
        The cursor.
    """
    raw = json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: Optional[str]) -> Optional[Dict[str, Any]]:
    """Decode a cursor from :func:`encode_cursor`.

    Args:
        cursor: The opaque cursor, or None for the first page.

    Returns:
        The position, or None for the first page.

    Raises:
        ValueError: The cursor is malformed.
    """
    if not cursor:
        return None
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        value = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Invalid cursor") from exc
    if not isinstance(value, dict):
        raise ValueError("Invalid cursor")
    return value


class RunGroupLatest(BaseModel):
    """The newest run of a group."""

    id: UUID
    flow_id: UUID
    flow_name: Optional[str] = None
    subject: Optional[str] = None
    subject_url: Optional[str] = None
    start_time: datetime


class RunGroup(BaseModel):
    """One group of runs under the shared filter and snapshot."""

    key: str
    label: str
    runs: int
    failed: int
    affected_flows: int
    latest: Optional[RunGroupLatest] = None
    estimated_cost_usd: Optional[float] = Field(
        0.0, description="Null without view_cost."
    )
    priced_runs: Optional[int] = Field(0, description="Null without view_cost.")


class RunGroupPage(BaseModel):
    """A page of run groups with the snapshot every later read must echo."""

    as_of: datetime
    items: List[RunGroup]
    next_cursor: Optional[str] = None


class RunGroupCounts(BaseModel):
    """Groups per dimension."""

    flow: int
    outcome: int
    cause: int


class RunCount(BaseModel):
    """Matched runs, all runs in the range and groups per dimension."""

    matched: int
    total: int
    groups: RunGroupCounts


class RunGroupMember(ExecutionModelProjection):
    """One run row inside a group."""

    id: UUID
    flow_id: UUID
    flow_name: Optional[str] = None
    status: str
    outcome: str
    failure_category: Optional[str] = None
    cause_label: str
    start_time: datetime
    end_time: Optional[datetime] = None
    subject: Optional[str] = None
    subject_url: Optional[str] = None
    estimated_cost_usd: Optional[float] = None
    runner_name: Optional[str] = None
    trigger_subject_ci: str | None = None
    trigger_subject_ci_url: str | None = None
    runner: ExecutionRunnerSummary | None = None
    queued_reason: str | None = None
    routing_reason: str | None = None
    parked_at: datetime | None = None
    park_expires_at: datetime | None = None
    park_resume_of: UUID | None = None
    tool_calls_count: int | None = None
    precheck_reason: str | None = None
    precheck_skip_count: int | None = None
    precheck_summary: str | None = None
    waiting_for_owner: bool = False
    has_session: bool = False
    can_stop: bool = False
    can_retry: bool = False
    retry_kind: ExecutionRetryKind | None = None
    repair_stop_reason: str | None = None


class RunGroupMemberPage(BaseModel):
    """A page of one group's runs."""

    items: List[RunGroupMember]
    next_cursor: Optional[str] = None


class MatchedCount(BaseModel):
    """How many rows one group holds."""

    matched: int


class FlowGroup(BaseModel):
    """One group of flows; every flow is in exactly one group."""

    key: str
    label: str
    detail: Optional[str] = None
    flows: int
    paused: int
    retired: int
    has_shared: bool
    has_unavailable_runs: bool = False
    latest_status: Optional[str] = None
    latest_run_at: Optional[datetime] = None


class FlowGroupPage(BaseModel):
    """A page of flow groups."""

    items: List[FlowGroup]
    next_cursor: Optional[str] = None


class FlowCount(BaseModel):
    """Flows matching the filters and all flows in the default scope."""

    matched: int
    total: int


class FlowLastRun(BaseModel):
    """The newest run of a flow."""

    id: UUID
    status: str
    start_time: datetime


class FlowGroupMember(BaseModel):
    """One flow row inside a group."""

    id: UUID
    name: str
    agent_type: str
    is_enabled: bool
    is_preset: bool
    is_shared: bool
    retired_at: Optional[datetime] = None
    config_revision: int
    trigger_event_source: Optional[str] = None
    trigger_event_types: Optional[List[str]] = None
    schedule_state: Optional[Dict[str, Any]] = None
    last_run: Optional[FlowLastRun] = None
    total_runs: int | None = None


class FlowGroupMemberPage(BaseModel):
    """A page of one flow group's flows."""

    items: List[FlowGroupMember]
    next_cursor: Optional[str] = None


class FlowLifecycleRequest(BaseModel):
    """Optional revision precondition for a retire or restore."""

    config_revision: Optional[int] = Field(
        default=None,
        description="Apply only while the flow is still at this revision (412).",
    )


class FlowLifecycleResponse(BaseModel):
    """A flow's state after a retire or restore."""

    id: UUID
    is_enabled: bool
    retired_at: Optional[datetime] = None
    config_revision: int


class RunnerGroup(BaseModel):
    """One group of runners; every runner is in exactly one group."""

    key: str
    label: str
    detail: Optional[str] = None
    runners: int
    online: int
    busy: int
    paused: int
    available: int
    retired: int
    #: Enabled flows routed to this pool (pool grouping only).
    flows: int = 0
    #: Distinct runner owners in the group.
    owners: int = 0


class RunnerGroupPage(BaseModel):
    """A page of runner groups."""

    items: List[RunnerGroup]
    next_cursor: Optional[str] = None


class RunnerCount(BaseModel):
    """Runners matching the filters, all runners and distinct pools."""

    matched: int
    total: int
    pools: int


class RunnerGroupMember(BaseModel):
    """One runner row inside a group."""

    id: UUID
    name: str
    owner_name: Optional[str] = None
    owner_id: Optional[UUID] = None
    status: str
    paused: bool
    retired_at: Optional[datetime] = None
    capacity: int
    concurrency: int
    reported_concurrency: Optional[int] = None
    running: int
    last_heartbeat: Optional[datetime] = None
    flow_execution_consent: str
    labels: List[str]
    is_owner: bool
    revision: int = 1
    #: The full runner record the legacy Runners page shows (inventory,
    #: grants, executions, discovery), so an open row needs no second read.
    record: Optional[RunnerResponse] = None


class RunnerGroupMemberPage(BaseModel):
    """A page of one runner group's runners."""

    items: List[RunnerGroupMember]
    next_cursor: Optional[str] = None


class RunnerImpactFlow(BaseModel):
    """An enabled flow whose runs route to this runner's pool.

    ``effect`` says what the previewed change does to it: ``moves`` (another
    runner takes its runs), ``waits`` (no other runner now; runs wait),
    ``stranded`` (no other runner at all), ``allowed``, ``asks`` (the owner
    is asked per run), ``refused`` or ``unchanged``.
    """

    id: UUID
    name: str
    pool: str
    other_eligible_runners: int
    other_accepting_runners: int = 0
    queued: int = 0
    always_allowed: bool = False
    effect: str = "unchanged"


class RunnerImpactCapacity(BaseModel):
    """Configured, reported and effective slots, now and as proposed."""

    configured: int
    reported: Optional[int] = None
    effective: int
    proposed: Optional[int] = None
    proposed_effective: Optional[int] = None


class RunnerImpactConsent(BaseModel):
    """Current and proposed consent and standing per-flow allowances."""

    current: str
    proposed: Optional[str] = None
    always_allowed: int = 0


class RunnerImpact(BaseModel):
    """What a retire, pause, consent or concurrency change would touch.

    ``revision`` is the runner revision the preview read; send it back as
    ``expected_revision`` so a change made since is refused. ``blockers``
    stop the change (``last_eligible_runner``); ``warnings`` name what to
    check first (``running_work``, ``queued_work``, ``active_sessions``,
    ``heartbeat_lost``, ``heartbeat_never``, ``reported_below_limit``,
    ``grants_unused``). Flows the viewer cannot see are only counted in
    ``hidden_flows``.
    """

    runner_id: UUID
    revision: int = 1
    change: str = "retire"
    flows: List[RunnerImpactFlow]
    hidden_flows: int = 0
    only_runner_for: int
    running: int = 0
    queued: int = 0
    active_sessions: int = 0
    heartbeat: str = "never"
    last_heartbeat: Optional[datetime] = None
    capacity: Optional[RunnerImpactCapacity] = None
    consent: Optional[RunnerImpactConsent] = None
    blockers: List[str] = []
    warnings: List[str] = []


class DefaultPoolImpactFlow(BaseModel):
    """An enabled flow that names no pool and follows the account default."""

    id: UUID
    name: str
    queued: int = 0


class DefaultPoolImpact(BaseModel):
    """Flows and runners a change of the account default pool touches."""

    current: str
    current_label: str
    proposed: str
    proposed_label: str
    flows: List[DefaultPoolImpactFlow]
    hidden_flows: int = 0
    runners: int
    accepting_runners: int
    queued: int = 0
    warnings: List[str] = []
    unchanged: bool = False

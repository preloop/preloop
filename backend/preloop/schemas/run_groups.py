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
    ExecutionRunnerSummary,
)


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
    estimated_cost_usd: float = 0.0
    priced_runs: int = 0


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
    is_enabled: bool
    retired_at: Optional[datetime] = None
    config_revision: int
    trigger_event_source: Optional[str] = None
    trigger_event_types: Optional[List[str]] = None
    schedule_state: Optional[Dict[str, Any]] = None
    last_run: Optional[FlowLastRun] = None
    total_runs: int = 0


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


class RunnerGroupMemberPage(BaseModel):
    """A page of one runner group's runners."""

    items: List[RunnerGroupMember]
    next_cursor: Optional[str] = None


class RunnerImpactFlow(BaseModel):
    """An enabled flow whose runs would route to this runner."""

    id: UUID
    name: str
    pool: str
    other_eligible_runners: int


class RunnerImpact(BaseModel):
    """What changing this runner's consent, capacity or pool would touch."""

    runner_id: UUID
    flows: List[RunnerImpactFlow]
    only_runner_for: int

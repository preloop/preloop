"""Overview bands: the Pulse histograms and Work delivered.

Both reads are bounded (one account, one named window, capped rows) and
index-backed; see ``preloop.models.crud.overview_bands``. Each response
reports its own database time in ``elapsed_ms`` and a ``Server-Timing``
header so the cost stays visible.
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.heavy_routes import heavy_route
from preloop.models import models
from preloop.models.crud import overview_bands as bands
from preloop.models.db.session import get_db_session
from preloop.utils.permissions import require_permission

router = APIRouter()

WindowName = Literal["10m", "1h", "1d", "7d"]


class PulseBucket(BaseModel):
    """One bar of both histograms."""

    start: datetime
    activity: int
    failures: int


class PulseMarker(BaseModel):
    """Something seen for the first time in the window."""

    dimension: Literal["error_type", "agent", "device", "flow"]
    key: str
    label: str
    at: datetime
    bucket: int
    href: Optional[str] = None


class PulseResponse(BaseModel):
    """Activity and failures/denials on one time axis."""

    window: WindowName
    since: datetime
    until: datetime
    bucket_seconds: int
    buckets: list[PulseBucket]
    markers: list[PulseMarker]
    elapsed_ms: float


class WorkRuleOut(BaseModel):
    """A rule in effect."""

    key: str
    kind: str
    source: str
    label: str


class WorkKindTotal(BaseModel):
    """Count of one kind in the window."""

    kind: str
    label: str
    count: int


class WorkBucket(BaseModel):
    """One bar: counts per kind."""

    start: datetime
    counts: dict[str, int]


class WorkItemOut(BaseModel):
    """One latest item."""

    kind: str
    label: str
    at: datetime
    bucket: int
    title: str
    url: Optional[str] = None
    sources: list[str]
    session_id: Optional[str] = None
    session_title: Optional[str] = None
    actor: Optional[str] = None


class WorkDeliveredResponse(BaseModel):
    """Delivered work in the window."""

    window: WindowName
    since: datetime
    until: datetime
    bucket_seconds: int
    rules: list[WorkRuleOut]
    totals: list[WorkKindTotal]
    buckets: list[WorkBucket]
    items: list[WorkItemOut]
    truncated: bool
    elapsed_ms: float


def _timed(response: Response, started: float, name: str) -> float:
    elapsed = round((time.perf_counter() - started) * 1000, 1)
    response.headers["Server-Timing"] = f"{name};dur={elapsed}"
    return elapsed


@router.get("/overview/pulse", response_model=PulseResponse, tags=["overview"])
@heavy_route
@require_permission("view_audit_logs")
def read_overview_pulse(
    response: Response,
    window: WindowName = Query("1d"),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PulseResponse:
    """Activity and failures/denials per bucket, with first-seen markers."""
    started = time.perf_counter()
    resolved = bands.resolve_window(window)
    counts = {
        bucket: (activity, failures)
        for bucket, activity, failures in bands.pulse_buckets(
            db, account_id=current_user.account_id, window=resolved
        )
    }
    starts = resolved.starts()
    markers = []
    for marker in bands.new_sources(
        db, account_id=current_user.account_id, window=resolved
    ):
        index = resolved.index(marker.at)
        if index is None:
            continue
        markers.append(
            PulseMarker(
                dimension=marker.dimension,  # type: ignore[arg-type]
                key=marker.key,
                label=marker.label,
                at=bands.aware_utc(marker.at),  # type: ignore[arg-type]
                bucket=index,
                href=marker.href,
            )
        )
    payload = PulseResponse(
        window=window,
        since=starts[0],
        until=bands.aware_utc(resolved.until),  # type: ignore[arg-type]
        bucket_seconds=int(resolved.step.total_seconds()),
        buckets=[
            PulseBucket(
                start=start,
                activity=counts.get(i, (0, 0))[0],
                failures=counts.get(i, (0, 0))[1],
            )
            for i, start in enumerate(starts)
        ],
        markers=markers,
        elapsed_ms=0.0,
    )
    payload.elapsed_ms = _timed(response, started, "pulse")
    return payload


@router.get(
    "/overview/work-delivered",
    response_model=WorkDeliveredResponse,
    tags=["overview"],
)
@heavy_route
@require_permission("view_runtime_sessions")
def read_overview_work_delivered(
    response: Response,
    window: WindowName = Query("7d"),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WorkDeliveredResponse:
    """PRs, issues and artifacts delivered in the window, per work rule."""
    started = time.perf_counter()
    resolved = bands.resolve_window(window)
    result = bands.work_delivered(
        db, account_id=current_user.account_id, window=resolved
    )
    labels: dict[str, str] = {}
    for rule in result.rules:
        labels.setdefault(rule.kind, rule.label)
    starts = resolved.starts()
    per_bucket: list[Counter[str]] = [Counter() for _ in starts]
    totals: Counter[str] = Counter()
    placed: list[tuple[int, bands.WorkItem]] = []
    for item in result.items:
        index = resolved.index(item.at)
        if index is None:
            continue
        per_bucket[index][item.kind] += 1
        totals[item.kind] += 1
        placed.append((index, item))
    payload = WorkDeliveredResponse(
        window=window,
        since=starts[0],
        until=bands.aware_utc(resolved.until),  # type: ignore[arg-type]
        bucket_seconds=int(resolved.step.total_seconds()),
        rules=[
            WorkRuleOut(key=r.key, kind=r.kind, source=r.source, label=r.label)
            for r in result.rules
        ],
        totals=[
            WorkKindTotal(kind=kind, label=label, count=totals.get(kind, 0))
            for kind, label in labels.items()
        ],
        buckets=[
            WorkBucket(start=start, counts=dict(per_bucket[i]))
            for i, start in enumerate(starts)
        ],
        items=[
            WorkItemOut(
                kind=item.kind,
                label=item.label,
                at=bands.aware_utc(item.at),  # type: ignore[arg-type]
                bucket=index,
                title=item.title,
                url=item.url,
                sources=item.sources,
                session_id=item.session_id,
                session_title=item.session_title,
                actor=item.actor,
            )
            for index, item in placed[: bands.ITEM_LIMIT * 4]
        ],
        truncated=result.truncated,
        elapsed_ms=0.0,
    )
    payload.elapsed_ms = _timed(response, started, "work")
    return payload

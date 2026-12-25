"""Open-source cost analytics endpoints."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_or_404
from preloop.api.endpoints import console_rules
from preloop.api.heavy_routes import heavy_route
from preloop.models import models
from preloop.models.crud import (
    console_read,
    crud_account,
    crud_api_usage,
    provider_subscription,
)
from preloop.services import subscription_fees as fees
from preloop.models.crud.api_usage import ModelSessionScope
from preloop.models.crud.report_visibility import report_scope
from preloop.models.db.session import get_db_session
from preloop.schemas.cost_analytics import (
    CostAnalyticsSummaryResponse,
    CostAttribution,
    CostSections,
    CostComparison,
    CostHealthResponse,
    CostTimeseriesResponse,
    ImportedUsageByConversation,
    ImportedUsageByModel,
    ImportedUsageSummary,
    LedgerBackfillBucket,
    LedgerBackfillResidual,
    LedgerBackfillResponse,
    LedgerBackfillUnmatched,
    PriceCatalogInfo,
    RepriceRequest,
    RepriceResponse,
    ReviewedRepriceRequest,
    SubscriptionUsageSummary,
    UnpricedModelUsage,
)
from preloop.schemas.pull_request_cost import Window
from preloop.schemas.gateway_usage import UsageBreakdown, GatewayTokenUsage
from preloop.services import key_reveal
from preloop.services.analytics_history import restrict_history_window
from preloop.services.gateway_accounting_check import run_accounting_checks
from preloop.services.gateway_usage_access import gateway_usage_scope
from preloop.services.ledger_backfill import (
    apply_ledger_backfill,
    load_unpriced_rows,
    parse_explorer_csv,
    plan_ledger_allocation,
)
from preloop.services.model_gateway_usage import (
    ModelGatewayUsageService,
    normalize_usage_period,
)
from preloop.services.usage_repricing import (
    PriceReview,
    StaleReviewError,
    reprice_gateway_usage,
)
from preloop.schemas.work_item_cost import WorkItemCostReport
from preloop.schemas.spend import (
    SpendAttentionResponse,
    SpendDimension,
    SpendGroupCount,
    SpendGroupsResponse,
    SpendRange,
    SpendSeriesResponse,
    SpendWindow,
    SpendWorkResponse,
)
from preloop.services import work_cost, work_item_cost
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.schemas.weekly_report_items import ReportKind, WeeklyReportItems
from preloop.plugins.base import get_plugin_manager

router = APIRouter(prefix="/cost", tags=["Cost Analytics"])


@router.get("/report-items", response_model=WeeklyReportItems)
def get_weekly_report_items(
    kind: ReportKind,
    account_id: UUID,
    start_date: datetime,
    end_date: datetime,
    user_id: UUID | None = None,
    model: str | None = None,
    agent: str | None = None,
    flow: str | None = None,
    status: str | None = None,
    item: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> WeeklyReportItems:
    """List the report's own collection in the authenticated account.

    The report plugin supplies the collector; core owns the console contract,
    permissions, account guard and bounded, exact UTC window.
    """
    account = get_account_or_404(db, current_user)
    if account.id != account_id:
        raise HTTPException(409, "Switch to the account this report belongs to")
    permission = (
        "view_approvals"
        if kind == "approvals"
        else "view_policies"
        if kind in {"first_seen", "policy_notices"}
        else "view_cost"
    )
    permissions = (
        ("view_policies", "view_device_fleet", "view_mcp_findings")
        if kind == "first_seen"
        else (permission,)
    )
    if not current_user.is_superuser and not any(
        user_holds_permission(db, current_user, name) for name in permissions
    ):
        raise HTTPException(403, f"Permission denied: {permission}")
    if user_id is not None and user_id != current_user.id:
        raise HTTPException(403, "Personal report links belong to their recipient")
    if (
        start_date.tzinfo is None
        or end_date.tzinfo is None
        or end_date - start_date != timedelta(days=7)
    ):
        raise HTTPException(422, "Use the report's exact seven-day UTC window")
    collector = get_plugin_manager().get_service("weekly_report_items")
    if collector is None:
        raise HTTPException(404, "Weekly report lists are not available")
    return WeeklyReportItems.model_validate(
        collector(
            db,
            account=account,
            current_user=current_user,
            kind=kind,
            start=start_date,
            end=end_date,
            user_id=user_id,
            model=model,
            agent=agent,
            flow=flow,
            status=status,
            item=item,
            offset=offset,
            limit=limit,
        )
    )


#: Hard cap for one synchronous reprice request. Keyset pagination keeps
#: memory flat, but a bound keeps one HTTP request from scanning unbounded
#: history — split longer backfills into consecutive calls.
REPRICE_MAX_WINDOW_DAYS = 92

#: Explore exports are one row per (day, model); even a year is tiny.
MAX_LEDGER_CSV_BYTES = 2 * 1024 * 1024

#: How many unpriced models the summary names for the banner. Capped so a
#: long tail of one-off aliases cannot bloat every cost-summary response;
#: the biggest token offenders sort first.
UNPRICED_MODELS_LIMIT = 10

#: Longest window one spend-chart request may cover. A year of day buckets is
#: 366 rows; the query runs on ix_api_usage_account_action_ts either way.
TIMESERIES_MAX_WINDOW_DAYS = 366

#: Hour buckets are capped tighter: 7 days is 168 rows.
TIMESERIES_MAX_HOURLY_WINDOW_DAYS = 7


def _price_catalog_info() -> Optional[PriceCatalogInfo]:
    """Return vendored price-catalog provenance for the staleness indicator."""
    try:
        from preloop.services.model_price_catalog import catalog_metadata

        meta = catalog_metadata()
        return PriceCatalogInfo(**meta) if meta else None
    except Exception:  # noqa: BLE001 - purely informational
        return None


@router.get("/timeseries", response_model=CostTimeseriesResponse)
@heavy_route
@require_permission("view_cost")
def get_cost_timeseries(
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    granularity: Literal["hour", "day", "week", "month"] = Query(
        "day", description="Bucket size; buckets start on UTC boundaries."
    ),
    include_subscription_fees: bool = False,
    runtime_principal_id: Optional[str] = Query(None),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> CostTimeseriesResponse:
    """Return gateway spend and requests per time bucket for the spend chart.

    Bounded to ``TIMESERIES_MAX_WINDOW_DAYS`` so one request never scans
    unbounded history.
    """
    account = get_account_or_404(db, current_user)
    start, end = normalize_usage_period(start_date, end_date)
    if end <= start:
        raise HTTPException(status_code=422, detail="end_date must be after start_date")
    if end - start > timedelta(days=TIMESERIES_MAX_WINDOW_DAYS):
        raise HTTPException(
            status_code=422,
            detail=f"Window exceeds {TIMESERIES_MAX_WINDOW_DAYS} days",
        )
    if granularity == "hour" and end - start > timedelta(
        days=TIMESERIES_MAX_HOURLY_WINDOW_DAYS
    ):
        raise HTTPException(
            status_code=422,
            detail=(f"Hourly window exceeds {TIMESERIES_MAX_HOURLY_WINDOW_DAYS} days"),
        )
    rows = crud_api_usage.get_gateway_usage_timeseries(
        db,
        account_id=str(account.id),
        start_date=start,
        end_date=end,
        runtime_principal_id=runtime_principal_id,
        granularity=granularity,
    )
    if include_subscription_fees and not runtime_principal_id:
        if granularity == "hour":
            raise HTTPException(422, "Subscription fees are accrued by day")
        lines = provider_subscription.fees_for_range(db, account.id, start, end)
        indexed = {row["date"]: {**row, "subscription_fees": 0.0} for row in rows}
        for day, amount in fees.buckets(lines, start, end, granularity).items():
            indexed.setdefault(day, {"date": day})["subscription_fees"] = amount
        rows = [indexed[day] for day in sorted(indexed)]
    return CostTimeseriesResponse(
        period_start=start,
        period_end=end,
        granularity=granularity,
        buckets=rows,
    )


CostProjection = Literal[
    "full",
    "headline",
    "comparison",
    "sections",
    "attribution",
    "subscription",
    "pricing",
]
CostResult = CostAnalyticsSummaryResponse | CostComparison | CostSections


def _cost_breakdowns(
    projection: CostProjection,
    include_breakdown: bool,
    breakdown: list[UsageBreakdown] | None,
) -> set[str]:
    """Resolve the default and explicit sections for both authorization and reads."""
    if projection == "full" and include_breakdown:
        if breakdown is None:
            return {"models", "flows", "sessions", "days", "tools", "imported"}
        return set(breakdown)
    if projection == "sections":
        selected: set[str] = set(breakdown or ())
        # The sections projection explicitly requests gateway groups. Imported
        # details additionally require include_breakdown, as on the full read.
        if not include_breakdown:
            selected.discard("imported")
        return selected
    return set()


@router.get("/summary", response_model=CostResult)
@heavy_route
@require_permission("view_cost")
def get_cost_summary(
    projection: CostProjection = "full",
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    runtime_principal_id: Optional[str] = Query(None),
    exclude_retries: bool = Query(
        False,
        description=(
            "Exclude rows marked as retries of an identical earlier request. "
            "Retries consume real provider tokens, so they count by default."
        ),
    ),
    include_breakdown: bool = Query(
        True,
        description="Include breakdowns; false returns totals and pricing context only.",
    ),
    breakdown: Optional[list[UsageBreakdown]] = Query(
        None,
        description="Optional breakdown selection. Repeat for multiple sections; omitted returns all. Ignored when include_breakdown=false.",
    ),
    session_limit: Optional[int] = Query(
        None,
        ge=1,
        le=200,
        description=(
            "Page the session breakdown: every model row of this many "
            "sessions, most recent first. Omitted keeps the historical 250 "
            "most recent rows. The first page also returns total_sessions."
        ),
    ),
    session_offset: int = Query(
        0, ge=0, description="Sessions to skip when session_limit is set."
    ),
    compare_start_date: Optional[datetime] = Query(
        None,
        description=(
            "Start of a comparison window. With compare_end_date, the "
            "response carries that window's totals in `previous`, so a page "
            "comparing two ranges needs one request instead of two."
        ),
    ),
    compare_end_date: Optional[datetime] = Query(
        None, description="End of the comparison window; see compare_start_date."
    ),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> CostResult:
    """Return the OSS cost overview using gateway usage and pricing metadata."""
    if (compare_start_date is None) != (compare_end_date is None):
        raise HTTPException(
            status_code=422,
            detail="compare_start_date and compare_end_date go together.",
        )
    account = get_account_or_404(db, current_user)
    if projection != "full" and compare_start_date is not None:
        raise HTTPException(
            status_code=422, detail="Comparison dates require the full projection."
        )
    if projection == "sections" and not breakdown:
        raise HTTPException(status_code=422, detail="Select at least one breakdown.")
    selected = _cost_breakdowns(projection, include_breakdown, breakdown)
    session_scope = gateway_usage_scope(
        db,
        account,
        current_user,
        include_sessions=projection == "attribution"
        or bool(selected & {"sessions", "imported", "tools"}),
    )
    summary = _cached_cost_summary(
        db,
        session_scope=session_scope,
        projection=projection,
        account=account,
        start_date=start_date,
        end_date=end_date,
        runtime_principal_id=runtime_principal_id,
        exclude_retries=exclude_retries,
        include_breakdown=include_breakdown,
        breakdown=breakdown,
        session_limit=session_limit,
        session_offset=session_offset,
    )
    if compare_start_date is not None and compare_end_date is not None:
        assert isinstance(summary, CostAnalyticsSummaryResponse)
        previous = _cached_cost_summary(
            db,
            account=account,
            start_date=compare_start_date,
            end_date=compare_end_date,
            runtime_principal_id=runtime_principal_id,
            exclude_retries=exclude_retries,
            include_breakdown=False,
            breakdown=None,
        )
        assert isinstance(previous, CostAnalyticsSummaryResponse)
        summary.previous = previous
    return summary


SUMMARY_CACHE_TTL_SECONDS = 60.0
# A window that ended before ``CLOSED_WINDOW_GRACE`` ago is closed: new gateway
# traffic cannot land in it, so its aggregates only change through a reprice,
# a ledger backfill or a usage import. Those writes bump the account's cost
# revision (``crud_account.bump_cost_revision``), which is part of every cache
# key, so the long TTL never serves numbers older than the last such write,
# on any worker or replica.
CLOSED_WINDOW_GRACE = timedelta(hours=1)
CLOSED_SUMMARY_CACHE_TTL_SECONDS = 6 * 60 * 60.0
_SUMMARY_CACHE_MAX_ENTRIES = 512
_SUMMARY_CACHE_LOCK = threading.Lock()
_SUMMARY_CACHE: dict[tuple[object, ...], tuple[float, Future[CostResult]]] = {}


def summary_cache_ttl(end: datetime, now: Optional[datetime] = None) -> float:
    """Return how long a cost aggregate for a window ending at ``end`` may live.

    Args:
        end: Timezone-aware end of the window.
        now: Current time, for tests; defaults to the wall clock.

    Returns:
        ``CLOSED_SUMMARY_CACHE_TTL_SECONDS`` for a closed window, otherwise
        ``SUMMARY_CACHE_TTL_SECONDS``.
    """
    now = now or datetime.now(timezone.utc)
    if end <= now - CLOSED_WINDOW_GRACE:
        return CLOSED_SUMMARY_CACHE_TTL_SECONDS
    return SUMMARY_CACHE_TTL_SECONDS


def _cached_cost_summary(
    db: Session,
    *,
    account: models.Account,
    start_date: Optional[datetime],
    end_date: Optional[datetime],
    runtime_principal_id: Optional[str],
    exclude_retries: bool,
    include_breakdown: bool,
    breakdown: Optional[list[UsageBreakdown]],
    session_limit: Optional[int] = None,
    session_offset: int = 0,
    projection: CostProjection = "full",
    session_scope: ModelSessionScope | None = None,
) -> CostResult:
    """Share exact-window aggregates, including concurrent reads.

    Open windows are shared for ``SUMMARY_CACHE_TTL_SECONDS``; closed windows
    for ``CLOSED_SUMMARY_CACHE_TTL_SECONDS`` (see ``summary_cache_ttl``).

    Authorization and current history policy run before every cache lookup.
    Return a copy so attaching a comparison cannot modify another response.
    Failed reads are never cached; the bounded cache is local to each worker.
    """
    start, end = normalize_usage_period(start_date, end_date)
    restricted_start, restricted_end = restrict_history_window(
        db, account=account, start_date=start, end_date=end
    )
    # Normalization supplies a lower bound even for an omitted start date.
    assert restricted_start is not None and restricted_end is not None
    start, end = restricted_start, restricted_end
    # Attribution has no reader-independent portion. Resolve names against
    # current ownership and ordinary work before grouping the ledger.
    if projection == "attribution":
        rows = crud_api_usage.get_cost_attribution(
            db,
            account_id=str(account.id),
            start_date=start,
            end_date=end,
            runtime_principal_id=runtime_principal_id,
            exclude_retries=exclude_retries,
            session_scope=session_scope,
        )
        return CostSections(
            period_start=start,
            period_end=end,
            total_sessions=None,
            attribution=[
                CostAttribution(**row, token_usage=GatewayTokenUsage.from_row(row))
                for row in rows
            ],
        )

    def for_reader(aggregate: CostResult) -> CostResult:
        """Attach current links only to this reader's copy of the aggregate."""
        result = aggregate.model_copy(deep=True)
        if not isinstance(result, CostSections):
            return result
        selected = _cost_breakdowns(projection, include_breakdown, breakdown)
        linked = selected & {"sessions", "tools"}
        if linked:
            page = ModelGatewayUsageService(db).get_account_breakdowns(
                account=account,
                start_date=result.period_start,
                end_date=result.period_end,
                runtime_principal_id=runtime_principal_id,
                include_breakdown=True,
                breakdowns=linked,
                session_limit=session_limit,
                session_offset=session_offset,
                session_scope=session_scope,
            )
            result.usage_by_session = page["usage_by_session"]
            result.total_sessions = page["total_sessions"]
            result.usage_by_tool = page["usage_by_tool"]
        if "imported" in selected and result.imported_usage:
            result.imported_usage.usage_by_conversation = [
                ImportedUsageByConversation(**row)
                for row in crud_api_usage.get_imported_usage_by_conversation(
                    db,
                    account_id=str(account.id),
                    start_date=result.period_start,
                    end_date=result.period_end,
                    runtime_principal_id=runtime_principal_id,
                    session_scope=session_scope,
                )
            ]
        return result

    named = projection == "sections" or (projection == "full" and include_breakdown)
    key = (
        str(account.id),
        json.dumps(account.meta_data or {}, sort_keys=True),
        start,
        end,
        runtime_principal_id,
        exclude_retries,
        include_breakdown,
        tuple(sorted(set(breakdown))) if breakdown is not None else None,
        session_limit,
        session_offset,
        projection,
        "session-links-v2",
        report_scope(db, account.id) if named else (),
    )
    ttl = summary_cache_ttl(end)
    now = time.monotonic()
    with _SUMMARY_CACHE_LOCK:
        cached = _SUMMARY_CACHE.get(key)
        if cached is not None and (not cached[1].done() or cached[0] > now):
            future = cached[1]
            owner = False
        else:
            future = Future()
            owner = True
            # Keep in-flight entries so readers can share them. If every slot
            # is busy, compute without caching rather than grow without bound.
            if len(_SUMMARY_CACHE) >= _SUMMARY_CACHE_MAX_ENTRIES:
                for old_key, (_, pending) in list(_SUMMARY_CACHE.items()):
                    if pending.done():
                        del _SUMMARY_CACHE[old_key]
                        break
            if len(_SUMMARY_CACHE) < _SUMMARY_CACHE_MAX_ENTRIES:
                _SUMMARY_CACHE[key] = (now + ttl, future)
    if not owner:
        return for_reader(future.result())
    try:
        result = _build_cost_summary(
            db,
            projection=projection,
            account=account,
            start_date=start,
            end_date=end,
            runtime_principal_id=runtime_principal_id,
            exclude_retries=exclude_retries,
            include_breakdown=include_breakdown,
            breakdown=breakdown,
            session_limit=session_limit,
            session_offset=session_offset,
        )
    except Exception as exc:
        with _SUMMARY_CACHE_LOCK:
            if _SUMMARY_CACHE.get(key, (0, None))[1] is future:
                del _SUMMARY_CACHE[key]
        future.set_exception(exc)
        raise
    with _SUMMARY_CACHE_LOCK:
        if _SUMMARY_CACHE.get(key, (0, None))[1] is future:
            _SUMMARY_CACHE[key] = (time.monotonic() + ttl, future)
    future.set_result(result)
    return for_reader(result)


def _build_cost_summary(
    db: Session,
    *,
    account: models.Account,
    start_date: Optional[datetime],
    end_date: Optional[datetime],
    runtime_principal_id: Optional[str],
    exclude_retries: bool,
    include_breakdown: bool,
    breakdown: Optional[list[UsageBreakdown]],
    session_limit: Optional[int] = None,
    session_offset: int = 0,
    projection: CostProjection = "full",
) -> CostResult:
    """Build only the shareable part of one history-restricted window."""
    # Ownership and late import links can change without a cost revision.
    # Keep session data out of both completed entries and pending futures.
    selected = _cost_breakdowns(projection, include_breakdown, breakdown)
    include_imported = "imported" in selected
    aggregates = selected & {"models", "flows", "days"}
    # The cache wrapper has already applied the account's history policy.
    assert start_date is not None and end_date is not None
    window = dict(period_start=start_date, period_end=end_date)
    filters: dict[str, Any] = dict(
        account_id=str(account.id),
        start_date=start_date,
        end_date=end_date,
        runtime_principal_id=runtime_principal_id,
        exclude_retries=exclude_retries,
    )
    service = ModelGatewayUsageService(db)
    if projection == "comparison":
        return CostComparison(
            **window, estimated_cost=crud_api_usage.get_cost_comparison(db, **filters)
        )
    result: CostSections
    if projection in ("full", "headline"):
        summary = service.get_account_summary(
            account=account,
            start_date=start_date,
            end_date=end_date,
            runtime_principal_id=runtime_principal_id,
            include_breakdown=include_breakdown and projection == "full",
            breakdowns=aggregates,
            exclude_retries=exclude_retries,
            session_limit=session_limit,
            session_offset=session_offset,
        )
        result = CostAnalyticsSummaryResponse.model_validate(summary.model_dump())
        result.total_cost = result.estimated_cost
        if not runtime_principal_id:
            result.subscription_fees = fees.summarize(
                provider_subscription.fees_for_range(
                    db, account.id, result.period_start, result.period_end
                )
            )
            result.total_cost = result.estimated_cost + result.subscription_fees.total
        if projection == "headline":
            result.has_imported_usage = crud_api_usage.has_imported_usage(
                db,
                account_id=str(account.id),
                start_date=summary.period_start,
                end_date=summary.period_end,
                runtime_principal_id=runtime_principal_id,
            )
            result.price_catalog = _price_catalog_info()
            return result
        start_date, end_date = summary.period_start, summary.period_end
    else:
        sections = (
            service.get_account_breakdowns(
                account=account,
                start_date=start_date,
                end_date=end_date,
                runtime_principal_id=runtime_principal_id,
                include_breakdown=True,
                breakdowns=aggregates,
                session_limit=session_limit,
                session_offset=session_offset,
            )
            if projection == "sections"
            else {}
        )
        result = CostSections(**window, **sections)
    # Imported and subscription workload remain separate from gateway spend.
    if projection == "full" or (projection == "sections" and include_imported):
        imported_totals = crud_api_usage.get_imported_usage_summary(
            db,
            account_id=str(account.id),
            start_date=start_date,
            end_date=end_date,
            runtime_principal_id=runtime_principal_id,
        )
        imported_usage = None
        if imported_totals["event_count"]:
            imported_usage = ImportedUsageSummary(
                event_count=imported_totals["event_count"],
                total_tokens=imported_totals["total_tokens"],
                imported_cost=imported_totals["imported_cost"],
                usage_by_model=[
                    ImportedUsageByModel(**row)
                    for row in crud_api_usage.get_imported_usage_by_model(
                        db,
                        account_id=str(account.id),
                        start_date=start_date,
                        end_date=end_date,
                        runtime_principal_id=runtime_principal_id,
                    )
                ]
                if include_imported
                else [],
            )
        result.imported_usage = imported_usage
    if projection in ("full", "subscription"):
        subscription_totals = crud_api_usage.get_subscription_usage_summary(
            db,
            account_id=str(account.id),
            start=start_date,
            end=end_date,
            runtime_principal_id=runtime_principal_id,
            exclude_retries=exclude_retries,
        )
        subscription_usage = None
        if subscription_totals["request_count"]:
            requests = subscription_totals["request_count"]
            covered = subscription_totals["coverage_rows"]
            subscription_usage = SubscriptionUsageSummary(
                request_count=requests,
                prompt_tokens=subscription_totals["prompt_tokens"],
                completion_tokens=subscription_totals["completion_tokens"],
                total_tokens=subscription_totals["total_tokens"],
                api_equivalent_cost=subscription_totals["api_equivalent_cost"],
                covered_requests=covered,
                coverage=covered / requests,
            )
        result.subscription_usage = subscription_usage
    if projection == "pricing" or (
        isinstance(result, CostAnalyticsSummaryResponse) and result.unpriced_requests
    ):
        result.unpriced_models = [
            UnpricedModelUsage(**row)
            for row in crud_api_usage.get_unpriced_model_breakdown(
                db,
                **filters,
                limit=UNPRICED_MODELS_LIMIT,
            )
        ]
    if projection in ("full", "pricing"):
        result.price_catalog = _price_catalog_info()
    return result


@router.get("/work-items", response_model=WorkItemCostReport)
@heavy_route
@require_permission("view_cost")
def get_work_item_costs(
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    limit: int = Query(50, ge=1, le=200, description="Groups per page."),
    offset: int = Query(0, ge=0, description="Groups to skip."),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> WorkItemCostReport:
    """Spend per issue and pull request, issues grouped with their pull requests.

    Counts every flow run and agentic session that worked on a work item,
    with the agents, flows, models and users that drove it.
    """
    account = get_account_or_404(db, current_user)
    start, end = normalize_usage_period(start_date, end_date)
    if end <= start:
        raise HTTPException(status_code=422, detail="end_date must be after start_date")
    restricted_start, restricted_end = restrict_history_window(
        db, account=account, start_date=start, end_date=end
    )
    assert restricted_start is not None and restricted_end is not None
    return work_item_cost.build_report(
        db,
        account_id=account.id,
        user=current_user,
        start=restricted_start,
        end=restricted_end,
        limit=limit,
        offset=offset,
    )


def _spend_window(
    db: Session,
    account: models.Account,
    range_: Optional[SpendRange],
    month: Optional[str],
    dates: Optional[tuple[datetime, datetime]] = None,
) -> SpendWindow:
    """Resolve the Spend window or answer 422 for a malformed selection."""
    if dates and (range_ or month):
        raise HTTPException(422, _ONE_PERIOD)
    try:
        return work_cost.resolve_window(
            db, account_id=str(account.id), range_=range_, month=month, dates=dates
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


_MONTH = Query(None, pattern=r"^\d{4}-\d{2}$", description="One month, YYYY-MM.")
_RANGE = Query(
    None,
    alias="range",
    description="period (the budget period, default), 24h, 7d, 30d or 1y.",
)


_ONE_PERIOD = "Choose one period or a start and end with time zones."


def _spend_dates(
    start: Optional[datetime] = Query(
        None, description="Start of exact dates, with a time zone. Needs `end`."
    ),
    end: Optional[datetime] = Query(
        None, description="Exclusive end of exact dates, at most 366 days on."
    ),
) -> Optional[tuple[datetime, datetime]]:
    """Read exact dates under the same rule as the pull request reads."""
    if start is None and end is None:
        return None
    if (
        start is None
        or end is None
        or not start.tzinfo
        or not end.tzinfo
        or end <= start
        or end - start > timedelta(days=366)
    ):
        raise HTTPException(422, _ONE_PERIOD)
    return start, end


@router.get("/spend/series", response_model=SpendSeriesResponse)
@heavy_route
@require_permission("view_cost")
def get_spend_series(
    response: Response,
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    dates: Optional[tuple[datetime, datetime]] = Depends(_spend_dates),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> SpendSeriesResponse:
    """Cumulative daily spend over the window against a matching limit.

    The limit line is the account-wide limit whose period is exactly the
    window; unlike limits are never added, and with none the response says so.
    """
    response.headers["Cache-Control"] = "private, no-store"
    account = get_account_or_404(db, current_user)
    window = _spend_window(db, account, range_, month, dates)
    series = work_cost.build_series(db, account_id=str(account.id), window=window)
    # A budget period can extend beyond today. The graph stops at the last
    # observed day, so only accrue fees through that same day.
    end = min(window.end, datetime.now(timezone.utc))
    lines = provider_subscription.fees_for_range(db, account.id, window.start, end)
    series.subscription_fees = fees.summarize(lines)
    series.total_cost = series.total + series.subscription_fees.total
    daily = fees.buckets(lines, window.start, end, "day")
    for point in series.points:
        if point.cumulative is not None:
            point.subscription_fees = daily.get(point.date, 0.0)
    return series


@router.get("/spend/groups", response_model=SpendGroupsResponse)
@heavy_route
@require_permission("view_cost")
def get_spend_groups(
    response: Response,
    dimension: SpendDimension = Query("person"),
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    dates: Optional[tuple[datetime, datetime]] = Depends(_spend_dates),
    search: Optional[str] = Query(None, max_length=200),
    sort: Literal["amount", "name"] = Query("amount"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> SpendGroupsResponse:
    """Spend per person, agent, flow or model, largest estimate first.

    Each usage id counts once. Unassigned usage is its own group so the
    groups add up to the total. Groups whose amount is unknown are not ranked.
    """
    response.headers["Cache-Control"] = "private, no-store"
    account = get_account_or_404(db, current_user)
    window = _spend_window(db, account, range_, month, dates)
    return work_cost.list_groups(
        db,
        session_scope=gateway_usage_scope(
            db, account, current_user, include_sessions=dimension == "agent"
        ),
        account_id=str(account.id),
        dimension=dimension,
        window=window,
        search=search,
        sort=sort,
        limit=limit,
        offset=offset,
    )


@router.get("/spend/groups/count", response_model=SpendGroupCount)
@heavy_route
@require_permission("view_cost")
def count_spend_groups(
    response: Response,
    dimension: SpendDimension = Query("person"),
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    dates: Optional[tuple[datetime, datetime]] = Depends(_spend_dates),
    search: Optional[str] = Query(None, max_length=200),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> SpendGroupCount:
    """Count the groups of a selection, independently of the page read."""
    response.headers["Cache-Control"] = "private, no-store"
    account = get_account_or_404(db, current_user)
    window = _spend_window(db, account, range_, month, dates)
    try:
        with console_read.bounded(db):
            return work_cost.count_groups(
                db,
                session_scope=gateway_usage_scope(
                    db, account, current_user, include_sessions=dimension == "agent"
                ),
                account_id=str(account.id),
                dimension=dimension,
                window=window,
                search=search,
            )
    except TimeoutError as exc:
        raise HTTPException(504, "Spend count timed out. Retry.") from exc


@router.get("/spend/work", response_model=SpendWorkResponse)
@heavy_route
@require_permission("view_cost")
def get_spend_work(
    response: Response,
    dimension: SpendDimension = Query("person"),
    key: Optional[str] = Query(
        None, max_length=255, description="Group id; omit for unassigned work."
    ),
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    dates: Optional[tuple[datetime, datetime]] = Depends(_spend_dates),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> SpendWorkResponse:
    """The runs, sessions and lone requests behind one group."""
    response.headers["Cache-Control"] = "private, no-store"
    account = get_account_or_404(db, current_user)
    window = _spend_window(db, account, range_, month, dates)
    return work_cost.list_work(
        db,
        session_scope=gateway_usage_scope(
            db, account, current_user, include_sessions=True
        ),
        account_id=str(account.id),
        dimension=dimension,
        key=key,
        window=window,
        limit=limit,
        offset=offset,
    )


@router.get("/spend/attention", response_model=SpendAttentionResponse)
@heavy_route
@require_permission("view_cost")
def get_spend_attention(
    response: Response,
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    dates: Optional[tuple[datetime, datetime]] = Depends(_spend_dates),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> SpendAttentionResponse:
    """Crossed budget thresholds and price gaps, as one notice."""
    response.headers["Cache-Control"] = "private, no-store"
    account = get_account_or_404(db, current_user)
    window = _spend_window(db, account, range_, month, dates)
    notice = work_cost.build_attention(db, account_id=str(account.id), window=window)
    if notice.price_gaps:
        from preloop.services.price_gap_access import may_set_prices

        notice.can_set_prices = may_set_prices(db, current_user)
    return notice


@router.get("/health", response_model=CostHealthResponse)
@require_permission("view_cost")
def get_cost_health(
    hours: int = Query(
        24,
        ge=1,
        le=168,
        description="Lookback window in hours (max 168 = 7 days).",
    ),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> CostHealthResponse:
    """Run the gateway accounting self-check over a lookback window.

    Verifies end-to-end that gateway traffic is recorded, streaming usage is
    captured, requests are priced, usage is provider-reported, and audit
    events are being written — so silent accounting breakage cannot go
    unnoticed.
    """
    account = get_account_or_404(db, current_user)
    account_id = str(account.id)
    key = (account_id, hours)
    now = time.monotonic()
    with _HEALTH_CACHE_LOCK:
        cached = _HEALTH_CACHE.get(key)
        generation = _HEALTH_GENERATION.get(account_id, 0)
    if cached is not None and cached[0] > now:
        return cached[1]
    result = CostHealthResponse(
        **run_accounting_checks(db, account_id=account_id, window_hours=hours)
    )
    with _HEALTH_CACHE_LOCK:
        # A reprice that finished while this ran made the result stale:
        # serve it once, but do not keep it for the next minute.
        if _HEALTH_GENERATION.get(account_id, 0) == generation:
            if len(_HEALTH_CACHE) >= _HEALTH_CACHE_MAX_ENTRIES:
                _HEALTH_CACHE.clear()
            _HEALTH_CACHE[key] = (now + HEALTH_CACHE_TTL_SECONDS, result)
    return result


# The accounting self-check reads a day (up to a week) of gateway and audit
# rows. It changes slowly and the Spend page asks it on every load, so each
# worker keeps an answer per (account, window) for a minute (#1583). A
# reprice drops the account's entries; nothing else the check reads is
# changed by a user action that expects to see it at once.
HEALTH_CACHE_TTL_SECONDS = 60.0
_HEALTH_CACHE_MAX_ENTRIES = 1024
_HEALTH_CACHE: dict[tuple[str, int], tuple[float, CostHealthResponse]] = {}
# Bumped by every reprice of the account, so a check that started before it
# is not stored after it.
_HEALTH_GENERATION: dict[str, int] = {}
_HEALTH_CACHE_LOCK = threading.Lock()


def invalidate_cost_reads(db: Session, account_id: str) -> None:
    """Expire cached cost reads for an account on every worker.

    Bumps the account's cost revision (part of each summary cache key, read
    fresh per request) and drops this worker's entries right away.
    """
    crud_account.bump_cost_revision(db, account_id=account_id, commit=True)
    _forget_cost_health(account_id)


def _forget_cost_health(account_id: str) -> None:
    """Drop summary and health entries for an account's plain string id.

    Removing in-flight summaries also prevents their old results from being
    stored after an OSS reprice or CSV reconciliation.
    """
    with _SUMMARY_CACHE_LOCK:
        for key in [key for key in _SUMMARY_CACHE if key[0] == account_id]:
            del _SUMMARY_CACHE[key]
    with _HEALTH_CACHE_LOCK:
        _HEALTH_GENERATION[account_id] = _HEALTH_GENERATION.get(account_id, 0) + 1
        for key in [key for key in _HEALTH_CACHE if key[0] == account_id]:
            del _HEALTH_CACHE[key]


@router.post("/reprice", response_model=RepriceResponse)
@require_permission("manage_budgets")
def reprice_account_gateway_usage(
    reprice_in: RepriceRequest,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> RepriceResponse:
    """Re-price historical gateway usage synchronously and report real counts.

    Unlike the billing plugin's ``/billing/cost/reprice`` (which dispatches
    windows over 7 days to a background worker and acknowledges with empty
    counters), this endpoint always scans in-request — keyset-paginated, so
    an operator backfilling weeks of history gets actual examined/updated
    numbers instead of an ambiguous async ack. Budget-spend buckets are never
    rewritten; provider-side actuals (``provider``/``reconciled``/
    ``imported``) and ``subscription`` rows are never touched.
    """
    return _reprice_usage(reprice_in, db, current_user)


@router.post(
    "/reprice/reviewed",
    response_model=RepriceResponse,
    dependencies=[Depends(console_rules.enabled)],
)
@require_permission("manage_budgets")
def reprice_reviewed_usage(
    request: Request,
    reprice_in: ReviewedRepriceRequest,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> RepriceResponse:
    """Preview historical estimates or apply the matching reviewed change."""
    key_reveal.require_person(request, current_user)
    return _reprice_usage(reprice_in, db, current_user)


def _reprice_usage(
    reprice_in: RepriceRequest, db: Session, current_user: models.User
) -> RepriceResponse:
    """Check authority, scan usage and record the result for both routes."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    account = get_account_or_404(db, current_user)
    label = account.organization_name
    actor = current_user.id
    window = reprice_in.end_date - reprice_in.start_date
    if window > timedelta(days=REPRICE_MAX_WINDOW_DAYS):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Window exceeds {REPRICE_MAX_WINDOW_DAYS} days; split the "
                "backfill into smaller ranges"
            ),
        )
    repricing_account_id = current_user.account_id
    token_args: dict[str, Any] = {
        "account_id": str(repricing_account_id),
        "start": reprice_in.start_date,
        "end": reprice_in.end_date,
        "only_unpriced": reprice_in.only_unpriced,
    }
    preview_token = work_cost.reprice_preview_token(db, **token_args)
    if (
        not reprice_in.reviewed
        and not reprice_in.dry_run
        and reprice_in.preview_token is not None
        and reprice_in.preview_token != preview_token
    ):
        raise HTTPException(status_code=409, detail="Review the change again.")
    # Authorization reads are complete. Release their transaction before the
    # catalog preflight performs provider I/O on detached credentials.
    review = None
    if reprice_in.reviewed:
        review = PriceReview(
            db,
            str(repricing_account_id),
            actor,
            preview_token,
            reprice_in.preview_token,
        )
    else:
        db.rollback()
    try:
        result = reprice_gateway_usage(
            db,
            account_id=repricing_account_id,
            start=reprice_in.start_date,
            end=reprice_in.end_date,
            only_unpriced=reprice_in.only_unpriced,
            dry_run=reprice_in.dry_run,
            review=review,
        )
    except StaleReviewError as exc:
        raise HTTPException(409, "Review the change again.") from exc
    if review:
        if not reprice_in.dry_run and preview_token != work_cost.reprice_preview_token(
            db, **token_args
        ):
            db.rollback()
            raise HTTPException(409, "Review the change again.")
        preview_token = review.digest.hexdigest()
        if not reprice_in.dry_run:
            from preloop.models.crud import crud_audit_log

            crud_audit_log.log_action(
                db,
                account_id=repricing_account_id,
                user_id=actor,
                action="price.reprice",
                resource_type="api_usage",
                status="success",
                details={
                    "from": reprice_in.start_date.isoformat(),
                    "until": reprice_in.end_date.isoformat(),
                    "only_unpriced": reprice_in.only_unpriced,
                    "updated": result.rows_updated,
                    "examined": result.rows_examined,
                    "skipped": result.rows_skipped,
                },
                commit=False,
            )
    if not reprice_in.dry_run:
        invalidate_cost_reads(db, str(repricing_account_id))
    return RepriceResponse(
        account_label=label,
        source_changes=review.changes if review else None,
        submitted_async=False,
        rows_examined=result.rows_examined,
        rows_updated=result.rows_updated,
        rows_skipped=result.rows_skipped,
        cost_before=result.cost_before,
        cost_after=result.cost_after,
        dry_run=result.dry_run,
        provider_lookup=result.provider_lookup,
        preview_token=preview_token if reprice_in.dry_run else None,
    )


@router.post("/ledger-backfill/csv", response_model=LedgerBackfillResponse)
@require_permission("manage_budgets")
async def backfill_from_provider_ledger_csv(
    file: UploadFile = File(
        ...,
        description=(
            "OpenRouter Activity -> Explore daily export "
            "(columns: date__day, model, total_usage)"
        ),
    ),
    provider: str = Form(default="openrouter"),
    start: Optional[date] = Form(
        default=None, description="First UTC day (inclusive); default: CSV min."
    ),
    end: Optional[date] = Form(
        default=None, description="Last UTC day (inclusive); default: CSV max."
    ),
    apply: bool = Form(
        default=False,
        description="Persist the allocation. Default is a dry run.",
    ),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> LedgerBackfillResponse:
    """Reconcile unpriced gateway rows against a provider daily-usage export.

    Distributes each (day x model) ledger total across this account's
    still-unpriced gateway rows for that day — pro-rata by tokens, equal
    split when the bucket recorded no tokens — and tags them
    ``cost_source='reconciled'`` so provider actuals never mix with catalog
    estimates. Only rows without a resolved cost are ever touched, which
    also makes re-running the same export idempotent. The export's "Other"
    bucket is reported as an unallocatable residual, never distributed.

    Defaults to a dry run that returns the full allocation plan; pass
    ``apply=true`` to persist it.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_budgets")
    )
    get_account_or_404(db, current_user)
    raw = await file.read(MAX_LEDGER_CSV_BYTES + 1)
    if len(raw) > MAX_LEDGER_CSV_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"CSV exceeds the {MAX_LEDGER_CSV_BYTES // (1024 * 1024)} MiB limit"
            ),
        )
    try:
        ledger = parse_explorer_csv(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ledger_days = [entry.day for entry in ledger.entries] + [
        day for day, _ in ledger.other_by_day
    ]
    if not ledger_days:
        raise HTTPException(
            status_code=422, detail="The export contains no usable ledger rows"
        )
    start = start or min(ledger_days)
    end = end or max(ledger_days)
    if end < start:
        raise HTTPException(status_code=422, detail="end must not be before start")

    entries = [entry for entry in ledger.entries if start <= entry.day <= end]
    other_residual = sum(usd for day, usd in ledger.other_by_day if start <= day <= end)
    rows = load_unpriced_rows(
        db,
        account_id=str(current_user.account_id),
        provider_name=provider.strip().lower(),
        start=start,
        end=end,
    )
    plan = plan_ledger_allocation(entries, rows)
    rows_updated = apply_ledger_backfill(db, plan) if apply else None
    if rows_updated:
        invalidate_cost_reads(db, str(current_user.account_id))

    return LedgerBackfillResponse(
        dry_run=not apply,
        provider=provider.strip().lower(),
        start=start,
        end=end,
        ledger_entries=len(entries),
        eligible_rows=len(rows),
        rows_to_reconcile=len(plan.allocations),
        total_allocated=round(
            sum(allocation.allocated_cost for allocation in plan.allocations), 12
        ),
        rows_updated=rows_updated,
        other_residual_usd=round(other_residual, 12),
        buckets=[
            LedgerBackfillBucket(
                day=bucket.day,
                family=bucket.family,
                ledger_total=bucket.ledger_total,
                row_count=bucket.row_count,
                allocated_total=bucket.allocated_total,
                ledger_models=list(bucket.ledger_models),
            )
            for bucket in plan.buckets
        ],
        unallocated_ledger=[
            LedgerBackfillResidual(day=day, family=family, amount_usd=usd)
            for day, family, usd in plan.unallocated_ledger
        ],
        unmatched_rows=[
            LedgerBackfillUnmatched(day=day, family=family, row_count=count)
            for day, family, count in plan.unmatched_rows
        ],
        skipped_csv_rows=ledger.skipped,
    )


def _pull_account(
    db: Session, user: models.User, response: Response, *, names: bool
) -> models.Account:
    """Check visibility before resolving any key or execution."""
    from preloop.services import work_selection

    response.headers["Cache-Control"] = "private, no-store"
    if not work_selection.holds_permission(db, user, "view_cost") or (
        names and not work_selection.holds_permission(db, user, "view_projects")
    ):
        raise HTTPException(403, "An admin can grant the required access.")
    return get_account_or_404(db, user)


def _pull_window(
    db: Session,
    account: models.Account,
    range_: SpendRange | None,
    month: str | None,
    start: datetime | None,
    end: datetime | None,
) -> Window:
    """Resolve the same half-open period on list, summary and detail."""
    if start or end:
        if (
            not start
            or not end
            or range_
            or month
            or not start.tzinfo
            or not end.tzinfo
            or end <= start
            or end - start > timedelta(days=366)
        ):
            raise HTTPException(422, _ONE_PERIOD)
        window = Window(start, end)
    else:
        period = _spend_window(db, account, range_, month)
        window = Window(period.start, period.end)
    return window


@router.get("/pull-requests")
@heavy_route
@require_permission("view_cost")
def pull_request_page(
    response: Response,
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    start: datetime | None = None,
    end: datetime | None = None,
    state: Literal["merged", "open", "closed"] | None = None,
    search: str = Query("", max_length=256),
    sort: Literal["amount", "merged_at"] = "amount",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    project_id: list[UUID] | None = Query(None),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Page period spend by pull request and reconcile it to Spend."""
    from preloop.services import pull_request_cost

    account = _pull_account(db, current_user, response, names=True)
    from preloop.models.crud import spend_groups

    window = _pull_window(db, account, range_, month, start, end)
    days = (
        {}
        if project_id is not None
        else spend_groups.daily_spend(
            db, account_id=str(account.id), start=window.start, end=window.end
        )
    )
    return pull_request_cost.rows(
        db,
        account.id,
        window,
        state=state,
        search=search,
        sort=sort,
        limit=limit,
        offset=offset,
        project_ids=project_id,
        period_total=sum(day["amount"] for day in days.values()),
    )


@router.get("/pull-requests/summary")
@heavy_route
@require_permission("view_cost")
def pull_request_summary(
    response: Response,
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    start: datetime | None = None,
    end: datetime | None = None,
    basis: Literal["merged", "spend"] = "merged",
    flow_id: UUID | None = None,
    project_id: list[UUID] | None = Query(None),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Return anonymous coverage and distribution statistics for one window."""
    from preloop.services import pull_request_cost

    account = _pull_account(db, current_user, response, names=False)
    window = _pull_window(db, account, range_, month, start, end)
    return pull_request_cost.summary(
        db, account.id, window, basis=basis, flow_id=flow_id, project_ids=project_id
    )


@router.get("/pull-request")
@heavy_route
@require_permission("view_cost")
def pull_request_detail(
    response: Response,
    key: str | None = Query(None, max_length=1000),
    run: UUID | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    range_: Optional[SpendRange] = _RANGE,
    month: Optional[str] = _MONTH,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Resolve a pull request by canonical key or contributing run."""
    from preloop.services import pull_request_cost

    account = _pull_account(db, current_user, response, names=True)
    if bool(key) == bool(run):
        raise HTTPException(422, "Supply one key or run.")
    period = (
        _pull_window(db, account, range_, month, start, end)
        if range_ or month or start or end
        else None
    )
    result = pull_request_cost.one(
        db,
        account.id,
        key=key,
        run_id=run,
        window=period,
    )
    if not result:
        raise HTTPException(404, "No pull request found.")
    return result

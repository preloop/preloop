"""Reporting service for model gateway usage."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from preloop.models.crud import (
    crud_account,
    crud_api_usage,
    crud_gateway_usage_search_document,
    crud_managed_agent,
)
from preloop.models.crud.api_usage import ModelSessionScope, zero_cost
from preloop.models.crud.console_inbox_usage import zero_price_item_id
from preloop.models.crud.gateway_usage_search_document import without_model_charges
from preloop.models.models.account import Account
from preloop.models.models.ai_model import AIModel
from preloop.models.models.flow import Flow
from preloop.schemas.ai_model import (
    AIModelAliasFailure,
    AIModelGatewayUsageSummaryResponse,
    AIModelGatewayUsageSearchResponse,
    AIModelInteraction,
    AIModelUsageDay,
    AIModelUsageSession,
)
from preloop.schemas.gateway_usage import (
    AccountUsageByModel,
    AccountGatewayUsageSearchResponse,
    AccountGatewayUsageSummaryResponse,
    AccountRateLimitReportResponse,
    FlowGatewayUsageSummaryResponse,
    GatewayBudgetSummary,
    GatewayTokenUsage,
    GatewayUsageByAgent,
    GatewayUsageByDay,
    GatewayUsageByExecution,
    GatewayUsageByFlow,
    GatewayUsageByModel,
    GatewayUsageBySession,
    GatewayUsageSearchResultItem,
    RateLimitByModel,
    RateLimitBySession,
    RateLimitSnapshotItem,
    RateLimitTotals,
)
from preloop.services.analytics_history import restrict_history_window
from preloop.services.tool_usage_stats import ToolUsageStatsService
from sqlalchemy.orm import Session

#: Window every usage report falls back to when the caller names no dates.
DEFAULT_USAGE_WINDOW_DAYS = 30
#: Model detail lists (interactions, runtime sessions) when the caller names
#: no dates. Shorter than the shared 30-day reports: those two reads used to
#: walk every request of a busy model (#1688).
MODEL_DETAIL_WINDOW_DAYS = 7


def normalize_usage_period(
    start_date: Optional[datetime], end_date: Optional[datetime]
) -> tuple[datetime, datetime]:
    """Return the reporting window, defaulting to the last 30 days in UTC.

    Shared so every usage answer for the same page covers the same period:
    the batch overview and the per-model detail summary must not disagree
    about what "this window" means.

    Args:
        start_date: Requested lower bound, naive values read as UTC.
        end_date: Requested upper bound, naive values read as UTC.

    Returns:
        Timezone-aware ``(start_date, end_date)``.
    """
    if end_date is None:
        end_date = datetime.now(timezone.utc)
    elif end_date.tzinfo is None:
        end_date = end_date.replace(tzinfo=timezone.utc)

    if start_date is None:
        start_date = end_date - timedelta(days=DEFAULT_USAGE_WINDOW_DAYS)
    elif start_date.tzinfo is None:
        start_date = start_date.replace(tzinfo=timezone.utc)

    return start_date, end_date


def model_detail_window(
    start_date: Optional[datetime], end_date: Optional[datetime]
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Default an omitted model-detail window to the last 7 days.

    An explicit window is returned unchanged so a caller that asks for 30
    days still gets 30 days. Only the "no dates at all" case is filled in.
    The summary uses the same default as the two lists: the console's
    All time option sends no dates, and the three cards have to cover one
    window (#1688).

    Args:
        start_date: Requested lower bound, or None.
        end_date: Requested upper bound, or None.

    Returns:
        ``(start_date, end_date)``, with both set when neither was.
    """
    if start_date is None and end_date is None:
        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(days=MODEL_DETAIL_WINDOW_DAYS)
    return start_date, end_date


def _latest_failure(
    usage_groups: List[Dict[str, Any]],
) -> tuple[Optional[datetime], Optional[str], int]:
    """Reduce per-alias usage groups to one model's newest failure.

    ``get_gateway_usage_by_model`` groups by (model, alias, provider), so a
    model called under two aliases comes back as two rows.

    Args:
        usage_groups: Grouped rows for a single model.

    Returns:
        ``(last_failure_at, alias it was recorded under, failures since the
        caller's moment summed over the aliases)``.
    """
    last_failure_at: Optional[datetime] = None
    last_failure_alias: Optional[str] = None
    failures_since = 0
    for row in usage_groups:
        failures_since += row.get("failed_request_count_since") or 0
        moment = row.get("last_failure_at")
        if moment is not None and (last_failure_at is None or moment > last_failure_at):
            last_failure_at = moment
            last_failure_alias = row.get("model_alias") or row.get("provider_name")
    return last_failure_at, last_failure_alias, failures_since


def _alias_failures(
    usage_groups: List[Dict[str, Any]],
    *,
    asked_since: bool,
) -> List[AIModelAliasFailure]:
    """Build the per-alias list the inbox keys, from the same groups.

    Shared by the Models overview and the per-model summary so the two
    pages cannot disagree about which aliases failed.

    Args:
        usage_groups: Grouped rows for a single model.
        asked_since: Whether the caller asked for failed_requests_since.

    Returns:
        One ``AIModelAliasFailure`` per inbox key, newest failure first.
    """
    groups: Dict[str, Dict[str, Any]] = {}
    for row in usage_groups:
        last_failure_at = row.get("last_failure_at")
        failed_requests = row.get("failed_request_count") or 0
        if last_failure_at is None or not failed_requests:
            continue
        alias = row.get("model_alias") or row.get("provider_name") or "Unknown model"
        existing = groups.get(alias)
        if existing is None:
            groups[alias] = {
                "alias": alias,
                "last_failure_at": last_failure_at,
                "failed_requests": failed_requests,
                "failed_request_count_since": row.get("failed_request_count_since")
                or 0,
            }
            continue
        existing["failed_requests"] += failed_requests
        existing["failed_request_count_since"] += (
            row.get("failed_request_count_since") or 0
        )
        if last_failure_at > existing["last_failure_at"]:
            existing["last_failure_at"] = last_failure_at
    return [
        AIModelAliasFailure(
            alias=group["alias"],
            last_failure_at=group["last_failure_at"],
            failed_requests=group["failed_requests"],
            failed_requests_since=(
                group["failed_request_count_since"] if asked_since else None
            ),
        )
        for group in sorted(
            groups.values(),
            key=lambda item: item["last_failure_at"],
            reverse=True,
        )
    ]


_WS_OVERRIDE_SOURCES = frozenset({"model", "account", "global"})


def _str_or_none(value: Any) -> Optional[str]:
    """Return ``value`` when it is a non-empty string, else ``None``."""
    return value if isinstance(value, str) and value else None


def _model_usage(row: dict[str, Any], allowed: bool) -> dict[str, Any]:
    """Project one model group without changing the source record."""
    return {
        **row,
        "cost_withheld": not allowed,
        "estimated_cost": row.get("estimated_cost")
        if allowed and row.get("cost_is_known") is not False
        else None,
    }


def _model_interaction_metadata(meta: dict[str, Any]) -> dict[str, Any]:
    """Keep tariffs, budget decisions and provenance without recorded charges."""
    filtered: dict[str, Any] = without_model_charges(meta)
    snapshot = meta.get("pricing_snapshot")
    if isinstance(snapshot, dict):
        filtered["pricing_snapshot"] = without_model_charges(snapshot)
    budget = meta.get("budget")
    if isinstance(budget, dict):
        filtered["budget"] = {
            key: budget[key]
            for key in (
                "pricing_available",
                "soft_limit_exceeded",
                "hard_limit_exceeded",
                "enforcement_reason",
            )
            if key in budget
        }
    return filtered


def _model_interaction(item: dict[str, Any], allowed: bool) -> AIModelInteraction:
    """Retain the same interaction and transport details as the account search."""
    row = _model_usage(item, allowed)
    meta = row.get("meta_data") or {}
    if not allowed:
        row["meta_data"] = _model_interaction_metadata(meta)
    return AIModelInteraction(
        **row,
        token_usage=GatewayTokenUsage.from_row(row),
        transport=_str_or_none(meta.get("transport")),
        ws_mode=_str_or_none(meta.get("ws_mode")),
        ws_override_source=(
            meta.get("ws_override_source")
            if meta.get("ws_override_source") in _WS_OVERRIDE_SOURCES
            else None
        ),
    )


class ModelGatewayUsageService:
    """Build product-facing summaries from gateway usage facts."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_account_summary(
        self,
        *,
        account: Account,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        runtime_principal_id: Optional[str] = None,
        include_breakdown: bool = True,
        exclude_retries: bool = False,
        breakdowns: Optional[set[str]] = None,
        session_limit: Optional[int] = None,
        session_offset: int = 0,
        session_scope: ModelSessionScope | None = None,
        attributed_flows_only: bool = False,
        defer_agent_estimates: bool = False,
    ) -> AccountGatewayUsageSummaryResponse:
        """Totals and the selected breakdowns of the account's gateway usage.

        ``session_limit`` pages the session breakdown by session (every model
        slice of ``session_limit`` sessions from ``session_offset``) and fills
        ``total_sessions`` on the first page. Without it the breakdown keeps
        its historical 250 most recent slices. Session visibility applies
        only to this breakdown and its count, leaving ledger totals intact.
        """
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db, account=account, start_date=start_date, end_date=end_date
        )
        totals = crud_api_usage.get_gateway_usage_summary(
            self.db,
            account_id=str(account.id),
            start_date=start_date,
            end_date=end_date,
            runtime_principal_id=runtime_principal_id,
            exclude_retries=exclude_retries,
        )
        budget_cfg = self._normalize_budget_config(
            (account.meta_data or {}).get("model_gateway_budget")
        )
        budget = GatewayBudgetSummary(
            monthly_limit_usd=budget_cfg["monthly_usd_limit"],
            soft_limit_usd=budget_cfg["soft_limit_usd"],
            current_spend_usd=totals["estimated_cost"],
            soft_limit_exceeded=(
                budget_cfg["soft_limit_usd"] is not None
                and totals["estimated_cost"] > budget_cfg["soft_limit_usd"]
            ),
            hard_limit_exceeded=(
                budget_cfg["monthly_usd_limit"] is not None
                and totals["estimated_cost"] > budget_cfg["monthly_usd_limit"]
            ),
        )

        return AccountGatewayUsageSummaryResponse(
            period_start=start_date,
            period_end=end_date,
            total_requests=totals["request_count"],
            successful_requests=totals["success_count"],
            failed_requests=totals["error_count"],
            token_usage=GatewayTokenUsage.from_row(totals),
            estimated_cost=totals["estimated_cost"],
            unpriced_requests=totals.get("unpriced_requests", 0),
            unpriced_tokens=totals.get("unpriced_tokens", 0),
            budget=budget,
            **self.get_account_breakdowns(
                account=account,
                start_date=start_date,
                end_date=end_date,
                runtime_principal_id=runtime_principal_id,
                include_breakdown=include_breakdown,
                breakdowns=breakdowns,
                session_limit=session_limit,
                session_offset=session_offset,
                session_scope=session_scope,
                attributed_flows_only=attributed_flows_only,
                defer_agent_estimates=defer_agent_estimates,
            ),
        )

    def get_account_breakdowns(
        self,
        *,
        account: Account,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str],
        include_breakdown: bool,
        breakdowns: Optional[set[str]],
        session_limit: Optional[int],
        session_offset: int,
        session_scope: ModelSessionScope | None = None,
        attributed_flows_only: bool = False,
        defer_agent_estimates: bool = False,
    ) -> dict[str, Any]:
        """Read selected groups for an already history-restricted window."""
        # None preserves the historical full response. An explicit selection
        # runs only the requested aggregates; lightweight readers run none.
        selected = (
            (
                {"models", "flows", "sessions", "tools", "days"}
                if breakdowns is None
                else breakdowns
            )
            if include_breakdown
            else set()
        )
        if "models" in selected:
            usage_by_model = crud_api_usage.get_gateway_usage_by_model(
                self.db,
                account_id=str(account.id),
                start_date=start_date,
                end_date=end_date,
                runtime_principal_id=runtime_principal_id,
            )
        else:
            usage_by_model = []
        if "flows" in selected:
            usage_by_flow = crud_api_usage.get_gateway_usage_by_flow(
                self.db,
                account_id=str(account.id),
                start_date=start_date,
                end_date=end_date,
                runtime_principal_id=runtime_principal_id,
                attributed_flows_only=attributed_flows_only,
                # These are full per-flow totals for Cost and Inventory,
                # including flows outside the recent-session/top-flow lists.
                limit=None,
            )
        else:
            usage_by_flow = []
        usage_by_session = []
        first_page = (
            "sessions" in selected and session_limit is not None and session_offset == 0
        )
        total_sessions: Optional[int] = 0 if first_page else None
        if "sessions" in selected and (session_scope is None or session_scope.allowed):
            session_filters: dict[str, Any] = {
                "account_id": str(account.id),
                "start_date": start_date,
                "end_date": end_date,
                "runtime_principal_id": runtime_principal_id,
                "session_scope": session_scope,
            }
            # Unpaged reads keep the historical cap on recent model slices.
            usage_by_session = crud_api_usage.get_gateway_usage_by_session(
                self.db,
                limit=session_limit if session_limit is not None else 250,
                session_offset=session_offset if session_limit is not None else None,
                **session_filters,
            )
            # Counted once per filter: later pages keep the first answer.
            if first_page:
                total_sessions = crud_api_usage.count_gateway_sessions(
                    self.db, **session_filters
                )
        tool_invocations_truncated = None
        if "tools" in selected:
            # A named invocation can identify a session's execution principal.
            # Keep account-wide totals independent of that detail.
            usage_by_tool = ToolUsageStatsService(self.db).get_account_usage_by_tool(
                account_id=str(account.id),
                start_date=start_date,
                end_date=end_date,
                include_agents=session_scope is None or session_scope.allowed,
                owner_user_id=session_scope.owner_user_id if session_scope else None,
            )
        elif "tool_invocations" in selected:
            usage_by_tool, tool_invocations_truncated = ToolUsageStatsService(
                self.db
            ).get_account_tool_invocations(
                account_id=str(account.id),
                start_date=start_date,
                end_date=end_date,
            )
        else:
            usage_by_tool = []
        # Opt-in and account-wide: a per-principal filter has no agent split.
        if "agents" in selected and runtime_principal_id is None:
            usage_by_agent = [
                GatewayUsageByAgent(
                    agent_id=row["agent_id"],
                    session_count=row["session_count"],
                    request_count=row["total_requests"],
                    successful_requests=row["successful_requests"],
                    failed_requests=row["failed_requests"],
                    token_usage=GatewayTokenUsage.from_row(row),
                    estimated_cost=row["estimated_cost"],
                    last_request_at=row["last_request_at"],
                    subscription_usage=row["subscription_usage"],
                    deferred_subscription_requests=row.get(
                        "deferred_subscription_requests"
                    ),
                )
                for row in crud_managed_agent.get_usage_by_agent_for_account(
                    self.db,
                    account_id=str(account.id),
                    start_date=start_date,
                    end_date=end_date,
                    include_latest_model=False,
                    defer_agent_estimates=defer_agent_estimates,
                )
            ]
        else:
            usage_by_agent = []
        if "days" in selected:
            requests_by_day = crud_api_usage.get_gateway_usage_timeseries(
                self.db,
                account_id=str(account.id),
                start_date=start_date,
                end_date=end_date,
                runtime_principal_id=runtime_principal_id,
            )
        else:
            requests_by_day = []

        return dict(
            requests_by_day=[GatewayUsageByDay(**row) for row in requests_by_day],
            usage_by_model=[
                self._account_model_row_to_schema(row) for row in usage_by_model
            ],
            usage_by_flow=[self._flow_row_to_schema(row) for row in usage_by_flow],
            usage_by_session=[
                self._session_row_to_schema(row) for row in usage_by_session
            ],
            total_sessions=total_sessions,
            usage_by_tool=usage_by_tool,
            tool_invocations_truncated=tool_invocations_truncated,
            usage_by_agent=usage_by_agent,
        )

    def get_flow_summary(
        self,
        *,
        account: Account,
        flow: Flow,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> FlowGatewayUsageSummaryResponse:
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db, account=account, start_date=start_date, end_date=end_date
        )
        totals = crud_api_usage.get_gateway_usage_summary(
            self.db,
            account_id=str(account.id),
            flow_id=str(flow.id),
            start_date=start_date,
            end_date=end_date,
        )
        usage_by_model = crud_api_usage.get_gateway_usage_by_model(
            self.db,
            account_id=str(account.id),
            flow_id=str(flow.id),
            start_date=start_date,
            end_date=end_date,
        )
        usage_by_execution = crud_api_usage.get_gateway_usage_by_execution(
            self.db,
            account_id=str(account.id),
            flow_id=str(flow.id),
            start_date=start_date,
            end_date=end_date,
        )
        budget_cfg = self._normalize_budget_config(
            (flow.agent_config or {}).get("model_gateway_budget")
        )
        budget = GatewayBudgetSummary(
            monthly_limit_usd=budget_cfg["monthly_usd_limit"],
            soft_limit_usd=budget_cfg["soft_limit_usd"],
            current_spend_usd=totals["estimated_cost"],
            soft_limit_exceeded=(
                budget_cfg["soft_limit_usd"] is not None
                and totals["estimated_cost"] > budget_cfg["soft_limit_usd"]
            ),
            hard_limit_exceeded=(
                budget_cfg["monthly_usd_limit"] is not None
                and totals["estimated_cost"] > budget_cfg["monthly_usd_limit"]
            ),
        )

        return FlowGatewayUsageSummaryResponse(
            flow_id=str(flow.id),
            flow_name=flow.name,
            period_start=start_date,
            period_end=end_date,
            total_requests=totals["request_count"],
            successful_requests=totals["success_count"],
            failed_requests=totals["error_count"],
            token_usage=GatewayTokenUsage.from_row(totals),
            estimated_cost=totals["estimated_cost"],
            budget=budget,
            usage_by_model=[self._model_row_to_schema(row) for row in usage_by_model],
            usage_by_execution=[
                GatewayUsageByExecution(
                    flow_execution_id=row["flow_execution_id"],
                    request_count=row["request_count"],
                    token_usage=GatewayTokenUsage.from_row(row),
                    estimated_cost=row["estimated_cost"],
                    last_request_at=row["last_request_at"],
                )
                for row in usage_by_execution
            ],
        )

    def get_ai_model_summary(
        self,
        *,
        ai_model: AIModel,
        can_view_cost: bool,
        session_scope: ModelSessionScope | None = None,
        account_id: Optional[UUID | str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        failed_since: Optional[datetime] = None,
    ) -> AIModelGatewayUsageSummaryResponse:
        """Return gateway usage totals for one durable AI model.

        Args:
            ai_model: The model to report on.
            can_view_cost: Effective permission for this membership and account.
            session_scope: Which linked sessions may contribute detail rows.
            account_id: Requesting account for usage of a shared built-in.
            start_date: Inclusive lower bound, naive values read as UTC.
            end_date: Exclusive upper bound, naive values read as UTC.
            failed_since: When set, ``failed_requests_since`` counts the
                failures newer than this moment. The console asks for the
                moment an operator marked the model fixed.

        Returns:
            The model's totals for the window, plus when it last failed and
            under which alias, which is what the console fingerprints a
            dismissed "needs attention" item with.
        """
        account_id = account_id if account_id is not None else ai_model.account_id
        account = crud_account.get(self.db, id=account_id)
        if account is None:
            raise ValueError("Account not found")
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db, account=account, start_date=start_date, end_date=end_date
        )
        totals = crud_api_usage.get_gateway_usage_summary(
            self.db,
            account_id=str(account_id),
            ai_model_id=str(ai_model.id),
            require_complete_cost=True,
            start_date=start_date,
            end_date=end_date,
        )
        usage_by_session = []
        if session_scope is None or session_scope.allowed:
            usage_by_session = crud_api_usage.get_gateway_usage_by_session(
                self.db,
                account_id=str(account_id),
                ai_model_id=str(ai_model.id),
                require_complete_cost=True,
                start_date=start_date,
                end_date=end_date,
                session_scope=session_scope,
            )
        requests_by_day = crud_api_usage.get_gateway_usage_timeseries(
            self.db,
            account_id=str(account_id),
            ai_model_id=str(ai_model.id),
            require_complete_cost=True,
            start_date=start_date,
            end_date=end_date,
        )
        # The same grouped aggregate the Models page runs for the whole fleet,
        # scoped to this one model, so the detail page fingerprints failures
        # exactly as the list does instead of inventing a second rule.
        failure_groups = crud_api_usage.get_gateway_usage_by_model(
            self.db,
            account_id=str(account_id),
            ai_model_ids=[str(ai_model.id)],
            start_date=start_date,
            end_date=end_date,
            failed_since=(
                {str(ai_model.id): failed_since} if failed_since is not None else None
            ),
            limit=None,
        )
        last_failure_at, last_failure_alias, failures_since = _latest_failure(
            failure_groups
        )
        model_id = str(ai_model.id)
        covered = (
            crud_api_usage.covered_models(
                self.db,
                account_id=str(account_id),
                ai_model_ids=[model_id],
                start_date=start_date,
                end_date=end_date,
            ).get(model_id, False)
            if can_view_cost
            else False
        )
        return AIModelGatewayUsageSummaryResponse(
            ai_model_id=str(ai_model.id),
            model_name=ai_model.name,
            provider_name=ai_model.provider_name,
            model_identifier=ai_model.model_identifier,
            period_start=start_date,
            period_end=end_date,
            total_requests=totals["request_count"],
            successful_requests=totals["success_count"],
            failed_requests=totals["error_count"],
            last_failure_at=last_failure_at,
            last_failure_alias=last_failure_alias,
            failed_requests_since=(
                failures_since if failed_since is not None else None
            ),
            alias_failures=_alias_failures(
                failure_groups, asked_since=failed_since is not None
            ),
            token_usage=GatewayTokenUsage.from_row(totals),
            unpriced_requests=totals.get("unpriced_requests", 0),
            cost_withheld=not can_view_cost,
            estimated_cost=totals.get("estimated_cost") if can_view_cost else None,
            zero_cost=zero_cost(covered),
            unpriced_request_count=totals.get("unpriced_requests", 0),
            requests_by_day=[
                AIModelUsageDay.model_validate(_model_usage(row, can_view_cost))
                for row in requests_by_day
            ],
            usage_by_session=[
                AIModelUsageSession(
                    **_model_usage(row, can_view_cost),
                    token_usage=GatewayTokenUsage.from_row(row),
                )
                for row in usage_by_session
            ],
        )

    def get_api_key_summary(
        self,
        *,
        api_key: Any,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> Any:
        """Return gateway usage totals for one API key."""
        account = crud_account.get(self.db, id=api_key.account_id)
        if account is None:
            raise ValueError("Account not found")
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db, account=account, start_date=start_date, end_date=end_date
        )
        totals = crud_api_usage.get_gateway_usage_summary(
            self.db,
            account_id=str(api_key.account_id),
            api_key_id=str(api_key.id),
            start_date=start_date,
            end_date=end_date,
        )
        usage_by_model = crud_api_usage.get_gateway_usage_by_model(
            self.db,
            account_id=str(api_key.account_id),
            api_key_id=str(api_key.id),
            start_date=start_date,
            end_date=end_date,
        )
        usage_by_session = crud_api_usage.get_gateway_usage_by_session(
            self.db,
            account_id=str(api_key.account_id),
            api_key_id=str(api_key.id),
            start_date=start_date,
            end_date=end_date,
        )
        requests_by_day = crud_api_usage.get_gateway_usage_timeseries(
            self.db,
            account_id=str(api_key.account_id),
            api_key_id=str(api_key.id),
            start_date=start_date,
            end_date=end_date,
        )

        from preloop.schemas.gateway_usage import ApiKeyGatewayUsageSummaryResponse

        return ApiKeyGatewayUsageSummaryResponse(
            api_key_id=str(api_key.id),
            period_start=start_date,
            period_end=end_date,
            total_requests=totals["request_count"],
            successful_requests=totals["success_count"],
            failed_requests=totals["error_count"],
            token_usage=GatewayTokenUsage.from_row(totals),
            estimated_cost=totals["estimated_cost"],
            requests_by_day=[GatewayUsageByDay(**row) for row in requests_by_day],
            usage_by_model=[self._model_row_to_schema(row) for row in usage_by_model],
            usage_by_session=[
                self._session_row_to_schema(row) for row in usage_by_session
            ],
        )

    def search_account_interactions(
        self,
        *,
        account: Account,
        query: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        ai_model_id: Optional[str] = None,
        provider_name: Optional[str] = None,
        model_alias: Optional[str] = None,
        flow_id: Optional[str] = None,
        runtime_session_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        session_source_type: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_total: bool = True,
        result: Optional[str] = None,
        model_cost_visible: bool | None = None,
        session_scope: ModelSessionScope | None = None,
    ) -> AccountGatewayUsageSearchResponse:
        """Search or list indexed gateway interactions for one account."""
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db, account=account, start_date=start_date, end_date=end_date
        )
        # A model page with no text query only needs the newest page. Counting
        # every indexed document in the window hash-joins the search corpus
        # (#1688).
        bounded_model_page = (
            limit > 0
            and bool(ai_model_id)
            and not any(
                (
                    query,
                    result,
                    runtime_session_id,
                    session_source_type,
                    provider_name,
                    model_alias,
                    flow_id,
                    runtime_principal_id,
                    api_key_id,
                )
            )
        )
        if bounded_model_page:
            results = crud_gateway_usage_search_document.list_model_interaction_page(
                self.db,
                account_id=str(account.id),
                withhold_cost=model_cost_visible is False,
                session_scope=session_scope,
                ai_model_id=str(ai_model_id),
                start_date=start_date,
                end_date=end_date,
                limit=limit,
                offset=offset,
            )
        else:
            results = crud_gateway_usage_search_document.search_account_documents(
                self.db,
                account_id=str(account.id),
                withhold_cost=model_cost_visible is False,
                session_scope=session_scope,
                start_date=start_date,
                end_date=end_date,
                query=query,
                ai_model_id=ai_model_id,
                provider_name=provider_name,
                model_alias=model_alias,
                flow_id=flow_id,
                runtime_session_id=runtime_session_id,
                runtime_principal_id=runtime_principal_id,
                api_key_id=api_key_id,
                session_source_type=session_source_type,
                limit=limit,
                offset=offset,
                include_total=include_total,
                result=result,
            )
        page = dict(
            period_start=start_date,
            period_end=end_date,
            query=query,
            total=results["total"],
            has_more=results.get("has_more", False),
            limit=limit,
            offset=offset,
        )
        if model_cost_visible is not None:
            return AIModelGatewayUsageSearchResponse(
                **page,
                cost_withheld=not model_cost_visible,
                items=[
                    _model_interaction(item, model_cost_visible)
                    for item in results["items"]
                ],
            )
        return AccountGatewayUsageSearchResponse(
            **page,
            items=[self._search_row_to_schema(item) for item in results["items"]],
        )

    def get_account_rate_limit_report(
        self,
        *,
        account: Account,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        runtime_principal_id: Optional[str] = None,
        include_breakdown: bool = True,
    ) -> AccountRateLimitReportResponse:
        """Build the account rate-limit telemetry and headroom report (#136).

        Aggregates observed upstream 429s (count, provider-advised blocked
        time, subtype split, per-model and per-session breakdowns) over the
        window, plus the most recent rate-limit header snapshot per
        provider/model as observed on real upstream responses. Snapshots are
        not window-filtered: the latest observation is the headroom signal
        regardless of when it happened, and it carries its own timestamp.

        Args:
            account: The account whose gateway traffic is reported.
            start_date: Inclusive window start; defaults to 30 days back.
            end_date: Exclusive window end; defaults to now.
            runtime_principal_id: Restrict the 429 aggregation to one
                principal (snapshots stay account-wide).
            include_breakdown: Include model, session and headroom details.

        Returns:
            The report response.
        """
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db, account=account, start_date=start_date, end_date=end_date
        )
        summary = crud_api_usage.get_rate_limit_summary(
            self.db,
            account_id=str(account.id),
            start_date=start_date,
            end_date=end_date,
            runtime_principal_id=runtime_principal_id,
            breakdown_limit=25 if include_breakdown else 0,
        )
        snapshots = (
            crud_api_usage.get_latest_rate_limit_snapshots(
                self.db, account_id=str(account.id)
            )
            if include_breakdown
            else []
        )
        return AccountRateLimitReportResponse(
            period_start=start_date,
            period_end=end_date,
            totals=RateLimitTotals(**summary["totals"]),
            by_model=[RateLimitByModel(**row) for row in summary["by_model"]],
            by_session=[RateLimitBySession(**row) for row in summary["by_session"]],
            latest_snapshots=[RateLimitSnapshotItem(**row) for row in snapshots],
        )

    @staticmethod
    def _normalize_period(
        start_date: Optional[datetime], end_date: Optional[datetime]
    ) -> tuple[datetime, datetime]:
        return normalize_usage_period(start_date, end_date)

    @staticmethod
    def _normalize_budget_config(config):
        config = config or {}
        monthly_limit = config.get("monthly_usd_limit")
        soft_limit = config.get("soft_limit_usd")
        if (
            soft_limit is None
            and monthly_limit is not None
            and config.get("soft_limit_ratio") is not None
        ):
            soft_limit = float(monthly_limit) * float(config["soft_limit_ratio"])
        return {
            "monthly_usd_limit": float(monthly_limit)
            if monthly_limit is not None
            else None,
            "soft_limit_usd": float(soft_limit) if soft_limit is not None else None,
        }

    @staticmethod
    def _model_row_to_schema(row) -> GatewayUsageByModel:
        return GatewayUsageByModel(
            ai_model_id=row["ai_model_id"],
            model_alias=row["model_alias"],
            provider_name=row["provider_name"],
            request_count=row["request_count"],
            token_usage=GatewayTokenUsage.from_row(row),
            estimated_cost=row["estimated_cost"],
            unpriced_request_count=row.get("unpriced_request_count") or 0,
            zero_priced_request_count=row.get("zero_priced_request_count") or 0,
            subscription_request_count=row.get("subscription_request_count"),
            failed_request_count=row.get("failed_request_count") or 0,
            last_request_at=row.get("last_request_at"),
        )

    @classmethod
    def _account_model_row_to_schema(cls, row) -> AccountUsageByModel:
        """Add the item that stores whether a $0 model is free."""
        usage = cls._model_row_to_schema(row)
        asked = usage.zero_priced_request_count and usage.model_alias
        last = row.get("zero_priced_last_at")
        return AccountUsageByModel(
            **vars(usage),
            zero_priced_last_at=last.replace(tzinfo=timezone.utc) if last else None,
            zero_price_item_id=zero_price_item_id(usage.model_alias) if asked else None,
        )

    @staticmethod
    def _flow_row_to_schema(row) -> GatewayUsageByFlow:
        return GatewayUsageByFlow(
            flow_id=row["flow_id"],
            flow_name=row["flow_name"],
            request_count=row["request_count"],
            token_usage=GatewayTokenUsage.from_row(row),
            estimated_cost=row["estimated_cost"],
        )

    @staticmethod
    def _session_row_to_schema(row) -> GatewayUsageBySession:
        return GatewayUsageBySession(
            ai_model_id=row["ai_model_id"],
            runtime_session_id=row["runtime_session_id"],
            session_source_type=row["session_source_type"],
            session_source_id=row["session_source_id"],
            title=row.get("title"),
            session_summary=row.get("session_summary"),
            session_summary_updated_at=row.get("session_summary_updated_at"),
            runtime_principal_type=row.get("runtime_principal_type"),
            runtime_principal_id=row.get("runtime_principal_id"),
            runtime_principal_name=row.get("runtime_principal_name"),
            agent_id=row.get("agent_id"),
            agent_name=row.get("agent_name"),
            flow_execution_id=row["flow_execution_id"],
            flow_id=row["flow_id"],
            flow_name=row["flow_name"],
            session_reference=row["session_reference"],
            model_alias=row["model_alias"],
            provider_name=row["provider_name"],
            request_count=row["request_count"],
            token_usage=GatewayTokenUsage.from_row(row),
            estimated_cost=row["estimated_cost"],
            last_request_at=row["last_request_at"],
            claude_seat_email=row.get("claude_seat_email"),
        )

    @staticmethod
    def _search_row_to_schema(item) -> GatewayUsageSearchResultItem:
        meta = item.get("meta_data") if isinstance(item.get("meta_data"), dict) else {}
        return GatewayUsageSearchResultItem(
            api_usage_id=item["api_usage_id"],
            ai_model_id=item["ai_model_id"],
            timestamp=item["timestamp"],
            status_code=item["status_code"],
            outcome=item["outcome"],
            error_class=item.get("error_class"),
            endpoint=item["endpoint"],
            method=item["method"],
            provider_name=item["provider_name"],
            model_alias=item["model_alias"],
            flow_id=item["flow_id"],
            flow_name=item["flow_name"],
            flow_execution_id=item["flow_execution_id"],
            runtime_session_id=item["runtime_session_id"],
            session_source_type=item["session_source_type"],
            session_source_id=item["session_source_id"],
            session_reference=item["session_reference"],
            runtime_principal_type=item["runtime_principal_type"],
            runtime_principal_id=item["runtime_principal_id"],
            runtime_principal_name=item["runtime_principal_name"],
            auth_subject_type=item["auth_subject_type"],
            api_key_id=item["api_key_id"],
            api_key_name=item["api_key_name"],
            estimated_cost=item["estimated_cost"],
            token_usage=GatewayTokenUsage.from_row(item),
            cache_detail_source=item.get("cache_detail_source"),
            transport=_str_or_none(meta.get("transport")),
            ws_mode=_str_or_none(meta.get("ws_mode")),
            ws_override_source=(
                meta.get("ws_override_source")
                if meta.get("ws_override_source") in _WS_OVERRIDE_SOURCES
                else None
            ),
            rate_source=item.get("rate_source"),
            unpriced=bool(item.get("unpriced")),
            excerpt=item["excerpt"],
            meta_data=item["meta_data"],
        )

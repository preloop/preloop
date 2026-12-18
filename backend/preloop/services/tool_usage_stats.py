"""Account-wide tool usage and schema-injection cost aggregation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_ai_model,
    crud_api_usage,
    crud_runtime_session_activity,
)
from preloop.models import models
from preloop.schemas.gateway_usage import GatewayToolUsageByAgent, GatewayUsageByTool
from preloop.services.model_pricing import estimate_ai_model_usage_cost


AIModel = models.AIModel


def _coerce_int(value: Any) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return 0
    return max(result, 0)


def _normalize_tool_name(name: str) -> str:
    """Strip an MCP client prefix so advertised and invoked names align.

    Some clients advertise MCP tools to the model as ``mcp__<server>__<tool>``
    while tool invocations are always recorded under the bare ``<tool>`` name.
    Keying schema cost by the raw advertised name therefore splits one tool
    into a bare row (invocations, no schema cost) and a phantom prefixed row
    (schema cost, no invocations). Normalizing both to the bare name merges
    them so per-tool schema tokens and cost line up with invocations.

    Args:
        name: Raw tool name from ``tools_meta`` or an activity row.

    Returns:
        The tool name with a leading ``mcp__<server>__`` prefix removed.
    """
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3 and parts[2]:
            return parts[2]
    return name


def _tools_meta(row: Any) -> Optional[list[dict[str, Any]]]:
    meta = row.meta_data
    if not isinstance(meta, dict):
        return None
    tools_meta = meta.get("tools_meta")
    if not isinstance(tools_meta, list):
        return None
    return [item for item in tools_meta if isinstance(item, dict)]


def _per_prompt_token_price(
    row: Any,
    model: Optional[AIModel],
    pricing_override: Optional[dict[str, Any]] = None,
) -> tuple[float, bool]:
    if getattr(row, "cost_source", None) == "subscription":
        # Subscription-covered call: schema tokens carry no marginal cost.
        return 0.0, True
    if model is not None:
        unit_cost = estimate_ai_model_usage_cost(
            model,
            prompt_tokens=1,
            completion_tokens=0,
            total_tokens=1,
            pricing_override=pricing_override,
        )
        if unit_cost is not None and unit_cost > 0:
            return float(unit_cost), True
    prompt_tokens = _coerce_int(row.prompt_tokens)
    estimated_cost = float(row.estimated_cost or 0.0)
    if prompt_tokens > 0 and estimated_cost > 0:
        return estimated_cost / prompt_tokens, True
    return 0.0, True


def _empty_tool_merge_entry(
    tool_name: str,
    *,
    server_name: Optional[str] = None,
    invocation_count: int = 0,
    successful_invocations: int = 0,
    failed_invocations: int = 0,
    last_activity_at: Optional[datetime] = None,
) -> dict[str, Any]:
    """Return a fresh merge bucket for one tool name."""
    return {
        "tool_name": tool_name,
        "server_name": server_name,
        "invocation_count": invocation_count,
        "successful_invocations": successful_invocations,
        "failed_invocations": failed_invocations,
        "last_activity_at": last_activity_at,
        "schema_injections": 0,
        "schema_tokens_total": 0,
        "estimated_schema_cost": 0.0,
        "usage_by_agent": [],
    }


@dataclass
class _SchemaCostAggregate:
    tool_name: str
    tool_source: str = "payload"
    schema_injections: int = 0
    schema_tokens_total: int = 0
    estimated_schema_cost: float = 0.0
    agent_costs: dict[str, float] = field(default_factory=dict)
    agent_names: dict[str, str] = field(default_factory=dict)
    agent_types: dict[str, str] = field(default_factory=dict)


class ToolUsageStatsService:
    """Build account-wide tool usage summaries for cost and tools views."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_account_usage_by_tool(
        self,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 100,
        include_agents: bool = True,
        owner_user_id: UUID | None = None,
    ) -> list[GatewayUsageByTool]:
        """Return merged invocation counts and schema-injection cost per tool.

        Args:
            account_id: Account to aggregate.
            start_date: Window start; 30 days before ``end_date`` by default.
            end_date: Window end; now by default.
            limit: Most tools to return.
            include_agents: When False, ``usage_by_agent`` stays empty and its
                query is skipped. The Tools list renders per-tool totals only,
                and the breakdown is most of the payload.
            owner_user_id: Restrict named invocations to this session owner.

        Returns:
            One aggregate per tool, costliest first.
        """
        end = end_date or datetime.now(timezone.utc)
        start = start_date or (end - timedelta(days=30))

        invocation_rows = crud_runtime_session_activity.get_tool_summary_for_account(
            self.db,
            account_id=account_id,
            start_date=start,
            end_date=end,
            limit=limit,
        )
        agent_rows = (
            crud_runtime_session_activity.get_tool_invocations_by_agent_for_account(
                self.db,
                account_id=account_id,
                owner_user_id=owner_user_id,
                start_date=start,
                end_date=end,
            )
            if include_agents
            else []
        )
        schema_costs = self._aggregate_schema_costs(
            account_id=account_id,
            start=start,
            end=end,
        )

        merged: dict[str, dict[str, Any]] = {}
        for row in invocation_rows:
            tool_name = row["tool_name"]
            if not tool_name:
                continue
            merged[tool_name] = _empty_tool_merge_entry(
                tool_name,
                server_name=row.get("server_name"),
                invocation_count=row.get("call_count", 0),
                successful_invocations=row.get("successful_calls", 0),
                failed_invocations=row.get("failed_calls", 0),
                last_activity_at=row.get("last_activity_at"),
            )

        for row in agent_rows:
            tool_name = row["tool_name"]
            if not tool_name:
                continue
            entry = merged.setdefault(
                tool_name,
                _empty_tool_merge_entry(tool_name),
            )
            principal_id = row.get("runtime_principal_id")
            principal_type = row.get("runtime_principal_type")
            agent_id = principal_id if principal_type == "managed_agent" else None
            schema_cost = schema_costs.get(tool_name)
            agent_schema_cost = 0.0
            if schema_cost and principal_id:
                agent_schema_cost = schema_cost.agent_costs.get(principal_id, 0.0)
            entry["usage_by_agent"].append(
                GatewayToolUsageByAgent(
                    runtime_principal_type=principal_type,
                    runtime_principal_id=principal_id,
                    runtime_principal_name=row.get("runtime_principal_name"),
                    agent_id=agent_id,
                    invocation_count=row.get("call_count", 0),
                    estimated_schema_cost=round(agent_schema_cost, 6),
                )
            )

        for tool_name, schema in schema_costs.items():
            entry = merged.setdefault(
                tool_name,
                _empty_tool_merge_entry(tool_name),
            )
            entry["schema_injections"] = schema.schema_injections
            entry["schema_tokens_total"] = schema.schema_tokens_total
            entry["estimated_schema_cost"] = round(schema.estimated_schema_cost, 6)

        results: list[GatewayUsageByTool] = []
        for entry in merged.values():
            invocations = int(entry["invocation_count"] or 0)
            schema_cost = float(entry["estimated_schema_cost"] or 0.0)
            avg_cost = schema_cost / invocations if invocations > 0 else 0.0
            entry["usage_by_agent"].sort(
                key=lambda item: item.invocation_count, reverse=True
            )
            results.append(
                GatewayUsageByTool(
                    tool_name=entry["tool_name"],
                    server_name=entry.get("server_name"),
                    invocation_count=invocations,
                    successful_invocations=int(entry["successful_invocations"] or 0),
                    failed_invocations=int(entry["failed_invocations"] or 0),
                    schema_injections=int(entry["schema_injections"] or 0),
                    schema_tokens_total=int(entry["schema_tokens_total"] or 0),
                    estimated_schema_cost=schema_cost,
                    avg_cost_per_invocation=round(avg_cost, 6),
                    last_activity_at=entry.get("last_activity_at"),
                    usage_by_agent=entry["usage_by_agent"],
                )
            )

        results.sort(
            key=lambda item: (item.estimated_schema_cost, item.invocation_count),
            reverse=True,
        )
        return results[:limit]

    def get_account_tool_invocations(
        self, *, account_id: str, start_date: datetime, end_date: datetime
    ) -> tuple[list[GatewayUsageByTool], bool]:
        """Return the top 100 invocation counts and whether any were omitted."""
        limit = 100
        rows = crud_runtime_session_activity.get_tool_summary_for_account(
            self.db,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            limit=limit + 1,
            group_by_server=False,
        )
        tools = [
            GatewayUsageByTool(
                tool_name=row["tool_name"],
                invocation_count=row["call_count"],
                successful_invocations=row["successful_calls"],
                failed_invocations=row["failed_calls"],
                last_activity_at=row["last_activity_at"],
            )
            for row in rows[:limit]
        ]
        return tools, len(rows) > limit

    def _aggregate_schema_costs(
        self,
        *,
        account_id: str,
        start: datetime,
        end: datetime,
    ) -> dict[str, _SchemaCostAggregate]:
        rows = crud_api_usage.list_gateway_tool_usage_in_window(
            self.db,
            account_id=account_id,
            start=start,
            end=end,
        )
        model_cache: dict[str, Optional[AIModel]] = {}
        override_cache: dict[str, Optional[dict[str, Any]]] = {}
        aggregates: dict[str, _SchemaCostAggregate] = {}

        for row in rows:
            tools_meta = _tools_meta(row)
            if tools_meta is None:
                continue
            model_id = str(row.ai_model_id) if row.ai_model_id is not None else None
            if model_id is not None and model_id not in model_cache:
                model_cache[model_id] = crud_ai_model.get(self.db, id=model_id)
            model = model_cache.get(model_id) if model_id is not None else None
            if model is not None and model_id not in override_cache:
                from preloop.services.pricing_overrides import (
                    resolve_pricing_override,
                )

                override_cache[model_id] = resolve_pricing_override(
                    self.db,
                    account_id=account_id,
                    ai_model=model,
                    requested_alias=row.model_alias,
                )
            pricing_override = (
                override_cache.get(model_id) if model_id is not None else None
            )
            price_per_token, _ = _per_prompt_token_price(row, model, pricing_override)
            principal_id = (
                str(row.runtime_principal_id)
                if row.runtime_principal_id is not None
                else None
            )
            principal_name = row.runtime_principal_name
            principal_type = row.runtime_principal_type

            for tool in tools_meta:
                raw_name = tool.get("name")
                if not isinstance(raw_name, str) or not raw_name.strip():
                    continue
                name = _normalize_tool_name(raw_name)
                schema_tokens = _coerce_int(tool.get("schema_tokens_estimate"))
                source = str(tool.get("source") or "payload")
                tool_cost = schema_tokens * price_per_token
                agg = aggregates.get(name)
                if agg is None:
                    agg = _SchemaCostAggregate(tool_name=name, tool_source=source)
                    aggregates[name] = agg
                agg.schema_injections += 1
                agg.schema_tokens_total += schema_tokens
                agg.estimated_schema_cost += tool_cost
                if principal_id:
                    agg.agent_costs[principal_id] = (
                        agg.agent_costs.get(principal_id, 0.0) + tool_cost
                    )
                    if principal_name:
                        agg.agent_names[principal_id] = principal_name
                    if principal_type:
                        agg.agent_types[principal_id] = principal_type

        return aggregates

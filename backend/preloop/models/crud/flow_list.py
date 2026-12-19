"""Predicates and ordering for the interactive flow summary list."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    String,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Query, Session

from preloop.models import models
from preloop.models.crud.api_usage import (
    exclude_replay_usage_condition,
    flow_price_columns,
)
from preloop.models.crud.flow_visibility import ordinary_flow
from preloop.services.flow_failure_category import FAILURE_STATUSES


def listing_scope(
    db: Session,
    account_id: str | UUID,
    *,
    include_shared: bool,
    include_retired: bool = False,
) -> ColumnElement[bool]:
    """Limit list and name candidates before the per-flow authorization check."""
    from preloop.plugins.account_hooks import VISIBLE_FLOW, extra_visible_ids

    flow = models.Flow
    owned: ColumnElement[bool] = flow.account_id == account_id
    if include_shared:
        shared = extra_visible_ids(db, account_id, VISIBLE_FLOW)
        if shared:
            owned = or_(owned, flow.id.in_(shared))
    scope = and_(owned, flow.builtin_agent.is_(False))
    if not include_retired:
        scope = and_(scope, flow.retired_at.is_(None))
    return scope


@dataclass(frozen=True)
class FlowListQuery:
    """Apply the same filters to scoped counts and pages before slicing."""

    account_id: UUID
    since: datetime
    search: str
    types: list[str]
    statuses: list[str]
    sort: list[str]
    triggers: dict[UUID, str]
    presets: dict[UUID, str]
    owner_user_id: UUID | None = None

    def matching_ids(
        self, db: Session, *, visible: list[UUID], ordered: bool = False
    ) -> list[UUID]:
        """Match only the authorized catalogue, including read-only shares."""
        query = db.query(models.Flow.id).filter(models.Flow.id.in_(visible))
        return [key for (key,) in self.apply(query, count=not ordered)]

    def apply(self, query: Query, *, count: bool = False) -> Query:
        """Filter a scoped flow query and optionally order it by display values."""
        flow, run, usage = models.Flow, models.FlowExecution, models.ApiUsage
        keys = set() if count else {key.lstrip("-") for key in self.sort}
        owned: ColumnElement[bool] = and_(
            flow.account_id == self.account_id, ordinary_flow()
        )
        if self.owner_user_id is not None:
            owned = and_(owned, flow.created_by_user_id == self.owner_user_id)
        started = literal(self.since) <= run.start_time
        window = and_(started, run.status != "SKIPPED")
        needs_state = self.search or self.statuses or "status" in keys
        fields: dict[str, Any] = {"flow": func.lower(flow.name)}
        if self.types:
            ids = [UUID(t) for t in self.types if t != "custom"]
            query = query.filter(
                or_(
                    flow.source_preset_id.in_(ids),
                    flow.source_preset_id.is_(None)
                    if "custom" in self.types
                    else false(),
                )
            )

        run_keys = {"runs", "failed", "last_run", "cost", "tokens"}
        if needs_state or keys & run_keys:
            # Keep both aggregates inside the authorized definition set. The
            # outer join still retains definitions with unavailable history.
            candidates = query.with_entities(flow.id).filter(owned).order_by(None)
            history = run.flow_id.in_(candidates.scalar_subquery())
            stats = (
                select(
                    run.flow_id,
                    func.max(run.start_time).label("last_run"),
                    func.count().filter(window).label("runs"),
                    func.count()
                    .filter(window, run.status.in_(FAILURE_STATUSES))
                    .label("failed"),
                )
                .where(history)
                .group_by(run.flow_id)
                .subquery()
            )
            query = query.outerjoin(stats, stats.c.flow_id == flow.id)
            fields.update(
                runs=func.coalesce(stats.c.runs, 0),
                failed=func.coalesce(stats.c.failed, 0),
                last_run=stats.c.last_run,
                status=case(
                    (flow.retired_at.isnot(None), "retired"),
                    (flow.is_enabled.is_(False), "paused"),
                    (
                        and_(
                            func.coalesce(flow.trigger_event_source, "") == "",
                            stats.c.flow_id.is_(None),
                            owned,
                        ),
                        "draft",
                    ),
                    else_="enabled",
                ),
            )

        if self.statuses:
            query = query.filter(
                or_(
                    fields["status"].in_(self.statuses),
                    flow.trigger_event_source == "schedule"
                    if "scheduled" in self.statuses
                    else false(),
                    fields["failed"] > 0 if "failing" in self.statuses else false(),
                )
            )
        if self.search:
            needle = self.search.casefold()
            matching = [
                key
                for key, value in self.triggers.items()
                if needle in value.casefold()
            ]
            sources = [
                key for key, value in self.presets.items() if needle in value.casefold()
            ]
            query = query.filter(
                or_(
                    *(
                        field.icontains(self.search, autoescape=True)
                        for field in (flow.name, flow.description, fields["status"])
                    ),
                    flow.id.in_(matching),
                    flow.source_preset_id.in_(sources),
                    flow.source_preset_id.is_(None)
                    if needle in "custom flow"
                    else false(),
                )
            )
        if count:
            return query
        if "trigger" in keys and self.triggers:
            # One bound lookup table keeps parameter count independent of
            # collection size, unlike a CASE arm per flow.
            labels = literal(
                {str(key): label for key, label in self.triggers.items()}, type_=JSONB
            )
            fields["trigger"] = func.lower(labels[cast(flow.id, String)].astext)
        if keys & {"tokens", "cost"}:
            cost, _ = flow_price_columns()
            spend = (
                select(
                    run.flow_id,
                    cost.label("cost"),
                    func.sum(usage.total_tokens).label("tokens"),
                    func.sum(usage.prompt_tokens).label("inputs"),
                    func.sum(usage.completion_tokens).label("outputs"),
                )
                .join(usage, usage.flow_execution_id == run.id)
                .where(
                    history,
                    started,
                    usage.action_type == "model_gateway",
                    exclude_replay_usage_condition(),
                )
                .group_by(run.flow_id)
                .subquery()
            )
            query = query.outerjoin(spend, spend.c.flow_id == flow.id)
            tokens = case(
                (spend.c.tokens > 0, spend.c.tokens),
                else_=func.coalesce(spend.c.inputs, 0)
                + func.coalesce(spend.c.outputs, 0),
            )
            fields["cost"] = case((fields["runs"] > 0, spend.c.cost))
            fields["tokens"] = case((fields["runs"] > 0, tokens), else_=0)
        for key in self.sort:
            value = fields.get(key.removeprefix("-"))
            if value is not None:
                if key.removeprefix("-") in run_keys:
                    # Unknown history sorts behind measured values in either direction.
                    query = query.order_by(case((owned, 0), else_=1))
                order = value.desc() if key.startswith("-") else value.asc()
                query = query.order_by(
                    order.nulls_last()
                    if key.startswith("-") or key == "cost"
                    else order.nulls_first()
                )
        return query.order_by(flow.id)

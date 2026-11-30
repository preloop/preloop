"""Fleet activity, delivery and policy figures for the console Overview."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import overview_pulse as pulse
from preloop.models.db.session import get_db_session
from preloop.schemas.overview_pulse import (
    OverviewPulseResponse,
    PulseActivity,
    PulseCost,
    PulseDelivery,
    PulseGovernance,
    PulseOutcomeCount,
    PulseOutcomeValue,
    PulseOutput,
)
from preloop.utils.permissions import require_permission

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "/overview/pulse",
    response_model=OverviewPulseResponse,
    tags=["overview"],
    summary="Fleet activity, agent outputs and policy figures for one window",
)
@require_permission("view_audit_logs")
def read_overview_pulse(
    current_user: models.User = Depends(get_current_active_user),
    start_date: datetime = Query(..., description="Window start (ISO 8601)."),
    end_date: datetime = Query(
        ..., description="Window end, exclusive (ISO 8601); may be in the future."
    ),
    granularity: Literal["hour", "day", "month"] = Query(
        "day", description="Bucket size, the same as the Usage chart's."
    ),
    db: Session = Depends(get_db_session),
) -> OverviewPulseResponse:
    """Count agent activity, errors, outputs and policy decisions per window.

    Activity is ``tool_call``, ``model_gateway_request`` and policy decision
    rows in the audit trail; console sign-ins are not agent activity and are
    not counted. An action that failed or was refused counts as an error and
    not as activity. Outputs are pull and merge requests and issues an agent
    opened, merged or updated, and documents or files it published to a
    session, each object counted once in the window, plus the account's
    own outcome definitions. Each output's cost is its even share of the
    priced gateway spend of the session or flow run that produced it.

    Raises:
        HTTPException: 422 for an empty window or one with too many buckets.
    """
    try:
        window = pulse.resolve_window(start_date, end_date, granularity)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    account_id = current_user.account_id
    started = time.perf_counter()
    counts = pulse.activity_buckets(db, account_id=account_id, window=window)
    after_activity = time.perf_counter()
    delivered = pulse.delivery(db, account_id=account_id, window=window)
    spend = pulse.attributed_spend(
        db, account_id=account_id, window=window, outputs=delivered.outputs
    )
    after_delivery = time.perf_counter()
    governance = pulse.governance_counts(db, account_id=account_id, window=window)
    logger.info(
        "overview pulse: activity %.0f ms, delivery %.0f ms, governance %.0f ms",
        (after_activity - started) * 1000,
        (after_delivery - after_activity) * 1000,
        (time.perf_counter() - after_delivery) * 1000,
    )
    return OverviewPulseResponse(
        since=pulse.aware(window.since),
        until=pulse.aware(window.until),
        granularity=granularity,
        buckets=[pulse.aware(start) for start in window.starts],
        activity=PulseActivity(
            activity=counts.activity,
            errors=counts.errors,
            activity_total=sum(counts.activity),
            errors_total=sum(counts.errors),
        ),
        delivery=PulseDelivery(
            total=len(delivered.outputs),
            pull_requests=delivered.counts.get("pull_request", 0),
            merge_requests=delivered.counts.get("merge_request", 0),
            issues=delivered.counts.get("issue", 0),
            artifacts=delivered.counts.get("artifact", 0),
            buckets=delivered.buckets,
            call_buckets=delivered.call_buckets,
            items=[
                PulseOutput(
                    kind=output.kind,
                    subject=output.subject[:300],
                    action=output.action,
                    at=pulse.aware(output.at),
                    agent=output.agent,
                    url=output.url,
                    session_id=output.session_id,
                    definition_id=output.definition_id,
                    self_reported=output.self_reported,
                )
                for output in delivered.outputs[: pulse.ITEM_LIMIT]
            ],
            truncated=delivered.truncated,
            outcomes=_outcome_counts(delivered, spend),
            kind_costs={
                kind: _cost(spend, [o for o in delivered.outputs if o.kind == kind])
                for kind in pulse.BUILTIN_KINDS
            },
            cost=_cost(spend, delivered.outputs),
        ),
        governance=PulseGovernance(
            policy_blocks=governance.policy_blocks,
            redactions=governance.redactions,
        ),
    )


def _cost(spend: pulse.SpendAttribution, outputs: list[pulse.Output]) -> PulseCost:
    found = spend.cost(outputs)
    return PulseCost(
        per_outcome_usd=found.per_outcome_usd,
        attributed=found.attributed,
        total=found.total,
    )


def _outcome_counts(
    delivered: pulse.Delivery, spend: pulse.SpendAttribution
) -> list[PulseOutcomeCount]:
    """One item per enabled definition with outputs in the window."""
    items = []
    for definition in delivered.definitions:
        key = str(definition.id)
        count = delivered.outcome_counts.get(key, 0)
        if count == 0:
            continue
        value = None
        if definition.value_amount is not None and definition.value_currency:
            value = PulseOutcomeValue(
                amount=str(definition.value_amount * count),
                currency=definition.value_currency,
            )
        items.append(
            PulseOutcomeCount(
                definition_id=key,
                name=definition.name,
                unit_label=definition.unit_label,
                count=count,
                value=value,
                cost=_cost(
                    spend, [o for o in delivered.outputs if o.definition_id == key]
                ),
            )
        )
    return items

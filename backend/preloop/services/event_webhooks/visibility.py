"""Eligibility of stored completion envelopes before claim or replay."""

from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import realtime_visibility
from preloop.services.event_webhooks.events import (
    EVENT_FLOW_EXECUTION_FINISHED,
    EVENT_SESSION_ENDED,
)
from preloop.services.realtime_visibility import ordinary_session_end

WITHHELD_REASON = "Delivery unavailable"


def completion_allowed(
    db: Session, delivery: models.WebhookDelivery, account_id: UUID
) -> bool:
    """Reauthorize the literal body, including a previous terminal outcome."""
    payload = delivery.payload
    kind = delivery.event_type
    stored_kind = payload.get("type") if isinstance(payload, dict) else None
    guarded = (EVENT_FLOW_EXECUTION_FINISHED, EVENT_SESSION_ENDED)
    if kind not in guarded and stored_kind not in guarded:
        return True
    # A previously withheld envelope can outlive every indirect association.
    # Keep ordinary transport failures eligible for historical replay.
    if delivery.status == "dead" and delivery.last_error in (
        WITHHELD_REASON,
        "Completion unavailable",
    ):
        return False
    if (
        account_id is None
        or delivery.account_id != account_id
        or stored_kind != kind
        or payload.get("account_id") != str(account_id)
        or not isinstance(data := payload.get("data"), dict)
    ):
        return False
    if kind == EVENT_SESSION_ENDED:
        return ordinary_session_end(db, account_id, delivery.subject_id, data)
    try:
        execution = UUID(str(data.get("execution_id", delivery.subject_id)))
        if delivery.subject_id is not None and delivery.subject_id != execution:
            return False
        flow = UUID(str(data["flow_id"])) if "flow_id" in data else None
    except ValueError:
        return False
    scope = realtime_visibility.execution_scope(db, execution)
    if scope is None:
        # A filtered miss can mean either a protected run or a pruned one.
        return flow is not None and realtime_visibility.retained_completion(
            db, account_id, execution, flow
        )
    return scope[0] == account_id and (flow is None or scope[1] == flow)

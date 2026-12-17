"""Check the execution and runtime associations of completion webhooks."""

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow, ordinary_session_id
from preloop.models.crud.realtime_visibility import EventLinks, can_share
from preloop.services.event_webhooks.events import (
    EVENT_FLOW_EXECUTION_FINISHED,
    EVENT_SESSION_ENDED,
)

logger = logging.getLogger(__name__)

# A known denial must survive a later purge of its execution or session.
_COMPLETION_UNAVAILABLE = "Completion unavailable"


def withhold_completion(delivery: models.WebhookDelivery) -> None:
    """Retain the original envelope without recording a failed send."""
    delivery.status = "dead"
    delivery.claimed_at = None
    delivery.last_error = _COMPLETION_UNAVAILABLE


def can_emit_completion(
    db: Session, account_id: UUID, fields: Mapping[str, Any]
) -> bool:
    """Verify a new completion without rolling back a stop or session close."""
    links = EventLinks()
    try:
        links.add(fields)
        if not links:
            return False
        with db.begin_nested():
            return can_share(db, UUID(str(account_id)), links)
    except (ValueError, TypeError, SQLAlchemyError) as exc:
        logger.warning("Cannot scope completion event: %s", type(exc).__name__)
        return False


def _stored_links(delivery: models.WebhookDelivery) -> EventLinks:
    """Read both the outbox subject and the snapshot retained across attempts."""
    links = EventLinks()
    if delivery.subject_id is not None:
        if delivery.event_type == EVENT_SESSION_ENDED:
            links.sessions.add(delivery.subject_id)
        else:
            links.executions.add(delivery.subject_id)
    body = delivery.payload
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        raise ValueError("Malformed completion envelope")
    if str(body.get("account_id", delivery.account_id)) != str(delivery.account_id):
        raise ValueError("Mismatched completion account")
    links.add(body["data"])
    return links


def blocked_completions(
    db: Session, deliveries: Iterable[models.WebhookDelivery]
) -> set[UUID]:
    """Find ineligible completion copies in one claim or replay.

    History outlives its subject. Check every surviving association, including
    aliases in the stored body, against unfiltered identities. An ordinary
    resource lookup alone cannot distinguish a hidden row from a deleted one.
    Group by account so copies for multiple endpoints share the same checks.
    Query failures abort the pass before any body is prepared.
    """
    blocked: set[UUID] = set()
    accounts: dict[UUID, dict[UUID, EventLinks]] = defaultdict(dict)
    for delivery in deliveries:
        if delivery.event_type not in (
            EVENT_FLOW_EXECUTION_FINISHED,
            EVENT_SESSION_ENDED,
        ):
            continue
        if delivery.status == "dead" and delivery.last_error == _COMPLETION_UNAVAILABLE:
            blocked.add(delivery.id)
            continue
        try:
            accounts[delivery.account_id][delivery.id] = _stored_links(delivery)
        except (ValueError, TypeError):
            blocked.add(delivery.id)

    flow, run, session = models.Flow, models.FlowExecution, models.RuntimeSession
    for account, copies in accounts.items():
        flows = {f for links in copies.values() for f in links.flows}
        runs = {r for links in copies.values() for r in links.executions}
        sessions = {s for links in copies.values() for s in links.sessions}
        private = or_(flow.account_id.is_distinct_from(account), ~ordinary_flow())
        if flows:
            flows = set(db.scalars(select(flow.id).where(flow.id.in_(flows), private)))
        if runs:
            runs = set(
                db.scalars(
                    select(run.id)
                    .join(flow, flow.id == run.flow_id)
                    .where(run.id.in_(runs), private)
                )
            )
        if sessions:
            target = next(iter(sessions)) if len(sessions) == 1 else None
            sessions = set(
                db.scalars(
                    select(session.id).where(
                        session.id.in_(sessions),
                        or_(
                            session.account_id != account,
                            ~ordinary_session_id(session.id, account, target_id=target),
                        ),
                    )
                )
            )
        for delivery_id, links in copies.items():
            if (
                flows & links.flows
                or runs & links.executions
                or sessions & links.sessions
            ):
                blocked.add(delivery_id)
    return blocked

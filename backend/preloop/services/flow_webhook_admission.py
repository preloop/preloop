"""Serialized admission and operator-note forwarding for flow events."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_audit_log,
    crud_flow_execution,
)
from preloop.models.schemas.flow import CIWebhookConfig, WebhookConcurrencyConfig
from preloop.services import operator_notes
from preloop.services.event_webhooks.emitters import emit_agent_note_sent
from preloop.services.webhook_delivery_dedupe import find_execution_for_delivery

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from preloop.services.flow_trigger_service import FlowTriggerService


def concurrency_key(
    service: FlowTriggerService, event: dict[str, Any], config: WebhookConcurrencyConfig
) -> str | None:
    """Resolve the configured scope using the same identities as tracker flows."""
    if config.key == "project" and event.get("_native_ci"):
        return f"project:{event['payload']['project_id']}"
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    if event.get("source") == "webhook":
        if isinstance(payload.get("repository"), dict):
            event = {**event, "source": "github"}
        elif isinstance(payload.get("project"), dict):
            event = {**event, "source": "gitlab"}
    if config.key == "project":
        key = service._extract_repo_key(event)
        return key.casefold() if key else None
    return service._extract_tracker_object_key(event)


def _note_id(flow: models.Flow, delivery_key: str | None) -> str:
    if delivery_key is None:
        return operator_notes.new_note_id()
    digest = hashlib.sha256(f"{flow.id}:{delivery_key}".encode()).hexdigest()
    return f"note_{digest[:32]}"


def _forward_note(
    db: Session,
    *,
    flow: models.Flow,
    execution: models.FlowExecution,
    event: dict[str, Any],
    note_id: str,
) -> None:
    """Persist an event in the operator inbox before acknowledging admission."""
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=operator_notes.DEFAULT_NOTE_TTL_SECONDS)
    body = json.dumps(
        {
            "source": event.get("source"),
            "type": event.get("type"),
            "payload": event.get("payload"),
        },
        ensure_ascii=True,
        separators=(",", ":"),
    )
    maximum = operator_notes.MAX_NOTE_BODY_CHARS
    if len(body) > maximum:
        body = body[: maximum - len("\n[truncated]")] + "\n[truncated]"
    envelope = operator_notes.build_note_envelope(
        note_id=note_id,
        body=body,
        runtime_session_id=None,
        managed_agent_id=None,
        author_user_id=None,
        author_display="Flow event",
        author_auth_method="flow_event",
        created_at=now,
        expires_at=expires,
    )
    envelope["metadata"]["flow_execution_id"] = str(execution.id)
    note = crud_agent_control_command.create_note(
        db,
        account_id=flow.account_id,
        managed_agent_id=None,
        runtime_session_id=None,
        note_id=note_id,
        body=body,
        envelope=envelope,
        author_display="Flow event",
        author_auth_method="flow_event",
        created_by_user_id=None,
        expires_at=expires,
        source="flow_event",
        flow_execution_id=execution.id,
        commit=False,
    )
    crud_audit_log.log_action(
        db,
        account_id=flow.account_id,
        user_id=None,
        action=operator_notes.AUDIT_NOTE_SENT,
        resource_type="operator_note",
        resource_id=note_id,
        status="success",
        details={"execution_id": str(execution.id), "source": "flow_event"},
        commit=False,
    )
    emit_agent_note_sent(db, note)


def admit(
    service: FlowTriggerService,
    flow: models.Flow,
    event: dict[str, Any],
    concurrency: WebhookConcurrencyConfig | None,
    ci: CIWebhookConfig | None,
    delivery_key: str | None,
) -> dict[str, Any] | None:
    """Return a coalesced or skipped result, or hold the lock for insertion."""
    db = service.db
    crud_flow_execution.lock_webhook_admission(db, flow.id)
    note_id = _note_id(flow, delivery_key)
    if delivery_key:
        duplicate = find_execution_for_delivery(
            db, flow_id=flow.id, delivery_key=delivery_key
        )
        if duplicate is not None:
            return {
                "id": str(duplicate.id),
                "status": duplicate.status,
                "coalesced": True,
            }
        note = crud_agent_control_command.get_note(
            db, account_id=flow.account_id, note_id=note_id
        )
        if note is not None:
            target = (
                crud_flow_execution.get(db, id=note.flow_execution_id)
                if note.flow_execution_id
                else None
            )
            if target is None:
                return {"status": "duplicate_delivery"}
            return {
                "id": str(target.id),
                "status": target.status,
                "note_id": note_id,
                "coalesced": True,
            }
    if concurrency:
        key = concurrency_key(service, event, concurrency)
        if key is None:
            if event.get("source") == "webhook":
                return {"status": "missing_concurrency_key"}
            logger.info(
                "Flow %s tracker event has no configured concurrency identity", flow.id
            )
            return None
        for active in crud_flow_execution.get_running_by_flow(
            db,
            flow_id=flow.id,
            account_id=flow.account_id,
            running_statuses=list(crud_flow_execution.RESOURCE_ACTIVE_STATUSES),
        ):
            if key != concurrency_key(
                service, active.trigger_event_details or {}, concurrency
            ):
                continue
            active = crud_flow_execution.lock_active_for_webhook(
                db, execution_id=active.id
            )
            if active is None:
                continue
            result = {"id": str(active.id), "status": active.status, "coalesced": True}
            if concurrency.mode == "forward_as_note":
                _forward_note(
                    db, flow=flow, execution=active, event=event, note_id=note_id
                )
                result["note_id"] = note_id
            return result
    if ci and ci.daily_execution_limit:
        day = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        if (
            crud_flow_execution.count_native_ci_starts(db, flow_id=flow.id, since=day)
            >= ci.daily_execution_limit
        ):
            return {"status": "daily_execution_limit"}
    return None

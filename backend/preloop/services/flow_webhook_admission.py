"""Serialized admission and operator-note forwarding for flow events."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_audit_log,
    crud_flow,
    crud_flow_execution,
    crud_project,
)
from preloop.models.crud.agent_control_command import (
    NATIVE_CI_DELIVERY_KEY,
    NATIVE_CI_FOLLOWUP_KEY,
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
    native_ci = event.get("_native_ci")
    expires = (
        None
        if native_ci
        else now + timedelta(seconds=operator_notes.DEFAULT_NOTE_TTL_SECONDS)
    )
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
    if native_ci:
        envelope[NATIVE_CI_DELIVERY_KEY] = {
            key: event["payload"].get(key)
            for key in (
                "provider",
                "forge_project_id",
                "project_id",
                "run_id",
                "attempt",
            )
        }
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
    *,
    readmit: bool = False,
    verified_key: str | None = None,
) -> dict[str, Any] | None:
    """Return a coalesced or skipped result, or hold the lock for insertion."""
    db = service.db
    crud_flow_execution.lock_webhook_admission(db, flow.id)
    if verified_key:
        # Another request may have committed while we waited for admission.
        duplicate = find_execution_for_delivery(
            db,
            flow_id=flow.id,
            delivery_key=verified_key,
            signed=True,
            window_seconds=int(
                (flow.webhook_config or {}).get("replay_window_seconds") or 300
            ),
        )
        if duplicate is not None:
            return {
                "id": str(duplicate.id),
                "status": duplicate.status,
                "coalesced": True,
                "replayed": True,
            }
    # An expired body fingerprint must not reuse a permanent note identity.
    windowed = verified_key == delivery_key and bool(
        verified_key and verified_key.startswith("content:")
    )
    note_id = _note_id(flow, None if windowed else delivery_key)
    if delivery_key and delivery_key != verified_key:
        duplicate = find_execution_for_delivery(
            db, flow_id=flow.id, delivery_key=delivery_key
        )
        if duplicate is not None:
            return {
                "id": str(duplicate.id),
                "status": duplicate.status,
                "coalesced": True,
            }
    if delivery_key and not windowed:
        note = (
            None
            if readmit
            else crud_agent_control_command.get_note(
                db, account_id=flow.account_id, note_id=note_id
            )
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
            if readmit:
                # This failure already tried forwarding. Keep it queued for
                # its own run when the project becomes available.
                return {"status": "waiting_for_project"}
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


def _stored_delivery(note: models.AgentControlCommand) -> dict[str, Any]:
    """Read the identity independently of any truncation in the model-facing note."""
    identity = note.envelope.get(NATIVE_CI_DELIVERY_KEY)
    if isinstance(identity, dict):
        return identity
    try:
        # Older forwarded CI notes kept the identity in the rendered body.
        event = json.loads(note.body or "")
        payload = event["payload"]
        return payload if isinstance(payload, dict) else {}
    except (ValueError, KeyError, TypeError):
        return {}


async def _verify_forwarded_ci(
    db: Session, flow: models.Flow, note: models.AgentControlCommand
) -> dict[str, Any] | str:
    """Return a reverified trigger event or the reason it can no longer run."""
    from preloop.services.ci_flow_webhook import (
        CIWebhookAuthenticationError,
        CIWebhookFilterError,
        Delivery,
        admit_delivery,
        ci_trigger_event,
    )

    config = (flow.webhook_config or {}).get("ci")
    if not flow.is_enabled or flow.trigger_event_source != "webhook" or config is None:
        return "native_ci_webhook_disabled"
    stored = _stored_delivery(note)
    if not stored:
        return "unrecoverable_delivery"
    project_id = stored.get("project_id")
    if project_id not in (flow.trigger_project_ids or ()):
        return "project_not_bound"
    forge_id = stored.get("forge_project_id")
    if forge_id is None:
        # Older notes predate the separate forge project id.
        project = crud_project.get(db, id=project_id)
        if project is None or not project.identifier.isdecimal():
            return "project_not_bound"
        forge_id = int(project.identifier)
    provider = stored.get("provider")
    run_id, attempt = stored.get("run_id"), stored.get("attempt")
    if provider not in ("github", "gitlab") or not all(
        type(value) is int and value > 0 for value in (forge_id, run_id, attempt)
    ):
        return "unrecoverable_delivery"
    try:
        failure = await admit_delivery(
            db,
            flow,
            Delivery(provider, forge_id, run_id, attempt),
            CIWebhookConfig.model_validate(config),
        )
    except CIWebhookAuthenticationError:
        return "project_not_bound"
    except CIWebhookFilterError as exc:
        return exc.reason
    if failure is None:
        return "not_current_failure"
    if failure["project_id"] != project_id:
        return "project_not_bound"
    return ci_trigger_event(flow.account_id, failure)


async def _readmit_ci_note(db: Session, note_id: UUID, flow_id: UUID) -> None:
    """Attempt a new execution or persist the reason admission filtered it out."""
    from preloop.services.flow_trigger_service import FlowTriggerService

    note = crud_agent_control_command.get(db, id=note_id)
    flow = crud_flow.get(db, id=flow_id)
    if note is None or flow is None or note.account_id != flow.account_id:
        return
    revision = flow.config_revision
    verified = await _verify_forwarded_ci(db, flow, note)
    if isinstance(verified, str):
        reason = verified
    else:
        service = FlowTriggerService(db)
        if service.matches_trigger_config(flow, verified):
            await service.trigger_flow(
                flow_id,
                trigger_event_data=verified,
                webhook_revision=revision,
                readmit_note_id=note_id,
            )
            return
        reason = "trigger_config"

    # A config edit during verification is retried against the new revision.
    if crud_flow.lock_revision(db, flow_id=flow_id) == revision:
        fresh = crud_agent_control_command.lock_readmittable_ci_note(
            db, note_id=note_id, flow_id=flow_id
        )
        if fresh is not None:
            crud_agent_control_command.finish_ci_followup(fresh, reason=reason)
    db.commit()


async def readmit_forwarded_ci_events(db: Session) -> None:
    """Recover undelivered failures after any terminal transition or API restart."""
    from preloop.services.flow_trigger_service import FlowDispatchError

    after = None
    while batch := crud_agent_control_command.list_readmittable_ci_notes(
        db, after=after, limit=50
    ):
        db.commit()
        for note_id, flow_id in batch:
            try:
                await _readmit_ci_note(db, note_id, flow_id)
            except FlowDispatchError as exc:
                # The execution and receipt committed. The normal dispatch
                # recovery owns retries of the queued run.
                logger.warning(
                    "Could not dispatch re-admitted CI run %s", exc.execution_id
                )
            except Exception as exc:
                logger.warning(
                    "Could not re-admit CI note %s: %s", note_id, type(exc).__name__
                )
            finally:
                db.rollback()
        after = batch[-1][0]


def forwarded_ci_events(
    db: Session, *, execution_id: UUID, account_id: UUID
) -> list[dict[str, Any]]:
    """Project delivery and re-admission receipts on the target execution."""
    return [
        {
            "note_id": note.command_id,
            "state": operator_notes.note_state(note),
            "delivery_channel": note.delivery_channel,
            "delivered_at": note.delivered_at,
            **note.envelope.get(NATIVE_CI_FOLLOWUP_KEY, {}),
        }
        for note in crud_agent_control_command.list_execution_ci_notes(
            db, account_id=account_id, execution_id=execution_id
        )
    ]

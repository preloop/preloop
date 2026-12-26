"""Persist-then-deliver dispatcher for Agent Control operator commands.

Operator prompts, flow executions on a persistent managed agent, and
in-session notices all need the same audited ``send_message`` path: persist
the envelope in ``agent_control_command`` before any WebSocket or NATS
attempt, then deliver at-least-once. This module is that shared core so the
endpoint does not own a second copy of the delivery contract.
"""

from __future__ import annotations

import logging
import shlex
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Optional, Union
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import agent_control_connection as control_connection
from preloop.models.crud import (
    crud_agent_control_command,
    crud_managed_agent_enrollment,
    crud_runtime_session,
)
from preloop.schemas.agent_control import AgentControlEnvelope, DeliveryPreview

logger = logging.getLogger(__name__)

SUPPORTED_CONTROL_AGENT_KINDS = {
    "hermes",
    "openclaw",
    "claude_code",
    "opencode",
    "pi",
    "deepseek",
    "codex",
    "nanobot",
}
# Pi and DeepSeek accept text on an already-open session only. Shared so the
# operator endpoint and persistent executor refuse start_new_session together.
CONTROL_NEW_SESSION_UNSUPPORTED_KINDS = {"pi", "deepseek"}

_UNAVAILABLE_DETAIL = "Managed agent command channel is unavailable"


class AgentControlDispatchError(Exception):
    """A managed-agent command could not be persisted or delivered.

    Attributes:
        status_code: HTTP status the operator endpoint maps this to.
    """

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class DispatchResult:
    """Outcome of persisting and attempting delivery of one command."""

    command_id: str
    envelope: AgentControlEnvelope
    local_delivery: bool
    subject: Optional[str]
    command_status: str
    expires_at: datetime
    command_ttl_seconds: int
    history_session_id: Optional[Union[UUID, str]] = None
    #: True when the prompt was stored to run after the current turn or
    #: after the agent reconnects, rather than sent now.
    queued: bool = False


#: Payload key on a queued prompt that must wait for its session to go idle.
HOLD_UNTIL_IDLE_KEY = "hold_until_idle"
#: Session turn states during which a held prompt stays queued.
BUSY_TURN_STATES = frozenset({"working", "waiting_for_approval"})
#: Command-mode reasons under which a typed line is queued as a prompt
#: instead of starting a turn now. A follow-up is always a prompt.
QUEUED_REASON_CODES = frozenset(
    {"turn_in_progress", "sidecar_update_required", "control_offline"}
)
#: Queued reasons whose prompt the server holds until the turn ends. An
#: offline prompt is simply left pending and redelivered on reconnect.
HELD_REASON_CODES = frozenset({"turn_in_progress", "sidecar_update_required"})


def publish_queue_event(
    *,
    account_id: Any,
    runtime_session_id: Any,
    kind: str,
    command_id: str,
    position: Optional[int] = None,
    reason: Optional[str] = None,
) -> None:
    """Tell session viewers a prompt joined or left the queue.

    Args:
        account_id: Account whose viewers see the session.
        runtime_session_id: Session the prompt targets; nothing is sent
            when it is unknown.
        kind: ``prompt_queued`` or ``prompt_dequeued``.
        command_id: The queued prompt's command id.
        position: 1-based queue place, for ``prompt_queued``.
        reason: ``sent`` or ``cancelled``, for ``prompt_dequeued``.
    """
    if runtime_session_id is None:
        return
    from preloop.services.session_progress_log import publish

    payload: dict[str, Any] = {"kind": kind, "queued_command_id": str(command_id)}
    if position is not None:
        payload["position"] = position
    if reason is not None:
        payload["reason"] = reason
    try:
        publish(str(account_id), str(runtime_session_id), payload)
    except Exception:  # noqa: BLE001 - a live hint must never fail a prompt
        logger.warning("Could not publish %s for %s", kind, command_id)


def held_prompt_is_releasable(envelope: dict[str, Any], session: Any) -> bool:
    """Say whether a pending command may be sent now.

    Args:
        envelope: Stored command envelope.
        session: Its runtime session row, or None when unknown.

    Returns:
        False only for a held prompt whose session is still mid-turn.
    """
    payload = envelope.get("payload") if isinstance(envelope, dict) else None
    if not isinstance(payload, dict) or not payload.get(HOLD_UNTIL_IDLE_KEY):
        return True
    if session is None or getattr(session, "ended_at", None) is not None:
        return True
    return getattr(session, "turn_state", None) not in BUSY_TURN_STATES


#: Ids the server can honor; a client shows a control only when listed.
SERVER_CONTROL_CAPABILITIES = (
    "send_text_prompt",
    "send_voice_transcript",
    "target_existing_session",
    "start_new_session",
    "interrupt",
    "request_takeover",
    "release",
    "queue_prompt",
    "set_model",
    "set_mode",
    "attachments_image",
    "attachments_file",
    "approval_scope_session",
    "approval_scope_always",
)
#: What an agent whose plugin reports no capability ids can do.
MINIMAL_CONTROL_CAPABILITIES = (
    "send_text_prompt",
    "target_existing_session",
    "queue_prompt",
)


def build_control_capabilities(
    capability_ids: Any,
    *,
    excluded: frozenset[str] = frozenset(),
    supports_interrupt: bool = False,
    approvals_through_preloop: bool = False,
) -> list[str]:
    """Capability ids for an agent, from what its plugin reported.

    Args:
        capability_ids: The plugin's ``capability_ids`` list, or None when
            the plugin did not report one (older plugins).
        excluded: Ids this agent kind cannot honor whatever it reports.
        supports_interrupt: The plugin advertised interrupt support.
        approvals_through_preloop: The agent's approvals are decided in
            Preloop (hook or plugin), so the server can remember a decision
            for the session or always whatever the plugin reports.

    Returns:
        The reported ids the server supports (the minimal set when none
        were reported), in :data:`SERVER_CONTROL_CAPABILITIES` order.
        ``queue_prompt`` is always present: the server queues every prompt
        that cannot start a turn right away.
    """
    if isinstance(capability_ids, (list, tuple)):
        enabled = {item for item in capability_ids if isinstance(item, str)}
    else:
        enabled = set(MINIMAL_CONTROL_CAPABILITIES)
    enabled |= {"send_text_prompt", "queue_prompt"}
    if supports_interrupt:
        enabled.add("interrupt")
    if approvals_through_preloop:
        enabled |= {"approval_scope_session", "approval_scope_always"}
    return [
        item
        for item in SERVER_CONTROL_CAPABILITIES
        if item in enabled and item not in excluded
    ]


def reported_choices(*reports: Any, current: Any = None) -> list[dict[str, str]]:
    """Normalize a plugin's model or mode list to ``{id, label}`` items.

    Args:
        *reports: Candidate lists; the first non-empty one is used. Items
            are strings or dicts with ``id`` and optional ``label``.
        current: The id the plugin reports as active. It is always kept and
            listed first, even when the report puts it past the cap or
            leaves it out.

    Returns:
        Up to 50 unique choices.
    """
    for report in reports:
        if not isinstance(report, list) or not report:
            continue
        choices: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in report:
            if isinstance(item, str):
                ident, label = item, item
            elif isinstance(item, dict) and isinstance(item.get("id"), str):
                ident = item["id"]
                raw_label = item.get("label")
                label = raw_label if isinstance(raw_label, str) else ident
            else:
                continue
            ident, label = ident[:200], str(label)[:200]
            if ident and ident not in seen:
                seen.add(ident)
                choices.append({"id": ident, "label": label})
        if not choices:
            continue
        if isinstance(current, str) and current:
            active = next((c for c in choices if c["id"] == current[:200]), None)
            if active is not None:
                choices.remove(active)
            choices.insert(0, active or {"id": current[:200], "label": current[:200]})
        return choices[:50]
    return []


#: Agent kinds whose control channel is a background sidecar service. An
#: OpenCode window plugin takes over from its sidecar while open, so with no
#: connection at all the sidecar is what stopped.
_SIDECAR_KINDS = frozenset({"claude_code", "codex", "opencode"})


def offline_reason_code(
    *,
    agent_kind: Optional[str],
    online: bool,
    configured: bool,
    active: bool = True,
    last_heartbeat_at: Optional[datetime] = None,
) -> Optional[str]:
    """Say why an agent cannot take a prompt right now.

    Args:
        agent_kind: The agent's kind.
        online: A control channel is connected.
        configured: A verified control plugin is installed.
        active: The agent's lifecycle state is active.
        last_heartbeat_at: Last control heartbeat, if any.

    Returns:
        None when online, else ``agent_inactive``, ``not_installed``,
        ``never_connected``, ``sidecar_stopped`` or ``disconnected``.
    """
    if online:
        return None
    if not active:
        return "agent_inactive"
    if not configured:
        return "not_installed"
    if last_heartbeat_at is None:
        return "never_connected"
    kind = str(agent_kind or "").lower()
    if kind in _SIDECAR_KINDS:
        return "sidecar_stopped"
    return "disconnected"


def control_offline_reason(db: Session, agent: Any) -> Optional[str]:
    """Offline reason for one managed agent row.

    Args:
        db: Database session.
        agent: Managed agent ORM row.

    Returns:
        See :func:`offline_reason_code`.
    """
    from preloop.services.agent_control_presence import control_heartbeat_is_fresh

    heartbeat = getattr(agent, "control_last_heartbeat_at", None)
    online = getattr(agent, "runtime_session_id", None) is not None and (
        control_heartbeat_is_fresh(heartbeat)
    )
    return offline_reason_code(
        agent_kind=getattr(agent, "agent_kind", None)
        or getattr(agent, "session_source_type", None),
        online=online,
        configured=agent_has_control_config(
            db, account_id=str(agent.account_id), agent=agent
        ),
        active=getattr(agent, "lifecycle_state", "active") == "active",
        last_heartbeat_at=heartbeat,
    )


def agent_has_control_config(db: Session, *, account_id: str, agent: Any) -> bool:
    """Return True when the agent is an allow-listed kind with verified config.

    Args:
        db: Database session.
        account_id: Owning account id.
        agent: Managed-agent ORM row.

    Returns:
        True when the kind is supported and an enrollment proved the control
        channel is configured. False for other kinds, even if a runtime is
        connected.
    """
    agent_kind = str(agent.agent_kind or agent.session_source_type or "").lower()
    if agent_kind not in SUPPORTED_CONTROL_AGENT_KINDS:
        return False

    enrollments = (
        crud_managed_agent_enrollment.get_latest_for_agent_by_type(
            db,
            account_id=account_id,
            agent_id=str(agent.id),
            enrollment_type="cli_managed_config",
        )
        or crud_managed_agent_enrollment.get_latest_for_agent(
            db, account_id=account_id, agent_id=str(agent.id)
        ),
        crud_managed_agent_enrollment.get_latest_for_agent_by_type(
            db,
            account_id=account_id,
            agent_id=str(agent.id),
            enrollment_type="runtime_plugin_control",
        ),
    )
    return any(control_enrollment_verified(enrollment) for enrollment in enrollments)


def control_enrollment_verified(enrollment: Any | None) -> bool:
    """Read the control-channel verification recorded by an enrollment."""
    validation = getattr(enrollment, "validation_result", None)
    return isinstance(validation, dict) and bool(
        validation.get("control_channel_configured")
        or (
            validation.get("control_plugin_verified")
            and validation.get("control_ws_url_ok")
            and validation.get("control_bearer_token_ok")
        )
    )


def command_source(metadata: dict[str, Any]) -> Optional[str]:
    """Best-effort originating surface (console|mobile|watch|api) for audit."""
    for key in ("source", "surface", "via", "device"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:32]
    return "api"


def build_operator_envelope(
    agent: Any,
    *,
    name: str,
    payload: dict[str, Any],
) -> AgentControlEnvelope:
    """Build a typed command envelope for a live managed agent.

    Args:
        agent: Managed-agent ORM row. Must currently hold a runtime session.
        name: Command name (``send_message``, ``request_takeover``, ...).
        payload: Command payload the runtime plugin already accepts.

    Returns:
        Envelope ready to persist and deliver.

    Raises:
        AgentControlDispatchError: When the agent has no live runtime session
            and the command is not a prompt. A prompt (``send_message``) to an
            offline agent is built anyway: it is stored pending and delivered
            in order when the agent reconnects (remote-control API, section 2).
    """
    if agent.runtime_session_id is None and name != "send_message":
        raise AgentControlDispatchError(
            "Managed agent is not online",
            status_code=409,
        )
    return AgentControlEnvelope(
        type="command",
        name=name,
        message_id=str(uuid.uuid4()),
        account_id=agent.account_id,
        managed_agent_id=agent.id,
        runtime_session_id=agent.runtime_session_id,
        session_source_type=agent.session_source_type,
        session_source_id=agent.session_source_id,
        timestamp=datetime.now(UTC),
        payload=payload,
    )


#: ``session_reference`` of the tracking row a ``start_new_session`` command
#: mints. The plugin runs that session itself, so it is never a terminal.
COMMAND_HISTORY_SESSION_REFERENCE = "Agent Control new session"


def create_command_history_session(
    db: Session,
    *,
    agent: Any,
    start_new_session: bool,
    target_session_id: Optional[Union[UUID, str]] = None,
    consuming_account_id: Optional[Union[UUID, str]] = None,
) -> Any:
    """Return the runtime session that should record this command's history.

    A ``start_new_session`` command mints a tracking session so later interrupt
    and log reads have a stable id. Targeting an existing session or the
    agent's current binding reuses that row.

    Args:
        db: Database session.
        agent: Managed-agent ORM row.
        start_new_session: Whether the command asked for a new session.
        target_session_id: Existing session the operator named, if any.

    Returns:
        Runtime session row, or None when there is no session to record on.
    """
    account_id = consuming_account_id or agent.account_id
    shared = str(account_id) != str(agent.account_id)
    if shared and not start_new_session and target_session_id is None:
        raise AgentControlDispatchError(
            "Shared agents require a new or consumer-owned session"
        )
    if target_session_id is not None:
        return crud_runtime_session.get_account_session(
            db,
            account_id=str(account_id),
            runtime_session_id=str(target_session_id),
        )
    if not start_new_session:
        if agent.runtime_session_id is None:
            return None
        return crud_runtime_session.get_account_session(
            db,
            account_id=str(account_id),
            runtime_session_id=str(agent.runtime_session_id),
        )

    if control_runtime(agent) in {"claude_code", "codex"} and not shared:
        # The harness start hook creates the canonical conversation row.
        return None
    if agent.session_source_type == "opencode" and not shared:
        from preloop.services.talk_capabilities import sidecar_features

        # A plugin with the command_session feature reports the ses_ id it ran
        # the command in; the server binds the command to that session.
        if sidecar_features(db, agent)["capabilities"].get("command_session"):
            return None

    now = datetime.now(UTC)
    command_session_id = f"{agent.session_source_id}-{uuid.uuid4()}"
    return crud_runtime_session.upsert_by_source(
        db,
        account_id=account_id,
        session_source_type=agent.session_source_type,
        session_source_id=command_session_id,
        session_reference=COMMAND_HISTORY_SESSION_REFERENCE,
        runtime_principal_type=agent.session_source_type,
        runtime_principal_id=agent.session_source_id,
        runtime_principal_name=agent.display_name,
        started_at=now,
        last_activity_at=now,
    )


def operator_still_authorized(db: Session, record: models.AgentControlCommand) -> bool:
    """Recheck a delayed operator command against the original consumer and actor."""
    from fastapi import HTTPException

    from preloop.models.crud import crud_managed_agent, crud_user
    from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable
    from preloop.services.member_scope import ensure_session_visible
    from preloop.utils.permissions import user_holds_permission

    account = record.consuming_account_id or record.account_id
    if not record.created_by_user_id or not record.managed_agent_id:
        return False
    user = crud_user.get(db, id=record.created_by_user_id, account_id=str(account))
    if (
        user is None
        or not user.is_active
        or not user_holds_permission(db, user, "control_managed_agent")
    ):
        return False
    agent = crud_managed_agent.get_visible_target(
        db, account_id=account, agent_id=record.managed_agent_id
    )
    if (
        agent is None
        or agent.lifecycle_state != "active"
        or not filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent])
    ):
        return False
    payload = record.envelope["payload"]
    target = payload.get("target_session_id")
    if target is None and payload.get("session_mode") == "current":
        target = record.runtime_session_id
    if target is None:
        return True
    session = crud_runtime_session.get_account_session(
        db, account_id=str(account), runtime_session_id=target
    )
    if session is None or ended_subagent_refused(db, session):
        return False
    try:
        ensure_session_visible(db, user, target)
    except HTTPException as exc:
        if exc.status_code in {403, 404}:
            return False
        raise
    if not session_matches_agent(session, agent):
        return False
    action = crud_agent_control_command.latest_session_action(
        db, account_id=agent.account_id, agent_id=agent.id, session_id=session.id
    )
    if action is None or action.command_id == record.command_id:
        return True
    # A hand-back or takeover after admission invalidates a queued send.
    return (
        action.status == "acked"
        and action.created_at <= record.created_at
        and (
            action.envelope.get("name") == "release"
            or action.created_by_user_id == user.id
        )
    )


def session_matches_agent(
    session: models.RuntimeSession, agent: models.ManagedAgent
) -> bool:
    """Check durable source or principal ownership, independent of recent activity."""
    return (
        session.session_source_type == agent.session_source_type
        and session.session_source_id == agent.session_source_id
    ) or (
        session.runtime_principal_type == agent.session_source_type
        and str(session.runtime_principal_id).split(":", 1)[0]
        == agent.session_source_id
    )


async def persist_and_deliver_command(
    db: Session,
    *,
    agent: Any,
    envelope: AgentControlEnvelope,
    source: Optional[str],
    created_by_user_id: Any = None,
    expires_at: Optional[datetime] = None,
    require_delivery: bool = True,
    consuming_account_id: Optional[Union[UUID, str]] = None,
    history_session_id: Optional[Union[UUID, str]] = None,
    hold_until_idle: bool = False,
    request_binding: dict[str, str] | None = None,
    bind_command: Callable[[str, UUID | str | None], None] | None = None,
) -> DispatchResult:
    """Persist one command then deliver it locally or via NATS.

    Args:
        db: Database session.
        agent: Managed-agent ORM row the envelope addresses.
        envelope: Fully built command envelope.
        source: Audit source stored on the command row.
        created_by_user_id: Optional operator user id.
        expires_at: Optional expiry; defaults to the configured TTL.
        require_delivery: When True, raise if neither local WS nor NATS
            accepted the envelope. When False, leave the row pending.
        request_binding: Server-only identity for an operator retry.
        bind_command: Optional flow binding written in the command transaction.
        hold_until_idle: Persist the command as a queued prompt without
            sending it. It is released by :func:`held_prompt_is_releasable`
            once its session's turn ends or the agent reconnects.

    Returns:
        DispatchResult with command id, delivery flags, and expiry.

    Raises:
        AgentControlDispatchError: When ``require_delivery`` is True and no
            delivery channel was available.
    """
    from preloop.api.endpoints.agent_control import (
        _publish_command,
        agent_control_manager,
    )

    now = datetime.now(UTC)
    command_ttl_seconds = int(settings.agent_control_command_ttl_seconds)
    command_expires_at = expires_at or (now + timedelta(seconds=command_ttl_seconds))
    envelope = envelope.model_copy(update={"expires_at": command_expires_at})
    if hold_until_idle:
        envelope = envelope.model_copy(
            update={"payload": {**envelope.payload, HOLD_UNTIL_IDLE_KEY: True}}
        )
    # A flow must be resumable by command ID as soon as the pending command
    # becomes visible, including to a reconnecting agent. Never await delivery
    # or release the transaction between these writes.
    try:
        crud_agent_control_command.create_command(
            db,
            account_id=agent.account_id,
            managed_agent_id=agent.id,
            runtime_session_id=history_session_id or envelope.runtime_session_id,
            consuming_account_id=consuming_account_id,
            command_id=envelope.message_id,
            envelope={
                **envelope.model_dump(mode="json"),
                **({"_client_request": request_binding} if request_binding else {}),
            },
            source=source,
            created_by_user_id=created_by_user_id,
            expires_at=command_expires_at,
            commit=bind_command is None,
        )
        if bind_command is not None:
            bind_command(envelope.message_id, history_session_id)
            db.commit()
    except Exception:
        db.rollback()
        raise
    delivery_agent_id = str(agent.id)
    await run_db_off_loop(partial(control_connection.release_read_transaction, db))
    command_status = "pending"
    subject: Optional[str] = None
    if hold_until_idle:
        db.commit()
        return DispatchResult(
            command_id=envelope.message_id,
            envelope=envelope,
            local_delivery=False,
            subject=None,
            command_status=command_status,
            expires_at=command_expires_at,
            command_ttl_seconds=command_ttl_seconds,
            history_session_id=history_session_id,
            queued=True,
        )
    local_delivery = await agent_control_manager.send_to_agent(
        managed_agent_id=delivery_agent_id,
        envelope=envelope,
    )
    if local_delivery:
        command_status = "delivered"
    if not local_delivery:
        from preloop.utils.control_credentials import protect_control_credentials

        protected = AgentControlEnvelope.model_validate(
            protect_control_credentials(envelope.model_dump(mode="json"))
        )
        subject = await _publish_command(protected)
        if subject is None and require_delivery:
            try:
                with db.begin_nested():
                    crud_agent_control_command.mark_failed(
                        db,
                        account_id=str(agent.account_id),
                        managed_agent_id=str(agent.id),
                        command_id=envelope.message_id,
                        error=_UNAVAILABLE_DETAIL,
                        commit=False,
                    )
                db.commit()
            except SQLAlchemyError:
                logger.error(
                    "Failed to mark Agent Control command %s failed",
                    envelope.message_id,
                )
            raise AgentControlDispatchError(
                _UNAVAILABLE_DETAIL,
                status_code=503,
            )
    return DispatchResult(
        command_id=envelope.message_id,
        envelope=envelope,
        local_delivery=local_delivery,
        subject=subject,
        command_status=command_status,
        expires_at=command_expires_at,
        command_ttl_seconds=command_ttl_seconds,
        history_session_id=history_session_id,
    )


async def dispatch_operator_message(
    db: Session,
    *,
    managed_agent: Any,
    text: str,
    metadata: Optional[dict[str, Any]] = None,
    start_new_session: bool = False,
    target_session_id: Optional[Union[UUID, str]] = None,
    source: Optional[str] = None,
    input_mode: str = "text",
    interrupt: bool = False,
    spawn_worktree: bool = False,
    voice: Optional[dict[str, Any]] = None,
    session_mode: Optional[str] = None,
    session_identity: Optional[dict[str, Any]] = None,
    created_by_user_id: Any = None,
    require_delivery: bool = True,
    expires_at: Optional[datetime] = None,
    consuming_account_id: Optional[Union[UUID, str]] = None,
    history_session_id: Optional[Union[UUID, str]] = None,
    hold_until_idle: bool = False,
    request_binding: dict[str, str] | None = None,
    bind_command: Callable[[str, UUID | str | None], None] | None = None,
) -> DispatchResult:
    """Build, persist, and deliver one ``send_message`` command.

    Args:
        db: Database session.
        managed_agent: Target managed-agent ORM row.
        text: Operator or flow prompt text.
        metadata: Envelope metadata the runtime already accepts.
        start_new_session: Ask the runtime to open a new session.
        target_session_id: Existing session to address, if any.
        source: Audit source for the command row.
        input_mode: ``text`` or ``voice_transcript``.
        interrupt: When True, the runtime should interrupt the target session.
        spawn_worktree: Optional worktree flag forwarded in the payload.
        voice: Optional voice payload.
        session_mode: ``new``, ``existing``, or ``current``. Derived when omitted.
        session_identity: Extra payload keys for an existing session.
        created_by_user_id: Optional operator user id.
        require_delivery: See :func:`persist_and_deliver_command`.
        expires_at: Optional command expiry.
        request_binding: Server-only identity for an operator retry.
        bind_command: See :func:`persist_and_deliver_command`.
        hold_until_idle: Queue the prompt until the session's turn ends.

    Returns:
        DispatchResult for the persisted command.

    Raises:
        AgentControlDispatchError: When the agent is offline or delivery
            is required and no channel was available.
    """
    if consuming_account_id is not None and str(consuming_account_id) != str(
        managed_agent.account_id
    ):
        from preloop.models.crud.resource_share import crud_resource_share

        visible = crud_resource_share.visible_resource(
            db,
            account_id=consuming_account_id,
            resource_type="managed_agent",
            resource_id=managed_agent.id,
        )
        if visible is None:
            raise AgentControlDispatchError("Managed agent not found", status_code=404)
        if not start_new_session and target_session_id is None:
            raise AgentControlDispatchError(
                "Shared agents require a consumer-owned session"
            )
        if history_session_id is None:
            history = create_command_history_session(
                db,
                agent=managed_agent,
                start_new_session=start_new_session,
                target_session_id=target_session_id,
                consuming_account_id=consuming_account_id,
            )
            if history is None:
                raise AgentControlDispatchError(
                    "Consumer runtime session not found", status_code=404
                )
            history_session_id = history.id
    resolved_metadata = dict(metadata or {})
    if history_session_id is not None:
        resolved_metadata["runtime_session_id"] = str(history_session_id)
        if consuming_account_id is not None and str(consuming_account_id) != str(
            managed_agent.account_id
        ):
            from preloop.models.crud import crud_api_key
            from preloop.models.crud.resource_share import crud_resource_share

            gateway = dict(resolved_metadata.get("gateway") or {})
            token = gateway.get("api_key")
            if not token:
                if created_by_user_id is None:
                    raise AgentControlDispatchError(
                        "Shared targets require a consumer runtime credential"
                    )
                _, token = crud_api_key.create_runtime_key(
                    db,
                    name="Shared agent session",
                    account_id=consuming_account_id,
                    user_id=created_by_user_id,
                    scopes=["mcp:read", "mcp:write"],
                    expires_at=datetime.now(UTC) + timedelta(hours=24),
                    commit=False,
                )
            crud_resource_share.bind_runtime_key(
                db,
                account_id=consuming_account_id,
                agent=managed_agent,
                token=token,
                runtime_session_id=history_session_id,
            )
            gateway.update(
                api_key=token,
                api_url=settings.preloop_url,
                base_url=f"{settings.preloop_url.rstrip('/')}/api/v1/gateway",
            )
            resolved_metadata["gateway"] = gateway
    if session_mode is None:
        if start_new_session:
            session_mode = "new"
        elif target_session_id is not None:
            session_mode = "existing"
        else:
            session_mode = "current"
    payload: dict[str, Any] = {
        "text": text,
        "metadata": resolved_metadata,
        "input_mode": input_mode,
        "session_mode": session_mode,
        "target_session_id": str(target_session_id) if target_session_id else None,
        "start_new_session": start_new_session,
        "voice": voice or {},
        "spawn_worktree": spawn_worktree,
        "interrupt": interrupt,
    }
    if session_identity:
        payload.update(session_identity)
    envelope = build_operator_envelope(
        managed_agent,
        name="send_message",
        payload=payload,
    )
    if start_new_session and (
        control_runtime(managed_agent) in {"claude_code", "codex"}
        or history_session_id is None
    ):
        # A new conversation never runs in the agent's current session; the
        # plugin's command_session report binds it once the harness made one.
        envelope = envelope.model_copy(
            update={"runtime_session_id": history_session_id}
        )
    elif target_session_id is not None:
        envelope = envelope.model_copy(update={"runtime_session_id": target_session_id})
    return await persist_and_deliver_command(
        db,
        agent=managed_agent,
        envelope=envelope,
        source=source or command_source(resolved_metadata),
        created_by_user_id=created_by_user_id,
        expires_at=expires_at,
        require_delivery=require_delivery,
        consuming_account_id=consuming_account_id,
        history_session_id=history_session_id,
        hold_until_idle=hold_until_idle,
        request_binding=request_binding,
        bind_command=bind_command,
    )


# --- terminal attach (#1150) -------------------------------------------------

#: Delivery states a client shows for one operator command, in order. The
#: command row stores pending|delivered|acked|failed|expired|cancelled; a
#: successful result leaves the row ``acked`` and stores the result in the
#: envelope, so "finished" is derived from that.
COMMAND_DELIVERY_STATES = (
    "queued",
    "delivered",
    "started",
    "finished",
    "failed",
    "expired",
    "cancelled",
)
TERMINAL_COMMAND_DELIVERY_STATES = frozenset(
    {"finished", "failed", "expired", "cancelled"}
)


def command_delivery_state(record: Any) -> tuple[str, Optional[str]]:
    """Map a stored command row to the state an operator sees.

    Args:
        record: ``AgentControlCommand`` row.

    Returns:
        ``(delivery_state, result_status)``. ``result_status`` is the
        runtime's own status for a finished command (``completed`` when it
        did not say), else None.
    """
    from preloop.models.crud.agent_control_command import (
        COMMAND_RESULT_ENVELOPE_KEY,
    )

    envelope = record.envelope if isinstance(record.envelope, dict) else {}
    result = envelope.get(COMMAND_RESULT_ENVELOPE_KEY)
    result_status: Optional[str] = None
    if isinstance(result, dict):
        result_status = str(result.get("status") or "completed")
    status = str(record.status or "pending")
    if status == "failed":
        return "failed", result_status or "failed"
    if status in {"expired", "cancelled"}:
        return status, result_status
    if result_status is not None:
        if result_status in {"failed", "error"}:
            return "failed", result_status
        return "finished", result_status
    if status == "acked":
        return "started", None
    if status == "delivered":
        return "delivered", None
    return "queued", None


@dataclass(frozen=True)
class SessionControlMode:
    """Whether a typed line on an attached session can start a new turn.

    ``mode`` is ``command`` when the session belongs to an active managed
    agent with a verified Agent Control plugin and a live control
    connection, and ``note`` otherwise. ``reason_code`` and ``reason`` say
    why a session is in note mode, in words an operator can act on.
    """

    mode: str
    reason_code: Optional[str]
    reason: Optional[str]
    agent: Any = None
    #: Set when no managed agent runs the session: the kind shown to the
    #: operator and where a command-mode line is sent (runner sessions).
    kind: Optional[str] = None
    send_path: Optional[str] = None
    herdr_target: Optional[dict[str, str]] = None
    # A shared daemon can steer a loaded TUI thread without owning its SDK session.
    daemon_thread_id: Optional[str] = None

    @property
    def queued(self) -> bool:
        """True when a line is stored as a prompt that runs later."""
        return self.mode == "command" and self.reason_code in QUEUED_REASON_CODES

    @property
    def hold_until_idle(self) -> bool:
        """True when the server holds the prompt until the turn ends."""
        return self.mode == "command" and self.reason_code in HELD_REASON_CODES

    def preview(self, session: Any) -> DeliveryPreview:
        """Describe the same route used when the operator sends a line."""
        if self.queued:
            return DeliveryPreview(
                state="queued",
                description=self.reason or "Queued as the next prompt",
            )
        if self.mode == "command":
            if self.daemon_thread_id:
                return DeliveryPreview(
                    state="delivered_now", description="Sends to the live Codex thread"
                )
            if self.reason_code == "runner_away":
                return DeliveryPreview(
                    state="resumes_session",
                    description=self.reason
                    or "The runner resumes this session when it reconnects",
                )
            if (
                native_control_session(self.agent, session)
                and self.herdr_target is None
                and (
                    session.ended_at is not None
                    or getattr(session, "turn_state", None)
                    not in {"working", "waiting_for_approval"}
                )
            ):
                return DeliveryPreview(
                    state="resumes_session",
                    description="Resumes this session with your prompt",
                )
            return DeliveryPreview(
                state="delivered_now", description="Sends a prompt to this session"
            )
        if (
            self.reason_code in {"turn_in_progress", "terminal_session", "not_managed"}
            or (
                not native_control_session(self.agent, session)
                and self.reason_code != "session_ended"
            )
        ) and getattr(session, "control_owned", None) is not True:
            return DeliveryPreview(
                state="next_step",
                description=self.reason or "Delivered at the agent's next step",
            )
        return DeliveryPreview(
            state="unavailable",
            description=self.reason or "This session is unavailable",
        )

    @property
    def delivery(self) -> str:
        """``turn`` when a line starts an agent turn, ``note`` otherwise."""
        return "turn" if self.mode == "command" else "note"


#: Reason shown when a line arrives while the session's turn is running.
QUEUED_TURN_REASON = "Queued; runs as the next prompt when this turn ends"


#: Note-mode reason for a live session the agent's plugin cannot type into.
TERMINAL_SESSION_REASON_CODE = "terminal_session"
TERMINAL_SESSION_REASON = (
    "this session runs in a terminal that Preloop cannot type into; a line is "
    "a note it reads at its next tool call, at the end of this turn, or with "
    "your next prompt in the terminal"
)


def _is_command_history_session(agent: Any, session: Any) -> bool:
    """Say whether ``session`` is a tracking row minted for a new session.

    ``start_new_session`` records its turns on a Preloop-created row
    (``create_command_history_session``) whose id no plugin reports. The
    plugin started that session itself, so follow-up lines are commands.
    """
    source_id = str(session.session_source_id or "")
    return (
        session.session_reference == COMMAND_HISTORY_SESSION_REFERENCE
        and session.session_source_type == agent.session_source_type
        and source_id.startswith(f"{agent.session_source_id}-")
    )


ENDED_SUBAGENT_REASON = "This subagent has ended. Open its parent session to continue."


def is_ended_subagent(session: models.RuntimeSession) -> bool:
    """Identify completed children even if their parent row has been deleted."""
    return getattr(session, "ended_at", None) is not None and bool(
        getattr(session, "parent_session_id", None)
        or getattr(session, "subagent_role", None)
    )


def resumable_worker(db: Session, session: Any) -> bool:
    """Whether an ended child is a ``preloop spawn`` worker that can be resumed.

    A worker started by ``preloop spawn`` is a process of its own, with its
    own harness session id and start directory, so its sidecar can resume it
    like any top-level session. A subagent that lives inside its parent's
    process has an id shaped ``parent:agent`` or a role, and cannot.

    Args:
        db: Database session.
        session: ``RuntimeSession`` row.

    Returns:
        True only for a spawn-backed session with a native id of its own.
    """
    if getattr(session, "subagent_role", None) or not getattr(session, "id", None):
        return False
    from preloop.models.crud import session_supervision
    from preloop.services.agent_session_headers import harness_resume_id

    native = harness_resume_id(
        str(getattr(session, "session_source_type", "") or ""),
        str(getattr(session, "session_source_id", "") or ""),
        getattr(session, "runtime_principal_id", None),
    )
    if not native:
        return False
    account_id = str(session.account_id)
    spawn = session_supervision.latest_spawns(db, account_id, [session.id]).get(
        session.id
    )
    if spawn is None:
        return False
    # Never on another machine: the worker's directory means nothing there.
    # This holds for a prompt from Talk as for a decision in the Inbox.
    from preloop.services.continuation import host_blocker

    agent = session_managed_agent(db, account_id=account_id, session=session)
    return agent is None or host_blocker(spawn, agent) is None


def ended_subagent_refused(db: Session, session: Any) -> bool:
    """Whether an ended child must be continued through its parent.

    Args:
        db: Database session.
        session: ``RuntimeSession`` row.

    Returns:
        True for an ended subagent that is not a resumable spawned worker.
    """
    return is_ended_subagent(session) and not resumable_worker(db, session)


def resume_command(session: Any, agent: Any = None) -> Optional[str]:
    """Exact shell command when the launch directory and harness id are known."""
    directory = getattr(session, "start_directory", None)
    native = native_session_id(session, agent)
    if not directory or not native or not native_control_session(agent, session):
        return None
    harness = (
        "claude --resume"
        if session.session_source_type == "claude_code"
        else "codex resume"
    )
    if session.session_source_type == "custom":
        # The server cannot infer the local profile path from the agent name.
        harness = 'CODEX_HOME="${CODEX_HOME:?Set CODEX_HOME to the registered profile}" codex resume'
    return f"cd {shlex.quote(directory)} && {harness} {shlex.quote(native)}"


def control_runtime(agent: Any) -> str:
    """Resolve the control protocol without changing the registered principal."""
    source = getattr(agent, "session_source_type", "")
    if source == "custom" and getattr(agent, "agent_kind", None) == "codex":
        return "codex"
    return source


def native_control_session(agent: Any, session: Any) -> bool:
    """Recognize native sessions, including an explicitly registered Codex."""
    return session.session_source_type in {"claude_code", "codex"} or (
        session.session_source_type == "custom"
        and control_runtime(agent) == "codex"
        and agent.session_source_type == "custom"
    )


def native_session_id(session: Any, agent: Any = None) -> Optional[str]:
    """Return the harness identity without the durable principal prefix."""
    source = str(session.session_source_id or "")
    if session.session_reference == COMMAND_HISTORY_SESSION_REFERENCE:
        return None
    if session.session_source_type == "custom" and native_control_session(
        agent, session
    ):
        prefix = f"{agent.session_source_id}:"
        return (source[len(prefix) :] or None) if source.startswith(prefix) else None
    if session.session_source_type in {"claude_code", "codex"}:
        from preloop.services.agent_session_headers import harness_resume_id

        return harness_resume_id(
            session.session_source_type,
            source,
            getattr(session, "runtime_principal_id", None),
        )
    if session.session_source_type == "opencode":
        # Stored as ``<principal>:ses_…``; OpenCode addresses only ``ses_…``.
        _, separator, native = source.rpartition(":")
        if separator and native.startswith("ses_"):
            return native
    return source or None


def live_codex_daemon_thread(
    db: Session, agent: Any, session: Any, *, now: Optional[datetime] = None
) -> Optional[str]:
    """Return a live, connection-bound daemon target, never a resume grant."""
    from preloop.services.agent_control_presence import control_heartbeat_is_fresh
    from preloop.services.talk_capabilities import sidecar_features

    if (
        session.session_source_type != getattr(agent, "session_source_type", None)
        or session.ended_at is not None
        or getattr(session, "control_owned", None) is True
        or (getattr(session, "terminal_location", None) or {}).get("multiplexer")
        == "herdr"
        or control_runtime(agent) != "codex"
        or getattr(agent, "control_session_mode", None) == "local"
        or not getattr(agent, "control_connection_id", None)
        or not getattr(agent, "runtime_session_id", None)
        or str(agent.account_id) != str(session.account_id)
        or not control_heartbeat_is_fresh(agent.control_last_heartbeat_at, now=now)
    ):
        return None
    native = native_session_id(session, agent)
    reachable = agent.control_reachable_session_ids
    if not native or not isinstance(reachable, list) or native not in reachable:
        return None
    features = sidecar_features(db, agent)
    daemon = features.get("daemon_thread_ids")
    if not isinstance(daemon, list) or native not in daemon:
        return None
    if native in (features.get("owned_session_ids") or []):
        return None
    return native


def sidecar_owns_live_session(db: Session, agent: Any, session: Any) -> bool:
    """Recognize a current SDK session, including rows created before ownership hooks."""
    reachable = getattr(agent, "control_reachable_session_ids", None)
    if (
        getattr(session, "control_owned", None) is False
        or getattr(session, "ended_at", None) is not None
        or getattr(agent, "control_session_mode", None) != "remote"
        or not isinstance(reachable, list)
    ):
        return False
    native = native_session_id(session, agent)
    if not native or native not in reachable:
        return False
    if getattr(session, "control_owned", None) is True:
        return True
    from preloop.services.talk_capabilities import sidecar_features

    return native in (sidecar_features(db, agent).get("owned_session_ids") or [])


def session_reachable_by_control(agent: Any, session: Any) -> bool:
    """Say whether the agent's control plugin can drive ``session`` itself.

    A plugin reports the native session ids it can drive (sessions it owns
    through its SDK, and a launcher session it holds locally) in every
    presence frame. A session outside that list is a plain terminal session:
    sending it a command would make the plugin resume the same native
    session in a second process and fork the user's transcript.

    Args:
        agent: The managed agent that owns the session.
        session: ``RuntimeSession`` row.

    Returns:
        True when a command can reach this session.
    """
    if (
        getattr(session, "control_owned", None) is False
        and getattr(session, "ended_at", None) is None
    ):
        return False
    if native_control_session(agent, session) and (
        getattr(session, "control_owned", False) is True
        or getattr(session, "ended_at", None) is not None
    ):
        return native_session_id(session, agent) is not None
    reachable = getattr(agent, "control_reachable_session_ids", None)
    if reachable is None:
        # The plugin predates the list; keep the earlier behaviour.
        return True
    if agent.runtime_session_id is not None and str(session.id) == str(
        agent.runtime_session_id
    ):
        return True
    if (
        session.session_source_type == agent.session_source_type
        and session.session_source_id == agent.session_source_id
    ):
        return True
    if _is_command_history_session(agent, session):
        return True
    native = native_session_id(session, agent)
    return bool(native) and native in {str(item) for item in reachable}


def session_managed_agent(db: Session, *, account_id: str, session: Any) -> Any:
    """Return the managed agent that owns ``session``, or None.

    Uses the same two identities the command endpoint accepts for
    ``target_session_id``: the session's own source, then its runtime
    principal. Anything this returns therefore passes that check.
    """
    from preloop.models.crud import crud_managed_agent

    pairs = (
        (session.session_source_type, session.session_source_id),
        (
            getattr(session, "runtime_principal_type", None),
            getattr(session, "runtime_principal_id", None),
        ),
    )
    for source_type, source_id in pairs:
        if not source_type or not source_id:
            continue
        agent = crud_managed_agent.get_by_source(
            db,
            account_id=account_id,
            session_source_type=str(source_type),
            session_source_id=str(source_id).split(":", 1)[0],
        )
        if agent is not None:
            return agent
    return None


#: ``RuntimeSession.session_source_type`` of a runner-hosted session (#1482).
RUNNER_SESSION_SOURCE_TYPE = "runner_session"


def _runner_session_control_mode(
    db: Session, *, account_id: str, session: Any
) -> SessionControlMode:
    """Command mode for a live runner-hosted session whose runner is online.

    The runner itself is the host, so there is no managed agent: a typed line
    becomes the next turn through ``send_path``. Notes and approvals keep
    working as for every governed session.
    """
    from preloop.models.crud import crud_runner_remote_session
    from preloop.services.runner_service import is_online
    from preloop.services.runner_sessions import (
        AWAY_FROM_STATES,
        RUNNER_AWAY,
        away_window_expired,
        runner_away_window,
        runner_session_turns_path,
    )

    row = crud_runner_remote_session.get_by_runtime_session(
        db, account_id=account_id, runtime_session_id=session.id
    )
    kind = RUNNER_SESSION_SOURCE_TYPE
    if row is None:
        return SessionControlMode(
            "note",
            "not_managed",
            "this runner session has no record on the server; a line is a note",
            kind=kind,
        )
    if not row.is_live or row.stop_mode:
        return SessionControlMode(
            "note",
            "session_ended",
            "the session has ended; nothing can be sent",
            kind=kind,
        )
    runner = db.get(models.FlowRunner, row.runner_id)
    away = (
        runner_away_window(row, runner)
        if row.state in (RUNNER_AWAY, *AWAY_FROM_STATES)
        else None
    )
    if row.state == RUNNER_AWAY and away_window_expired(row):
        # Past the deadline a held turn would be dropped; keep the line as
        # a note. The sweep ends the session.
        return SessionControlMode(
            "note",
            "session_ended",
            "the runner stayed away past the resume window; the session is "
            "ending and a line is kept as a note",
            kind=kind,
        )
    if away is not None:
        # #1509: a started session keeps taking turns while its runner is
        # asleep or offline; the turn is held and runs on reconnect.
        until = away["resume_until"].replace(tzinfo=UTC).isoformat()
        return SessionControlMode(
            "command",
            RUNNER_AWAY,
            f"the runner hosting this session is {away['presence']}; a line is "
            f"held and starts the next turn when it reconnects, if it does by "
            f"{until}",
            kind=kind,
            send_path=runner_session_turns_path(session.id),
        )
    if runner is None or not is_online(runner):
        return SessionControlMode(
            "note",
            "control_offline",
            "the runner hosting this session is offline; a line is a note until "
            "it reconnects",
            kind=kind,
        )
    return SessionControlMode(
        "command",
        None,
        None,
        kind=kind,
        # Keyed by the runtime session id, per contract C.
        send_path=runner_session_turns_path(session.id),
    )


def resolve_session_control_mode(
    db: Session,
    *,
    account_id: str,
    session: Any,
    now: Optional[datetime] = None,
) -> SessionControlMode:
    """Decide command or note mode for one attached session.

    Args:
        db: Database session.
        account_id: Caller's account.
        session: ``RuntimeSession`` row already scoped to ``account_id``.
        now: Override for tests.

    Returns:
        The mode, the reason for note mode, and the managed agent if any.
    """
    from preloop.services.agent_control_presence import (
        AGENT_CONTROL_PRESENCE_TTL,
        control_heartbeat_is_fresh,
    )

    if ended_subagent_refused(db, session):
        return SessionControlMode("note", "session_ended", ENDED_SUBAGENT_REASON)
    if (
        session.session_source_type == RUNNER_SESSION_SOURCE_TYPE
        and session.ended_at is None
    ):
        return _runner_session_control_mode(db, account_id=account_id, session=session)
    agent = session_managed_agent(db, account_id=account_id, session=session)
    if session.ended_at is not None and not native_control_session(agent, session):
        return SessionControlMode(
            "note", "session_ended", "the session has ended; nothing can be sent"
        )
    location = getattr(session, "terminal_location", None) or {}
    live_owner = sidecar_owns_live_session(db, agent, session)
    owned = live_owner or getattr(session, "control_owned", None)
    if (
        location.get("multiplexer") == "herdr"
        and (location.get("pane_closed_at") or location.get("state") == "closed")
        and not live_owner
    ):
        return SessionControlMode(
            "note", "herdr_unavailable", "The herdr pane has closed.", agent
        )
    daemon_thread = live_codex_daemon_thread(db, agent, session, now=now)
    if (
        daemon_thread
        and agent.lifecycle_state == "active"
        and (agent.agent_kind or agent.session_source_type) == "codex"
        and agent_has_control_config(db, account_id=account_id, agent=agent)
    ):
        return SessionControlMode(
            "command", None, None, agent, daemon_thread_id=daemon_thread
        )
    ownership_unavailable = None
    if native_control_session(agent, session) and session.ended_at is None:
        if owned is False:
            ownership_unavailable = SessionControlMode(
                "note", TERMINAL_SESSION_REASON_CODE, TERMINAL_SESSION_REASON, agent
            )
        elif owned is None:
            last = getattr(session, "last_activity_at", None) or getattr(
                session, "started_at", None
            )
            if isinstance(last, datetime):
                last = last if last.tzinfo else last.replace(tzinfo=UTC)
            if (
                isinstance(last, datetime)
                and (now or datetime.now(UTC)) - last
                <= crud_runtime_session.ACTIVE_WINDOW
            ):
                ownership_unavailable = SessionControlMode(
                    "note",
                    TERMINAL_SESSION_REASON_CODE
                    if agent is not None
                    else "not_managed",
                    TERMINAL_SESSION_REASON
                    if agent is not None
                    else "This session receives notes at its next tool or model call",
                    agent,
                )
            else:
                ownership_unavailable = SessionControlMode(
                    "note",
                    "session_owner_unknown",
                    "Cannot confirm that this older session is still open. Resume it locally from its original directory, then retry.",
                    agent,
                )
    location = getattr(session, "terminal_location", None) or {}
    if ownership_unavailable is not None and location.get("multiplexer") != "herdr":
        return ownership_unavailable
    if agent is None:
        if native_control_session(agent, session):
            return SessionControlMode(
                "note",
                "session_unavailable",
                "No managed agent can resume this session.",
            )
        return SessionControlMode(
            "note",
            "not_managed",
            "this session is governed through hooks or the gateway, not run by "
            "an Agent Control agent; a line is a note read at its next tool or "
            "model call",
        )
    if (
        native_control_session(agent, session)
        and session.ended_at is None
        and owned is not True
        and getattr(session, "turn_state", None) in {"working", "waiting_for_approval"}
    ):
        return SessionControlMode(
            "command", "turn_in_progress", QUEUED_TURN_REASON, agent
        )
    kind = str(agent.agent_kind or agent.session_source_type or "").lower()
    name = agent.display_name or kind or "the agent"
    if kind not in SUPPORTED_CONTROL_AGENT_KINDS:
        return SessionControlMode(
            "note",
            "unsupported_kind",
            f"{name} ({kind}) does not take commands through Agent Control; "
            "a line is a note read at its next tool or model call",
            agent,
        )
    if agent.lifecycle_state != "active":
        return SessionControlMode(
            "note",
            "agent_inactive",
            f"{name} is {agent.lifecycle_state}, so it cannot take commands",
            agent,
        )
    if ownership_unavailable is not None:
        unavailable = ownership_unavailable
    elif not agent_has_control_config(db, account_id=account_id, agent=agent):
        unavailable = SessionControlMode(
            "note",
            "no_control_plugin",
            f"{name} has no verified Agent Control plugin. Run preloop agents install-plugin to configure it.",
            agent,
        )
    elif agent.runtime_session_id is None or not control_heartbeat_is_fresh(
        agent.control_last_heartbeat_at, now=now
    ):
        seconds = int(AGENT_CONTROL_PRESENCE_TTL.total_seconds())
        unavailable = SessionControlMode(
            "command",
            "control_offline",
            f"{name} has no live Agent Control connection (no heartbeat in the "
            f"last {seconds}s). Your prompt is queued and runs when it "
            "reconnects.",
            agent,
        )
    elif not session_reachable_by_control(agent, session):
        if owned is True:
            return SessionControlMode(
                "note",
                "session_unavailable",
                "No resumable harness session id was reported.",
                agent,
            )
        unavailable = SessionControlMode(
            "note",
            TERMINAL_SESSION_REASON_CODE,
            TERMINAL_SESSION_REASON,
            agent,
        )
    elif (
        not live_owner
        and native_control_session(agent, session)
        and not getattr(session, "start_directory", None)
    ):
        unavailable = SessionControlMode(
            "note",
            "session_directory_unknown",
            "The original working directory was not recorded. Resume locally from that directory to register it, then retry.",
            agent,
        )
    else:
        if (
            native_control_session(agent, session)
            and owned is True
            and not live_owner
            and getattr(session, "turn_state", None)
            in {"working", "waiting_for_approval"}
        ):
            from preloop.services.talk_capabilities import (
                require_features,
                sidecar_features,
                TalkCapabilityError,
            )

            try:
                require_features(sidecar_features(db, agent), ["followup_prompts"])
            except TalkCapabilityError as exc:
                return SessionControlMode(
                    "command",
                    "sidecar_update_required",
                    f"{exc} Your prompt is queued and runs when this turn ends.",
                    agent,
                )
        if (
            getattr(session, "turn_state", None) in {"working", "waiting_for_approval"}
            and session.ended_at is None
            and owned is not True
        ):
            return SessionControlMode(
                "command", "turn_in_progress", QUEUED_TURN_REASON, agent
            )
        return SessionControlMode("command", None, None, agent)
    if owned is True:
        return unavailable
    # One additional delivery rung, only after sidecar resume was unavailable.
    from preloop.models.crud.herdr_command import assess_target

    target, pane_reason = assess_target(
        db, account_id=account_id, session=session, agent=agent
    )
    if target is not None:
        return SessionControlMode("command", None, None, agent, herdr_target=target)
    location = getattr(session, "terminal_location", None) or {}
    if location.get("multiplexer") == "herdr":
        if location.get("state") == "working":
            return SessionControlMode(
                "command", "turn_in_progress", QUEUED_TURN_REASON, agent
            )
        if location.get("state") == "blocked":
            return SessionControlMode(
                "note",
                "agent_blocked",
                "The agent is waiting at a terminal dialog. Handle it locally.",
                agent,
            )
        return SessionControlMode(
            "note",
            "herdr_unavailable",
            pane_reason,
            agent,
        )
    return unavailable

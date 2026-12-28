"""Managed-agent control-plane WebSocket and operator command endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Awaitable, Callable, Optional, TypeVar, Union

import anyio
import nats.errors
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from starlette import status
from starlette.requests import Request
from starlette.responses import Response

from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable
from preloop.services.member_scope import ensure_session_visible
from preloop.services.talk_capabilities import plugin_reports_capability
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.auth import get_current_active_user
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.api.auth.jwt import (
    RuntimeBearerAuthContext,
    authenticate_runtime_bearer_token,
)
from preloop.config import settings
from preloop.api.auth.approval_credentials import requester_fields
from preloop.models import models
from preloop.models.crud.herdr_command import is_herdr_command
from preloop.models.crud import (
    crud_agent_control_command,
    crud_audit_log,
    crud_managed_agent,
    crud_managed_agent_enrollment,
    crud_runtime_session,
    crud_runtime_session_activity,
)
from preloop.models.crud import agent_control_connection as control_connection
from preloop.models.crud import (
    agent_control_command as crud_agent_control_command_module,
)
from preloop.models.crud.agent_control_connection import AgentControlConnectionContext
from preloop.models.db.session import get_db_session
from preloop.utils.redaction import redact_dict
from preloop.schemas.agent_control import (
    AgentControlCommandResponse,
    AgentControlReceipt,
    AgentControlCommandStatusResponse,
    AgentControlEnvelope,
    AgentControlEnvelopeType,
    AgentControlInboundEnvelope,
    AgentControlSendMessageRequest,
    AgentControlSessionActionRequest,
    AgentControlSessionSettingRequest,
    AgentControlSessionMode,
    AgentControlVoiceTranscriptRequest,
    RuntimeSessionControlResponse,
)
from preloop.services.sidecar_versions import REQUIRED_SIDECAR_VERSIONS
from preloop.services.session_search_index import request_embedding
from preloop.services import continuation_workers, session_progress_log, talk_push
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_AGENT_CONTROL,
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    ACCOUNT_TOPIC_SESSION_PROGRESS,
    build_account_event,
    emit_account_event,
)
from preloop.sync.services.event_bus import get_nats_client
from preloop.services.agent_control_dispatch import (
    CONTROL_NEW_SESSION_UNSUPPORTED_KINDS,
    ENDED_SUBAGENT_REASON,
    SUPPORTED_CONTROL_AGENT_KINDS,
    TERMINAL_COMMAND_DELIVERY_STATES,
    AgentControlDispatchError,
    agent_has_control_config,
    build_operator_envelope,
    command_delivery_state,
    command_source,
    create_command_history_session,
    dispatch_operator_message,
    persist_and_deliver_command,
    operator_still_authorized,
    session_matches_agent,
    TERMINAL_SESSION_REASON,
    TERMINAL_SESSION_REASON_CODE,
    ended_subagent_refused,
    is_ended_subagent,
    native_session_id,
    control_runtime,
    native_control_session,
    live_codex_daemon_thread,
    resolve_session_control_mode,
    resumable_worker,
    session_managed_agent,
    session_reachable_by_control,
    sidecar_owns_live_session,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Close code sent to an evicted WebSocket so clients can distinguish eviction
# from other closures and skip immediate reconnection.  The Python client
# already defines the same value as ``EVICTION_CLOSE_CODE`` in
# ``integrations/agent_control/core.py``; keep them in sync.
EVICTION_CLOSE_CODE: int = 4000
# Registration is serialized through the claim/registry handoff. A stalled
# evicted socket must not hold that lock while unrelated agents try to connect.
EVICTION_CLOSE_TIMEOUT_SECONDS: float = 1.0

# How long the control WebSocket waits for an inbound frame before it pings the
# agent, and how many of those windows may pass in silence before the socket is
# closed.
#
# Presence itself is retired by the ~90s heartbeat TTL, independent of this
# close. Two windows is 120s: that is how long a half-open socket (a closed
# laptop lid, a network that dropped without sending a FIN) can occupy this
# replica. Closing frees the dead connection so a wedged plugin can reconnect,
# and the disconnect path can drop the registry entry and clear the heartbeat.
AGENT_CONTROL_RECEIVE_TIMEOUT_SECONDS: float = 60.0
AGENT_CONTROL_MAX_SILENT_RECEIVES: int = 2

# Operational failures on the delivery path (NATS / DB / WS). Catch these
# instead of bare ``Exception`` so programming bugs (AttributeError, TypeError,
# etc.) still surface.
_NATS_DELIVERY_ERRORS = (
    nats.errors.Error,
    OSError,
    TimeoutError,
    ConnectionError,
    asyncio.TimeoutError,
)
_DB_DELIVERY_ERRORS = (SQLAlchemyError,)
# Agent/session vanished under the live WebSocket (deleted row or concurrent
# modification). Distinct from transient DB failures so logs stay accurate.
_AGENT_GONE_ERRORS = (ObjectDeletedError, StaleDataError)
_WS_DELIVERY_ERRORS = (
    WebSocketDisconnect,
    OSError,
    ConnectionError,
    RuntimeError,
    ValueError,
    json.JSONDecodeError,
    UnicodeDecodeError,
)
_SERIALIZATION_ERRORS = (
    TypeError,
    ValueError,
    OverflowError,
    PydanticSerializationError,
)

HEARTBEAT_TOUCH_INTERVAL = timedelta(seconds=15)


def _connection_context_from_auth(
    context: RuntimeBearerAuthContext,
) -> AgentControlConnectionContext:
    """Capture connection identifiers before ORM rows can be deleted."""
    from preloop.models.crud.managed_agent_auth import actor_user_id

    creator_id = actor_user_id(context.user)
    return AgentControlConnectionContext(
        api_key_id=str(context.api_key.id),
        user_id=str(creator_id) if creator_id is not None else None,
        agent_kind=context.managed_agent.agent_kind,
        session_reference=context.runtime_session.session_reference,
        runtime_principal_id=context.runtime_session.runtime_principal_id,
        connection_id=str(uuid.uuid4()),
        account_id=str(context.runtime_session.account_id),
        managed_agent_id=str(context.managed_agent.id),
        runtime_session_id=str(context.runtime_session.id),
        session_source_type=context.runtime_session.session_source_type,
        session_source_id=context.runtime_session.session_source_id,
        managed_agent_session_source_type=context.managed_agent.session_source_type,
        managed_agent_session_source_id=context.managed_agent.session_source_id,
    )


T = TypeVar("T")


class _ControlDatabase:
    """Serialize short DB phases without pinning a connection to the socket."""

    def __init__(self, db: Session) -> None:
        # Resolving the bind does not check out a connection. The dependency's
        # empty session remains unused; each worker owns and closes its session.
        self._bind = db.get_bind()
        self._lock = db.info.setdefault("agent_control_db_lock", asyncio.Lock())

    async def run(self, operation: Callable[[Session], T]) -> T:
        """Finish/close a worker session before yielding to network operations."""

        def execute() -> T:
            # create_savepoint also respects externally managed test transactions.
            with Session(
                bind=self._bind, join_transaction_mode="create_savepoint"
            ) as db:
                control_connection.configure_transaction(db)
                return operation(db)

        async with self._lock:
            # Cancellation drains the worker before releasing this lock.
            return await run_db_off_loop(execute)


def _load_control_identity(db: Session, token: str) -> AgentControlConnectionContext:
    """Authenticate in the worker and return scalar identity only."""
    context = authenticate_runtime_bearer_token(
        db, token, enforce_current_binding=False
    )
    return _connection_context_from_auth(context)


def _agent_has_control_config(db: Session, *, account_id: str, agent: Any) -> bool:
    """True when the agent kind is allow-listed and control config is verified."""
    return agent_has_control_config(db, account_id=account_id, agent=agent)


class AgentControlConnectionManager:
    """In-process registry for currently connected managed agents."""

    def __init__(self) -> None:
        self._connections: dict[str, WebSocket] = {}
        self._agent_connections: dict[str, str] = {}
        self._connection_agents: dict[str, str] = {}
        self._presence: dict[str, dict[str, Any]] = {}
        self._senders: dict[str, Callable[[dict[str, Any]], Awaitable[bool]]] = {}
        self._lock = asyncio.Lock()
        self.registration_lock = asyncio.Lock()

    async def connect(
        self,
        *,
        managed_agent_id: str,
        websocket: WebSocket,
        sender: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> str:
        """Register one accepted managed-agent WebSocket.

        If another connection is already registered for the same agent,
        the previous connection is evicted: it receives a close frame
        with code EVICTION_CLOSE_CODE so the client can distinguish eviction from other
        closures and avoid an immediate reconnect storm.
        """
        connection_id = str(uuid.uuid4())
        evicted_ws: WebSocket | None = None
        evicted_id: str | None = None
        async with self._lock:
            previous_connection_id = self._agent_connections.get(managed_agent_id)
            if previous_connection_id:
                evicted_ws = self._connections.pop(previous_connection_id, None)
                evicted_id = previous_connection_id
                self._connection_agents.pop(previous_connection_id, None)
                self._senders.pop(previous_connection_id, None)
            self._connections[connection_id] = websocket
            if sender is not None:
                self._senders[connection_id] = sender
            self._agent_connections[managed_agent_id] = connection_id
            self._connection_agents[connection_id] = managed_agent_id
        if evicted_ws is not None:
            logger.warning(
                "Evicting agent-control connection for managed_agent_id=%s: "
                "connection %s superseded by %s",
                managed_agent_id,
                evicted_id,
                connection_id,
            )
            try:
                await asyncio.wait_for(
                    evicted_ws.close(
                        code=EVICTION_CLOSE_CODE,
                        reason="Superseded by a newer connection for this agent",
                    ),
                    timeout=EVICTION_CLOSE_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.debug(
                    "Failed to send close frame to evicted WebSocket for agent %s",
                    managed_agent_id,
                    exc_info=True,
                )
        return connection_id

    async def disconnect(self, connection_id: str) -> bool:
        """Remove one connection if it is still the active binding."""
        async with self._lock:
            managed_agent_id = self._connection_agents.pop(connection_id, None)
            self._connections.pop(connection_id, None)
            self._senders.pop(connection_id, None)
            if managed_agent_id is None:
                return False
            if self._agent_connections.get(managed_agent_id) == connection_id:
                self._agent_connections.pop(managed_agent_id, None)
                self._presence.pop(managed_agent_id, None)
                return True
            return False

    def snapshot(self, managed_agent_id: str) -> dict[str, Any]:
        """Return WS liveness and last advertised capabilities for one agent."""
        online = managed_agent_id in self._agent_connections
        presence = self._presence.get(managed_agent_id, {})
        capabilities = presence.get("capabilities")
        if not isinstance(capabilities, dict):
            capabilities = {}
        session_mode = presence.get("session_mode")
        if not online:
            session_mode = "offline"
        elif session_mode not in {"local", "remote", "queued"}:
            session_mode = "remote"
        queued_count = presence.get("queued_count") or 0
        try:
            queued_count = int(queued_count)
        except (TypeError, ValueError):
            queued_count = 0
        if queued_count > 0:
            session_mode = "queued"
        raw_desktop = capabilities.get("desktop")
        desktop = raw_desktop if raw_desktop in ("vnc", "rdp") else "none"
        desktop_display = capabilities.get("desktop_display")
        if desktop == "none" or not isinstance(desktop_display, str):
            desktop_display = None
        return {
            "online": online,
            "supports_interrupt": bool(capabilities.get("interrupt")),
            "session_mode": session_mode,
            "capabilities": capabilities,
            "queued_count": queued_count,
            "desktop": desktop,
            "desktop_display": desktop_display,
            # What the plugin reported on its capabilities frame; account
            # enrichment builds control_capabilities and the pickers from it.
            **{
                key: presence[key]
                for key in (
                    "capability_ids",
                    "models",
                    "modes",
                    "current_model",
                    "current_mode",
                )
                if key in presence
            },
        }

    def record_presence(
        self,
        managed_agent_id: str,
        payload: dict[str, Any] | None,
        *,
        connection_id: str | None = None,
    ) -> None:
        """Remember the last capabilities/session_mode envelope from the plugin."""
        if (
            connection_id is not None
            and self._agent_connections.get(managed_agent_id) != connection_id
        ):
            return
        incoming = dict(payload or {})
        # Heartbeat and status frames omit capabilities. Replacing the whole
        # entry would drop desktop (and interrupt) about 30s after connect.
        previous = self._presence.get(managed_agent_id, {})
        if "capabilities" not in incoming:
            previous_capabilities = previous.get("capabilities")
            if isinstance(previous_capabilities, dict):
                incoming["capabilities"] = previous_capabilities
        # The plugin reports its control ids, models and modes on the
        # capabilities frame and again only when they change.
        for key in (
            "capability_ids",
            "models",
            "modes",
            "current_model",
            "current_mode",
        ):
            if key not in incoming and key in previous:
                incoming[key] = previous[key]
        self._presence[managed_agent_id] = incoming

    async def send_to_agent(
        self, *, managed_agent_id: str, envelope: AgentControlEnvelope
    ) -> bool:
        """Send one envelope to a locally connected managed agent."""
        async with self._lock:
            connection_id = self._agent_connections.get(managed_agent_id)
            websocket = self._connections.get(connection_id or "")
            sender = self._senders.get(connection_id or "")
        if websocket is None:
            return False
        try:
            payload = envelope.model_dump(mode="json")
        except _SERIALIZATION_ERRORS:
            logger.error(
                "Failed to serialize Agent Control envelope for agent %s; sending minimal fallback",
                managed_agent_id,
            )
            payload = {
                "type": getattr(envelope, "type", "error"),
                "name": "serialization_error",
                "message_id": getattr(envelope, "message_id", None),
                "managed_agent_id": managed_agent_id,
                "payload": {"error": "envelope_serialization_failed"},
            }
        try:
            if sender is not None:
                return bool(await sender(payload))
            await websocket.send_json(payload)
        except _WS_DELIVERY_ERRORS:
            logger.error(
                "Failed to send Agent Control envelope to agent %s", managed_agent_id
            )
            return False
        return True


agent_control_manager = AgentControlConnectionManager()


def agent_control_snapshot(managed_agent_id: str) -> dict[str, Any]:
    """Process-local Agent Control WS snapshot for account enrichment."""
    return agent_control_manager.snapshot(managed_agent_id)


def _extract_bearer_token(websocket: WebSocket) -> Optional[str]:
    auth_header = websocket.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:]
    query_token = websocket.query_params.get("token")
    if not query_token:
        return None
    if not settings.agent_control_allow_query_token:
        logger.warning(
            "Agent Control WebSocket ?token= query auth rejected "
            "(set AGENT_CONTROL_ALLOW_QUERY_TOKEN=true to enable; prefer "
            "Authorization: Bearer)"
        )
        return None
    logger.warning(
        "Agent Control WebSocket authenticated via ?token= query parameter; "
        "prefer Authorization: Bearer and redact token query params from "
        "reverse-proxy access logs"
    )
    return query_token


def _connection_envelope(
    connection: AgentControlConnectionContext,
    *,
    envelope_type: AgentControlEnvelopeType,
    name: str,
    message_id: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
) -> AgentControlEnvelope:
    return AgentControlEnvelope(
        type=envelope_type,
        name=name,
        message_id=message_id or str(uuid.uuid4()),
        account_id=connection.account_id,
        managed_agent_id=connection.managed_agent_id,
        runtime_session_id=connection.runtime_session_id,
        session_source_type=connection.session_source_type,
        session_source_id=connection.session_source_id,
        timestamp=datetime.now(UTC),
        payload=payload or {},
    )


#: Sessions Agent Control cannot type into but whose harness hooks read
#: queued input at the next turn boundary (a terminal the user runs).
HOOK_QUEUED_REASON_CODES = frozenset(
    {"terminal_session", "turn_in_progress", "not_managed"}
)


def _queue_prompt_for_hooks(
    db: Session,
    *,
    agent: Any,
    session: Any,
    current_user: models.User,
    text: str,
    reason: Optional[str],
    binding: dict[str, str] | None,
) -> AgentControlCommandResponse:
    """Queue a prompt that the session's own hooks pick up.

    The session runs in a terminal Agent Control cannot type into. Its
    harness hooks read queued input at the next turn boundary, so the line
    is stored for them and reported as a queued prompt.

    Args:
        db: Database session.
        agent: Managed agent that owns the session.
        session: Target runtime session.
        current_user: Operator who typed the line.
        text: Prompt text.
        reason: Why the prompt waits, shown to the operator.
        binding: Private request identity to persist with the queued prompt.

    Returns:
        A ``queued`` response; ``note_id`` stays empty.
    """
    from preloop.api.endpoints.operator_notes import _create_note
    from preloop.schemas.operator_notes import OperatorNoteCreate

    queued = _create_note(
        db,
        request=Request({"type": "http", "headers": []}),
        current_user=current_user,
        payload=OperatorNoteCreate(text=text, runtime_session_id=session.id),
        route_session=False,
        commit=False,
    )
    if binding and (
        queued.managed_agent_id != agent.id or queued.runtime_session_id != session.id
    ):
        raise HTTPException(409, "Session control has changed.")
    crud_agent_control_command.commit_hook_prompt(
        db, note=queued, text=text, binding=binding
    )
    envelope = AgentControlEnvelope(
        type="command",
        name="send_message",
        message_id=str(queued.command_id),
        account_id=agent.account_id,
        managed_agent_id=agent.id,
        runtime_session_id=session.id,
        session_source_type=agent.session_source_type,
        session_source_id=agent.session_source_id,
        timestamp=datetime.now(UTC),
        payload={"text": text, "delivery_route": "session_hooks"},
    )
    from preloop.services.agent_control_dispatch import publish_queue_event

    publish_queue_event(
        account_id=current_user.account_id,
        runtime_session_id=session.id,
        kind="prompt_queued",
        command_id=str(queued.command_id),
        position=1,
    )
    return AgentControlCommandResponse(
        command_id=queued.command_id,
        managed_agent_id=agent.id,
        runtime_session_id=session.id,
        target_session_id=session.id,
        session_mode="existing",
        command_status="pending",
        command_envelope=envelope.model_copy(update={"payload": {}})
        if binding
        else envelope,
        receipt=_receipt(queued) if binding else None,
        delivery_message=reason,
        delivery="queued",
        queue_position=1,
    )


def _prompt_delivery(
    db: Session,
    *,
    agent: Any,
    dispatched: Any,
    session: Any = None,
    account_id: Any = None,
    interrupt: bool = False,
) -> dict[str, Any]:
    """Say whether a routed prompt runs now or waits in the queue.

    Args:
        db: Database session.
        agent: Managed agent the prompt was sent to.
        dispatched: Result of dispatching the prompt.
        session: Target session, when the prompt addressed one.
        account_id: Caller's account, which receives the queue event.
        interrupt: The prompt interrupts the running turn, so it is never
            queued behind it.

    Returns:
        ``delivery``, ``queue_position`` and ``control_offline_reason``
        fields for :class:`AgentControlCommandResponse`.
    """
    from preloop.services.agent_control_dispatch import (
        control_offline_reason,
        publish_queue_event,
    )

    if interrupt:
        return {"delivery": "immediate"}
    envelope = getattr(dispatched, "envelope", None)
    payload = getattr(envelope, "payload", None) or {}
    # A Herdr pane is only targeted while idle; its runner types it now.
    herdr = payload.get("delivery_route") == "herdr_pane"
    queued = bool(getattr(dispatched, "queued", False)) or (
        not herdr
        and not getattr(dispatched, "local_delivery", False)
        and getattr(dispatched, "subject", None) is None
    )
    forwarded = not queued
    if forwarded and session is not None:
        from preloop.services.agent_control_dispatch import BUSY_TURN_STATES

        # The plugin takes a prompt mid-turn and runs it after the turn.
        queued = (
            getattr(session, "ended_at", None) is None
            and getattr(session, "turn_state", None) in BUSY_TURN_STATES
        )
    if not queued:
        return {"delivery": "immediate"}
    # Sent to the agent at once, which holds it until the running turn ends.
    if forwarded and crud_agent_control_command.mark_held_by_agent(
        db,
        account_id=str(agent.account_id),
        managed_agent_id=str(agent.id),
        command_id=str(dispatched.command_id),
        held=True,
    ):
        db.commit()
    position = crud_agent_control_command.queue_position(
        db,
        account_id=str(agent.account_id),
        managed_agent_id=str(agent.id),
        command_id=str(dispatched.command_id),
    )
    publish_queue_event(
        account_id=account_id or agent.account_id,
        runtime_session_id=getattr(dispatched, "history_session_id", None)
        or getattr(envelope, "runtime_session_id", None),
        kind="prompt_queued",
        command_id=str(dispatched.command_id),
        position=position,
    )
    return {
        "delivery": "queued",
        "queue_position": position,
        "control_offline_reason": control_offline_reason(db, agent),
    }


def _command_source(metadata: dict[str, Any]) -> Optional[str]:
    """Best-effort originating surface (console|mobile|watch|api) for audit."""
    return command_source(metadata)


def _operator_command_envelope(
    agent: Any,
    *,
    name: str,
    payload: dict[str, Any],
) -> AgentControlEnvelope:
    try:
        return build_operator_envelope(agent, name=name, payload=payload)
    except AgentControlDispatchError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
        ) from exc


def _touch_presence(
    db: Session,
    context: AgentControlConnectionContext,
    *,
    observed_at: datetime,
    session_mode: Optional[str] = None,
    reachable_session_ids: Optional[list[Any]] = None,
    commit: bool = True,
) -> None:
    # Match operator lifecycle transactions: managed agent before runtime.
    # Reversing this order lets heartbeat and decommission wait on each other.
    crud_managed_agent.touch_last_seen_for_principal(
        db,
        account_id=context.account_id,
        session_source_type=context.managed_agent_session_source_type,
        session_source_id=context.managed_agent_session_source_id,
        observed_at=observed_at,
        control_session_mode=session_mode,
        # This function is only reachable from the Agent Control WebSocket, so
        # every call here is proof the plugin is connected right now. It is the
        # only presence signal the other api replicas can read.
        control_heartbeat_at=observed_at,
        control_reachable_session_ids=reachable_session_ids,
        commit=False,
    )
    # Connectivity is agent presence, not a turn in the conversation. Actual
    # activity writers advance the session using the record's timestamp.
    if commit:
        control_connection.commit(db)


def _mark_control_verified_from_capabilities(
    db: Session,
    context: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
    *,
    commit: bool = True,
) -> None:
    """Treat a live capabilities envelope as runtime-plugin verification."""
    heartbeat = (
        inbound.type == "status"
        and inbound.name == "heartbeat"
        and (
            context.managed_agent_session_source_type == "codex"
            or (
                context.managed_agent_session_source_type == "custom"
                and context.agent_kind == "codex"
            )
        )
        and "daemon_thread_ids" in inbound.payload
    )
    if not heartbeat and (
        inbound.type != "presence"
        or inbound.name
        not in {
            "capabilities",
            "checkout_inventory",
            "session_mode",
        }
    ):
        return

    agent_kind = str(
        context.agent_kind
        or context.managed_agent_session_source_type
        or context.session_source_type
        or ""
    ).lower()
    if agent_kind not in SUPPORTED_CONTROL_AGENT_KINDS:
        return

    latest_enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db,
        account_id=str(context.account_id),
        agent_id=str(context.managed_agent_id),
        enrollment_type="cli_managed_config",
    ) or crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db,
        account_id=str(context.account_id),
        agent_id=str(context.managed_agent_id),
        enrollment_type="runtime_plugin_control",
    )
    from preloop.models.crud.managed_agent import normalize_reachable_session_ids

    owned = inbound.payload.get("owned_session_ids")
    ownership = {}
    if isinstance(owned, list):
        ids = {
            value.strip()
            for value in owned
            if isinstance(value, str) and 0 < len(value.strip()) <= 255
        }
        ownership = {
            "talk_owned_count": len(ids),
            "talk_owned_session_ids": normalize_reachable_session_ids(owned),
        }
    if agent_kind == "codex" and inbound.name != "checkout_inventory":
        daemon = inbound.payload.get("daemon_thread_ids")
        ownership["talk_daemon_thread_ids"] = normalize_reachable_session_ids(
            daemon if isinstance(daemon, list) else []
        )
    if inbound.name != "capabilities":
        changes = (
            {"talk_checkouts": inbound.payload.get("checkouts", [])}
            if inbound.name == "checkout_inventory"
            else ownership
        )
        if latest_enrollment is not None and changes:
            previous = latest_enrollment.validation_result or {}
            if previous.get("talk_connection_id") == context.connection_id and any(
                previous.get(key) != value for key, value in changes.items()
            ):
                crud_managed_agent_enrollment.mark_validated(
                    db,
                    account_id=context.account_id,
                    agent_id=context.managed_agent_id,
                    enrollment_id=str(latest_enrollment.id),
                    validation_result={**previous, **changes},
                    commit=commit,
                )
        return
    validation_result = {
        **(
            latest_enrollment.validation_result
            if latest_enrollment is not None
            and isinstance(latest_enrollment.validation_result, dict)
            else {}
        ),
        "talk_owned_count": None,
        "talk_owned_session_ids": None,
        **ownership,
        "talk_connection_id": context.connection_id,
        "talk_capabilities": inbound.payload.get("capabilities", {}),
        # The remote control ids, kept so every replica (and a request made
        # while the plugin is briefly disconnected) sees what it reported.
        "control_capability_ids": [
            str(item)[:64]
            for item in (inbound.payload.get("capability_ids") or [])[:64]
            if isinstance(item, str)
        ]
        if isinstance(inbound.payload.get("capability_ids"), list)
        else None,
        "talk_version": inbound.payload.get("version"),
        "talk_default_directory": inbound.payload.get("default_directory"),
        "talk_checkouts": inbound.payload.get("checkouts", []),
        "control_channel_configured": True,
        "control_plugin_installed": True,
        "control_plugin_verified": True,
        "control_plugin_verification": "verified_by_runtime_connection",
        "control_ws_url_ok": True,
        "control_bearer_token_ok": True,
        "control_runtime_principal_id_ok": True,
        "control_runtime_session_id_present": True,
    }
    if latest_enrollment is not None:
        crud_managed_agent_enrollment.mark_validated(
            db,
            account_id=context.account_id,
            agent_id=context.managed_agent_id,
            enrollment_id=str(latest_enrollment.id),
            validation_result=validation_result,
            commit=commit,
        )
        return

    crud_managed_agent_enrollment.create_for_agent(
        db,
        account_id=context.account_id,
        agent_id=context.managed_agent_id,
        created_by_user_id=context.user_id,
        enrollment_type="runtime_plugin_control",
        adapter_key=agent_kind,
        status="validated",
        target_config_path=context.session_reference,
        discovered_config={
            "session_source_type": context.session_source_type,
            "session_source_id": context.session_source_id,
            "runtime_principal_id": context.runtime_principal_id,
        },
        managed_config={
            "preloop": {
                "control": {
                    "enabled": True,
                    "runtime": agent_kind,
                    "control_ws_url": "/api/v1/agents/control/ws",
                    "managed_agent_id": str(context.managed_agent_id),
                    "runtime_session_id": str(context.runtime_session_id),
                    "runtime_principal_id": context.runtime_principal_id,
                }
            }
        },
        validation_result=validation_result,
        restore_available=False,
        last_applied_at=datetime.now(UTC),
        last_validated_at=datetime.now(UTC),
        commit=commit,
    )


async def _publish_command(
    envelope: AgentControlEnvelope,
) -> Optional[str]:
    subject = f"agent-control.commands.{envelope.managed_agent_id}"
    try:
        nats_client = await get_nats_client()
        if not nats_client or not nats_client.is_connected:
            return None
        await nats_client.publish(
            subject,
            json.dumps(envelope.model_dump(mode="json")).encode("utf-8"),
        )
        return subject
    except _NATS_DELIVERY_ERRORS:
        logger.error("Failed to publish managed-agent command")
        return None


def _safe_mark_command_delivered(
    db: Session,
    *,
    account_id: str,
    command_id: str,
    managed_agent_id: Optional[str] = None,
    commit: bool = True,
) -> None:
    """Mark a persisted command delivered; DB errors never break delivery.

    Uses a savepoint so a failed mark cannot roll back unrelated outer
    transaction work on the shared WebSocket session.
    """
    try:
        with db.begin_nested():
            crud_agent_control_command.mark_delivered(
                db,
                account_id=account_id,
                command_id=command_id,
                managed_agent_id=managed_agent_id,
                delivered_at=datetime.now(UTC),
                commit=False,
            )
        if commit:
            db.commit()
    except _DB_DELIVERY_ERRORS:
        logger.error("Failed to mark Agent Control command %s delivered", command_id)


def _reject_replaced_daemon_command(
    db: Session,
    connection: AgentControlConnectionContext,
    record: models.AgentControlCommand,
) -> bool:
    """Never replay a live daemon prompt to a replacement or older plugin."""
    payload = (
        record.envelope.get("payload") if isinstance(record.envelope, dict) else None
    )
    metadata = payload.get("metadata") if isinstance(payload, dict) else None
    if not isinstance(metadata, dict) or "daemon_thread_id" not in metadata:
        return False
    if metadata.get("daemon_connection_id") == connection.connection_id:
        return False
    if record.status == "pending":
        crud_agent_control_command.mark_failed(
            db,
            account_id=connection.account_id,
            managed_agent_id=connection.managed_agent_id,
            command_id=record.command_id,
            error="The Codex daemon connection changed. Check the thread before retrying.",
            commit=False,
        )
    return True


async def _send_control_command(
    database: _ControlDatabase,
    connection: AgentControlConnectionContext,
    websocket: WebSocket,
    payload: dict[str, Any],
) -> bool:
    """Fence database effects around at-least-once socket delivery.

    Use the persisted account/agent-scoped envelope, never broker-supplied
    command content. Replacement can happen after the read and before the
    send; that old socket can no longer acknowledge or mark delivery.
    """
    command_id = payload.get("message_id")
    if payload.get("type") != "command" or not isinstance(command_id, str):
        return False

    def load(db: Session) -> dict[str, Any] | None:
        if control_connection.authorize(db, connection) is None:
            return None
        record = crud_agent_control_command.get_by_command_id(
            db,
            account_id=connection.account_id,
            managed_agent_id=connection.managed_agent_id,
            command_id=command_id,
        )
        if (
            record is None
            or record.kind != "command"
            or is_herdr_command(record)
            or record.status not in {"pending", "delivered"}
        ):
            return None
        if record.expires_at is not None and record.expires_at.replace(
            tzinfo=UTC
        ) <= datetime.now(UTC):
            return None
        if _reject_replaced_daemon_command(db, connection, record):
            control_connection.commit(db)
            return None
        from preloop.utils.control_credentials import hydrate_control_credentials

        delivery = hydrate_control_credentials(record.envelope)
        if delivery.pop("_client_request", None) is not None:
            if record.status != "pending" or record.envelope.get("_write_started"):
                return None
            if not crud_agent_control_command.reserve_socket_write(
                db, record=record, authorized=operator_still_authorized(db, record)
            ):
                return None
        return delivery

    def mark(db: Session) -> None:
        if control_connection.authorize(db, connection) is not None:
            _safe_mark_command_delivered(
                db,
                account_id=connection.account_id,
                managed_agent_id=connection.managed_agent_id,
                command_id=command_id,
            )

    try:
        envelope = await database.run(load)
        if envelope is None:
            return False
        await websocket.send_json(envelope)
        await database.run(mark)
        return True
    except _DB_DELIVERY_ERRORS + _WS_DELIVERY_ERRORS:
        logger.warning("Control command delivery unavailable")
        return False


async def _subscribe_to_commands(
    *,
    managed_agent_id: str,
    websocket: WebSocket,
    database: Optional[_ControlDatabase] = None,
    account_id: Optional[str] = None,
    connection: AgentControlConnectionContext | None = None,
) -> Any:
    subject = f"agent-control.commands.{managed_agent_id}"
    try:
        nats_client = await get_nats_client()
        if not nats_client or not nats_client.is_connected:
            return None

        async def forward_command(msg: Any) -> None:
            try:
                payload = json.loads(msg.data.decode())
            except _WS_DELIVERY_ERRORS:
                logger.error("Invalid managed-agent command notification")
                return
            if not isinstance(payload, dict) or database is None or connection is None:
                return
            await _send_control_command(database, connection, websocket, payload)

        return await nats_client.subscribe(subject, cb=forward_command)
    except _NATS_DELIVERY_ERRORS:
        logger.debug("Managed-agent command subscription unavailable", exc_info=True)
        return None


def _is_held_prompt(envelope: Any) -> bool:
    """Say whether a stored envelope is a prompt held behind a running turn."""
    from preloop.services.agent_control_dispatch import HOLD_UNTIL_IDLE_KEY

    payload = envelope.get("payload") if isinstance(envelope, dict) else None
    return isinstance(payload, dict) and bool(payload.get(HOLD_UNTIL_IDLE_KEY))


def _releasable_commands(
    db: Session,
    connection: AgentControlConnectionContext,
    pending: list[Any],
) -> list[Any]:
    """Drop queued prompts whose session is still mid-turn.

    A prompt queued behind a running turn is held on the server. Once one
    prompt of a session is held, later prompts of that session wait too, so
    queued prompts run in the order they were typed.

    Args:
        db: Database session.
        connection: The agent's control connection.
        pending: Pending commands in send order.

    Returns:
        The commands that may be sent now, in order.
    """
    from preloop.services.agent_control_dispatch import held_prompt_is_releasable

    blocked: set[str] = set()
    sessions: dict[str, Any] = {}
    releasable = []
    for record in pending:
        if _reject_replaced_daemon_command(db, connection, record):
            continue
        session_key = str(record.runtime_session_id or "")
        if session_key and session_key in blocked:
            continue
        if session_key and session_key not in sessions:
            sessions[session_key] = crud_runtime_session.get_account_session(
                db,
                account_id=str(connection.account_id),
                runtime_session_id=session_key,
            )
        if not held_prompt_is_releasable(
            dict(record.envelope), sessions.get(session_key)
        ):
            blocked.add(session_key)
            continue
        releasable.append(record)
    return releasable


async def _redeliver_pending_commands(
    database: _ControlDatabase,
    connection: AgentControlConnectionContext,
    websocket: WebSocket,
    *,
    held_only: bool = False,
) -> None:
    """Load plain command envelopes, release the connection, then redeliver.

    Args:
        database: Control database runner.
        connection: The agent's control connection.
        websocket: The agent's socket.
        held_only: Only send prompts that were held behind a running turn.
            Used on heartbeats and turn ends, so a command another replica
            is delivering right now is not sent twice.
    """
    now = datetime.now(UTC)

    def load(db: Session) -> list[tuple[str, dict[str, Any]]]:
        if control_connection.authorize(db, connection) is None:
            return []
        with db.begin_nested():
            crud_agent_control_command.expire_stale(
                db,
                now=now,
                account_id=connection.account_id,
                managed_agent_id=connection.managed_agent_id,
                commit=False,
            )
            pending = crud_agent_control_command.get_undelivered_for_agent(
                db,
                managed_agent_id=connection.managed_agent_id,
                account_id=connection.account_id,
                now=now,
            )
            snapshots = [
                (record.command_id, dict(record.envelope))
                for record in _releasable_commands(db, connection, pending)
                if not held_only or _is_held_prompt(record.envelope)
            ]
        db.commit()
        return snapshots

    try:
        pending = await database.run(load)
    except _DB_DELIVERY_ERRORS:
        logger.error(
            "Failed to load undelivered Agent Control commands for agent %s",
            connection.managed_agent_id,
        )
        return

    from preloop.services.agent_control_dispatch import publish_queue_event

    for command_id, envelope in pending:
        if not await _send_control_command(database, connection, websocket, envelope):
            break
        if _is_held_prompt(envelope):
            publish_queue_event(
                account_id=connection.account_id,
                runtime_session_id=envelope.get("runtime_session_id"),
                kind="prompt_dequeued",
                command_id=command_id,
                reason="sent",
            )


_COMMAND_ACK_NAMES = {
    "ack",
    "command_ack",
    "command_session",
    "command_result",
    "command_error",
    "command_progress",
}


def _handle_command_ack(
    db: Session,
    connection: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
    *,
    commit: bool = True,
) -> None:
    """Record an end-to-end command acknowledgement from the agent.

    Runtime plugins ack by sending an inbound envelope named ``ack`` or
    ``command_ack`` (a ``command_result``/``command_error`` also proves
    receipt) carrying the original command id. The ack is scoped to the
    connected ``managed_agent_id`` so a peer agent cannot spoof another
    agent's delivery state. Unknown ids are logged, not errors, and DB
    failures never break the WebSocket loop.
    """
    if inbound.name not in _COMMAND_ACK_NAMES:
        return
    command_id = inbound.payload.get("command_id")
    if not isinstance(command_id, str) or not command_id.strip():
        return
    record = crud_agent_control_command.get_by_command_id(
        db,
        account_id=connection.account_id,
        managed_agent_id=connection.managed_agent_id,
        command_id=command_id.strip(),
    )
    if is_herdr_command(record):
        return
    try:
        with db.begin_nested():
            record = crud_agent_control_command.mark_acked(
                db,
                account_id=connection.account_id,
                managed_agent_id=connection.managed_agent_id,
                command_id=command_id.strip(),
                acked_at=datetime.now(UTC),
                commit=False,
            )
        if commit:
            control_connection.commit(db)
        if record is None:
            logger.info(
                "Received ack for unknown or cross-agent Agent Control command %s",
                command_id,
            )
    except _DB_DELIVERY_ERRORS:
        if not commit:
            raise
        logger.error("Failed to mark Agent Control command %s acked", command_id)


_AGENT_CONTROL_TRUNCATE_KEYS = frozenset(
    {"result", "reply_text", "error", "message", "text", "output"}
)
_MAX_AGENT_CONTROL_PAYLOAD_CHARS = 4096
_MAX_AGENT_CONTROL_RESULT_CHARS = 1_048_576
_AGENT_CONTROL_TRUNCATION_MARKER = "...[truncated]"
_AGENT_CONTROL_OMISSION_MARKERS = frozenset({"result_too_large", "structured_result"})


def _truncate_agent_control_text(value: str, max_chars: int) -> str:
    """Cap one string field, keeping a marker when the tail is dropped."""
    if len(value) > max_chars:
        return value[:max_chars] + _AGENT_CONTROL_TRUNCATION_MARKER
    return value


def _is_omission_marker(value: Any) -> bool:
    """True for a marker this sanitizer wrote, not an agent-supplied dict."""
    return (
        isinstance(value, dict)
        and set(value) <= {"_omitted", "type"}
        and value.get("_omitted") in _AGENT_CONTROL_OMISSION_MARKERS
    )


def _payload_within_budget(payload: dict[str, Any], max_chars: int) -> bool:
    """True when the JSON form of ``payload`` fits in ``max_chars``."""
    try:
        return len(json.dumps(payload, default=str)) <= max_chars
    except (TypeError, ValueError):
        return False


def _single_truncated_field_fits(payload: dict[str, Any], max_chars: int) -> bool:
    """Allow one truncated string to carry its marker past the serialized budget.

    The slack is the marker only, measured on ``json.dumps`` so key names
    and punctuation count. A second bulky field, or a key long enough to
    blow the envelope, does not qualify.
    """
    texts = [value for value in payload.values() if isinstance(value, str)]
    if len(texts) != 1 or not texts[0].endswith(_AGENT_CONTROL_TRUNCATION_MARKER):
        return False
    if not all(
        isinstance(value, (str, int, float, bool, type(None)))
        or _is_omission_marker(value)
        for value in payload.values()
    ):
        return False
    try:
        serialized = len(json.dumps(payload, default=str))
    except (TypeError, ValueError):
        return False
    return serialized - len(_AGENT_CONTROL_TRUNCATION_MARKER) <= max_chars


def _refit_string_field(payload: dict[str, Any], key: str, max_chars: int) -> bool:
    """Shorten ``payload[key]`` until the envelope fits, keeping a prefix.

    Returns:
        True when the shortened field meets the hard budget or the
        single-truncated-field slack. False when even a marker-only value
        cannot fit; the caller should omit the field.
    """
    text = payload.get(key)
    if not isinstance(text, str):
        return False
    original = text
    lo = 0
    hi = len(text)
    best: str | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if mid >= len(text):
            candidate = text
        else:
            candidate = text[:mid] + _AGENT_CONTROL_TRUNCATION_MARKER
        payload[key] = candidate
        if _payload_within_budget(payload, max_chars) or _single_truncated_field_fits(
            payload, max_chars
        ):
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    if best is None:
        payload[key] = original
        return False
    payload[key] = best
    return True


def _cap_persisted_result_payload(
    sanitized: dict[str, Any], max_chars: int
) -> dict[str, Any]:
    """Drop or shorten values until the persisted envelope fits its budget.

    Each string is already truncated to ``max_chars``. Structured values
    become an omission marker. A string that still blows the serialized
    envelope is shortened so the JSON fits, marker included, before it is
    omitted. One truncated string may exceed the budget by the marker only.
    Key names count toward the serialized size.
    """
    if _payload_within_budget(sanitized, max_chars) or _single_truncated_field_fits(
        sanitized, max_chars
    ):
        return sanitized
    capped = dict(sanitized)
    if "result" in capped and not _is_omission_marker(capped["result"]):
        capped["result"] = {"_omitted": "result_too_large"}
        if _payload_within_budget(capped, max_chars):
            return capped
    bounded: dict[str, Any] = {}
    for key, value in capped.items():
        if isinstance(value, (str, int, float, bool, type(None))):
            bounded[key] = value
        elif _is_omission_marker(value):
            bounded[key] = value
        else:
            bounded[key] = {
                "_omitted": "result_too_large",
                "type": type(value).__name__,
            }
    while not _payload_within_budget(
        bounded, max_chars
    ) and not _single_truncated_field_fits(bounded, max_chars):
        strings = [
            (key, value) for key, value in bounded.items() if isinstance(value, str)
        ]
        if not strings:
            return {"_omitted": "result_too_large"}
        longest = max(strings, key=lambda item: len(item[1]))[0]
        if _refit_string_field(bounded, longest, max_chars):
            continue
        bounded[longest] = {"_omitted": "result_too_large"}
    return bounded


def _sanitize_agent_control_payload(
    payload: dict[str, Any],
    *,
    max_chars: int = _MAX_AGENT_CONTROL_PAYLOAD_CHARS,
    drop_structured_result: bool = True,
) -> dict[str, Any]:
    """Redact secrets and bound bulky agent output before emit or persist.

    Args:
        payload: Inbound agent-control envelope fields.
        max_chars: Character budget for each string and, when structured
            results are kept, for the serialized payload.
        drop_structured_result: When True, replace a non-scalar ``result``
            with a type marker. Live console and audit logs use this.
            Persistent command rows pass False so a later step can read a
            structured result that still fits in ``max_chars``.

    Returns:
        A JSON-safe dict. Secrets are redacted. Oversized values are
        truncated or replaced with an omission marker.
    """
    from preloop.utils.redaction import redact_dict

    safe = redact_dict(payload)
    if not isinstance(safe, dict):
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in safe.items():
        if (
            drop_structured_result
            and key == "result"
            and not isinstance(value, (str, int, float, bool, type(None)))
        ):
            sanitized[key] = {
                "_omitted": "structured_result",
                "type": type(value).__name__,
            }
        elif isinstance(value, str) and (
            key in _AGENT_CONTROL_TRUNCATE_KEYS or not drop_structured_result
        ):
            sanitized[key] = _truncate_agent_control_text(value, max_chars)
        else:
            sanitized[key] = value
    if drop_structured_result:
        return sanitized
    return _cap_persisted_result_payload(sanitized, max_chars)


def _sanitize_agent_control_result_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Redact secrets and bound execution output persisted on the command row."""
    return _sanitize_agent_control_payload(
        payload,
        max_chars=_MAX_AGENT_CONTROL_RESULT_CHARS,
        drop_structured_result=False,
    )


def _timeline_attachments(agent_id: Any, attachments: Any) -> list[dict[str, Any]]:
    """Attachment entries stored on a prompt's timeline row.

    Args:
        agent_id: Agent the prompt went to.
        attachments: The envelope entries from ``resolve_attachments``.

    Returns:
        ``{attachment_id, filename, content_type, kind, preview_url}`` per
        attachment; ``preview_url`` is set for images only.
    """
    from preloop.api.endpoints.agent_control_attachments import (
        IMAGE_CONTENT_TYPES,
        attachment_preview_path,
    )

    entries: list[dict[str, Any]] = []
    for item in attachments if isinstance(attachments, list) else []:
        if not isinstance(item, dict) or not item.get("attachment_id"):
            continue
        content_type = str(item.get("content_type") or "")
        image = content_type in IMAGE_CONTENT_TYPES
        entries.append(
            {
                "attachment_id": str(item["attachment_id"]),
                "filename": str(item.get("filename") or "attachment"),
                "content_type": content_type,
                "kind": "image" if image else "file",
                "preview_url": attachment_preview_path(agent_id, item["attachment_id"])
                if image
                else None,
            }
        )
    return entries


#: Follow-ups of failed resumes that are still running, kept referenced.
_FOLLOW_UPS: set[asyncio.Task[None]] = set()


def _persist_agent_control_result(
    db: Session,
    context: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
    *,
    commit: bool = True,
) -> Any:
    """Record a command result or error on the command's session.

    Returns:
        The account the result was recorded for, or ``None`` when the frame
        was not a recordable result.
    """
    if inbound.type != "status" or inbound.name not in {
        "command_result",
        "command_error",
    }:
        return None

    command_id = inbound.payload.get("command_id")
    if not isinstance(command_id, str) or not command_id.strip():
        return None

    command = crud_agent_control_command.get_by_command_id(
        db,
        account_id=context.account_id,
        managed_agent_id=context.managed_agent_id,
        command_id=command_id.strip(),
    )
    if command is None or command.kind != "command" or is_herdr_command(command):
        return None
    if command.status in {"failed", "expired", "cancelled"} or isinstance(
        crud_agent_control_command.command_result_payload(command), dict
    ):
        return None
    # Results are recorded after ack. Errors may land on a still-pending
    # command if the runtime never acknowledged delivery.
    if inbound.name == "command_result" and command.status != "acked":
        return None

    inbound.payload["runtime_session_id"] = (
        str(command.runtime_session_id) if command.runtime_session_id else None
    )
    default_status = "failed" if inbound.name == "command_error" else "completed"
    result_status = str(inbound.payload.get("status") or default_status)
    reply_text = inbound.payload.get("reply_text")
    error_text = inbound.payload.get("error")
    message = None
    if isinstance(reply_text, str) and reply_text.strip():
        message = reply_text.strip()
    elif isinstance(error_text, str) and error_text.strip():
        message = error_text.strip()

    command_payload = (
        command.envelope.get("payload") if isinstance(command.envelope, dict) else None
    )
    if (
        isinstance(command_payload, dict)
        and command_payload.get("interrupt")
        and isinstance(message, str)
        and message.rstrip(".").strip().lower() == "interrupted"
    ):
        # The runtime's "interrupted" acknowledgement is the outcome of the
        # interrupt event already on the timeline, not an agent reply. A
        # partial answer is a reply and is kept.
        message = None

    sanitized = _sanitize_agent_control_payload(inbound.payload)
    result_account_id = command.consuming_account_id or context.account_id
    crud_runtime_session_activity.log_agent_control_result(
        db,
        account_id=result_account_id,
        command_id=command_id.strip(),
        fallback_runtime_session_id=command.runtime_session_id,
        status=result_status,
        message=message,
        metadata=sanitized,
        commit=False,
    )
    failed = inbound.name == "command_error" or result_status in {
        "failed",
        "error",
    }
    error_text = inbound.payload.get("error")
    full_result_payload = _sanitize_agent_control_result_payload(inbound.payload)
    envelope_name = (
        command.envelope.get("name") if isinstance(command.envelope, dict) else None
    )
    # Audit the first result only: a repeated result is ignored by
    # mark_terminal_result and must not write a second audit row.
    if (
        envelope_name == DESKTOP_INSTALL_COMMAND
        and command.status not in {"failed", "expired", "cancelled"}
        and crud_agent_control_command.command_result_payload(command) is None
    ):
        _audit_desktop_install_result(
            db, command=command, failed=failed, payload=inbound.payload
        )
    crud_agent_control_command.mark_terminal_result(
        db,
        account_id=context.account_id,
        managed_agent_id=context.managed_agent_id,
        command_id=command_id.strip(),
        result_payload=full_result_payload,
        failed=failed,
        error=error_text if isinstance(error_text, str) else None,
        commit=commit,
    )
    # The end of the turn ends the invocation of a continued worker.
    continuation_workers.command_finished(
        db,
        command,
        failed=failed,
        started=not continuation_workers.is_failed_start(inbound.name, inbound.payload),
    )
    if command.runtime_session_id is not None:
        crud_runtime_session.record_control_turn(
            db,
            account_id=result_account_id,
            runtime_session_id=command.runtime_session_id,
            completed=True,
        )
        if commit:
            control_connection.commit(db)
    return result_account_id


def _persist_agent_control_progress(
    db: Session,
    context: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
) -> Any:
    """Accept progress only for a command dispatched to this authenticated agent.

    Returns:
        The account the progress line was recorded for, or ``None`` when the
        frame was not accepted.
    """
    if inbound.type != "event" or inbound.name != "command_progress":
        return None
    command_id = inbound.payload.get("command_id")
    summary = inbound.payload.get("summary")
    if (
        not isinstance(command_id, str)
        or not isinstance(summary, str)
        or not isinstance(inbound.message_id, str)
        or not inbound.message_id
    ):
        return None
    command = crud_agent_control_command.get_by_command_id(
        db,
        account_id=context.account_id,
        managed_agent_id=context.managed_agent_id,
        command_id=command_id,
    )
    if (
        command is None
        or command.kind != "command"
        or is_herdr_command(command)
        or command.status != "acked"
    ):
        return None
    kind = inbound.payload.get("kind")
    call_id = inbound.payload.get("call_id")
    tool_name = inbound.payload.get("tool_name")
    if not isinstance(kind, str) or kind not in {"assistant", "tool", "summary"}:
        return None
    if kind == "tool" and not (
        isinstance(call_id, str)
        and 0 < len(call_id) <= 200
        and isinstance(tool_name, str)
        and 0 < len(tool_name) <= 100
    ):
        return None
    consuming_account_id = command.consuming_account_id or context.account_id
    activity = crud_runtime_session_activity.log_agent_control_progress(
        db,
        account_id=consuming_account_id,
        command_id=command_id,
        event_id=str(inbound.message_id),
        kind=kind,
        summary=summary[:2000],
        call_id=call_id if isinstance(call_id, str) else None,
        tool_name=tool_name if isinstance(tool_name, str) else None,
        commit=False,
    )
    _broadcast_command_progress(
        consuming_account_id,
        activity,
        command_id=command_id,
        kind=kind,
        call_id=call_id if isinstance(call_id, str) else None,
        tool_name=tool_name if isinstance(tool_name, str) else None,
    )
    return consuming_account_id


def _broadcast_command_progress(
    account_id: Any,
    activity: Any,
    *,
    command_id: str,
    kind: str,
    call_id: Optional[str],
    tool_name: Optional[str],
) -> None:
    """Tell the consuming session's viewers that an SDK turn moved.

    Scoped to the consuming account and the progress row's runtime session,
    like ``runtime_session_turn_ended``, on the ``session_progress`` topic so
    views that reload on any ``agent_control`` event are not woken by every
    step. The payload says what kind of step it was and which tool, never the
    summary text: viewers read text from the stored activity stream, which
    applies its own access checks.
    """
    runtime_session_id = getattr(activity, "runtime_session_id", None)
    if activity is None or runtime_session_id is None:
        return
    try:
        emit_account_event(
            build_account_event(
                account_id=str(account_id),
                topic=ACCOUNT_TOPIC_SESSION_PROGRESS,
                event_type="managed_agent_command_progress",
                payload={
                    "runtime_session_id": str(runtime_session_id),
                    "command_id": command_id,
                    "kind": kind,
                    "call_id": call_id,
                    "tool_name": tool_name,
                },
                runtime_session_id=str(runtime_session_id),
            )
        )
    except Exception:
        logger.warning("Failed to emit command progress")


#: Live events a sidecar forwards for a session it can drive but did not
#: start through a command (a Codex TUI thread on the shared app-server
#: daemon). They are broadcast on their own topic, not stored; the sidecar
#: merges per-token deltas into at most four events a second.
SESSION_PROGRESS_KINDS = frozenset(
    {
        "turn_started",
        "turn_completed",
        "assistant_delta",
        "status_title",
        "tool_start",
        "tool_end",
        "usage",
        # The agent is blocked on the user outside an approval request.
        "waiting_input",
        # Server-side: a Talk prompt was queued behind a running turn, or
        # left the queue for delivery.
        "prompt_queued",
        "prompt_dequeued",
        "model_changed",
        "mode_changed",
        # One file edit with its unified diff, for the Talk diff view.
        "file_edit",
    }
)
_SESSION_PROGRESS_TEXT_FIELDS = {
    "turn_id": 200,
    "item_id": 200,
    "call_id": 200,
    "tool_name": 100,
    "status": 40,
    "delta": 2000,
    "command": 400,
    # waiting_input: why the agent stopped (question, plan_approval,
    # permission) and what it asked.
    "reason": 40,
    "text": 2000,
    # turn_completed: the final reply; its first line is the push body.
    "final_text": 4000,
    # prompt_queued / prompt_dequeued: the queued Talk command. Not the
    # envelope's ``command_id``, which scopes a command turn's progress.
    "queued_command_id": 200,
    "model": 200,
    "mode": 100,
    "path": 1000,
    "diff": 64 * 1024,
}
#: Queue bookkeeping kinds whose ``command_id`` names the queued command.
_QUEUE_KINDS = frozenset({"prompt_queued", "prompt_dequeued"})
#: Fields cut to their limit rather than kept whole; a cut diff says so.
_SESSION_PROGRESS_TRUNCATION_FLAGS = {"diff": "diff_truncated"}
_SESSION_PROGRESS_INT_FIELDS = ("exit_code", "duration_ms", "position")
_SESSION_PROGRESS_USAGE_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def _session_progress_payload(payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Keep only the known, bounded fields of a ``session_progress`` event.

    Args:
        payload: Inbound envelope payload from the sidecar.

    Returns:
        The allow-listed, redacted payload, or None when the kind is unknown.
    """
    kind = payload.get("kind")
    if not isinstance(kind, str) or kind not in SESSION_PROGRESS_KINDS:
        return None
    clean: dict[str, Any] = {"kind": kind}
    for field, limit in _SESSION_PROGRESS_TEXT_FIELDS.items():
        value = payload.get(field)
        if isinstance(value, str):
            clean[field] = value[:limit]
            flag = _SESSION_PROGRESS_TRUNCATION_FLAGS.get(field)
            if flag and len(value) > limit:
                clean[flag] = True
    for field in _SESSION_PROGRESS_INT_FIELDS:
        value = payload.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            clean[field] = value
    seq = payload.get("seq")
    # The sidecar's own counter is kept as ``agent_seq`` for diagnostics; the
    # ``seq`` viewers see is assigned by the server (session_progress_log) so
    # server-side kinds share one gap-free stream that clients can resume.
    if isinstance(seq, int) and not isinstance(seq, bool) and 0 <= seq < 2**31:
        clean["agent_seq"] = seq
    clean = _sanitize_agent_control_payload(clean)
    usage = payload.get("usage")
    if kind == "usage" and isinstance(usage, dict):
        # Integers only, added after redaction: the redactor masks any key
        # that contains "token", which would blank the token counters.
        clean["usage"] = {
            key: usage[key]
            for key in _SESSION_PROGRESS_USAGE_FIELDS
            if isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)
        }
    return clean


#: How long a native id to runtime session mapping is trusted. Reply deltas
#: arrive several times a second; the mapping does not change within a turn.
_SESSION_PROGRESS_TARGET_TTL = timedelta(seconds=30)
#: Unknown or foreign ids are re-checked sooner, so a session that registers
#: a moment after its first event is picked up quickly.
_SESSION_PROGRESS_MISS_TTL = timedelta(seconds=5)
_SESSION_PROGRESS_TARGET_CACHE_MAX = 2048
#: Where one session's progress goes: (viewer account id, runtime session id).
_ProgressTarget = tuple[str, str]
_session_progress_targets: dict[
    tuple[str, str, str], tuple[Optional[_ProgressTarget], datetime]
] = {}


def _cached_session_progress_target(
    connection: AgentControlConnectionContext, session_source_id: str
) -> tuple[bool, Optional[_ProgressTarget]]:
    """Return ``(hit, target)`` from the per-agent cache."""
    key = (
        str(connection.account_id),
        str(connection.managed_agent_id),
        session_source_id,
    )
    entry = _session_progress_targets.get(key)
    if entry is None or entry[1] <= datetime.now(UTC):
        _session_progress_targets.pop(key, None)
        return False, None
    return True, entry[0]


def _remember_session_progress_target(
    connection: AgentControlConnectionContext,
    session_source_id: str,
    target: Optional[_ProgressTarget],
) -> None:
    if len(_session_progress_targets) >= _SESSION_PROGRESS_TARGET_CACHE_MAX:
        _session_progress_targets.clear()
    ttl = _SESSION_PROGRESS_TARGET_TTL if target else _SESSION_PROGRESS_MISS_TTL
    _session_progress_targets[
        (
            str(connection.account_id),
            str(connection.managed_agent_id),
            session_source_id,
        )
    ] = (target, datetime.now(UTC) + ttl)


def _resolve_session_progress_target(
    db: Session,
    connection: AgentControlConnectionContext,
    session_source_id: str,
) -> Optional[_ProgressTarget]:
    """Map a native session id to a runtime session this agent owns.

    Args:
        db: Database session.
        connection: The authenticated sidecar connection.
        session_source_id: Native id the sidecar reported (a Codex thread id).

    Returns:
        ``(account id, runtime session id)``, or None when the session is unknown, ended or
        belongs to another agent. Account isolation comes from the
        connection's account; agent isolation from the ownership check.
    """
    session = crud_runtime_session.get_open_by_source_id(
        db,
        account_id=connection.account_id,
        session_source_id=session_source_id,
    )
    if session is None:
        return None
    agent = session_managed_agent(db, account_id=connection.account_id, session=session)
    if agent is None or str(agent.id) != str(connection.managed_agent_id):
        return None
    return str(connection.account_id), str(session.id)


def _resolve_command_progress_target(
    db: Session,
    connection: AgentControlConnectionContext,
    command_id: str,
) -> Optional[_ProgressTarget]:
    """Map a command this agent is running to the session it was sent for.

    A Talk turn (New session included) is recorded on the command's tracking
    session, whose source id is not the native id the sidecar knows, and a
    shared agent's turn belongs to the consuming account, not the agent owner.
    The command row holds both, so live progress for a command turn goes
    exactly where its stored reply goes.

    Args:
        db: Database session.
        connection: The authenticated sidecar connection.
        command_id: Envelope id of the command whose turn is streaming.

    Returns:
        ``(consuming account id, runtime session id)``, or None when the
        command is unknown, not this agent's, not running or unrecorded.
    """
    command = crud_agent_control_command.get_by_command_id(
        db,
        account_id=connection.account_id,
        managed_agent_id=connection.managed_agent_id,
        command_id=command_id,
    )
    if (
        command is None
        or command.kind != "command"
        or is_herdr_command(command)
        or command.status not in {"delivered", "acked"}
    ):
        return None
    account_id = command.consuming_account_id or connection.account_id
    # The session the operator's message was recorded on (a New session's
    # tracking row, the targeted session, or the current binding), read the
    # same way stored command progress is: the command row itself may still
    # name the agent's previous binding.
    message = crud_runtime_session_activity.command_message(
        db, account_id=account_id, command_id=command_id
    )
    if message is None or message.runtime_session_id is None:
        return None
    return str(account_id), str(message.runtime_session_id)


#: Reply and reasoning deltas one session may broadcast: a burst of
#: ``_SESSION_PROGRESS_DELTA_BURST`` refilled at ``_SESSION_PROGRESS_DELTA_RATE``
#: a second. Sidecars already merge per-token deltas to four a second; this
#: bounds a sidecar that does not, so a chatty agent cannot flood the account's
#: realtime channel. A dropped delta leaves a ``seq`` gap and the viewer
#: re-reads the thread. Turn bounds, tools and usage are never throttled.
_SESSION_PROGRESS_DELTA_RATE = 8.0
_SESSION_PROGRESS_DELTA_BURST = 16
#: Only reply text is throttled. Reasoning titles are accumulated by the
#: status line, which has no re-read on a gap, so they are never dropped.
_SESSION_PROGRESS_THROTTLED_KINDS = frozenset({"assistant_delta"})
_session_progress_buckets: dict[tuple[str, str, str], tuple[float, float]] = {}


def _allow_session_progress_delta(
    connection: AgentControlConnectionContext, session_source_id: str
) -> bool:
    """Take one token from the session's delta bucket; False when it is empty."""
    key = (
        str(connection.account_id),
        str(connection.managed_agent_id),
        session_source_id,
    )
    now = time.monotonic()
    tokens, last = _session_progress_buckets.get(
        key, (float(_SESSION_PROGRESS_DELTA_BURST), now)
    )
    tokens = min(
        float(_SESSION_PROGRESS_DELTA_BURST),
        tokens + (now - last) * _SESSION_PROGRESS_DELTA_RATE,
    )
    if len(_session_progress_buckets) >= _SESSION_PROGRESS_TARGET_CACHE_MAX:
        _session_progress_buckets.clear()
    if tokens < 1.0:
        _session_progress_buckets[key] = (tokens, now)
        return False
    _session_progress_buckets[key] = (tokens - 1.0, now)
    return True


def _held_prompt_change(payload: dict[str, Any]) -> Optional[tuple[str, bool]]:
    """How a plugin event changes a forwarded prompt's place in the queue.

    Args:
        payload: Inbound ``session_progress`` payload.

    Returns:
        ``(command_id, held)``: held is True for ``prompt_queued`` (the agent
        put it behind a running turn, even if the server expected it to run
        at once), False for ``prompt_dequeued`` or a command turn's
        ``turn_started``. None for any other event.
    """
    kind = payload.get("kind")
    if kind == "prompt_queued":
        held = True
    elif kind in {"prompt_dequeued", "turn_started"}:
        held = False
    else:
        return None
    command_id = payload.get("command_id")
    if isinstance(command_id, str) and 0 < len(command_id) <= 200:
        return command_id, held
    return None


def _set_held_prompt(
    db: Session,
    *,
    connection: AgentControlConnectionContext,
    command_id: str,
    held: bool,
) -> None:
    """Keep a forwarded prompt in the queue while the agent holds it."""
    if crud_agent_control_command.mark_held_by_agent(
        db,
        account_id=connection.account_id,
        managed_agent_id=connection.managed_agent_id,
        command_id=command_id,
        held=held,
    ):
        db.commit()


def _release_held_prompt(
    db: Session,
    *,
    connection: AgentControlConnectionContext,
    command_id: str,
) -> None:
    """Drop a prompt from the queue once the agent dequeued or started it."""
    _set_held_prompt(db, connection=connection, command_id=command_id, held=False)


async def _emit_session_progress(
    database: Any,
    connection: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
) -> None:
    """Broadcast one ``session_progress`` event scoped to its runtime session."""
    source_id = inbound.payload.get("session_source_id")
    if not isinstance(source_id, str) or not 0 < len(source_id) <= 200:
        return
    raw = inbound.payload
    change = _held_prompt_change(raw)
    if change is not None:
        try:
            await database.run(
                partial(
                    _set_held_prompt,
                    connection=connection,
                    command_id=change[0],
                    held=change[1],
                )
            )
        except _DB_DELIVERY_ERRORS:
            logger.warning("Could not update a held prompt")
    if raw.get("kind") in _QUEUE_KINDS:
        # Queue events name the queued command, which is not running yet, so
        # it must not scope the event like a running command turn does.
        raw = {key: value for key, value in raw.items() if key != "command_id"}
        raw["queued_command_id"] = inbound.payload.get("command_id")
    payload = _session_progress_payload(raw)
    if payload is None:
        return
    command_id = raw.get("command_id")
    if command_id is not None and (
        not isinstance(command_id, str) or not 0 < len(command_id) <= 200
    ):
        return
    # A command turn is scoped by its command, never by the native id: the
    # two can name different sessions (or accounts, for a shared agent).
    cache_key = f"command:{command_id}" if command_id else source_id
    hit, target = _cached_session_progress_target(connection, cache_key)
    if not hit:
        try:
            if command_id:
                target = await database.run(
                    partial(
                        _resolve_command_progress_target,
                        connection=connection,
                        command_id=command_id,
                    )
                )
            else:
                target = await database.run(
                    partial(
                        _resolve_session_progress_target,
                        connection=connection,
                        session_source_id=source_id,
                    )
                )
        except _DB_DELIVERY_ERRORS:
            # Live progress is best effort; never drop the control socket.
            logger.warning("Could not scope session progress")
            return
        _remember_session_progress_target(connection, cache_key, target)
    if target is None:
        return
    account_id, runtime_session_id = target
    if command_id:
        # Clients match the running command to the line they sent or queued.
        payload["command_id"] = command_id
    if payload[
        "kind"
    ] in _SESSION_PROGRESS_THROTTLED_KINDS and not _allow_session_progress_delta(
        connection, source_id
    ):
        return
    stamped = session_progress_log.record(
        runtime_session_id, {**payload, "message_id": inbound.message_id}
    )
    emit_account_event(
        build_account_event(
            account_id=account_id,
            topic=ACCOUNT_TOPIC_SESSION_PROGRESS,
            event_type="managed_agent_session_progress",
            payload=stamped,
            managed_agent_id=connection.managed_agent_id,
            runtime_session_id=runtime_session_id,
            session_source_type=connection.session_source_type,
            session_source_id=source_id,
        )
    )
    if payload["kind"] in talk_push.PUSH_KINDS:
        _schedule_talk_push(
            database,
            kind=payload["kind"],
            agent_account_id=str(connection.account_id),
            runtime_session_id=runtime_session_id,
            managed_agent_id=connection.managed_agent_id,
            command_id=command_id,
            text=payload.get(
                "final_text" if payload["kind"] == "turn_completed" else "text"
            ),
        )


_talk_push_tasks: set[asyncio.Task[Any]] = set()


def _schedule_talk_push(database: Any, **kwargs: Any) -> None:
    """Send a Talk push off the control socket's path; never raises.

    Args:
        database: The connection's ``_ControlDatabase``.
        **kwargs: Arguments for :func:`talk_push.notify_talk_event`.
    """

    async def _send() -> None:
        try:
            await database.run(partial(talk_push.notify_talk_event, **kwargs))
        except Exception:  # noqa: BLE001 - a push must not break the socket
            logger.warning("Talk push failed")

    task = asyncio.get_running_loop().create_task(_send())
    _talk_push_tasks.add(task)
    task.add_done_callback(_talk_push_tasks.discard)


async def _emit_agent_message(
    connection: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
) -> None:
    # Progress is delivered through the consuming execution/session's stored
    # activity stream. The generic topic belongs to the agent owner, which can
    # be a different account for a shared agent, and must not receive its text.
    # Session progress is emitted scoped to its own session instead.
    if inbound.type == "heartbeat" or inbound.name in {
        "command_progress",
        "session_progress",
        "command_session",
    }:
        return
    event_type = f"agent_control_{inbound.type}"
    emit_account_event(
        build_account_event(
            account_id=connection.account_id,
            topic=ACCOUNT_TOPIC_AGENT_CONTROL,
            event_type=event_type,
            payload={
                "name": inbound.name or inbound.type,
                "message_id": inbound.message_id,
                "agent_payload": _sanitize_agent_control_payload(inbound.payload),
            },
            managed_agent_id=connection.managed_agent_id,
            runtime_session_id=(
                inbound.payload.get("runtime_session_id")
                if inbound.payload.get("command_id")
                else connection.runtime_session_id
            ),
            session_source_type=connection.session_source_type,
            session_source_id=connection.session_source_id,
        )
    )


def _bind_command_session(
    db: Session,
    connection: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
) -> None:
    """Attach native startup (or a replayed result) to its own command."""
    if getattr(inbound, "name", None) not in {
        "command_session",
        "command_result",
        "command_error",
    }:
        return
    from preloop.services.agent_session_headers import normalize_session_id
    from preloop.services.agent_session_lineage import session_source_id_for

    native = normalize_session_id(inbound.payload.get("native_session_id"))
    command_id = inbound.payload.get("command_id")
    if native is None or not isinstance(command_id, str):
        return
    command = crud_agent_control_command.get_by_command_id(
        db,
        account_id=connection.account_id,
        managed_agent_id=connection.managed_agent_id,
        command_id=command_id,
    )
    if (
        command is None
        or command.kind != "command"
        or is_herdr_command(command)
        or command.status not in {"delivered", "acked"}
    ):
        return
    if command.runtime_session_id is not None:
        return
    account_id = command.consuming_account_id or connection.account_id
    source_type = connection.managed_agent_session_source_type
    if source_type not in {"claude_code", "codex", "opencode"} and not (
        source_type == "custom" and connection.agent_kind == "codex"
    ):
        return
    source_id = session_source_id_for(
        connection.managed_agent_session_source_id, native
    )
    payload = command.envelope.get("payload", {})
    if payload.get("start_new_session") or payload.get("session_mode") == "new":
        existing = crud_runtime_session.get_by_source(
            db,
            account_id=account_id,
            session_source_type=source_type,
            session_source_id=source_id,
        )
        if (
            existing is not None
            and isinstance(existing.started_at, datetime)
            and isinstance(command.created_at, datetime)
        ):
            started = (
                existing.started_at.replace(tzinfo=UTC)
                if existing.started_at.tzinfo is None
                else existing.started_at
            )
            created = (
                command.created_at.replace(tzinfo=UTC)
                if command.created_at.tzinfo is None
                else command.created_at
            )
            first_created = getattr(existing, "created_at", None)
            if isinstance(first_created, datetime):
                first_created = (
                    first_created
                    if first_created.tzinfo
                    else first_created.replace(tzinfo=UTC)
                )
                started = min(started, first_created)
            if started < created:
                reason = "Harness reported a pre-existing session for a new conversation; start a new session"
                crud_agent_control_command.mark_terminal_result(
                    db,
                    account_id=connection.account_id,
                    managed_agent_id=connection.managed_agent_id,
                    command_id=command_id,
                    result_payload={"status": "failed", "error": reason},
                    failed=True,
                    error=reason,
                    commit=False,
                )
                return
    now = datetime.now(UTC)
    session = crud_runtime_session.resolve_control_session(
        db,
        account_id=account_id,
        session_source_type=source_type,
        session_source_id=source_id,
        runtime_principal_type=source_type,
        runtime_principal_id=source_id,
        started_at=now,
        last_activity_at=now,
    )
    crud_runtime_session.record_start_directory(
        db,
        session=session,
        cwd=inbound.payload.get("working_directory"),
        control_owned=True,
    )
    crud_agent_control_command.bind_session(
        db, command=command, runtime_session_id=session.id
    )
    # A worker that a decision started again reports on its own record.
    continuation_workers.session_bound(db, command, session.id)
    crud_runtime_session.record_control_turn(
        db, account_id=account_id, runtime_session_id=session.id
    )
    if (
        crud_runtime_session_activity.command_message(
            db, account_id=account_id, command_id=command_id
        )
        is None
    ):
        crud_runtime_session_activity.log_agent_control_message(
            db,
            account_id=account_id,
            runtime_session_id=session.id,
            message=command.envelope.get("payload", {}).get("text", ""),
            status="delivered",
            metadata={
                "kind": "operator_command",
                "command_id": command_id,
                # Same thumbnails as a prompt row written at send time.
                "attachments": _timeline_attachments(
                    connection.managed_agent_id,
                    command.envelope.get("payload", {}).get("attachments"),
                ),
            },
            timestamp=command.created_at,
            commit=False,
        )
    emit_account_event(
        build_account_event(
            account_id=str(account_id),
            topic=ACCOUNT_TOPIC_AGENT_CONTROL,
            event_type="managed_agent_command_session",
            payload={"command_id": command_id, "runtime_session_id": str(session.id)},
            managed_agent_id=connection.managed_agent_id,
            runtime_session_id=str(session.id),
        )
    )


def _process_control_message(
    db: Session,
    connection: AgentControlConnectionContext,
    inbound: AgentControlInboundEnvelope,
    observed_at: datetime,
) -> bool:
    """Persist one inbound frame using one isolated worker session."""
    if control_connection.authorize(db, connection) is None:
        return False
    inbound_mode = inbound.payload.get("session_mode")
    if inbound_mode not in {"local", "remote", "queued"}:
        inbound_mode = None
    # Native ids the plugin can drive. Absent on older plugins and on frames
    # that do not carry presence, which leaves the stored list unchanged.
    reachable = inbound.payload.get("reachable_session_ids")
    if not isinstance(reachable, list):
        reachable = (
            inbound.payload.get("owned_session_ids")
            if inbound.type == "presence" and inbound.name == "session_mode"
            else None
        )
        if not isinstance(reachable, list):
            reachable = None
    _touch_presence(
        db,
        connection,
        observed_at=observed_at,
        session_mode=inbound_mode,
        reachable_session_ids=reachable,
        commit=False,
    )
    _mark_control_verified_from_capabilities(db, connection, inbound, commit=False)
    _handle_command_ack(db, connection, inbound, commit=False)
    if getattr(inbound, "name", None) == "prompt_delivery":
        from preloop.models.crud.talk_delivery import record_prompt_delivery

        record_prompt_delivery(
            db,
            account_id=connection.account_id,
            agent_id=connection.managed_agent_id,
            command_id=str(inbound.payload.get("command_id") or ""),
            state=str(inbound.payload.get("state") or ""),
        )
    _bind_command_session(db, connection, inbound)
    indexed_accounts = {
        _persist_agent_control_result(db, connection, inbound, commit=False),
        _persist_agent_control_progress(db, connection, inbound),
    }
    control_connection.commit(db)
    # The control-message chunks were written inside this transaction, so
    # the embedding worker is nudged only now that they are visible.
    for indexed_account_id in indexed_accounts - {None}:
        request_embedding(indexed_account_id)
    return True


def _retire_control_presence(
    db: Session,
    connection: AgentControlConnectionContext,
) -> bool:
    """Retire presence atomically using the persisted generation."""
    return control_connection.retire(db, connection)


def _claim_control_connection(
    db: Session, connection: AgentControlConnectionContext, observed_at: datetime
) -> bool:
    if control_connection.authorize(db, connection, claim=True) is None:
        return False
    _touch_presence(db, connection, observed_at=observed_at)
    return True


@router.websocket("/agents/control/ws")
async def managed_agent_control_websocket(
    websocket: WebSocket,
    db: Session = Depends(get_db_session),
) -> None:
    """Keep one managed agent online for low-latency operator commands."""
    manager = agent_control_manager
    token = _extract_bearer_token(websocket)
    if token is None:
        await websocket.close(code=1008, reason="Runtime bearer token required")
        return

    database = _ControlDatabase(db)
    try:
        connection = await database.run(
            lambda session: _load_control_identity(session, token)
        )
    except HTTPException as exc:
        # Starlette collapses a pre-accept close into a bare 403 handshake
        # failure, so the reason never reaches the agent's logs. Log it here or
        # the operator has no way to tell an expired credential from a revoked
        # one.
        logger.warning(
            "Agent control websocket rejected: error_type=%s", type(exc).__name__
        )
        await websocket.close(code=1008, reason=str(exc.detail))
        return

    await websocket.accept()
    connection_id = ""
    command_subscription = None
    now = datetime.now(UTC)
    try:
        async with manager.registration_lock:
            if not await database.run(
                lambda session: _claim_control_connection(session, connection, now)
            ):
                await websocket.close(
                    code=1008, reason="Control credential is no longer active"
                )
                return
            connection_id = await manager.connect(
                managed_agent_id=connection.managed_agent_id,
                websocket=websocket,
                sender=partial(_send_control_command, database, connection, websocket),
            )
        command_subscription = await _subscribe_to_commands(
            managed_agent_id=connection.managed_agent_id,
            websocket=websocket,
            database=database,
            account_id=connection.account_id,
            connection=connection,
        )
        # The last heartbeat this connection wrote, so a clean close can retire
        # its own presence without stealing a newer connection's.
        presence = {"status": "online"}
        runtime = connection.agent_kind or connection.managed_agent_session_source_type
        if minimum := REQUIRED_SIDECAR_VERSIONS.get(runtime):
            presence["required_plugin_version"] = minimum
        connected = _connection_envelope(
            connection,
            envelope_type="presence",
            name="connected",
            payload=presence,
        )
        await websocket.send_json(connected.model_dump(mode="json"))
        emit_account_event(
            build_account_event(
                account_id=connection.account_id,
                topic=ACCOUNT_TOPIC_AGENT_CONTROL,
                event_type="managed_agent_online",
                payload=connected.model_dump(mode="json"),
                managed_agent_id=connection.managed_agent_id,
                runtime_session_id=connection.runtime_session_id,
            )
        )
        # Recover commands persisted while the agent was offline. Runs right
        # after the connection handshake so reconnecting agents catch up before
        # (or alongside) sending their capabilities envelope.
        await _redeliver_pending_commands(database, connection, websocket)

        # Consecutive receive timeouts. A live plugin beats every 30s, so one
        # timeout is a slow agent and two is a socket nobody is on the other end of.
        silent_receives = 0
        while True:
            try:
                raw_message = await asyncio.wait_for(
                    websocket.receive_json(),
                    timeout=AGENT_CONTROL_RECEIVE_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                silent_receives += 1
                if silent_receives >= AGENT_CONTROL_MAX_SILENT_RECEIVES:
                    logger.info(
                        "Managed agent %s control websocket silent for %ss; "
                        "closing so presence can be retired",
                        connection.managed_agent_id,
                        int(AGENT_CONTROL_RECEIVE_TIMEOUT_SECONDS * silent_receives),
                    )
                    # Close explicitly: the client has to learn the socket is
                    # gone so a plugin that is merely wedged can reconnect.
                    try:
                        await websocket.close(code=status.WS_1001_GOING_AWAY)
                    except _WS_DELIVERY_ERRORS:
                        logger.debug(
                            "Silent control websocket already gone", exc_info=True
                        )
                    break
                await websocket.send_json({"type": "ping"})
                continue
            silent_receives = 0

            try:
                inbound = AgentControlInboundEnvelope.model_validate(raw_message)
            except ValidationError as exc:
                await websocket.send_json(
                    {
                        "type": "error",
                        "name": "invalid_envelope",
                        "error": exc.errors(),
                    }
                )
                continue

            last_presence_at = datetime.now(UTC)
            try:
                active = await database.run(
                    partial(
                        _process_control_message,
                        connection=connection,
                        inbound=inbound,
                        observed_at=last_presence_at,
                    )
                )
                if not active:
                    logger.info(
                        "Managed agent %s deleted or inactive during control websocket; closing",
                        connection.managed_agent_id,
                    )
                    await websocket.close(
                        code=EVICTION_CLOSE_CODE,
                        reason="Control ownership or credential changed",
                    )
                    break
                failed_command = inbound.payload.get("command_id")
                if isinstance(
                    failed_command, str
                ) and continuation_workers.is_failed_start(
                    inbound.name, inbound.payload
                ):
                    # A session that a decision resumed did not start: one
                    # new session replaces it, else the decision is kept.
                    # Not awaited here: the new session is dispatched over
                    # this same connection.
                    follow_up = asyncio.create_task(
                        anyio.to_thread.run_sync(
                            continuation_workers.retry_failed_resume,
                            connection.account_id,
                            connection.managed_agent_id,
                            failed_command.strip(),
                        )
                    )
                    _FOLLOW_UPS.add(follow_up)
                    follow_up.add_done_callback(_FOLLOW_UPS.discard)
                if inbound.type in {"presence", "heartbeat", "status"}:
                    manager.record_presence(
                        connection.managed_agent_id,
                        inbound.payload,
                        connection_id=connection_id,
                    )
            except _AGENT_GONE_ERRORS:
                logger.info(
                    "Managed agent %s deleted during control websocket; closing",
                    connection.managed_agent_id,
                )
                break
            except _DB_DELIVERY_ERRORS:
                logger.warning(
                    "Managed agent %s DB update failed; closing control websocket",
                    connection.managed_agent_id,
                )
                await websocket.close(code=1013, reason="Database busy; reconnect")
                break
            await _emit_agent_message(connection, inbound)
            if inbound.type == "event" and inbound.name == "session_progress":
                await _emit_session_progress(database, connection, inbound)
            if inbound.type == "heartbeat" or (
                inbound.type == "event"
                and inbound.name == "session_progress"
                and inbound.payload.get("kind") == "turn_completed"
            ):
                # A prompt queued behind a turn runs once that turn ends.
                await _redeliver_pending_commands(
                    database, connection, websocket, held_only=True
                )
            if inbound.type == "heartbeat":
                ack = _connection_envelope(
                    connection,
                    envelope_type="ack",
                    name="heartbeat",
                    message_id=inbound.message_id,
                    payload={"status": "ok"},
                )
                await websocket.send_json(ack.model_dump(mode="json"))
    except _WS_DELIVERY_ERRORS:
        logger.info("Managed-agent control WebSocket disconnected")
    except _DB_DELIVERY_ERRORS:
        logger.warning("Control database phase failed")
        await websocket.close(code=1013, reason="Database busy; reconnect")
    finally:
        if command_subscription is not None:
            try:
                await command_subscription.unsubscribe()
            except _NATS_DELIVERY_ERRORS:
                logger.debug(
                    "Failed to unsubscribe agent command subscription",
                    exc_info=True,
                )
        removed_active = await manager.disconnect(connection_id)
        if removed_active or not connection_id:
            # A clean close is presence information every replica can read, so
            # retire the heartbeat instead of waiting out the window. This runs
            # in a finally block: a session that already failed must not stop
            # the disconnect bookkeeping below.
            retired = False
            try:
                retired = await database.run(
                    lambda session: _retire_control_presence(session, connection)
                )
            except _DB_DELIVERY_ERRORS:
                logger.warning(
                    "Failed to retire control presence for managed agent %s",
                    connection.managed_agent_id,
                )
            if retired:
                emit_account_event(
                    build_account_event(
                        account_id=connection.account_id,
                        topic=ACCOUNT_TOPIC_AGENT_CONTROL,
                        event_type="managed_agent_offline",
                        payload={
                            "managed_agent_id": connection.managed_agent_id,
                            "runtime_session_id": connection.runtime_session_id,
                        },
                        managed_agent_id=connection.managed_agent_id,
                        runtime_session_id=connection.runtime_session_id,
                    )
                )


def _resolve_session_mode(
    db: Session,
    *,
    account_id: str,
    agent: Any,
    request: AgentControlSendMessageRequest,
) -> tuple[AgentControlSessionMode, Optional[models.RuntimeSession]]:
    if request.start_new_session:
        return "new", None
    if request.target_session_id is None:
        return "current", None

    return "existing", _resolve_existing_target(
        db, account_id=account_id, agent=agent, target=request.target_session_id
    )


def _resolve_existing_target(
    db: Session,
    *,
    account_id: str,
    agent: models.ManagedAgent,
    target: uuid.UUID,
) -> models.RuntimeSession:
    """Require the same exact session and agent pairing on sends and receipts."""
    target_session = crud_runtime_session.get_account_session(
        db,
        account_id=account_id,
        runtime_session_id=str(target),
    )
    if target_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Target runtime session not found",
        )
    if not session_matches_agent(target_session, agent):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target runtime session does not belong to this managed agent",
        )
    if (
        agent.session_source_type == "custom"
        and control_runtime(agent) == "codex"
        and (
            target_session.session_source_type != "custom"
            or not native_session_id(target_session, agent)
        )
    ):
        raise HTTPException(
            409, "Select a conversation belonging to this Codex profile"
        )
    if ended_subagent_refused(db, target_session):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "session_unavailable", "message": ENDED_SUBAGENT_REASON},
        )
    return target_session


def _existing_session_identity(
    target_session: Optional[models.RuntimeSession],
    agent: Any = None,
) -> dict[str, Any]:
    """Native resume fields for a targeted existing session.

    Clients address sessions by Preloop UUID. Sidecars such as Claude Code
    resume by ``session_source_id``. Attach the stored identity so plugins
    do not have to map UUIDs themselves.
    """
    if target_session is None:
        return {}
    return {
        "session_source_id": native_session_id(target_session, agent),
        "session_reference": target_session.session_reference,
        "working_directory": getattr(target_session, "start_directory", None),
    }


def _command_history_session(
    db: Session,
    *,
    agent: Any,
    request: AgentControlSendMessageRequest,
) -> Optional[models.RuntimeSession]:
    return create_command_history_session(
        db,
        agent=agent,
        start_new_session=request.start_new_session,
        target_session_id=request.target_session_id,
    )


#: Live events carry a preview of the operator's message; the timeline row
#: keeps the stored summary.
_MAX_LIVE_COMMAND_CHARS = 2000


def _emit_operator_command_activity(
    *,
    account_id: str,
    runtime_session_id: str,
    message: str,
    status: str,
    command_id: str,
    author_display: Optional[str],
    agent: Any,
) -> None:
    """Put an operator command on the session's live stream (#1150).

    The command is already a timeline row (``agent_control_message``); this
    is the same fact as the ``runtime_session_updated`` event notes and tool
    calls use, so the console's session view and ``preloop sessions attach``
    show the new turn as soon as it is sent instead of at the agent's first
    model or tool call. Never raises.
    """
    try:
        emit_account_event(
            build_account_event(
                account_id=account_id,
                topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
                event_type="runtime_session_updated",
                payload={
                    "runtime_session_id": runtime_session_id,
                    "last_activity_at": datetime.now(UTC).isoformat(),
                    "activity_type": "agent_control_message",
                    "status": status,
                    "summary": message[:_MAX_LIVE_COMMAND_CHARS],
                    "metadata": {
                        "kind": "operator_command",
                        "command_id": command_id,
                        "sent_by": author_display,
                        "managed_agent_id": str(agent.id),
                        "agent_name": agent.display_name,
                    },
                },
                managed_agent_id=str(agent.id),
                runtime_session_id=runtime_session_id,
            )
        )
    except Exception:  # pragma: no cover - live delivery is best effort
        logger.debug("Live operator command event failed", exc_info=True)


def _public_shared_command_envelope(
    envelope: AgentControlEnvelope,
) -> AgentControlEnvelope:
    """Recipient command responses never include runtime credentials or metadata."""
    fields = {
        "text",
        "session_mode",
        "start_new_session",
        "input_mode",
        "target_session_id",
        "interrupt",
        "spawn_worktree",
    }
    return envelope.model_copy(
        update={
            "payload": {
                key: value for key, value in envelope.payload.items() if key in fields
            }
        }
    )


async def _require_session_start_consent(
    db: Session,
    *,
    agent: Any,
    request: AgentControlSendMessageRequest,
    current_user: models.User,
) -> None:
    """Authorize a new session before any command or history row is created."""
    starts_session = request.start_new_session or request.spawn_worktree
    if not starts_session and request.target_session_id is None:
        current = (
            crud_runtime_session.get_account_session(
                db,
                account_id=str(agent.account_id),
                runtime_session_id=str(agent.runtime_session_id),
            )
            if agent.runtime_session_id is not None
            else None
        )
        starts_session = current is None or current.ended_at is not None
    if not starts_session and request.target_session_id is not None:
        # Resuming an ended worker starts its process again, so it takes the
        # consent a new session takes. Other targets keep their own rule.
        target = crud_runtime_session.get_account_session(
            db,
            account_id=str(current_user.account_id),
            runtime_session_id=str(request.target_session_id),
        )
        starts_session = (
            target is not None
            and is_ended_subagent(target)
            and resumable_worker(db, target)
        )
    if not starts_session:
        return

    mode = agent.others_may_start_sessions
    is_owner = agent.owner_user_id is not None and str(agent.owner_user_id) == str(
        current_user.id
    )
    if is_owner or mode == "allow":
        crud_audit_log.log_action(
            db,
            account_id=agent.account_id,
            user_id=current_user.id,
            action="agent_session_consent",
            resource_type="managed_agent",
            resource_id=str(agent.id),
            status="success",
            details={"decision": "owner" if is_owner else "allow"},
        )
        return
    if mode != "ask_me" or agent.owner_user_id is None:
        crud_audit_log.log_action(
            db,
            account_id=agent.account_id,
            user_id=current_user.id,
            action="agent_session_consent",
            resource_type="managed_agent",
            resource_id=str(agent.id),
            status="denied",
            details={"decision": "deny"},
        )
        raise HTTPException(403, "The agent owner does not permit new sessions")
    if request.consent_request_id is None:
        raise HTTPException(
            422,
            "A consent_request_id is required to request owner approval",
        )
    from preloop.services.owner_consent import require_owner_consent

    intent = {
        "agent_id": str(agent.id),
        "requester_id": str(current_user.id),
        "account_id": str(current_user.account_id),
        "request": request.model_dump(mode="json"),
    }
    request_key = hashlib.sha256(
        json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    await require_owner_consent(
        db,
        account_id=agent.account_id,
        owner_user_id=agent.owner_user_id,
        requester_user_id=current_user.id,
        **requester_fields(current_user),
        subject_id=str(agent.id),
        action="agent_session_start",
        request_key=request_key,
        details={
            "agent_name": agent.display_name,
            "consent_request_id": str(request.consent_request_id),
        },
    )


def _binding(
    request: AgentControlSendMessageRequest, action: str = "send_message"
) -> dict[str, str] | None:
    """Bind the unmodified input, including text Herdr strips before dispatch."""
    if request.client_request_id is None:
        return None
    content = request.model_dump(
        mode="json",
        exclude={
            "runtime_session_id",
            "client_request_id",
            "consent_request_id",
            "metadata",
        },
    )
    digest = hashlib.sha256(
        json.dumps([action, content], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {"id": str(request.client_request_id), "digest": digest}


def _lock_admission(db: Session, key: str) -> None:
    """Return a retryable conflict while another writer owns admission."""
    if not crud_agent_control_command.try_admission_lock(db, key=key):
        raise HTTPException(
            409,
            {"code": "admission_pending", "message": "Still checking this request."},
        )


def _find_request(
    db: Session, user: models.User, request_id: str
) -> models.AgentControlCommand | None:
    """Serialize per account and sender, independent of the chosen route."""
    _lock_admission(db, f"request:{user.account_id}:{user.id}:{request_id}")
    return crud_agent_control_command.get_by_client_request_id(
        db,
        account_id=user.account_id,
        created_by_user_id=user.id,
        client_request_id=request_id,
    )


def _check_controller(
    db: Session,
    agent: models.ManagedAgent,
    user: models.User,
    target: uuid.UUID | None,
    action: str,
    takeover_command_id: str | None = None,
    *,
    keyed: bool = False,
) -> None:
    """Fence competing claims, releases and sends on this session only."""
    if target is None:
        return
    _lock_admission(db, f"session:{agent.account_id}:{agent.id}:{target}")
    latest = crud_agent_control_command.latest_session_action(
        db, account_id=agent.account_id, agent_id=agent.id, session_id=target
    )
    if (takeover_command_id or (keyed and action == "release")) and (
        latest is None
        or (takeover_command_id and latest.command_id != takeover_command_id)
        or latest.envelope.get("name") != "request_takeover"
        or latest.created_by_user_id != user.id
    ):
        raise HTTPException(
            409, {"code": "control_changed", "message": "Session control has changed."}
        )
    if latest is None:
        return
    if latest.status != "acked":
        raise HTTPException(
            409,
            {
                "code": "control_pending",
                "message": "A control change is still pending.",
            },
        )
    if latest.envelope.get("name") != "request_takeover":
        return
    if agent.control_session_mode == "local" and (
        agent.control_last_heartbeat_at
        and latest.acked_at
        and agent.control_last_heartbeat_at.replace(tzinfo=UTC) > latest.acked_at
    ):
        # A more recent local heartbeat supersedes an old remote claim.
        if takeover_command_id or (keyed and action == "release"):
            raise HTTPException(
                409,
                {"code": "control_changed", "message": "Session control has changed."},
            )
        return
    if latest.created_by_user_id != user.id:
        raise HTTPException(
            409, {"code": "control_conflict", "message": "Another person has control."}
        )
    if keyed and action == "request_takeover":
        raise HTTPException(
            409, {"code": "already_controlled", "message": "You already have control."}
        )


def _receipt(record: models.AgentControlCommand) -> AgentControlReceipt:
    """Report only confirmed outcomes. A socket write is not a device result."""
    envelope = record.envelope
    payload = envelope.get("payload") or {}
    result = crud_agent_control_command.command_result_payload(record) or {}
    hook = crud_agent_control_command_module.is_hook_prompt(record)
    expired = record.expires_at and record.expires_at <= datetime.now(UTC)
    state: Any
    if (
        envelope.get("_write_started")
        and record.status in {"pending", "expired", "failed"}
        and not result
    ):
        state = "uncertain"
    elif result.get("delivery") == "unknown":
        state = "uncertain"
    elif record.status in {"cancelled", "expired", "failed"}:
        state = record.status
    elif record.status == "undeliverable" or result.get("status") in {
        "failed",
        "error",
    }:
        state = "failed"
    elif record.status == "pending" and expired:
        state = "expired"
    elif is_herdr_command(record) and record.status != "pending" and not result:
        state = "uncertain" if expired else "pending"
    elif hook and record.status == "delivered":
        state = "confirmed"
    elif record.status == "pending" or (
        not result
        and (
            envelope.get("_held_by_agent")
            or envelope.get("_prompt_delivery") == "queued"
        )
    ):
        state = (
            "queued" if envelope.get("name") == "send_message" or hook else "pending"
        )
    elif record.status == "acked" or result.get("delivery") == "sent":
        state = "confirmed"
    else:
        state = "uncertain" if expired else "pending"
    return AgentControlReceipt(
        action="send_message" if hook else envelope["name"],
        command_id=record.command_id,
        target_session_id=payload.get("target_session_id"),
        state=state,
    )


def _client_request_receipt(
    db: Session,
    *,
    agent: models.ManagedAgent,
    request: AgentControlSendMessageRequest,
    current_user: models.User,
    binding: dict[str, str] | None,
    action: str = "send_message",
) -> AgentControlCommandResponse | None:
    """Return only the sender's matching receipt, never stored command content."""
    if binding is None:
        return None
    record = _find_request(db, current_user, binding["id"])
    if record is None:
        return None
    payload = record.envelope.get("payload") or {}
    original = record.envelope.get("_client_request")
    target = str(request.target_session_id) if request.target_session_id else None
    mode: AgentControlSessionMode = (
        "new" if request.start_new_session else "existing" if target else "current"
    )
    if original is None:
        # Commands from the first implementation carried just the id.
        matches = (
            action == "send_message"
            and payload.get("text") == request.message
            and payload.get("session_mode") == mode
            and payload.get("input_mode", "text") == request.input_mode
            and bool(payload.get("interrupt")) == request.interrupt
            and bool(payload.get("spawn_worktree")) == request.spawn_worktree
            and [a.get("attachment_id") for a in payload.get("attachments", [])]
            == request.attachment_ids
        )
    else:
        matches = original == binding
    if (
        not matches
        or record.managed_agent_id != agent.id
        or payload.get("target_session_id") != target
    ):
        raise HTTPException(
            409,
            {
                "code": "client_request_conflict",
                "message": "This request id was already used.",
            },
        )
    receipt = _receipt(record)
    return AgentControlCommandResponse(
        command_id=record.command_id,
        managed_agent_id=agent.id,
        runtime_session_id=record.runtime_session_id,
        target_session_id=record.runtime_session_id
        if request.start_new_session
        else request.target_session_id,
        session_mode=mode,
        command_status=record.status,
        expires_at=record.expires_at,
        command_envelope=AgentControlEnvelope(
            type="command",
            name=action,
            message_id=record.command_id,
            account_id=current_user.account_id,
            managed_agent_id=agent.id,
            runtime_session_id=record.runtime_session_id,
            session_source_type=agent.session_source_type,
            session_source_id="",
            timestamp=record.created_at.replace(tzinfo=UTC),
            payload={},
        ),
        delivery="queued" if receipt.state == "queued" else "immediate",
        deduplicated=True,
        receipt=receipt,
    )


def _check_scope(
    db: Session, user: models.User, agent: models.ManagedAgent, target: uuid.UUID | None
) -> None:
    """Apply the current resource and member scope to body and query targets."""
    if not filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent]):
        raise HTTPException(404, "Managed agent not found")
    if target:
        ensure_session_visible(db, user, target)


@router.get("/agents/{agent_id}/control/receipts/{client_request_id}")
@require_permission("control_managed_agent")
def get_control_receipt(
    response: Response,
    agent_id: uuid.UUID,
    client_request_id: uuid.UUID,
    target_session_id: uuid.UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlReceipt | None:
    """Reconcile a lost response without sending a prompt or claiming control."""
    response.headers["Cache-Control"] = "private, no-store"
    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    agent = crud_managed_agent.get_visible_target(
        db, account_id=current_user.account_id, agent_id=agent_id
    )
    if agent is None or agent.lifecycle_state != "active":
        raise HTTPException(404, "Managed agent not found")
    _check_scope(db, current_user, agent, target_session_id)
    _resolve_existing_target(
        db,
        account_id=str(current_user.account_id),
        agent=agent,
        target=target_session_id,
    )
    record = _find_request(db, current_user, str(client_request_id))
    if record is None:
        return None
    if record.managed_agent_id != agent.id or record.envelope["payload"].get(
        "target_session_id"
    ) != str(target_session_id):
        raise HTTPException(404, "Receipt not found")
    return _receipt(record)


async def _route_managed_agent_prompt(
    *,
    agent_id: str,
    request: AgentControlSendMessageRequest,
    current_user: models.User,
    db: Session,
) -> AgentControlCommandResponse:
    agent = crud_managed_agent.get_visible_target(
        db,
        account_id=str(current_user.account_id),
        agent_id=agent_id,
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Managed agent not found",
        )
    if agent.lifecycle_state != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Managed agent is not active",
        )
    if getattr(agent, "agent_kind", None) in CONTROL_NEW_SESSION_UNSUPPORTED_KINDS and (
        request.start_new_session
        or request.spawn_worktree
        or request.input_mode != "text"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This harness supports text messages to active sessions only",
        )
    if (
        str(agent.account_id) != str(current_user.account_id)
        and not request.start_new_session
        and request.target_session_id is None
    ):
        raise HTTPException(400, "Shared agents require a consumer-owned session")
    session_mode, target_session = _resolve_session_mode(
        db,
        account_id=str(current_user.account_id),
        agent=agent,
        request=request,
    )
    control_target = (
        agent.runtime_session_id
        if session_mode == "current"
        else request.target_session_id
    )
    _check_scope(db, current_user, agent, control_target)
    binding = _binding(request)
    receipt = _client_request_receipt(
        db, agent=agent, request=request, current_user=current_user, binding=binding
    )
    if receipt is not None:
        return receipt
    native_target = target_session is not None and native_control_session(
        agent, target_session
    )
    herdr_pane = native_target and (
        (getattr(target_session, "terminal_location", None) or {}).get("multiplexer")
        == "herdr"
    )
    # A native session in a Herdr pane is driven through Herdr and needs no
    # plugin; every other prompt (and any interrupt) still requires one.
    if (request.interrupt or not herdr_pane) and not _agent_has_control_config(
        db, account_id=str(agent.account_id), agent=agent
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Managed agent does not have an Agent Control plugin configured",
        )
    if (
        session_mode == "existing"
        and target_session is not None
        and not native_target
        and not session_reachable_by_control(agent, target_session)
    ):
        # The plugin cannot type into this terminal; a command would resume
        # the same session in a second process and fork it. The operator
        # sends a note instead (POST /operator-notes).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": TERMINAL_SESSION_REASON_CODE,
                "message": TERMINAL_SESSION_REASON,
            },
        )
    await _require_session_start_consent(
        db, agent=agent, request=request, current_user=current_user
    )
    # Owner consent can commit an audit record. Reacquire the transaction
    # lock and recheck after that boundary before creating a command.
    if binding and (target_session is None or request.spawn_worktree):
        receipt = _client_request_receipt(
            db, agent=agent, request=request, current_user=current_user, binding=binding
        )
        if receipt is not None:
            return receipt
    _check_controller(
        db,
        agent,
        current_user,
        control_target,
        "send_message",
        request.takeover_command_id,
    )
    herdr_target = None
    cancel_notes_for = None
    hold_until_idle = False
    daemon_thread = None
    if target_session is not None and native_target and request.interrupt:
        daemon_thread = live_codex_daemon_thread(db, agent, target_session)
    if target_session is not None and native_target and not request.interrupt:
        from preloop.services.agent_control_dispatch import resume_command

        decision = resolve_session_control_mode(
            db, account_id=str(current_user.account_id), session=target_session
        )
        if decision.mode == "note" and decision.reason_code not in (
            HOOK_QUEUED_REASON_CODES
        ):
            # A line typed into Talk is always a prompt. When no prompt can
            # reach this session, say why instead of filing a note.
            raise HTTPException(
                409,
                {
                    "code": "control_unsupported",
                    "reason_code": decision.reason_code,
                    "message": decision.reason,
                    "resume_command": resume_command(target_session, agent),
                },
            )
        if decision.mode == "note":
            if request.attachment_ids:
                raise HTTPException(
                    409,
                    {
                        "code": "control_unsupported",
                        "reason_code": decision.reason_code,
                        "message": "Attachments need a session Preloop runs; "
                        "this one runs in a terminal",
                    },
                )
            return _queue_prompt_for_hooks(
                db,
                agent=agent,
                session=target_session,
                current_user=current_user,
                text=request.message,
                reason=decision.reason,
                binding=binding,
            )
        daemon_thread = decision.daemon_thread_id
        if daemon_thread and decision.agent.id != agent.id:
            raise HTTPException(409, "Codex daemon session belongs to another agent")
        hold_until_idle = decision.hold_until_idle
        herdr_target = decision.herdr_target
        # Supersede pending notes only once the prompt was delivered.
        # Steering the current daemon thread does not resume a session or
        # supersede explicit notes waiting for the local hook.
        if not daemon_thread:
            cancel_notes_for = target_session.id
    identity = _existing_session_identity(target_session, agent)
    # The caller cannot select a daemon thread or a socket generation.
    from preloop.services.continuation import client_metadata

    # What ties a prompt to a decision is set by the server alone.
    metadata = {**client_metadata(request.metadata), **request._server_metadata}
    metadata.pop("daemon_thread_id", None)
    metadata.pop("daemon_connection_id", None)
    metadata.pop("client_request_id", None)
    if daemon_thread:
        # The daemon uses the loaded thread's cwd and checks approval hooks
        # there. No new or resumed session directory may be supplied here.
        identity.pop("working_directory", None)
        metadata["daemon_thread_id"] = daemon_thread
        metadata["daemon_connection_id"] = str(agent.control_connection_id)
    if target_session is None:
        identity["working_directory"] = request.working_directory
        if not request.working_directory and control_runtime(agent) not in {
            "claude_code",
            "codex",
        }:
            directories = crud_runtime_session.recent_directories(
                db,
                account_id=current_user.account_id,
                principal_type=agent.session_source_type,
                principal_id=agent.session_source_id,
            )
            identity["working_directory"] = directories[0] if directories else None
    if (
        control_runtime(agent) in {"claude_code", "codex"}
        and herdr_target is None
        and not request.interrupt
    ):
        from preloop.services.talk_capabilities import (
            TalkCapabilityError,
            require_features,
            sidecar_features,
        )

        features = sidecar_features(db, agent)
        if (
            target_session is None
            and not request.working_directory
            and features["capabilities"].get("start_directory")
        ):
            directories = crud_runtime_session.recent_directories(
                db,
                account_id=current_user.account_id,
                principal_type=agent.session_source_type,
                principal_id=agent.session_source_id,
            )
            identity["working_directory"] = next(
                iter(directories), features.get("default_directory")
            )
        if target_session is not None and sidecar_owns_live_session(
            db, agent, target_session
        ):
            if not features["capabilities"].get("start_directory"):
                identity.pop("working_directory", None)
        if identity.get("working_directory"):
            try:
                require_features(features, ["start_directory"])
            except TalkCapabilityError as exc:
                raise HTTPException(409, str(exc)) from exc
    if request.attachment_ids:
        from preloop.api.endpoints.agent_control_attachments import (
            resolve_attachments,
        )

        if herdr_target is not None:
            raise HTTPException(409, "Attachments cannot be typed into a terminal pane")
        identity["attachments"] = resolve_attachments(
            db, current_user.account_id, agent.id, request.attachment_ids
        )
    try:
        if herdr_target is not None:
            if (
                request.interrupt
                or request.spawn_worktree
                or request.input_mode != "text"
            ):
                raise AgentControlDispatchError(
                    "Herdr accepts only text prompts to the selected idle pane"
                )
            from preloop.services.herdr_commands import dispatch_prompt

            dispatched = dispatch_prompt(
                db,
                agent=agent,
                session=target_session,
                target=herdr_target,
                request_binding=binding,
                text=request.message,
                user_id=current_user.id,
                source=_command_source(request.metadata),
            )
        else:
            dispatched = await dispatch_operator_message(
                db,
                managed_agent=agent,
                request_binding=binding,
                text=request.message,
                start_new_session=request.start_new_session,
                target_session_id=request.target_session_id,
                source=_command_source(request.metadata),
                input_mode=request.input_mode,
                interrupt=request.interrupt,
                spawn_worktree=request.spawn_worktree,
                voice=request.voice,
                session_mode=session_mode,
                metadata=metadata,
                session_identity=identity,
                created_by_user_id=current_user.id,
                # Offline agents keep the prompt pending; it is redelivered
                # when the agent reconnects.
                require_delivery=False,
                consuming_account_id=current_user.account_id,
                hold_until_idle=hold_until_idle,
            )
    except AgentControlDispatchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    if cancel_notes_for is not None and (
        dispatched.local_delivery or dispatched.subject is not None
    ):
        crud_agent_control_command.cancel_pending_session_notes(
            db,
            account_id=current_user.account_id,
            runtime_session_id=cancel_notes_for,
            user_id=current_user.id,
        )
        db.commit()

    envelope = dispatched.envelope
    local_delivery = dispatched.local_delivery
    subject = dispatched.subject
    command_status = dispatched.command_status
    expires_at = dispatched.expires_at
    command_ttl_seconds = dispatched.command_ttl_seconds

    if getattr(dispatched, "history_session_id", None) is not None:
        history_session = crud_runtime_session.get_account_session(
            db,
            account_id=str(current_user.account_id),
            runtime_session_id=str(dispatched.history_session_id),
        )
    else:
        history_session = _command_history_session(db, agent=agent, request=request)
    author_display = (
        getattr(current_user, "full_name", None)
        or getattr(current_user, "username", None)
        or getattr(current_user, "email", None)
    )
    if history_session is not None:
        crud_runtime_session_activity.log_agent_control_message(
            db,
            account_id=current_user.account_id,
            runtime_session_id=history_session.id,
            message=request.message,
            status="delivered" if local_delivery else "queued",
            metadata={
                # An interrupt is a session event, not a prompt: clients show
                # one "Interrupted" divider for it, never a chat bubble.
                "kind": "interrupt" if request.interrupt else "operator_command",
                "delivery_route": "herdr_pane" if herdr_target else "agent_control",
                # Not "author_*": the activity redactor masks any key that
                # contains "auth".
                "sent_by": author_display,
                "command_id": envelope.message_id,
                "managed_agent_id": str(agent.id),
                "agent_name": agent.display_name,
                "input_mode": request.input_mode,
                "session_mode": session_mode,
                "target_session_id": str(request.target_session_id)
                if request.target_session_id
                else None,
                "start_new_session": request.start_new_session,
                # What the prompt carried, for thumbnails under the bubble.
                # ``preview_url`` takes the viewer's own credentials.
                "attachments": _timeline_attachments(
                    agent.id, identity.get("attachments")
                ),
                "source_metadata": request.metadata,
                "local_delivery": local_delivery,
                "published": subject is not None,
                "subject": subject,
            },
        )

        _emit_operator_command_activity(
            account_id=str(current_user.account_id),
            runtime_session_id=str(history_session.id),
            message="" if binding else request.message,
            status="delivered" if local_delivery else "queued",
            command_id=envelope.message_id,
            author_display=author_display,
            agent=agent,
        )

    public_envelope = (
        _public_shared_command_envelope(envelope)
        if str(agent.account_id) != str(current_user.account_id)
        else envelope
    )
    emit_account_event(
        build_account_event(
            account_id=str(current_user.account_id),
            topic=ACCOUNT_TOPIC_AGENT_CONTROL,
            event_type="managed_agent_command_sent",
            payload=redact_dict(
                {
                    **(
                        {"message_id": envelope.message_id, "name": envelope.name}
                        if binding
                        else public_envelope.model_dump(mode="json")
                    ),
                    "runtime_session_id": str(history_session.id)
                    if history_session
                    else None,
                }
            ),
            managed_agent_id=str(agent.id),
            runtime_session_id=str(history_session.id) if history_session else None,
        )
    )
    identity_session = target_session
    if identity_session is None and request.start_new_session:
        identity_session = history_session
    recorded = (
        crud_agent_control_command.get_by_command_id(
            db,
            account_id=agent.account_id,
            command_id=envelope.message_id,
            managed_agent_id=agent.id,
        )
        if binding
        else None
    )
    outcome = _receipt(recorded) if recorded else None
    # Never label a failed or ambiguous socket write as queued.
    delivery = (
        {"delivery": "immediate"}
        if outcome and outcome.state in {"uncertain", "cancelled", "failed", "expired"}
        else _prompt_delivery(
            db,
            agent=agent,
            dispatched=dispatched,
            session=target_session,
            account_id=current_user.account_id,
            interrupt=request.interrupt,
        )
    )
    if (
        not herdr_target
        and outcome is not None
        and outcome.state in {"pending", "queued"}
    ):
        outcome.state = "queued" if delivery["delivery"] == "queued" else "pending"
    return AgentControlCommandResponse(
        command_id=envelope.message_id,
        managed_agent_id=agent.id,
        runtime_session_id=history_session.id
        if history_session and str(agent.account_id) != str(current_user.account_id)
        else envelope.runtime_session_id,
        target_session_id=(
            history_session.id
            if request.start_new_session and history_session is not None
            else request.target_session_id
        ),
        session_source_id=(
            identity_session.session_source_id if identity_session is not None else None
        ),
        session_reference=(
            identity_session.session_reference if identity_session is not None else None
        ),
        session_mode=session_mode,
        subject=subject,
        local_delivery=local_delivery,
        published=subject is not None,
        command_status=command_status,
        expires_at=expires_at,
        command_ttl_seconds=command_ttl_seconds,
        command_envelope=public_envelope.model_copy(update={"payload": {}})
        if binding
        else public_envelope,
        receipt=outcome,
        **delivery,
    )


@router.get("/agents/{agent_id}/control/start-options")
@require_permission("control_managed_agent")
def get_agent_start_options(
    agent_id: uuid.UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Offer known host checkouts, recent directories and current capabilities."""
    from preloop.services.talk_capabilities import project_choices, sidecar_features

    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    agent = crud_managed_agent.get_visible_target(
        db, account_id=str(current_user.account_id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(404, "Managed agent not found")
    from preloop.models.crud.talk_checkouts import observed_checkouts

    features = sidecar_features(db, agent)
    features.pop("owned_session_ids", None)
    features.pop("daemon_thread_ids", None)
    checkouts = features.pop("checkouts", []) + observed_checkouts(
        db, account_id=current_user.account_id, agent=agent
    )
    return {
        **features,
        "projects": project_choices(db, current_user.account_id, checkouts),
        "recent_directories": crud_runtime_session.recent_directories(
            db,
            account_id=current_user.account_id,
            principal_type=agent.session_source_type,
            principal_id=agent.session_source_id,
        ),
    }


@router.get("/agents/{agent_id}/control/directories", response_model=list[str])
@require_permission("control_managed_agent")
def get_agent_directories(
    agent_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[str]:
    """Offer this account's recent directories; the host validates authorization."""
    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    agent = crud_managed_agent.get_visible_target(
        db, account_id=str(current_user.account_id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(404, "Managed agent not found")
    return crud_runtime_session.recent_directories(
        db,
        account_id=current_user.account_id,
        principal_type=agent.session_source_type,
        principal_id=agent.session_source_id,
    )


@router.post(
    "/agents/{agent_id}/control/commands",
    response_model=AgentControlCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@require_permission("control_managed_agent")
async def send_managed_agent_command(
    agent_id: str,
    request: Union[AgentControlSessionSettingRequest, AgentControlSendMessageRequest],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlCommandResponse:
    """Send a text command, or a ``set_model``/``set_mode`` session setting."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "control_managed_agent")
    )
    if isinstance(request, AgentControlSessionSettingRequest):
        field = "model" if request.type == "set_model" else "mode"
        return await _route_session_action(
            agent_id=agent_id,
            name=request.type,
            request=AgentControlSessionActionRequest(
                target_session_id=request.runtime_session_id,
                metadata={**request.metadata, "command": request.type},
            ),
            current_user=current_user,
            db=db,
            extra_payload={
                field: getattr(request, field),
                "runtime_session_id": (
                    str(request.runtime_session_id)
                    if request.runtime_session_id
                    else None
                ),
            },
            required_capability=request.type,
        )
    return await _route_managed_agent_prompt(
        agent_id=agent_id,
        request=request,
        current_user=current_user,
        db=db,
    )


@router.post(
    "/agents/{agent_id}/control/prompts",
    response_model=AgentControlCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@require_permission("control_managed_agent")
async def send_managed_agent_prompt(
    agent_id: str,
    request: AgentControlSendMessageRequest,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlCommandResponse:
    """Route a text prompt to the current, existing, or next agent session."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "control_managed_agent")
    )
    return await _route_managed_agent_prompt(
        agent_id=agent_id,
        request=request,
        current_user=current_user,
        db=db,
    )


@router.get(
    "/agents/{agent_id}/control/commands/{command_id}",
    response_model=AgentControlCommandStatusResponse,
)
@require_permission("control_managed_agent")
def get_managed_agent_command_status(
    agent_id: str,
    command_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlCommandStatusResponse:
    """Delivery state of one operator command, for clients that follow it.

    Returns delivery state for a command belonging to the requested agent
    in the current account. A command belonging to another agent returns
    404. FastAPI runs this sync handler in the threadpool, off the event loop.
    """
    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    try:
        agent_uuid = uuid.UUID(agent_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Command not found"
        ) from None
    record = crud_agent_control_command.get_for_consumer(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent_uuid,
        command_id=command_id.strip(),
    )
    if record is None or not crud_agent_control_command_module.is_prompt_record(record):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Command not found"
        )
    if "_client_request" in record.envelope:
        agent = crud_managed_agent.get_visible_target(
            db, account_id=current_user.account_id, agent_id=agent_uuid
        )
        if agent is None or record.created_by_user_id != current_user.id:
            raise HTTPException(404, "Command not found")
        _check_scope(db, current_user, agent, record.runtime_session_id)
    crud_agent_control_command.expire_stale(
        db,
        now=datetime.now(UTC),
        account_id=current_user.account_id,
        managed_agent_id=agent_uuid,
    )
    delivery_state, result_status = command_delivery_state(record)
    if record.status == "undeliverable":
        delivery_state, terminal = "failed", True
    elif crud_agent_control_command_module.is_hook_prompt(record) and record.status in {
        "pending",
        "delivered",
    }:
        # The session's hooks take it at the next turn boundary; nothing
        # reports back after that, so handing it over is the end state.
        delivery_state = "queued" if record.status == "pending" else "delivered"
        terminal = record.status != "pending"
    else:
        terminal = delivery_state in TERMINAL_COMMAND_DELIVERY_STATES
    return AgentControlCommandStatusResponse(
        command_id=record.command_id,
        runtime_session_id=record.runtime_session_id,
        managed_agent_id=record.managed_agent_id,
        status=record.status,
        delivery_state=delivery_state,
        terminal=terminal,
        result_status=result_status,
        prompt_delivery=(record.envelope or {}).get("_prompt_delivery"),
        last_error=None if "_client_request" in record.envelope else record.last_error,
        created_at=getattr(record, "created_at", None),
        delivered_at=record.delivered_at,
        acked_at=record.acked_at,
        expires_at=record.expires_at,
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/control",
    response_model=RuntimeSessionControlResponse,
)
@require_permission("view_runtime_sessions")
def get_runtime_session_control_mode(
    runtime_session_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RuntimeSessionControlResponse:
    """Say whether a line typed on this session can start a new agent turn.

    ``preloop sessions attach`` reads this once on attach and again when a
    command is refused. Sending still goes through the command endpoint and
    its ``control_managed_agent`` check; this only picks the input mode. A
    sync handler: FastAPI runs it in the threadpool, off the event loop.
    """
    try:
        uuid.UUID(runtime_session_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Runtime session not found",
        ) from None
    session = crud_runtime_session.get_account_session(
        db,
        account_id=str(current_user.account_id),
        runtime_session_id=runtime_session_id,
    )
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Runtime session not found",
        )
    ensure_session_visible(db, current_user, session.id)
    decision = resolve_session_control_mode(
        db, account_id=str(current_user.account_id), session=session
    )
    agent = decision.agent
    if agent is not None and not filter_viewable(
        db, current_user, VISIBLE_MANAGED_AGENT, [agent]
    ):
        raise HTTPException(404, "Runtime session not found")
    return RuntimeSessionControlResponse(
        runtime_session_id=session.id,
        mode=decision.mode,
        reason_code=decision.reason_code,
        reason=decision.reason,
        delivery=decision.delivery,
        delivery_preview=decision.preview(session),
        herdr=decision.herdr_target is not None,
        send_path=decision.send_path,
        managed_agent_id=agent.id if agent is not None else None,
        agent_name=agent.display_name if agent is not None else None,
        agent_kind=(agent.agent_kind or agent.session_source_type)
        if agent is not None
        else decision.kind,
    )


@router.post(
    "/agents/{agent_id}/control/voice-transcripts",
    response_model=AgentControlCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@require_permission("control_managed_agent")
async def send_managed_agent_voice_transcript(
    agent_id: str,
    request: AgentControlVoiceTranscriptRequest,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlCommandResponse:
    """Mobile-friendly alias that routes a voice transcript as a prompt."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "control_managed_agent")
    )
    prompt_request = AgentControlSendMessageRequest(
        message=request.transcript,
        client_request_id=request.client_request_id,
        takeover_command_id=request.takeover_command_id,
        attachment_ids=request.attachment_ids,
        working_directory=request.working_directory,
        consent_request_id=request.consent_request_id,
        metadata=request.metadata,
        target_session_id=request.target_session_id,
        start_new_session=request.start_new_session,
        input_mode="voice_transcript",
        voice=request.voice,
    )
    return await _route_managed_agent_prompt(
        agent_id=agent_id,
        request=prompt_request,
        current_user=current_user,
        db=db,
    )


async def _route_session_action(
    *,
    agent_id: str,
    name: str,
    request: AgentControlSessionActionRequest,
    current_user: models.User,
    db: Session,
    extra_payload: Optional[dict[str, Any]] = None,
    required_capability: Optional[str] = None,
) -> AgentControlCommandResponse:
    """Persist and deliver a session action (takeover, release, set_model...).

    Args:
        agent_id: Managed agent id.
        name: Envelope name sent to the plugin.
        request: Session target and consent.
        current_user: Caller.
        db: Database session.
        extra_payload: Command-specific fields merged into the payload.
        required_capability: Plugin-reported capability the agent must have.

    Returns:
        The persisted command.

    Raises:
        HTTPException: 404 for an unknown agent, 409 when it cannot take it.
    """
    prompt = AgentControlSendMessageRequest(
        message=name,
        client_request_id=request.client_request_id,
        consent_request_id=request.consent_request_id,
        metadata={**request.metadata, "command": name},
        target_session_id=request.target_session_id,
        start_new_session=request.start_new_session,
        spawn_worktree=request.spawn_worktree,
    )
    agent = crud_managed_agent.get_for_account(
        db,
        account_id=str(current_user.account_id),
        agent_id=agent_id,
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Managed agent not found",
        )
    if agent.lifecycle_state != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Managed agent is not active",
        )
    if not _agent_has_control_config(
        db, account_id=str(current_user.account_id), agent=agent
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Managed agent does not have an Agent Control plugin configured",
        )
    if required_capability is not None and not plugin_reports_capability(
        db, agent, required_capability
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "capability_unsupported",
                "capability": required_capability,
                "message": (
                    f"This agent's plugin does not report {required_capability}"
                ),
            },
        )
    session_mode, target_session = _resolve_session_mode(
        db,
        account_id=str(current_user.account_id),
        agent=agent,
        request=prompt,
    )
    await _require_session_start_consent(
        db, agent=agent, request=prompt, current_user=current_user
    )
    control_target = (
        agent.runtime_session_id
        if session_mode == "current"
        else request.target_session_id
    )
    _check_scope(db, current_user, agent, control_target)
    binding = _binding(prompt, name)
    receipt = _client_request_receipt(
        db,
        agent=agent,
        request=prompt,
        current_user=current_user,
        binding=binding,
        action=name,
    )
    if receipt is not None:
        return receipt
    _check_controller(
        db, agent, current_user, control_target, name, keyed=binding is not None
    )
    payload: dict[str, Any] = {
        "metadata": prompt.metadata,
        "session_mode": session_mode,
        "target_session_id": (
            str(request.target_session_id) if request.target_session_id else None
        ),
        "spawn_worktree": request.spawn_worktree,
    }
    payload.update(extra_payload or {})
    payload.update(_existing_session_identity(target_session, agent))
    envelope = _operator_command_envelope(agent, name=name, payload=payload)
    try:
        dispatched = await persist_and_deliver_command(
            db,
            agent=agent,
            envelope=envelope,
            source=_command_source(prompt.metadata),
            request_binding=binding,
            created_by_user_id=current_user.id,
            require_delivery=True,
        )
    except AgentControlDispatchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    command_status = dispatched.command_status
    subject = dispatched.subject
    local_delivery = dispatched.local_delivery
    expires_at = dispatched.expires_at
    command_ttl_seconds = dispatched.command_ttl_seconds
    emit_account_event(
        build_account_event(
            account_id=str(current_user.account_id),
            topic=ACCOUNT_TOPIC_AGENT_CONTROL,
            event_type=f"managed_agent_{name}",
            payload={"message_id": envelope.message_id}
            if binding
            else envelope.model_dump(mode="json"),
            managed_agent_id=str(agent.id),
            runtime_session_id=str(agent.runtime_session_id)
            if agent.runtime_session_id
            else None,
        )
    )
    return AgentControlCommandResponse(
        command_id=envelope.message_id,
        managed_agent_id=agent.id,
        runtime_session_id=envelope.runtime_session_id,
        target_session_id=request.target_session_id,
        session_source_id=(
            target_session.session_source_id if target_session is not None else None
        ),
        session_reference=(
            target_session.session_reference if target_session is not None else None
        ),
        session_mode=session_mode,
        subject=subject,
        local_delivery=local_delivery,
        published=subject is not None,
        command_status=command_status,
        expires_at=expires_at,
        command_ttl_seconds=command_ttl_seconds,
        command_envelope=envelope.model_copy(update={"payload": {}})
        if binding
        else envelope,
        receipt=AgentControlReceipt(
            command_id=envelope.message_id,
            target_session_id=request.target_session_id,
            action="release" if name == "release" else "request_takeover",
            state="pending",
        )
        if binding
        else None,
    )


@router.post(
    "/agents/{agent_id}/control/takeover",
    response_model=AgentControlCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@require_permission("control_managed_agent")
async def request_managed_agent_takeover(
    agent_id: str,
    request: AgentControlSessionActionRequest,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlCommandResponse:
    """Ask the sidecar to switch a local TUI session into remote SDK mode."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "control_managed_agent")
    )
    return await _route_session_action(
        agent_id=agent_id,
        name="request_takeover",
        request=request,
        current_user=current_user,
        db=db,
    )


@router.post(
    "/agents/{agent_id}/control/release",
    response_model=AgentControlCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@require_permission("control_managed_agent")
async def release_managed_agent_session(
    agent_id: str,
    request: AgentControlSessionActionRequest,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlCommandResponse:
    """Release a remote SDK session back to the local `preloop claude` TUI."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "control_managed_agent")
    )
    return await _route_session_action(
        agent_id=agent_id,
        name="release",
        request=request,
        current_user=current_user,
        db=db,
    )


# ---------------------------------------------------------------------------
# Console "Enable desktop" (#1566)
#
# ``desktop.install {request_id}`` asks the runtime plugin to run
# ``preloop desktop enable --agent <id>`` on its host with the CLI login it
# already has. The plugin answers with the usual ``command_result`` carrying
# ``desktop_install: {ok, error?}`` or a ``command_error`` whose ``error`` is
# one of DESKTOP_INSTALL_ERRORS. A plugin that predates the command answers
# with neither; that reads as ``unsupported`` and the console shows the
# one-line command instead. The request id is the command id.

DESKTOP_INSTALL_COMMAND = "desktop.install"
#: What the agent-control kit answers for a command name it does not know.
UNKNOWN_COMMAND_ERROR = "unsupported agent-control command"
DESKTOP_INSTALL_ERRORS = frozenset(
    {
        "desktop_unsupported_os",
        "desktop_unsupported_distro",
        "desktop_privilege_required",
        "desktop_failed",
    }
)


def _desktop_enable_command(agent_id: Any) -> str:
    return f"preloop desktop enable --agent {agent_id}"


def _desktop_install_outcome(
    payload: Optional[dict[str, Any]], *, errored: bool
) -> tuple[str, Optional[str]]:
    """``(state, error)`` for a finished ``desktop.install``."""
    payload = payload or {}
    result = payload.get("desktop_install")
    if isinstance(result, dict):
        if result.get("ok") is True:
            return "done", None
        error = result.get("error")
        error = error if isinstance(error, str) else None
        return "failed", error if error in DESKTOP_INSTALL_ERRORS else "desktop_failed"
    error = payload.get("error")
    error = error if isinstance(error, str) else None
    if errored:
        # Only the kit's own refusal means the plugin predates the command.
        if error == UNKNOWN_COMMAND_ERROR:
            return "unsupported", None
        return "failed", str(error) if error in DESKTOP_INSTALL_ERRORS else (
            "desktop_failed"
        )
    return "unsupported", None


def _audit_desktop_install_result(
    db: Session,
    *,
    command: Any,
    failed: bool,
    payload: dict[str, Any],
) -> None:
    state, error = _desktop_install_outcome(payload, errored=failed)
    if state == "unsupported":
        return
    crud_audit_log.log_action(
        db,
        account_id=command.account_id,
        user_id=command.created_by_user_id,
        action="desktop.install.succeeded"
        if state == "done"
        else "desktop.install.failed",
        resource_type="managed_agent",
        resource_id=str(command.managed_agent_id),
        status="success" if state == "done" else "failure",
        details={"request_id": command.command_id, "error": error},
        commit=False,
    )


@require_permission("manage_agents")
def _require_manage_agents(*, current_user: models.User, db: Session) -> None:
    """``manage_agents``: enabling a desktop installs packages and mints a key."""
    ensure_permission_in_oss(db, current_user, "manage_agents")


def _require_desktop_install_enabled() -> None:
    """Apply the desktop feature flag to installation and status requests."""
    if not settings.desktop_views_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "desktop_views_disabled",
                "message": "Desktop views are not enabled",
            },
        )


@router.post(
    "/agents/{agent_id}/desktop/install",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        409: {
            "description": (
                "No Agent Control channel; ``detail.command`` is the one-line "
                "command to run on the host"
            )
        }
    },
)
async def request_agent_desktop_install(
    agent_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Ask the agent's runtime plugin to enable a live desktop on its host.

    Returns 404 ``desktop_views_disabled`` when desktop views are disabled.
    """
    _require_desktop_install_enabled()
    await run_db_off_loop(
        lambda: _require_manage_agents(current_user=current_user, db=db)
    )
    try:
        uuid.UUID(agent_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Managed agent not found") from None
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(current_user.account_id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(status_code=404, detail="Managed agent not found")
    unavailable = HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "desktop_install_unavailable",
            "message": "This agent has no Agent Control channel",
            "command": _desktop_enable_command(agent.id),
        },
    )
    if agent.lifecycle_state != "active" or not _agent_has_control_config(
        db, account_id=str(current_user.account_id), agent=agent
    ):
        raise unavailable
    request_id = str(uuid.uuid4())
    try:
        # Raises when the control socket is gone (no runtime session).
        envelope = build_operator_envelope(
            agent,
            name=DESKTOP_INSTALL_COMMAND,
            payload={"request_id": request_id, "managed_agent_id": str(agent.id)},
        )
    except AgentControlDispatchError as exc:
        raise unavailable from exc
    envelope = envelope.model_copy(update={"message_id": request_id})
    try:
        await persist_and_deliver_command(
            db,
            agent=agent,
            envelope=envelope,
            source="console",
            created_by_user_id=current_user.id,
            require_delivery=True,
        )
    except AgentControlDispatchError as exc:
        raise unavailable from exc
    crud_audit_log.log_action(
        db,
        account_id=current_user.account_id,
        user_id=current_user.id,
        action="desktop.install.requested",
        resource_type="managed_agent",
        resource_id=str(agent.id),
        status="success",
        details={"request_id": request_id},
    )
    return {"request_id": request_id, "state": "pending"}


@router.get("/agents/{agent_id}/desktop/install/{request_id}")
def get_agent_desktop_install(
    agent_id: str,
    request_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """State of one ``desktop.install`` request: pending, done, failed or
    unsupported (the plugin does not know the command). Sync, so FastAPI
    runs it in the threadpool off the event loop.

    Returns 404 ``desktop_views_disabled`` when desktop views are disabled.
    """
    _require_desktop_install_enabled()
    _require_manage_agents(current_user=current_user, db=db)
    try:
        agent_uuid = uuid.UUID(agent_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Request not found") from None
    record = crud_agent_control_command.get_for_consumer(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent_uuid,
        command_id=request_id.strip(),
    )
    envelope = record.envelope if record is not None else None
    if (
        record is None
        or not isinstance(envelope, dict)
        or envelope.get("name") != DESKTOP_INSTALL_COMMAND
    ):
        raise HTTPException(status_code=404, detail="Request not found")
    delivery_state, _ = command_delivery_state(record)
    state, error = "pending", None
    if delivery_state in TERMINAL_COMMAND_DELIVERY_STATES:
        payload = crud_agent_control_command.command_result_payload(record)
        if payload is None and record.last_error:
            payload = {"error": record.last_error}
        state, error = _desktop_install_outcome(
            payload, errored=str(record.status) == "failed"
        )
        if delivery_state in {"expired", "cancelled"} and state == "unsupported":
            state, error = "failed", "desktop_failed"
    return {
        "request_id": record.command_id,
        "state": state,
        "error": error,
        "command": _desktop_enable_command(agent_uuid),
    }

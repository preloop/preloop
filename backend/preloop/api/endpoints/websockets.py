import asyncio
import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from preloop.api.auth import get_current_active_user
from preloop.models.crud import execution_realtime as crud_realtime
from preloop.models.crud import realtime_visibility
from preloop.plugins import account_hooks
from preloop.services import work_selection
from preloop.services.execution_realtime import (
    lifecycle_event,
    LifecycleBacklog,
    MAX_LIFECYCLE_BYTES,
    LIFECYCLE_TYPES,
)
from preloop.services.execution_visibility import without_live_usage
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketState
from nats.aio.msg import Msg
from nats.errors import SlowConsumerError

from preloop.api.auth.jwt import get_user_from_token_if_valid_sync
from preloop.api.auth.key_scopes import api_key_allowed_on_channel
from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.api.loop_safety import run_db_off_loop
from preloop.models.db.session import (
    _safe_close_db_session,
    get_db_session,
    release_transaction,
)
from preloop.services.db_executor import detach_user, run_db_async
from preloop.services.execution_event_cost import (
    Delivery,
    EventScope,
    ExecutionRecipient,
    delivery_scope,
)
from preloop.services.flow_execution_stop import stop_execution
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models import models
from preloop.services.activity_tracker import handle_activity
from preloop.services.session_manager import session_manager
from preloop.services.websocket_manager import SessionStreamFilter, manager
from preloop.sync.services.event_bus import EventBus, get_nats_client
from preloop.utils import get_client_ip
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()
logger = logging.getLogger(__name__)


def _watch_user(websocket: WebSocket, user: models.User) -> str | None:
    """Track the credential actually used by header/query authentication."""
    token = _bearer_token(websocket) or websocket.query_params.get("token")
    return manager.watch_user_connection(websocket, user, token)


async def _resolve_token_user(token: str) -> Optional[models.User]:
    """Validate a token using a short-lived database session."""

    def _lookup(db: Session) -> Optional[models.User]:
        user = get_user_from_token_if_valid_sync(token, db)
        if user is not None and not api_key_allowed_on_channel(
            getattr(user, "_auth_api_key", None), "console websocket"
        ):
            return None
        return detach_user(db, user)

    return await run_db_async(_lookup)


# Opening a page asks these two on its own. Nobody requested anything that
# could be refused, so the answer is computed without the endpoint decorator,
# which writes a "Refused" event to the audit log for every page load.


def _presence_visibility(*, current_user: models.User, db: Session) -> bool:
    """Whether the viewer may see other people's presence (#1889)."""
    return work_selection.holds_permission(db, current_user, "view_users")


def _approval_visibility(*, current_user: models.User, db: Session) -> bool:
    """Apply the same OSS, RBAC and account authorizer as approval REST reads."""
    return work_selection.holds_permission(db, current_user, "view_approvals")


@require_permission("execute_flows")
def _execution_command_permission(*, current_user: models.User, db: Session) -> bool:
    """Apply the same permission check as the HTTP execution command endpoint."""
    ensure_permission_in_oss(db, current_user, "execute_flows")
    return True


async def _run_execution_command(
    user: Optional[models.User], execution_id: object, data: dict
) -> Optional[dict]:
    """Authorize and run a command for an execution over a WebSocket.

    Returns None, without publishing anything, unless ``user`` is authenticated,
    has ``execute_flows`` and the execution belongs to ``user.account_id``.
    ``stop`` goes through ``stop_execution`` like the HTTP endpoint.
    """
    command = data.get("command")
    if user is None or not isinstance(command, str) or not command:
        return None
    try:
        execution_uuid = uuid.UUID(str(execution_id))
    except (TypeError, ValueError):
        return None

    db = next(get_db_session())
    try:

        def _authorize() -> Optional[models.FlowExecution]:
            try:
                _execution_command_permission(current_user=user, db=db)
            except HTTPException:
                return None
            # Stop hands the execution to the mutation/teardown service;
            # forwarded commands only need the account-scoped existence check.
            lookup = (
                crud_flow_execution.get
                if command == "stop"
                else crud_flow_execution.get_without_workspace
            )
            found = lookup(db=db, id=execution_uuid, account_id=user.account_id)
            # Do not hold the transaction open across NATS/runtime awaits.
            release_transaction(db)
            return found

        execution = await run_db_off_loop(_authorize)
        if not execution:
            return None

        try:
            nc = await get_nats_client()
        except Exception as e:
            logger.error(f"Failed to get NATS client: {type(e).__name__}")
            nc = None

        payload = data.get("payload") or {}
        if command == "stop":
            outcome = await stop_execution(
                db,
                execution,
                account_id=user.account_id,
                nats_client=nc,
                command_payload=payload,
            )
            if outcome.stopped or outcome.status.upper() == "STOPPED":
                return {"status": "stopped"}
            return {"status": "not_running", "execution_status": outcome.status}

        if nc is None or not nc.is_connected:
            logger.warning("NATS not connected, cannot forward command")
            return {"status": "command_not_sent"}
        command_data = {
            "command": command,
            "payload": payload,
            "message": data.get("message"),
        }
        await nc.publish(
            f"flow-commands.{execution_uuid}", json.dumps(command_data).encode()
        )
        return {"status": "command_sent"}
    finally:
        _safe_close_db_session(db)


async def _set_approval_visibility(connection_id: str, user: models.User) -> None:
    """Fail closed before sending any approval payload, including legacy sockets."""
    manager.approval_visibility[connection_id] = False
    manager.approval_recipients.pop(connection_id, None)

    def check(db: Session) -> bool:
        return _approval_visibility(current_user=user, db=db)

    try:
        manager.approval_visibility[connection_id] = await run_db_async(check)
        if not is_managed_execution_credential(user):
            manager.approval_recipients[connection_id] = str(user.id)
    except HTTPException as exc:
        if exc.status_code != 403:
            logger.warning("Approval websocket authorization unavailable")
    except Exception:
        logger.warning("Approval websocket authorization failed")


async def _set_presence_visibility(connection_id: str, user: models.User) -> None:
    """Record whether this socket may receive other people's presence.

    Fails closed: until the check answers, and when it fails, the socket
    receives only its own user's presence events.
    """
    manager.presence_visibility[connection_id] = False
    manager.connection_users[connection_id] = str(user.id)

    def check(db: Session) -> bool:
        return _presence_visibility(current_user=user, db=db)

    try:
        manager.presence_visibility[connection_id] = await run_db_async(check)
    except HTTPException as exc:
        if exc.status_code != 403:
            logger.warning("Presence websocket authorization unavailable")
    except Exception:
        logger.warning("Presence websocket authorization failed")


async def _set_topic_visibility(connection_id: str, user: models.User) -> None:
    """Withhold execution frames until the new identity has been registered."""
    manager.execution_recipients.pop(connection_id, None)
    await _set_approval_visibility(connection_id, user)
    await _set_presence_visibility(connection_id, user)
    if connection_id in manager.active_connections:
        manager.execution_recipients[connection_id] = ExecutionRecipient.from_user(user)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """
    WebSocket endpoint for streaming Flow execution updates.
    Includes authentication and account-based filtering.
    Includes a heartbeat to keep the connection alive.

    Only broadcasts flow execution updates that belong to the authenticated user's account.

    Authentication is handled by WebSocketAuthMiddleware which validates the
    Bearer token from the Authorization header during HTTP upgrade.
    """
    await websocket.accept()

    # Get authenticated user from middleware (set during HTTP upgrade)
    user = websocket.scope.get("state", {}).get("user")
    if not user:
        # Middleware already rejected unauthenticated requests to /ws,
        # but handle edge case for safety
        logger.warning("WebSocket /ws: no authenticated user in scope")
        await websocket.send_json({"error": "Authentication required"})
        await websocket.close(code=1008)
        return

    # Get connection info
    client_ip = get_client_ip(websocket)
    user_agent = websocket.headers.get("user-agent", "")

    # Detect mobile client from user-agent
    is_mobile = any(
        x in user_agent.lower()
        for x in ["preloopai", "iphone", "ipad", "android", "mobile"]
    )
    client_type = "mobile_app" if is_mobile else "browser"

    logger.info(
        f"WebSocket authenticated for user {user.username} (account {user.account_id}) "
        f"from {client_ip} via {client_type}"
    )

    # Create session for tracking in admin UI
    session = await session_manager.create_session(
        websocket=websocket,
        user=user,
        fingerprint=None,
        ip_address=client_ip,
        user_agent=user_agent,
    )

    # Add client type metadata
    session.metadata["client_type"] = client_type
    session.metadata["endpoint"] = "/ws"

    # Connect with account_id for filtering
    connection_id = await manager.connect_with_account(websocket, str(user.account_id))
    revocation_id = None
    try:
        await _set_topic_visibility(connection_id, user)
        revocation_id = _watch_user(websocket, user)
        logger.info(
            f"WebSocket session {session.id} established for {user.username} "
            f"(connection_id={connection_id}, type={client_type})"
        )
        while True:
            # Wait for a message from the client (e.g., a pong response)
            # Set a timeout to detect unresponsive clients.
            try:
                message = await asyncio.wait_for(websocket.receive_text(), timeout=60.0)

                # Update session activity
                session_manager.update_activity(session.id)

                if message == "pong":
                    # Client is alive
                    continue

                # Log user interaction events
                try:
                    event_data = json.loads(message)
                    logger.debug(
                        f"Received event from {connection_id} ({client_type}): {event_data.get('type', 'unknown')}"
                    )
                except json.JSONDecodeError:
                    logger.debug(
                        f"Received non-JSON message from {connection_id}: {message[:50]}"
                    )

            except asyncio.TimeoutError:
                # No message received in time, send a ping.
                await websocket.send_text("ping")
                # Wait for a pong response
                try:
                    response = await asyncio.wait_for(
                        websocket.receive_text(), timeout=10.0
                    )
                    if response != "pong":
                        logger.warning(
                            "Session %s expected pong: response_chars=%s",
                            session.id,
                            len(response),
                        )
                        break
                except asyncio.TimeoutError:
                    logger.warning(
                        "Session did not respond to ping: session_id=%s", session.id
                    )
                    break  # Client did not respond to ping, assume disconnected.
    except WebSocketDisconnect:
        logger.info(f"Session {session.id} disconnected normally")
    except Exception as e:
        logger.error(f"Error in WebSocket session {session.id}: {type(e).__name__}")
    finally:
        manager.disconnect(connection_id)
        await manager.unwatch_user_connection(revocation_id)
        try:
            await session_manager.end_session(session.id)
        except Exception as e:
            logger.error(f"Error ending session {session.id}: {type(e).__name__}")


def _execution_hidden(db: Session, user: Any, execution_id: Any) -> bool:
    """Whether the member visibility rule hides this run from ``user``."""
    from preloop.services.member_scope import ensure_execution_visible

    try:
        ensure_execution_visible(db, user, execution_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            return True
        raise
    return False


@router.websocket("/ws/flow-executions/{execution_id}")
async def flow_execution_websocket(
    websocket: WebSocket,
    execution_id: uuid.UUID,
) -> None:
    """
    WebSocket endpoint for bidirectional flow execution monitoring.

    Streams:
    - Real-time logs from agent execution (line-by-line)
    - Status updates (every 5 seconds)
    - Parsed actions and MCP calls

    Accepts commands:
    - {"command": "stop"} - Stop execution
    - {"command": "send_message", "message": "..."} - Send message to agent
    - {"command": "pause"} - Pause execution (future)

    Args:
        websocket: WebSocket connection
        execution_id: UUID of the flow execution to monitor
    """
    await websocket.accept()

    user = websocket.scope.get("state", {}).get("user")

    if not user:
        token = websocket.query_params.get("token")
        if token:
            user = await _resolve_token_user(token)
            if not user:
                logger.warning("Invalid token for WebSocket connection")
                await websocket.send_json(
                    {"error": "Invalid or expired authentication token"}
                )
                await websocket.close(code=1008)
                return
        else:
            logger.warning("WebSocket connection attempted without authentication")
            await websocket.send_json({"error": "Authentication required"})
            await websocket.close(code=1008)
            return

    def _load_execution(db: Session) -> uuid.UUID | str | None:
        flow_id = crud_flow_execution.get_flow_id(db, id=str(execution_id))
        if flow_id is None:
            return None
        flow = crud_flow.get(db, id=flow_id)
        if not flow:
            return "missing_flow"
        if flow.builtin_agent is not False:
            return None
        if flow.account_id == user.account_id and _execution_hidden(
            db, user, execution_id
        ):
            # A member kept to their own work may not follow another
            # member's run; the answer matches a missing execution.
            return None
        if flow.account_id == user.account_id and (
            not work_selection.holds_permission(db, user, "view_flows")
            or not account_hooks.filter_viewable(
                db, user, account_hooks.VISIBLE_FLOW, [flow]
            )
        ):
            return None
        return flow.account_id

    auth_result = await run_db_async(_load_execution)
    if auth_result is None:
        await websocket.send_json({"error": "Execution not found"})
        await websocket.close(code=1008)
        return

    if auth_result == "missing_flow":
        logger.error(f"Flow not found for execution {execution_id}")
        await websocket.send_json({"error": "Flow not found"})
        await websocket.close(code=1008)
        return

    flow_account_id = auth_result
    if flow_account_id and flow_account_id != user.account_id:
        logger.warning(
            f"User {user.username} (account {user.account_id}) attempted to access flow "
            f"(account {flow_account_id}) via WebSocket for execution {execution_id}"
        )
        await websocket.send_json(
            {"error": "Unauthorized - you do not have access to this flow execution"}
        )
        await websocket.close(code=1008)
        return

    logger.info(
        f"WebSocket authorized for user {user.username} to access execution {execution_id}"
    )

    # Connect to NATS event bus
    event_bus = EventBus()
    nats_sub = None
    recipient = ExecutionRecipient.from_user(user)
    stopped = False
    revocation_id = _watch_user(websocket, user)

    try:
        await event_bus.connect()
        logger.info(f"WebSocket connected for execution {execution_id}")

        # Subscribe to NATS updates for this execution
        update_subject = f"flow-updates.{execution_id}"

        send_lock = asyncio.Lock()
        await send_lock.acquire()
        snapshot_seq = 0
        snapshot_sent = False
        snapshot: dict[str, Any] | None = None

        async def nats_message_handler(msg: Msg) -> None:
            """Forward NATS messages to WebSocket client."""
            try:
                data = json.loads(msg.data.decode())
                async with send_lock:
                    if stopped or not snapshot_sent or snapshot is None:
                        return
                    if (
                        getattr(msg, "subject", None) != update_subject
                        or manager.resolve_topic(data) == "approvals"
                        or data.get("account_id") != str(flow_account_id)
                        or data.get("execution_id") != str(execution_id)
                        or data.get("flow_id") not in (None, snapshot["flow_id"])
                        or (
                            data.get("type") == "agent_log_line"
                            and not data.get("flow_id")
                        )
                    ):
                        return
                    seq = data.get("seq")
                    if (
                        data.get("type") in LIFECYCLE_TYPES
                        and type(seq) is int
                        and seq <= snapshot_seq
                    ):
                        return
                    scope = await delivery_scope(data, str(flow_account_id))
                    if (
                        scope is None
                        or scope.execution_id != execution_id
                        or str(scope.flow_id) != snapshot["flow_id"]
                    ):
                        return
                    public = without_live_usage(data)
                    decision = await recipient.delivery(
                        scope, metered=public is not data
                    )
                    if (
                        stopped
                        or decision not in (Delivery.FULL, Delivery.PROJECT)
                        or (
                            revocation_id is not None
                            and revocation_id not in manager.revocable_connections
                        )
                    ):
                        return
                    await websocket.send_json(
                        data if decision is Delivery.FULL else public
                    )
            except Exception as e:
                logger.error(
                    f"Error forwarding NATS message to WebSocket: {type(e).__name__}"
                )

        nats_sub = await event_bus.nc.subscribe(update_subject, cb=nats_message_handler)
        await event_bus.nc.flush()
        logger.info(f"Subscribed to NATS subject: {update_subject}")

        # Send initial connection confirmation
        await websocket.send_json(
            {
                "type": "connected",
                "execution_id": str(execution_id),
                "message": "Connected to flow execution stream",
            }
        )

        snapshot = await run_db_async(
            lambda db: crud_realtime.lifecycle_snapshot(
                db, execution_id, user.account_id
            )
        )
        if (
            snapshot is None
            or await recipient.delivery(
                EventScope(execution_id, uuid.UUID(snapshot["flow_id"]))
            )
            is not Delivery.FULL
            or (
                revocation_id is not None
                and revocation_id not in manager.revocable_connections
            )
        ):
            await websocket.close(code=1008)
            return
        snapshot_seq = snapshot["seq"]
        await websocket.send_json(snapshot)
        snapshot_sent = True
        send_lock.release()

        # Listen for commands from WebSocket client
        while True:
            try:
                data = await websocket.receive_json()

                # Validate command structure
                if "command" not in data:
                    await websocket.send_json({"error": "Missing 'command' field"})
                    continue

                command = data["command"]
                logger.info(
                    f"Received command '{command}' for execution {execution_id}"
                )

                error = "unauthorized"
                result = None
                try:
                    result = await _run_execution_command(user, execution_id, data)
                except Exception as e:
                    logger.error(f"Failed to run execution command: {type(e).__name__}")
                    error = "failed"
                if result is None:
                    await websocket.send_json(
                        {
                            "type": "command_error",
                            "execution_id": str(execution_id),
                            "error": error,
                        }
                    )
                    continue

                # Acknowledge command
                await websocket.send_json(
                    {
                        "type": "command_ack",
                        "command": command,
                        "message": f"Command '{command}' sent",
                        **result,
                    }
                )

            except WebSocketDisconnect:
                logger.info(f"WebSocket disconnected for execution {execution_id}")
                break
            except json.JSONDecodeError:
                await websocket.send_json({"error": "Invalid JSON"})
            except Exception as e:
                logger.error(f"Error processing WebSocket message: {type(e).__name__}")
                await websocket.send_json({"error": f"Error processing message: {e}"})

    except Exception as e:
        logger.error(
            f"Error in WebSocket connection for execution {execution_id}: {type(e).__name__}"
        )
        await websocket.send_json({"error": f"Connection error: {e}"})

    finally:
        stopped = True
        await manager.unwatch_user_connection(revocation_id)
        if "send_lock" in locals() and not snapshot_sent and send_lock.locked():
            send_lock.release()
        # Cleanup
        if nats_sub:
            try:
                await nats_sub.unsubscribe()
            except Exception as e:
                logger.error(f"Error unsubscribing from NATS: {type(e).__name__}")

        try:
            await event_bus.close()
        except Exception as e:
            logger.error(f"Error closing NATS connection: {type(e).__name__}")

        try:
            await websocket.close()
        except Exception:
            pass  # Already closed

        logger.info(f"WebSocket connection closed for execution {execution_id}")


@router.get("/flow-executions/{execution_id}/lifecycle")
@require_permission("view_flows")
def get_execution_lifecycle(
    execution_id: uuid.UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    sequence_domain: Literal["execution", "lifecycle"] = "execution",
) -> dict:
    """Authoritative, small snapshot for realtime gap recovery (no log replay)."""

    from preloop.services.member_scope import ensure_execution_visible

    ensure_permission_in_oss(db, current_user, "view_flows")
    snapshot = crud_realtime.lifecycle_snapshot(
        db, execution_id, current_user.account_id
    )
    if snapshot is not None:
        ensure_execution_visible(db, current_user, execution_id)
        flow = crud_flow.get(
            db, id=snapshot["flow_id"], account_id=current_user.account_id
        )
        if not flow or not account_hooks.filter_viewable(
            db, current_user, account_hooks.VISIBLE_FLOW, [flow]
        ):
            snapshot = None
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    if sequence_domain == "lifecycle":
        snapshot["seq"] = snapshot["lifecycle_seq"]
        snapshot["sequence_domain"] = sequence_domain
    return snapshot


@router.websocket("/ws/flows/{flow_id}/lifecycle")
async def flow_lifecycle_websocket(websocket: WebSocket, flow_id: uuid.UUID) -> None:
    """Subscribe before triggering one flow, with lifecycle-only bounded frames.

    This socket never registers for account broadcasts. No unfiltered frame can
    race the handshake, and missing account/flow identity is rejected.
    """
    await websocket.accept()
    user = websocket.scope.get("state", {}).get("user")
    if not user:
        token = websocket.query_params.get("token")
        user = await _resolve_token_user(token) if token else None
    if user is None:
        await websocket.close(code=1008)
        return

    @require_permission("view_flows")
    def authorize(*, db: Session, current_user: models.User) -> bool:
        ensure_permission_in_oss(db, current_user, "view_flows")
        flow = crud_flow.get(db, id=flow_id, account_id=current_user.account_id)
        return bool(
            flow
            and account_hooks.filter_viewable(
                db, current_user, account_hooks.VISIBLE_FLOW, [flow]
            )
        )

    try:
        allowed = await run_db_async(lambda db: authorize(db=db, current_user=user))
    except HTTPException:
        allowed = False
    if not allowed:
        await websocket.close(code=1008)
        return
    bus = EventBus()
    subscription = None
    recipient = ExecutionRecipient.from_user(user)
    stopped = asyncio.Event()
    send_lock = asyncio.Lock()
    revocation_id = _watch_user(websocket, user)
    backlog = LifecycleBacklog()
    wanted_flow = str(flow_id).encode()

    async def collect(msg: Msg) -> None:
        """Take one message off the shared subject without waiting.

        The subject carries every account's updates, logs included. Anything
        awaited here would leave that bulk in the subscription's buffer.
        """
        if stopped.is_set() or wanted_flow not in msg.data:
            return
        try:
            data = json.loads(msg.data.decode())
            if data.get("flow_id") != str(flow_id) or data.get("account_id") != str(
                user.account_id
            ):
                return
            subject = f"flow-updates.{data.get('execution_id')}"
            if getattr(msg, "subject", None) != subject:
                return
            if data.get("type") not in LIFECYCLE_TYPES:
                return
            backlog.add(uuid.UUID(str(data["execution_id"])), data, len(msg.data))
        except (ValueError, TypeError):
            logger.warning("Invalid lifecycle update dropped")

    def recover_overflow(error: SlowConsumerError) -> bool:
        """Arrange a resync for the run whose message the client dropped."""
        if getattr(error.sub, "subject", None) != "flow-updates.*":
            return False
        try:
            execution_id = uuid.UUID(error.subject.removeprefix("flow-updates."))
        except ValueError:
            return False
        backlog.lose(execution_id)
        return True

    async def owned_run(execution_id: uuid.UUID) -> EventScope | None:
        """Resolve a run to resync, or return None if it is another flow's.

        The dropped message is gone, so ownership comes from the stored run. A
        failed read raises and ends the socket: the viewer reads on reconnect.
        """
        owner = await run_db_async(
            lambda db: realtime_visibility.execution_scope(db, execution_id)
        )
        if owner != (user.account_id, flow_id):
            return None
        return EventScope(execution_id, flow_id)

    async def deliver() -> None:
        """Authorize and send queued events until this viewer may not read."""
        while True:
            item = await backlog.next()
            scope: EventScope | None
            if isinstance(item, uuid.UUID):
                scope = await owned_run(item)
                data = {
                    "type": "status_update",
                    "execution_id": str(item),
                    "flow_id": str(flow_id),
                    "resync_required": True,
                }
            else:
                scope = await delivery_scope(item, str(user.account_id))
                data = item
            if scope is None or scope.flow_id != flow_id or scope.execution_id is None:
                continue
            event = lifecycle_event(data)
            if event is None:
                continue
            encoded = json.dumps(event)
            if len(encoded.encode("utf-8")) > MAX_LIFECYCLE_BYTES:
                # An explicit invalidation preserves recovery without leaking
                # arbitrary oversized fields or silently dropping the transition.
                event["payload"] = {}
                event["resync_required"] = True
                encoded = json.dumps(event)
            # Recheck after the handshake and any slow earlier delivery.
            if await recipient.delivery(scope) is not Delivery.FULL or (
                revocation_id is not None
                and revocation_id not in manager.revocable_connections
            ):
                stopped.set()
                return
            async with send_lock:
                with _unified_socket_io(websocket):
                    await websocket.send_text(encoded)

    bus.recover_overflow = recover_overflow
    deliver_task: asyncio.Task[None] | None = None
    failed = False
    try:
        await bus.connect()
        subscription = await bus.nc.subscribe(
            "flow-updates.*",
            cb=collect,
            pending_msgs_limit=256,
            pending_bytes_limit=1024 * 1024,
        )
        await bus.nc.flush()
        await websocket.send_json(
            {
                "type": "connected",
                "flow_id": str(flow_id),
                "stream": "lifecycle",
                "sequence_domain": "lifecycle",
                "max_message_bytes": MAX_LIFECYCLE_BYTES,
            }
        )
        deliver_task = asyncio.create_task(deliver())
        while not stopped.is_set():
            receive_task = asyncio.create_task(websocket.receive_text())
            try:
                done, _ = await asyncio.wait(
                    {receive_task, deliver_task},
                    timeout=60,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if deliver_task in done:
                    # Returns after a revocation, raises if delivery failed.
                    deliver_task.result()
                    break
                if not done:
                    break
                text = receive_task.result()
                if text == "ping":
                    async with send_lock:
                        await websocket.send_json({"type": "pong"})
            finally:
                if not receive_task.done():
                    receive_task.cancel()
                await asyncio.gather(receive_task, return_exceptions=True)
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception as exc:
        # Close rather than stay open with an update missing: the viewer
        # reads the current state when it connects again.
        failed = True
        logger.error("Lifecycle stream failed: error_type=%s", type(exc).__name__)
    finally:
        close_code = 1008 if stopped.is_set() else 1011 if failed else 1000
        stopped.set()
        if deliver_task is not None:
            deliver_task.cancel()
            await asyncio.gather(deliver_task, return_exceptions=True)
        await manager.unwatch_user_connection(revocation_id)
        if subscription is not None:
            await subscription.unsubscribe()
        await bus.close()
        try:
            await websocket.close(code=close_code)
        except RuntimeError:
            pass


@contextmanager
def _unified_socket_io(websocket: WebSocket) -> Iterator[None]:
    """Normalize close races only at the socket boundary."""
    if websocket.application_state is WebSocketState.DISCONNECTED:
        raise WebSocketDisconnect(code=1006)
    try:
        yield
    except RuntimeError as exc:
        # uvloop and ASGI can lose the transport before Starlette sees a close.
        if str(exc).startswith(
            (
                "unable to perform operation on <TCPTransport closed=True",
                "Unexpected ASGI message 'websocket.send', after sending 'websocket.close'",
                'Cannot call "send" once a close message has been sent.',
                'Cannot call "receive" once a disconnect message has been received.',
            )
        ):
            raise WebSocketDisconnect(code=1006) from exc
        raise
    # A revocation watcher can close while receive_text awaits a queued
    # message. Do not dispatch that message under the old identity.
    if websocket.application_state is WebSocketState.DISCONNECTED:
        raise WebSocketDisconnect(code=1006)


@router.websocket("/ws/unified")
async def unified_websocket(websocket: WebSocket) -> None:
    """Unified WebSocket endpoint for all real-time updates.

    Features:
    - Single persistent connection per user
    - Supports authenticated and anonymous users
    - Activity tracking and analytics
    - Message routing to appropriate handlers
    - Automatic session management

    Authentication:
        - Bearer token in Authorization header (preferred)
        - Token query param (backwards compatibility)
        - Anonymous if no token provided

    Query Parameters:
        fingerprint (optional): Browser fingerprint for anonymous users
    """
    await websocket.accept()

    # Get authenticated user from middleware (set during HTTP upgrade)
    # Middleware validates Bearer token from Authorization header
    user = websocket.scope.get("state", {}).get("user")

    # Extract fingerprint for anonymous tracking
    fingerprint = websocket.query_params.get("fingerprint")

    # Get real IP address (behind ingress)
    client_ip = get_client_ip(websocket)
    user_agent = websocket.headers.get("user-agent", "")

    # Create session
    session = await session_manager.create_session(
        websocket=websocket,
        user=user,
        fingerprint=fingerprint,
        ip_address=client_ip,
        user_agent=user_agent,
    )

    logger.info(
        f"Unified WebSocket session {session.id} established for "
        f"{session.display_name} from {client_ip}"
    )

    async def send_json(message: dict[str, Any]) -> None:
        with _unified_socket_io(websocket):
            await websocket.send_json(message)

    async def receive_text(timeout: float) -> str:
        async with asyncio.timeout(timeout):
            with _unified_socket_io(websocket):
                return await websocket.receive_text()

    # Start heartbeat monitoring
    heartbeat_task = None
    manager_connection_id = None
    revocation_id = None

    try:
        # Register connection with the existing WebSocket manager for broadcast compatibility
        if user:
            manager_connection_id = await manager.connect_with_account(
                websocket, str(user.account_id)
            )
            await _set_topic_visibility(manager_connection_id, user)
            revocation_id = _watch_user(websocket, user)
        else:
            # For anonymous users, register without account filtering
            manager_connection_id = str(session.connection_id)
            manager.active_connections[manager_connection_id] = websocket

        await send_json(
            {
                "type": "handshake",
                "session_id": session.id,
                "authenticated": session.is_authenticated,
                "message": "Connected to unified WebSocket",
            }
        )

        # Message loop
        while True:
            try:
                # Wait for message with timeout for heartbeat
                # Use receive_text() instead of receive_json() to handle non-JSON messages
                text = await receive_text(timeout=60.0)

                # Try to parse as JSON
                try:
                    data = json.loads(text)
                except json.JSONDecodeError as e:
                    # Log non-JSON messages with client info to identify problematic clients
                    user_agent = websocket.headers.get("user-agent", "unknown")
                    logger.warning(
                        "Received non-JSON message: session_id=%s chars=%s",
                        session.id,
                        len(text),
                    )
                    continue

                # Update activity timestamp
                session_manager.update_activity(session.id)

                # Handle different message types
                message_type = data.get("type")

                if message_type == "authenticate":
                    # Message-based authentication for browsers
                    token = data.get("token")
                    if not token:
                        await send_json(
                            {
                                "type": "auth_error",
                                "error": "Token required for authentication",
                            }
                        )
                        continue

                    # Validate token
                    auth_user = await _resolve_token_user(token)
                    if not auth_user:
                        await send_json(
                            {"type": "auth_error", "error": "Invalid or expired token"}
                        )
                        continue

                    # Re-register with manager for account-based broadcasts
                    subscribed_topics = (
                        manager.get_subscriptions(manager_connection_id)
                        if manager_connection_id
                        else set()
                    )

                    # Withdraw the old identity before the first upgrade await.
                    if (
                        manager_connection_id
                        and manager_connection_id in manager.active_connections
                    ):
                        manager.disconnect(manager_connection_id)

                    await session_manager.upgrade_session(session.id, auth_user)
                    user = auth_user
                    await manager.unwatch_user_connection(revocation_id)
                    revocation_id = None

                    # Register with account filtering for broadcast messages
                    manager_connection_id = await manager.connect_with_account(
                        websocket, str(user.account_id)
                    )
                    await _set_topic_visibility(manager_connection_id, user)
                    revocation_id = manager.watch_user_connection(
                        websocket, user, token
                    )
                    for topic in subscribed_topics:
                        manager.subscribe(manager_connection_id, topic)

                    await send_json(
                        {
                            "type": "authenticated",
                            "user": {
                                "id": str(user.id),
                                "username": user.username,
                                "email": user.email,
                            },
                        }
                    )
                    logger.info(
                        f"Session {session.id} authenticated via message as {user.username}"
                    )

                elif message_type == "activity":
                    await handle_activity(data, session)

                elif message_type == "command":
                    # Handle commands for flow executions (stop, send_message, etc.)
                    command = data.get("command")
                    execution_id = data.get("execution_id")

                    logger.info(
                        f"Received command '{command}' from session {session.id} "
                        f"for execution {execution_id}"
                    )

                    error = "unauthorized"
                    result = None
                    try:
                        result = await _run_execution_command(user, execution_id, data)
                    except Exception as e:
                        logger.error(
                            f"Failed to run execution command: {type(e).__name__}"
                        )
                        error = "failed"
                    if result is None:
                        await send_json(
                            {
                                "type": "command_error",
                                "execution_id": execution_id,
                                "error": error,
                            }
                        )
                    else:
                        await send_json(
                            {
                                "type": "command_ack",
                                "execution_id": execution_id,
                                "command": command,
                                **result,
                            }
                        )

                elif message_type == "subscribe":
                    # Handle topic subscriptions
                    topic = data.get("topic")
                    if (
                        manager_connection_id is None
                        or not isinstance(topic, str)
                        or not manager.subscribe(manager_connection_id, topic)
                    ):
                        await send_json(
                            {
                                "type": "subscription_error",
                                "topic": topic,
                                "error": "Unsupported topic",
                            }
                        )
                        continue
                    logger.info(f"Session {session.id} subscribed to topic: {topic}")
                    await send_json(
                        {
                            "type": "subscription_ack",
                            "topic": topic,
                            "action": "subscribed",
                            "topics": sorted(
                                manager.get_subscriptions(manager_connection_id)
                            ),
                        }
                    )

                elif message_type == "unsubscribe":
                    # Handle topic unsubscriptions
                    topic = data.get("topic")
                    if (
                        manager_connection_id is None
                        or not isinstance(topic, str)
                        or not manager.unsubscribe(manager_connection_id, topic)
                    ):
                        await send_json(
                            {
                                "type": "subscription_error",
                                "topic": topic,
                                "error": "Subscription not found",
                            }
                        )
                        continue
                    logger.info(
                        f"Session {session.id} unsubscribed from topic: {topic}"
                    )
                    await send_json(
                        {
                            "type": "subscription_ack",
                            "topic": topic,
                            "action": "unsubscribed",
                            "topics": sorted(
                                manager.get_subscriptions(manager_connection_id)
                            ),
                        }
                    )

                elif message_type == "pong":
                    # Heartbeat response from client
                    continue

                elif message_type == "ping":
                    # Heartbeat request from client - respond with pong
                    await send_json({"type": "pong"})

                else:
                    logger.warning(
                        f"Unknown message type '{message_type}' from session {session.id}"
                    )

            except asyncio.TimeoutError:
                # Send ping for heartbeat
                try:
                    await send_json({"type": "ping"})
                    # Wait for pong response
                    pong_text = await receive_text(timeout=10.0)
                    try:
                        pong = json.loads(pong_text)
                        if pong.get("type") != "pong":
                            logger.warning(
                                "Expected pong: session_id=%s message_chars=%s",
                                session.id,
                                len(pong_text),
                            )
                            break
                    except json.JSONDecodeError:
                        # Non-JSON response to ping, treat as invalid
                        logger.warning(
                            "Session %s sent non-JSON ping response: chars=%s",
                            session.id,
                            len(pong_text),
                        )
                        break
                except asyncio.TimeoutError:
                    logger.warning(
                        "Session did not respond to ping: session_id=%s", session.id
                    )
                    break

    except WebSocketDisconnect as e:
        # Log detailed disconnection info
        # Get session once to avoid TOCTOU race condition
        current_session = session_manager.sessions.get(session.id)
        if current_session:
            duration = (
                current_session.last_activity - current_session.connected_at
            ).total_seconds()
            duration_str = f"{duration}s"
        else:
            duration_str = "unknown"
        username = session.display_name
        logger.info(
            f"Session {session.id} disconnected - User: {username}, Duration: {duration_str}, Reason: {type(e).__name__}"
        )
    except Exception as e:
        from sqlalchemy.exc import OperationalError

        username = session.display_name
        if isinstance(e, OperationalError):
            logger.warning(
                "Unified WebSocket session %s lost database connection: %s (User: %s, IP: %s)",
                session.id,
                type(e).__name__,
                username,
                client_ip,
            )
        else:
            # Report a stable source location without connection identifiers,
            # exception text, or message payloads.
            origin = e.__traceback__
            while origin and origin.tb_next:
                origin = origin.tb_next
            location = (
                f"{origin.tb_frame.f_code.co_name}:{origin.tb_lineno}"
                if origin
                else "unknown"
            )
            logger.error(
                "Error in unified WebSocket session handler: %s, location=%s",
                type(e).__name__,
                location,
            )
    finally:
        # Cleanup
        if heartbeat_task:
            heartbeat_task.cancel()

        # Disconnect from manager (only if connection was established)
        if manager_connection_id is not None:
            try:
                manager.disconnect(manager_connection_id)
            except Exception as e:
                logger.error(f"Error disconnecting from manager: {type(e).__name__}")

        await manager.unwatch_user_connection(revocation_id)
        try:
            await session_manager.end_session(session.id)
        except Exception as e:
            logger.error(f"Error ending session: {type(e).__name__}")

        # Close WebSocket
        try:
            await websocket.close()
        except Exception:
            pass  # Already closed

        logger.info(f"Unified WebSocket session {session.id} closed")


# --- Session attach (#1149) -------------------------------------------------
#
# ``preloop sessions attach`` follows one session from a terminal. The unified
# socket fans out every event in the account and leaves filtering to the
# browser, which is fine for the console but would hand a terminal the whole
# account's traffic and skip the session read check. This channel is the
# session-scoped one the issue allows for: it authenticates the bearer token,
# requires session read on a session in the caller's account, withholds
# approval payloads from a viewer who cannot read approvals, audits attach and
# detach, and forwards only the events that belong to the session.
#
# It is receive-only. Notes and approval decisions go through their REST
# endpoints, so they keep their own permission checks and audit. A command
# channel for Agent Control agents (#1150) would be a new message type here.

SESSION_ATTACH_AUDIT_ATTACHED = "runtime_session.attached"
SESSION_ATTACH_AUDIT_DETACHED = "runtime_session.detached"

#: Close codes in the private 4000 range, mirroring the HTTP status meant.
SESSION_ATTACH_CLOSE_UNAUTHORIZED = 4401
SESSION_ATTACH_CLOSE_FORBIDDEN = 4403
SESSION_ATTACH_CLOSE_NOT_FOUND = 4404


@require_permission("view_runtime_sessions")
def _session_read_allowed(*, current_user: models.User, db: Session) -> bool:
    """Apply the same RBAC check the session REST reads use."""
    return True


@require_permission("view_approvals")
def _approval_read_allowed(*, current_user: models.User, db: Session) -> bool:
    """Apply the same RBAC check the approval REST reads use."""
    return True


def _bearer_token(websocket: WebSocket) -> Optional[str]:
    """Read the bearer token from the upgrade request's Authorization header.

    Header only: a token in the query string ends up in every access log on
    the way, and the CLI can always set a header.
    """
    header = websocket.headers.get("authorization", "")
    if header[:7].lower() == "bearer ":
        token = header[7:].strip()
        return token or None
    return None


def _authorize_session_attach(
    db: Session,
    *,
    user: models.User,
    runtime_session_id: str,
    execution_id: Optional[str],
) -> dict:
    """Decide whether ``user`` may follow the session, without side effects.

    Returns a dict with ``error`` (an HTTP-like status) on refusal, otherwise
    the session's identity and whether approvals may be shown.
    """
    from preloop.models.crud import crud_runtime_session, realtime_visibility
    from preloop.services.realtime_visibility import ordinary_session

    try:
        _session_read_allowed(current_user=user, db=db)
    except HTTPException as exc:
        if exc.status_code == 403:
            return {"error": 403, "detail": "Attaching needs session read access"}
        raise
    try:
        uuid.UUID(runtime_session_id)
    except ValueError:
        return {"error": 404, "detail": "Runtime session not found"}
    from preloop.services.artifact_access import bind_user

    bind_user(db, user)
    session = crud_runtime_session.get_account_session(
        db, account_id=str(user.account_id), runtime_session_id=runtime_session_id
    )
    if session is None or not ordinary_session(db, user.account_id, session.id):
        return {"error": 404, "detail": "Runtime session not found"}
    if execution_id is not None:
        try:
            uuid.UUID(execution_id)
        except ValueError:
            return {"error": 404, "detail": "Flow execution not found"}
        execution = crud_flow_execution.get_without_workspace(
            db, execution_id, account_id=str(user.account_id)
        )
        if execution is None or realtime_visibility.execution_scope(
            db, execution.id
        ) != (user.account_id, execution.flow_id):
            return {"error": 404, "detail": "Flow execution not found"}
    from preloop.services.member_scope import (
        ensure_execution_visible,
        ensure_session_visible,
    )

    # A member kept to their own work may not follow someone else's session,
    # and gets the same 404 as the REST routes.
    try:
        ensure_session_visible(db, user, runtime_session_id)
        if execution_id is not None:
            ensure_execution_visible(db, user, execution_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return {"error": 404, "detail": exc.detail}
    try:
        approvals_visible = _approval_read_allowed(current_user=user, db=db)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        approvals_visible = False
    return {
        "runtime_session_id": str(session.id),
        "account_id": str(user.account_id),
        "ended_at": session.ended_at.isoformat() if session.ended_at else None,
        "approvals_visible": bool(approvals_visible),
    }


def _audit_session_attach(
    db: Session,
    *,
    action: str,
    user_id: object,
    account_id: str,
    runtime_session_id: str,
    details: dict,
    ip_address: Optional[str],
    user_agent: Optional[str],
) -> None:
    from preloop.models.crud import crud_audit_log

    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=user_id,
        action=action,
        resource_type="runtime_session",
        resource_id=runtime_session_id,
        status="success",
        ip_address=ip_address,
        user_agent=user_agent,
        details=details,
    )


@router.websocket("/ws/runtime-sessions/{runtime_session_id}")
async def runtime_session_websocket(
    websocket: WebSocket, runtime_session_id: str
) -> None:
    """Stream one runtime session's live events to an attached client.

    Authentication: ``Authorization: Bearer <token>`` on the upgrade request.

    Query parameters:
        execution_id (optional): also stream events of this flow execution.
        read_only (optional): recorded on the audit event; enforcement of a
            read-only attach is the REST endpoints' permission checks.

    Messages sent: one ``attached`` message, then every account realtime
    event of the session exactly as the unified socket would deliver it.
    Messages accepted: ``{"type": "ping"}``, answered with ``pong``.
    """
    await websocket.accept()

    async def refuse(code: int, error: str, detail: str) -> None:
        try:
            await websocket.send_json(
                {"type": "error", "error": error, "detail": detail}
            )
            await websocket.close(code=code)
        except (RuntimeError, WebSocketDisconnect):
            pass

    token = _bearer_token(websocket)
    user = await _resolve_token_user(token) if token else None
    if user is None:
        await refuse(
            SESSION_ATTACH_CLOSE_UNAUTHORIZED,
            "unauthorized",
            "A valid bearer token is required",
        )
        return

    execution_id = websocket.query_params.get("execution_id") or None
    read_only = websocket.query_params.get("read_only") in {"1", "true", "yes"}
    client_ip = get_client_ip(websocket)
    user_agent = websocket.headers.get("user-agent", "")

    try:
        decision = await run_db_async(
            lambda db: _authorize_session_attach(
                db,
                user=user,
                runtime_session_id=runtime_session_id,
                execution_id=execution_id,
            )
        )
    except Exception:
        logger.warning("Session attach authorization failed")
        await refuse(
            SESSION_ATTACH_CLOSE_FORBIDDEN,
            "forbidden",
            "Session access could not be verified",
        )
        return
    if decision.get("error") == 403:
        await refuse(SESSION_ATTACH_CLOSE_FORBIDDEN, "forbidden", decision["detail"])
        return
    if decision.get("error") == 404:
        await refuse(SESSION_ATTACH_CLOSE_NOT_FOUND, "not_found", decision["detail"])
        return

    session_id = decision["runtime_session_id"]
    account_id = decision["account_id"]
    audit_details = {"execution_id": execution_id, "read_only": read_only}

    async def audit(action: str) -> None:
        try:
            await run_db_async(
                lambda db: _audit_session_attach(
                    db,
                    action=action,
                    user_id=user.id,
                    account_id=account_id,
                    runtime_session_id=session_id,
                    details=audit_details,
                    ip_address=client_ip,
                    user_agent=user_agent,
                )
            )
        except Exception:
            logger.warning("Session attach audit failed (%s)", action)

    connection_id = await manager.connect_with_account(websocket, account_id)
    manager.session_streams[connection_id] = SessionStreamFilter(
        runtime_session_id=session_id,
        execution_id=execution_id,
        approvals_visible=decision["approvals_visible"],
    )
    revocation_id = None
    try:
        manager.execution_recipients[connection_id] = ExecutionRecipient.from_user(user)
        await audit(SESSION_ATTACH_AUDIT_ATTACHED)
        revocation_id = manager.watch_user_connection(websocket, user, token)
        await websocket.send_json(
            {
                "type": "attached",
                "runtime_session_id": session_id,
                "execution_id": execution_id,
                "ended_at": decision["ended_at"],
                "approvals_visible": decision["approvals_visible"],
            }
        )
        while True:
            try:
                text = await asyncio.wait_for(websocket.receive_text(), timeout=60.0)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
                continue
            try:
                message = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and message.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        manager.disconnect(connection_id)
        await manager.unwatch_user_connection(revocation_id)
        await audit(SESSION_ATTACH_AUDIT_DETACHED)

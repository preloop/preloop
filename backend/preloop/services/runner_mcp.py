"""Ephemeral tools-only RPC over a live runner socket."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import nats
from fastapi import WebSocket
from nats.aio.msg import Msg
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_flow_runner, crud_mcp_server, crud_user
from preloop.models.db.session import get_db_session
from preloop.services.runner_service import is_inventory_only_runner, is_online

LIMIT = 512 * 1024

SCAN_ADVICE = {
    "auth": "Sign in to the local app or set an access token with --ask-token, then rescan.",
    "refused_connection": "Nothing is listening. Start the app and check its port, then rescan.",
    "missing": "Command not found. Install the program or correct its path, update the entry and rescan.",
    "exited": "The program exited. Check that it runs in stdio mode, then rescan.",
    "timeout": "The server timed out. Check that the app is ready, then rescan.",
    "protocol": "No compatible MCP server answered. Check the MCP endpoint or stdio command, then rescan.",
    "too_large": "The response is too large. Reduce the tools or schema size, then rescan.",
}


def generation(token_hash: str) -> str:
    """Bind consent to one token without retaining an authentication key."""
    return hashlib.sha256(("mcp-v1/" + token_hash).encode()).hexdigest()


def personal_id(caller: Any) -> UUID | None:
    """Use a verified member binding, never a credential creator alone."""
    if getattr(caller, "is_active", True) is False:
        return None
    if getattr(caller, "api_key_id", None):
        bound = getattr(caller, "private_member_id", None)
        return bound if isinstance(bound, UUID) else None
    if getattr(caller, "runtime_principal_type", None) not in (
        None,
        "mcp_oauth",
    ) or any(
        getattr(caller, k, None)
        for k in (
            "managed_agent_id",
            "flow_execution_id",
            "runtime_session_id",
            "api_key_id",
            "_auth_api_key",
            "builtin_agent",
        )
    ):
        return None
    try:
        return UUID(
            str(getattr(caller, "user_id", None) or getattr(caller, "id", None))
        )
    except ValueError:
        return None


def private(server: Any) -> bool:
    """Local consent and remote visibility have the same audience."""
    if getattr(server, "transport", None) == "runner":
        return not server.runner_shared
    return getattr(server, "only_me", False) is True


def can_use(server: Any, caller: Any) -> bool:
    """Require the same active account and personal identity on every transport."""
    if not private(server) and getattr(server, "transport", None) != "runner":
        return True
    return bool(
        server.owner_user_id
        and str(server.account_id) == str(getattr(caller, "account_id", None))
        and (not private(server) or server.owner_user_id == personal_id(caller))
    )


def binding(
    db: Session, server: models.MCPServer, account_id: UUID, user_id: UUID | None
) -> models.FlowRunner | None:
    """Check current owner, membership, runner and credential on each hop."""
    if (
        server.transport != "runner"
        or not server.runner_id
        or not server.owner_user_id
        or account_id != server.account_id
        or (not server.runner_shared and server.owner_user_id != user_id)
    ):
        return None
    from preloop.models.crud.server_access import allowed

    owner = crud_user.get(db, id=server.owner_user_id)
    runner = crud_flow_runner.get(db, id=server.runner_id, account_id=str(account_id))
    if (
        not owner
        or not owner.is_active
        or owner.account_id != account_id
        or (private(server) and not allowed(db, owner))
        or not runner
        or runner.registered_by_user_id != owner.id
        or not runner.token_hash
        or runner.retired_at
        or is_inventory_only_runner(runner)
        or generation(runner.token_hash) != server.runner_generation
    ):
        return None
    return runner


def online(runner: models.FlowRunner | None) -> bool:
    """Use stored presence only, without contacting the laptop."""
    return bool(
        runner
        and runner.status in ("online", "busy")
        and not runner.sleep_signaled_at
        and is_online(runner)
        and (runner.publication_capabilities or {}).get("connection_id")
    )


@dataclass(frozen=True)
class RunnerTarget:
    """An invocation's authority and socket generation. Never pool across users."""

    server_id: UUID
    account_id: UUID
    runner_id: UUID
    user_id: UUID | None
    name: str
    connection: str | None
    compatible: bool = True
    scan: bool = False
    revision: UUID | None = None

    @property
    def approval_session(self) -> str:
        """Bind deferred approvals to this socket and its local settings."""
        value = self.connection or "offline"
        if self.revision:
            value += f"/{self.revision}"
        return hashlib.sha256(value.encode()).hexdigest()

    @property
    def subject(self) -> str:
        """Scope to one account, machine and connection across API workers."""
        return (
            f"preloop.runner_mcp.{self.account_id}.{self.runner_id}.{self.connection}"
        )

    async def request(self, method: str, **params: Any) -> Any:
        """Make exactly one Core NATS request. No reconnect buffer or retry."""
        from preloop.services.mcp_client_pool import MCPDiscoveryUnavailableError

        offline = f"Runner {self.name} is offline. The tool did not run."
        if not self.compatible:
            raise MCPDiscoveryUnavailableError(
                f"Update the runner on {self.name} for MCP v1. The tool did not run."
            )
        if not self.connection:
            raise MCPDiscoveryUnavailableError(offline)
        body = json.dumps(
            {
                "user": str(self.user_id) if self.user_id else None,
                "scan": self.scan,
                "mcp": {
                    "version": 1,
                    "entry": str(self.server_id),
                    "method": method,
                    "expires": int(time.time()) + 8,
                    **params,
                    **({"revision": str(self.revision)} if self.revision else {}),
                },
            },
            separators=(",", ":"),
        ).encode()
        if len(body) > LIMIT:
            raise MCPDiscoveryUnavailableError(
                "Runner MCP request too large. The tool did not run."
            )
        try:
            async with asyncio.timeout(35):
                nc = await _connect()
                try:
                    msg = await nc.request(self.subject, body, timeout=34)
                    reply = json.loads(msg.data)
                finally:
                    await nc.close()
        except nats.errors.NoRespondersError:
            raise MCPDiscoveryUnavailableError(offline) from None
        except (nats.errors.Error, TimeoutError, OSError, ValueError):
            reply = {"error": "lost"}
        if "result" in reply:
            return reply["result"]
        code = reply.get("error")
        if code in ("busy", "offline", "refused"):
            reason = (
                offline
                if code == "offline"
                else f"Runner {self.name} is busy or access was revoked. The tool did not run."
            )
        elif method == "tools/list":
            advice = SCAN_ADVICE.get(code) if isinstance(code, str) else None
            reason = (
                f"Cannot list tools on {self.name}. {advice or 'The tool did not run.'}"
            )
        else:
            reason = f"No reliable result from {self.name}. The tool may have run. Preloop did not retry."
        raise MCPDiscoveryUnavailableError(reason)


def target(
    db: Session, server: models.MCPServer, caller: Any, *, scan: bool = False
) -> RunnerTarget:
    """Capture a single dispatch after caller and server selection."""
    if not can_use(server, caller):
        raise PermissionError("Private runner tool")
    user = personal_id(caller)
    runner = binding(db, server, server.account_id, user)
    if not runner:
        raise PermissionError("Runner access revoked. The tool did not run.")
    return RunnerTarget(
        server.id,
        server.account_id,
        runner.id,
        user,
        runner.name,
        runner.publication_capabilities["connection_id"] if online(runner) else None,
        (runner.capabilities or {}).get("mcp_proxy_version") == 1,
        scan,
        server.runner_revision,
    )


async def _connect() -> Any:
    """Disable reconnect so no pending write can outlive a session."""
    return await nats.connect(
        settings.nats_url,
        connect_timeout=2,
        max_reconnect_attempts=0,
        allow_reconnect=False,
    )


class RunnerMCPBridge:
    """Bounded, independent RPC lane on the authenticated runner websocket."""

    def __init__(
        self,
        socket: WebSocket,
        account: UUID,
        runner: UUID,
        connection: str,
        credential: str | None,
    ) -> None:
        self.socket = socket
        self.route = RunnerTarget(UUID(int=0), account, runner, None, "", connection)
        self.credential = credential
        self.nc: Any = None
        self.probes: dict[str, asyncio.Event] = {}
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.tasks: set[asyncio.Task[None]] = set()
        self.closed = False

    async def start(self) -> None:
        """Subscribe only for this socket's lifetime."""
        self.nc = await _connect()
        await self.nc.subscribe(
            self.route.subject,
            cb=self.receive,
            pending_msgs_limit=16,
            pending_bytes_limit=4 * LIMIT,
        )
        await self.nc.flush()

    async def receive(self, msg: Msg) -> None:
        """Reserve a slot before scheduling database or websocket I/O."""
        if self.closed or len(self.tasks) >= 4 or len(msg.data) > LIMIT:
            await msg.respond(b'{"error":"busy"}')
            return
        task = asyncio.create_task(self.dispatch(msg))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def authorized(self, raw: dict[str, Any]) -> bool:
        """Reject stale authority before send and after a delayed response."""
        payload = raw["mcp"]
        for db in get_db_session():
            server = crud_mcp_server.get(
                db, id=UUID(payload["entry"]), account_id=str(self.route.account_id)
            )
            if (
                not server
                or server.status == "disabled"
                or payload.get("revision")
                != (str(server.runner_revision) if server.runner_revision else None)
                or (
                    server.runner_revision
                    and not server.last_scan_at
                    and not raw["scan"]
                )
                or (server.status != "active" and not raw["scan"])
            ):
                return False
            user = UUID(raw["user"]) if raw["user"] else None
            if user and user != server.owner_user_id:
                caller = crud_user.get(db, id=user)
                if (
                    not caller
                    or not caller.is_active
                    or caller.account_id != self.route.account_id
                ):
                    return False
            runner = binding(db, server, self.route.account_id, user)
            return bool(
                runner
                and runner.id == self.route.runner_id
                and online(runner)
                and runner.publication_capabilities["connection_id"]
                == self.route.connection
                and self.credential
                and hmac.compare_digest(self.credential, runner.token_hash)
            )
        return False

    async def dispatch(self, msg: Msg) -> None:
        """Match a fresh request ID only on this websocket."""
        request_id = uuid4().hex
        result: dict[str, Any] = {"error": "refused"}
        try:
            raw = json.loads(msg.data)
            payload = raw["mcp"]
            if (
                payload["version"] != 1
                or set(payload)
                - {
                    "version",
                    "revision",
                    "entry",
                    "method",
                    "expires",
                    "name",
                    "arguments",
                    "cursor",
                }
                or payload["method"] not in ("tools/list", "tools/call")
                or (raw["scan"] and payload["method"] != "tools/list")
                or self.closed
                or payload["expires"] < time.time()
            ):
                return
            # A half-open socket can accept writes for minutes after a laptop
            # disappears. Check liveness before sending any tool arguments.
            result = {"error": "offline"}
            ready = self.probes[request_id] = asyncio.Event()
            async with asyncio.timeout(2):
                await self.socket.send_json(
                    {"type": "mcp_probe", "request_id": request_id}
                )
                await ready.wait()
            result = {"error": "refused"}
            if (
                not await asyncio.to_thread(self.authorized, raw)
                or self.closed
                or payload["expires"] < time.time()
            ):
                return
            result = {"error": "lost"}
            future = self.pending[request_id] = (
                asyncio.get_running_loop().create_future()
            )
            await asyncio.wait_for(
                self.socket.send_json(
                    {"type": "mcp_request", "request_id": request_id, "mcp": payload}
                ),
                2,
            )
            response = await asyncio.wait_for(future, 31)
            if not self.closed and await asyncio.to_thread(self.authorized, raw):
                result = response
        except (TimeoutError, KeyError, ValueError, TypeError, RuntimeError, OSError):
            pass
        finally:
            self.probes.pop(request_id, None)
            self.pending.pop(request_id, None)
            with suppress(nats.errors.Error, OSError):
                await msg.respond(json.dumps(result, separators=(",", ":")).encode())

    def response(self, frame: dict[str, Any]) -> None:
        """Strip everything except a bounded result or a fixed failure code."""
        request_id = str(frame.get("request_id"))
        if frame.get("type") == "mcp_ready":
            if probe := self.probes.get(request_id):
                probe.set()
            return
        future = self.pending.get(request_id)
        if future and not future.done():
            value = frame.get("result")
            if isinstance(value, dict) and len(json.dumps(value).encode()) <= LIMIT:
                future.set_result({"result": value})
            else:
                code = frame.get("error")
                future.set_result(
                    {
                        "error": code
                        if isinstance(code, str)
                        and (code in ("busy", "refused") or code in SCAN_ADVICE)
                        else "upstream"
                    }
                )

    async def close(self) -> None:
        """Fail all outstanding calls before dropping the NATS connection."""
        self.closed = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.nc:
            await self.nc.close()

"""Standalone Hermes plugin entrypoint for Preloop."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import threading
from collections.abc import Coroutine
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib import parse, request
from uuid import uuid4

import aiohttp
import yaml

from preloop.integrations.agent_control import (
    AgentControlCapabilities,
    AgentControlClient,
    AgentControlConfig,
    AgentControlResult,
    OperatorCommand,
    create_hermes_agent_control_client,
    load_hermes_control_config,
)

from .notes import OperatorNotes

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# Hermes fires this lifecycle hook after the model selects a tool but before the
# tool runs. Returning a block envelope vetoes the call.
#
# Pinned against the Hermes hook API (docs + PR #9377 / issue #9388):
#   - Event payload (shell-hook form): {"hook_event_name": "pre_tool_call",
#     "tool_name": ..., "tool_input": {...}, "session_id": ..., "cwd": ...,
#     "extra": {...}} -- https://hermes-agent.nousresearch.com/docs/user-guide/features/hooks
#   - Python plugin form registers via ctx.register_hook("pre_tool_call", cb)
#     with callback (tool_name, args, task_id, **kwargs)
#     -- https://hermes-agent.nousresearch.com/docs/guides/build-a-hermes-plugin
#   - Canonical BLOCK return (upstream): {"action": "block", "message": ...}
#     Extra keys are ignored by Hermes' strict validator. We also include the
#     plan-era aliases ``decision``/``reason`` for older docs/tests.
#   - Any other / empty return allows the call.
# The handler below accepts both calling conventions defensively.
HOOK_EVENT_PRE_TOOL_CALL = "pre_tool_call"

PERMISSION_CHECK_PATH = "/api/v1/agents/permission-check"
# Cover the supported workflow range, including unknown rule-selected workflows.
MAX_APPROVAL_WAIT_SECONDS = 86_400
PERMISSION_HTTP_HEADROOM_SECONDS = 15.0
# Outer deadline for the sync bridge. Strictly greater than the HTTP timeout so
# the aiohttp timeout fires first and produces a precise error message; this is
# only a backstop against the coroutine wedging somewhere other than the socket.
BRIDGE_HEADROOM_SECONDS = 15.0
# Filenames the CLI also probes (see hermesConfigRelativePaths). `.yml` is
# included so a sibling of the canonical `.yaml` cannot hide `preloop.control`.
_HERMES_CONFIG_FILENAMES = ("config.yaml", "config.yml")
_CONTROL_CONFIG_REMEDIATION = (
    "run `preloop agents validate Hermes`; if the path differs from the "
    "one onboarding wrote, restart the Hermes gateway and any systemd "
    "user units (`systemctl --user restart hermes-gateway.service`)"
)


class _BridgeLoop:
    """A dedicated daemon thread running a persistent asyncio event loop.

    Hermes invokes plugin hooks synchronously (``ret = cb(**kwargs)`` in
    ``hermes_cli/plugins.py``) from whichever thread is executing the tool --
    the main thread on the CLI path, a ``ThreadPoolExecutor`` worker during
    parallel tool execution, and an executor thread owned by a live event loop
    when Hermes is embedded in an async host (gateway, ACP adapter).

    ``asyncio.run()`` cannot serve all three: it raises if the calling thread
    already has a running loop, and it closes the loop it creates, which
    invalidates the cached aiohttp connector. Owning one long-lived loop on a
    separate thread and submitting work to it with
    ``asyncio.run_coroutine_threadsafe`` is correct from any caller, needs no
    knowledge of the caller's loop state, and keeps HTTP connections poolable
    across calls.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """Start the worker thread and loop on first use.

        Returns:
            The running event loop owned by the bridge thread.
        """
        with self._lock:
            loop = self._loop
            if loop is not None and not loop.is_closed():
                return loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def _run() -> None:
                asyncio.set_event_loop(loop)
                loop.call_soon(ready.set)
                loop.run_forever()

            threading.Thread(
                target=_run,
                name="preloop-hermes-approval",
                daemon=True,
            ).start()
            ready.wait()
            self._loop = loop
            return loop

    def run(self, coro: Coroutine[Any, Any, _T], timeout: float) -> _T:
        """Run a coroutine on the bridge loop and block for its result.

        Args:
            coro: The coroutine to execute.
            timeout: Seconds to wait before giving up and cancelling.

        Returns:
            Whatever the coroutine returned.

        Raises:
            TimeoutError: If the coroutine did not finish within ``timeout``.
            Exception: Any exception raised by the coroutine itself.
        """
        future = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())
        try:
            return future.result(timeout=timeout)
        except FuturesTimeoutError as exc:
            # Cancel inside the owning loop so the request winds down instead
            # of leaking a pending task for the process lifetime.
            future.cancel()
            raise TimeoutError(
                f"Preloop approval timed out after {timeout:.0f}s"
            ) from exc


_bridge = _BridgeLoop()


class HermesPreloopPlugin:
    """Hermes plugin wrapper around Preloop's Agent Control client."""

    runtime_name = "hermes"

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path
        self.client: AgentControlClient | None = None
        self._notes: OperatorNotes | None = None
        self._notes_lock = threading.Lock()
        self._notes_hooks_ready = False
        self._control_settings: tuple[AgentControlConfig, dict[str, Any]] | None = None
        # Outer deadline for the sync bridge; overridable in tests.
        self._bridge_timeout_seconds: float | None = None

    def load_config(self) -> AgentControlConfig:
        """Load the `preloop.control` block from Hermes configuration.

        Returns:
            The parsed Agent Control config.

        Raises:
            ValueError: If the resolved file has no usable control block. The
                message names the path and the discovery inputs so an operator
                can tell a systemd unit is reading a different file than
                onboarding wrote.
        """
        path = _discover_config_path(self.config_path)
        try:
            return load_hermes_control_config(path)
        except ValueError as exc:
            raise ValueError(_control_config_error(str(exc), path)) from exc

    def capabilities(self) -> AgentControlCapabilities:
        """Report connected runtime support, or no runnable surface before start."""
        if self.client is not None:
            return self.client.hooks.capabilities()
        desktop, desktop_display = read_desktop_capability()
        return AgentControlCapabilities(
            supports_new_session=False,
            supports_existing_session=False,
            supports_text=False,
            supports_tool_approval=True,
            desktop=desktop,
            desktop_display=desktop_display,
        )

    async def start(self, hermes_runtime: Any | None = None) -> AgentControlClient:
        """Create and connect the Preloop WebSocket client."""
        config_path = _discover_config_path(self.config_path)
        if hermes_runtime is None:
            from .runtime import NativeHermesRuntime

            hermes_runtime = NativeHermesRuntime(self)

        async def send_message(command: OperatorCommand) -> AgentControlResult:
            if hasattr(hermes_runtime, "send_command"):
                return await hermes_runtime.send_command(command)
            metadata = dict(command.metadata)
            if command.input_mode in {"voice", "voice_transcript"}:
                if hermes_runtime and hasattr(hermes_runtime, "send_voice_transcript"):
                    reply = await hermes_runtime.send_voice_transcript(
                        command.text,
                        metadata,
                    )
                elif hermes_runtime and hasattr(hermes_runtime, "send_prompt"):
                    reply = await hermes_runtime.send_prompt(command.text, metadata)
                else:
                    raise RuntimeError("Hermes runtime voice hook is not available")
            elif hermes_runtime and hasattr(hermes_runtime, "send_prompt"):
                reply = await hermes_runtime.send_prompt(command.text, metadata)
            else:
                raise RuntimeError("Hermes runtime hook send_prompt is not available")
            reply_text = str(reply) if reply is not None else ""
            return AgentControlResult(
                reply_text=reply_text,
                session_reference=command.session_reference,
            )

        async def interrupt_session(session_reference: str | None) -> None:
            if hermes_runtime and hasattr(hermes_runtime, "interrupt"):
                await hermes_runtime.interrupt({"session_reference": session_reference})
                return
            raise RuntimeError("Hermes runtime interrupt hook is not available")

        # Gate Hermes's native tool calls through Preloop approval when the
        # runtime exposes the plugin hook registry.
        if hermes_runtime is not None and hasattr(hermes_runtime, "register_hook"):
            self.register(hermes_runtime)

        caps = (
            hermes_runtime.capabilities()
            if hasattr(hermes_runtime, "capabilities")
            else AgentControlCapabilities(
                supports_new_session=callable(
                    getattr(hermes_runtime, "send_prompt", None)
                ),
                supports_existing_session=False,
                supports_text=callable(getattr(hermes_runtime, "send_prompt", None)),
                supports_voice=callable(
                    getattr(hermes_runtime, "send_voice_transcript", None)
                ),
                supports_interrupt=callable(getattr(hermes_runtime, "interrupt", None)),
            )
        )
        desktop, desktop_display = read_desktop_capability()
        caps = replace(caps, desktop=desktop, desktop_display=desktop_display)
        self.client = create_hermes_agent_control_client(
            config_path,
            send_message=send_message,
            interrupt_session=interrupt_session,
            supports_interrupt=caps.supports_interrupt,
            supports_voice=caps.supports_voice,
            supports_tool_approval=caps.supports_tool_approval,
        )
        self.client.hooks.capabilities_value = caps
        await self.client.run_forever()
        return self.client

    def register(self, ctx: Any) -> None:
        """Register Hermes lifecycle hooks (the native tool-approval gate).

        Hermes calls this with its plugin context at load time. ``ctx`` is
        expected to expose ``register_hook(event_name, callback)``.

        Args:
            ctx: The Hermes plugin context / runtime hook registry.

        Raises:
            RuntimeError: If the context cannot register hooks.
        """
        register_hook = getattr(ctx, "register_hook", None)
        if not callable(register_hook):
            raise RuntimeError("Hermes plugin context does not expose register_hook")
        # MUST be the sync wrapper: Hermes calls hooks as ``ret = cb(**kwargs)``
        # with no await, then drops any result that is not a dict. Registering
        # the async method hands Hermes a coroutine it discards -- every tool
        # call would then run ungated.
        register_hook(HOOK_EVENT_PRE_TOOL_CALL, self.pre_tool_call_sync)
        # Register only hooks the installed host actually declares. The native
        # context and admitted-body contracts are paired; no fabricated hooks.
        try:
            from hermes_cli.plugins import VALID_HOOKS
        except ImportError:
            return
        if {"pre_llm_call", "pre_api_request"}.issubset(VALID_HOOKS):
            try:
                register_hook("pre_llm_call", self.note_context)
                register_hook("pre_api_request", self.note_admitted)
            except Exception:
                logger.warning(
                    "Hermes note hooks unavailable; native approval remains installed"
                )
                return
            self._notes_hooks_ready = True
            for name, callback in (
                ("on_session_end", self.note_turn_ended),
                ("on_session_finalize", self.note_finalized),
            ):
                if name in VALID_HOOKS:
                    try:
                        register_hook(name, callback)
                    except Exception:
                        logger.warning(
                            "Hermes note lifecycle hook %s unavailable", name
                        )

    def _note_carrier(self) -> OperatorNotes:
        config, _ = self._load_control_settings()
        base = _permission_check_url(config.control_ws_url).removesuffix(
            PERMISSION_CHECK_PATH
        )
        with self._notes_lock:
            if self._notes is None or (self._notes.base, self._notes.token) != (
                base,
                config.bearer_token,
            ):
                self._notes = OperatorNotes(base, config.bearer_token)
            return self._notes

    def note_context(self, **kwargs: Any) -> dict[str, str] | None:
        """Return Hermes pre_llm_call context, failing open on note I/O."""
        if not self._notes_hooks_ready:
            return None
        try:
            return self._note_carrier().prepare(
                str(kwargs.get("session_id") or ""), str(kwargs.get("turn_id") or "")
            )
        except Exception:
            return None

    def note_admitted(self, **kwargs: Any) -> None:
        """Observe effective request messages after host context admission."""
        try:
            self._note_carrier().admitted(
                str(kwargs.get("session_id") or ""),
                str(kwargs.get("turn_id") or ""),
                kwargs.get("request_messages"),
            )
        except Exception:
            pass

    def note_turn_ended(self, **kwargs: Any) -> None:
        """Per-turn end only releases unadmitted context, never terminal notes."""
        try:
            self._note_carrier().turn_ended(
                str(kwargs.get("session_id") or ""), str(kwargs.get("turn_id") or "")
            )
        except Exception:
            pass

    def note_finalized(self, **kwargs: Any) -> None:
        """Authoritative host finalization, unlike per-turn on_session_end."""
        try:
            self._note_carrier().finalized(
                str(kwargs.get("session_id") or ""),
                str(kwargs.get("reason") or "finalized"),
            )
        except Exception:
            pass

    def pre_tool_call_sync(
        self, payload: Any = None, /, **kwargs: Any
    ) -> dict[str, Any] | None:
        """Synchronous ``pre_tool_call`` hook -- the callback Hermes invokes.

        Bridges to the async :meth:`pre_tool_call` implementation on a
        dedicated event loop thread, so the decision is available as a plain
        dict by the time Hermes inspects the return value.

        Only transport/timeouts and HTTP 5xx may use explicit ``fail_open``.
        Configuration, authentication and protocol errors always block. Hermes
        swallows hook exceptions and treats them as "allow", so this method
        must never propagate one.

        Args:
            payload: Event payload mapping, when Hermes passes one positionally.
            **kwargs: Event fields when Hermes passes them as keywords.

        Returns:
            A block envelope to veto the tool call, or ``None`` to allow it.
        """
        try:
            _, approval = self._load_control_settings()
            _validate_approval_settings(approval)
            if not approval.get("enabled", True):
                return None
            # Resolve before constructing the coroutine to avoid leaking it if
            # config validation fails.
            timeout = self._approval_bridge_timeout_seconds()
        except Exception as exc:
            return _block(f"Preloop approval configuration invalid: {exc}")
        try:
            return _bridge.run(
                self.pre_tool_call(payload, **kwargs),
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning(
                "Preloop approval bridge failed for tool %r: %s",
                kwargs.get("tool_name") or payload,
                exc,
            )
            if _is_availability_failure(exc) and self._fail_open_safe():
                return None
            return _block(f"Preloop approval unavailable: {exc}")

    def _permission_timeout_seconds(self) -> float:
        """Return the configured workflow budget plus HTTP completion headroom."""
        _, approval = self._load_control_settings()
        return _resolve_permission_timeout(approval)

    def _approval_bridge_timeout_seconds(self) -> float:
        """Keep the host bridge alive beyond the underlying HTTP request."""
        if self._bridge_timeout_seconds is not None:
            return self._bridge_timeout_seconds
        return self._permission_timeout_seconds() + BRIDGE_HEADROOM_SECONDS

    def _fail_open_safe(self) -> bool:
        """Resolve ``fail_open`` without ever raising.

        Used on the failure path, where the config itself may be the thing that
        is broken. An unreadable config is not treated as consent to run
        ungoverned, so it resolves to fail-closed unless the environment
        override says otherwise.

        Returns:
            True if the tool call should be allowed despite the failure.
        """
        try:
            _, approval = self._load_control_settings()
        except Exception:
            approval = {}
        try:
            return _resolve_fail_open(approval)
        except Exception:
            return False

    async def pre_tool_call(
        self, payload: Any = None, /, **kwargs: Any
    ) -> dict[str, Any] | None:
        """Gate one native Hermes tool call through Preloop approval.

        Accepts both Hermes calling conventions: a single event payload dict
        (shell-hook form) and/or keyword arguments (Python plugin form).

        Args:
            payload: Event payload mapping, when Hermes passes one positionally.
            **kwargs: Event fields when Hermes passes them as keywords.

        Returns:
            Upstream block envelope ``{"action": "block", "message": ...}``
            (plus plan-era ``decision``/``reason`` aliases) to veto the tool
            call, or ``None`` to allow it.
        """
        event: dict[str, Any] = {}
        if isinstance(payload, dict):
            event.update(payload)
        # Python plugin form: register_hook("pre_tool_call", cb) calls
        # cb(tool_name=..., args=..., task_id=...). A bare string first arg is
        # treated as tool_name when kwargs omit it.
        if isinstance(payload, str) and "tool_name" not in kwargs:
            event["tool_name"] = payload
        if kwargs:
            event.update(kwargs)

        tool_name = _coerce_optional_str(event.get("tool_name"))
        if not tool_name:
            # Non-tool lifecycle events carry no tool to gate.
            return None

        tool_input = event.get("tool_input")
        if not isinstance(tool_input, dict):
            args = event.get("args")
            tool_input = args if isinstance(args, dict) else {}

        extra = event.get("extra") if isinstance(event.get("extra"), dict) else {}
        session_id = _coerce_optional_str(
            event.get("session_id") or event.get("task_id") or extra.get("task_id")
        )
        cwd = _coerce_optional_str(event.get("cwd"))
        agent_reasoning = _coerce_optional_str(
            event.get("agent_reasoning")
            or extra.get("agent_reasoning")
            or extra.get("reasoning")
        )
        # Hermes has no Claude-style allow/deny/ask lists for native tools; the
        # pre_tool_call hook fires on every call, so escalate as "ask" unless
        # the operator disabled the gate.
        return await self._check_permission(
            tool_name=tool_name,
            tool_input=tool_input,
            session_id=session_id,
            cwd=cwd,
            agent_reasoning=agent_reasoning,
            client_decision="ask",
        )

    async def _check_permission(
        self,
        *,
        tool_name: str,
        tool_input: dict[str, Any],
        session_id: str | None,
        cwd: str | None,
        agent_reasoning: str | None,
        client_decision: str | None = "ask",
    ) -> dict[str, Any] | None:
        """Call the Preloop permission-check endpoint and map the decision."""
        try:
            config, approval = self._load_control_settings()
            _validate_approval_settings(approval)
            if not approval.get("enabled", True):
                return None
            fail_open = _resolve_fail_open(approval)
            timeout = self._permission_timeout_seconds()
            url = _permission_check_url(config.control_ws_url)
            if (
                not config.bearer_token
                or "\n" in config.bearer_token
                or "\r" in config.bearer_token
            ):
                raise ValueError("A valid runtime bearer credential is required")
        except (ValueError, TypeError, OSError, yaml.YAMLError) as exc:
            return _block(f"Preloop approval configuration invalid: {exc}")

        body: dict[str, Any] = {
            "source": "hermes",
            "hook_wait_seconds": int(timeout - PERMISSION_HTTP_HEADROOM_SECONDS),
            "tool_name": tool_name,
            "tool_input": tool_input,
            "session_id": session_id,
            "cwd": cwd,
            "agent_reasoning": agent_reasoning,
        }
        if client_decision:
            body["client_decision"] = client_decision
        headers = {
            "Authorization": f"Bearer {config.bearer_token}",
            "Content-Type": "application/json",
        }
        try:
            self._permission_timeout_seconds()
            data = await self._request_decision(url, body, headers)
        except Exception as exc:  # network/timeout/HTTP error
            logger.warning(
                "Preloop permission check failed for tool %s: %s", tool_name, exc
            )
            if fail_open and _is_availability_failure(exc):
                return None
            return _block(f"Preloop approval unavailable: {exc}")

        if not isinstance(data, dict):
            # An unparseable body is an unusable decision, not an allow.
            logger.warning(
                "Preloop permission check returned a non-object body for tool %s",
                tool_name,
            )
            return _block("Preloop approval unavailable: malformed response")

        decision = data.get("decision")
        if (
            decision not in ("allow", "deny")
            or ("reason" in data and not isinstance(data["reason"], str))
            or ("timed_out" in data and type(data["timed_out"]) is not bool)
            or (data.get("timed_out") is True and decision != "deny")
        ):
            return _block("Preloop approval unavailable: malformed decision")
        if decision == "deny":
            reason = str(data.get("reason") or "Denied by Preloop approval")
            return _block(reason)
        return None

    async def _request_decision(
        self, url: str, body: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        """POST the permission-check request and return the decoded response."""
        timeout = aiohttp.ClientTimeout(total=self._permission_timeout_seconds())
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url, json=body, headers=headers, timeout=timeout
            ) as response:
                response.raise_for_status()
                return await response.json()

    def _load_control_settings(self) -> tuple[AgentControlConfig, dict[str, Any]]:
        """Resolve the control config plus the optional ``tool_approval`` block."""
        if self._control_settings is None:
            block = self._read_control_block()
            config = AgentControlConfig.from_control_block(block)
            raw_approval = block.get("tool_approval")
            if "tool_approval" in block and not isinstance(raw_approval, dict):
                raise ValueError("tool_approval must be an object")
            approval = raw_approval if isinstance(raw_approval, dict) else {}
            _validate_approval_settings(approval)
            self._control_settings = (config, approval)
        return self._control_settings

    def _read_control_block(self) -> dict[str, Any]:
        """Read the raw ``preloop.control`` mapping from Hermes config.

        Returns:
            The ``preloop.control`` mapping.

        Raises:
            ValueError: If the file is missing the control block. Fail-closed
                behaviour is unchanged; only the message names the path.
        """
        path = _discover_config_path(self.config_path)
        document = yaml.safe_load(path.read_text())
        if not isinstance(document, dict):
            raise ValueError(
                _control_config_error("Hermes config root must be an object", path)
            )
        preloop = document.get("preloop")
        control = preloop.get("control") if isinstance(preloop, dict) else None
        if not isinstance(control, dict):
            raise ValueError(
                _control_config_error("missing preloop.control config block", path)
            )
        return control

    def verify(self) -> None:
        """Validate local plugin load and config shape."""
        path = _discover_config_path(self.config_path)
        previous = self.config_path
        self.config_path = path
        try:
            config = self.load_config()
            block = self._read_control_block()
            runtime = block.get("runtime")
            if runtime != self.runtime_name:
                raise ValueError(f"Expected Hermes runtime config, got {runtime!r}")
            if not config.control_ws_url:
                raise ValueError(
                    _control_config_error(
                        "preloop.control.control_ws_url is required", path
                    )
                )
            if not config.bearer_token:
                raise ValueError(
                    _control_config_error(
                        "preloop.control.bearer_token is required", path
                    )
                )
            approval = block.get("tool_approval")
            if "tool_approval" in block and not isinstance(approval, dict):
                raise ValueError("tool_approval must be an object")
            approval = approval if isinstance(approval, dict) else {}
            _validate_approval_settings(approval)
            _resolve_permission_timeout(approval)
        finally:
            self.config_path = previous

    def login(self, base_url: str) -> None:
        """Bootstrap Preloop auth and write Hermes Agent Control config."""
        config_path = _discover_config_path(self.config_path)
        runtime_principal_id = f"hermes-{uuid4()}"
        authorize_url = _build_url(
            base_url,
            "/oauth/authorize",
            {
                "response_type": "code",
                "client_id": "cli",
                "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
                "scope": "offline_access",
            },
        )
        print("Open this Preloop login/signup URL:")
        print(authorize_url)
        code = input("Paste the authorization code: ").strip()
        if not code:
            raise ValueError("Authorization code is required")

        token_response = _post_form(
            _build_url(base_url, "/oauth/token"),
            {
                "grant_type": "authorization_code",
                "code": code,
                "client_id": "cli",
                "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
            },
        )
        access_token = str(token_response.get("access_token") or "")
        if not access_token:
            raise ValueError("Preloop did not return an access token")

        session_request: dict[str, Any] = {
            "session_source_type": "hermes",
            "session_source_id": runtime_principal_id,
            "session_reference": str(config_path),
            "runtime_principal_name": "Hermes",
        }
        desktop_endpoint_id = read_desktop_endpoint_id()
        if desktop_endpoint_id:
            # Links the session to this host's live desktop (#1568).
            session_request["desktop_endpoint_id"] = desktop_endpoint_id
        runtime_session = _post_json(
            _build_url(base_url, "/api/v1/auth/runtime-sessions/token"),
            session_request,
            access_token,
        )
        runtime_token = str(runtime_session.get("token") or "")
        if not runtime_token:
            raise ValueError("Preloop did not return a runtime token")

        document: dict[str, Any] = {}
        if config_path.exists():
            original = config_path.read_text()
            loaded = yaml.safe_load(original)
            if isinstance(loaded, dict):
                document = loaded
            # Back up the existing config before rewriting so a bad rewrite is
            # recoverable (the rewrite drops comments/formatting).
            backup_path = config_path.with_suffix(config_path.suffix + ".preloop.bak")
            try:
                backup_path.write_text(original)
            except OSError as exc:
                logger.warning(
                    "Failed to write backup config to %s; continuing without backup: %s",
                    backup_path,
                    exc,
                )
        # Guard against an existing non-dict ``preloop:`` scalar, which would
        # make setdefault(...)/item-assignment raise.
        existing_preloop = document.get("preloop")
        if not isinstance(existing_preloop, dict):
            existing_preloop = {}
            document["preloop"] = existing_preloop
        preloop = existing_preloop
        preloop["control"] = {
            "enabled": True,
            "protocol": "preloop.agent_control.v1",
            "runtime": "hermes",
            "control_ws_url": _websocket_url(base_url),
            "bearer_token": runtime_token,
            "managed_agent_id": runtime_session.get("managed_agent_id"),
            "runtime_session_id": runtime_session.get("runtime_session_id"),
            "runtime_principal_id": runtime_principal_id,
            "runtime_principal_name": "Hermes",
            "session_reference": str(config_path),
        }
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(yaml.safe_dump(document, sort_keys=False))
        print(f"Wrote Preloop Agent Control config to {config_path}")


plugin = HermesPreloopPlugin()


def register(ctx: Any) -> None:
    """Module-level entry point Hermes can call to wire plugin hooks."""
    plugin.register(ctx)


def read_desktop_capability() -> tuple[Literal["vnc", "none"], str | None]:
    """Report a loopback Preloop desktop without sending secret material.

    Reads ``$PRELOOP_DESKTOP_FILE`` or ``~/.preloop/desktop.json``. A parsed
    object whose ``vnc.host`` is exactly ``127.0.0.1`` yields ``"vnc"`` and
    the manifest ``display`` string. Every other case yields ``"none"``.
    The VNC password file is never opened, and host, port, auth, and browser
    are not returned.

    Returns:
        ``("vnc", display)`` or ``("none", None)``.
    """
    override = os.environ.get("PRELOOP_DESKTOP_FILE", "").strip()
    path = Path(override) if override else Path.home() / ".preloop" / "desktop.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return "none", None
    if not isinstance(document, dict):
        return "none", None
    vnc = document.get("vnc")
    if not isinstance(vnc, dict) or vnc.get("host") != "127.0.0.1":
        return "none", None
    display = document.get("display")
    desktop_display = display if isinstance(display, str) and display else None
    return "vnc", desktop_display


def read_desktop_endpoint_id() -> str | None:
    """This host's desktop endpoint id, or ``None`` without a desktop.

    ``PRELOOP_DESKTOP_ENDPOINT_ID`` (exported by ``preloop desktop enable``)
    wins; else ``endpoint_id`` from ``$PRELOOP_DESKTOP_FILE`` or
    ``~/.preloop/desktop.json``.

    Returns:
        The endpoint id, or ``None``.
    """
    value = os.environ.get("PRELOOP_DESKTOP_ENDPOINT_ID", "").strip()
    if value:
        return value
    override = os.environ.get("PRELOOP_DESKTOP_FILE", "").strip()
    path = Path(override) if override else Path.home() / ".preloop" / "desktop.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    found = document.get("endpoint_id") if isinstance(document, dict) else None
    if isinstance(found, str) and found.strip():
        return found.strip()
    return None


def _env_presence(name: str) -> str:
    """Format ``NAME=value`` or ``NAME=<unset>`` for operator diagnostics."""
    value = os.environ.get(name)
    if value is None or value == "":
        return f"{name}=<unset>"
    return f"{name}={value}"


def _control_config_error(message: str, resolved: Path) -> str:
    """Attach the resolved path, discovery inputs, and a one-line remedy.

    Args:
        message: The fail-closed reason (unchanged in meaning).
        resolved: The config path the plugin actually read.

    Returns:
        A single error string. Fail-closed behaviour is unchanged.
    """
    diagnosis = (
        f"read {resolved}; {_env_presence('HERMES_HOME')}, {_env_presence('HOME')}"
    )
    return f"{message} ({diagnosis}). {_CONTROL_CONFIG_REMEDIATION}"


def _candidate_config_paths(explicit: Path | None = None) -> list[Path]:
    """Return config paths in CLI-aligned order, de-duplicated.

    Args:
        explicit: An operator-supplied path, which short-circuits search.

    Returns:
        Ordered candidates. ``explicit`` is the only entry when set.
    """
    if explicit is not None:
        return [explicit]
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        if path in seen:
            return
        seen.add(path)
        candidates.append(path)

    hermes_home = os.environ.get("HERMES_HOME")
    if hermes_home:
        for name in _HERMES_CONFIG_FILENAMES:
            add(Path(hermes_home) / name)
    home_hermes = Path.home() / ".hermes"
    for name in _HERMES_CONFIG_FILENAMES:
        add(home_hermes / name)
    return candidates


def _control_block_from_path(path: Path) -> dict[str, Any] | None:
    """Return the ``preloop.control`` mapping, or None if it is absent.

    Args:
        path: A candidate Hermes YAML file.

    Returns:
        The control mapping when present and a dict, otherwise None.
        Unreadable or malformed files are treated as no control block.
    """
    try:
        document = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(document, dict):
        return None
    preloop = document.get("preloop")
    control = preloop.get("control") if isinstance(preloop, dict) else None
    if isinstance(control, dict):
        return control
    return None


def _discover_config_path(explicit: Path | None = None) -> Path:
    """Resolve the Hermes config path using CLI-aligned defaults.

    Priority: *explicit*, then ``$HERMES_HOME/config.yaml`` and
    ``config.yml``, then ``~/.hermes/config.yaml`` and ``config.yml``.
    When several candidates exist, prefer the first that contains a
    ``preloop.control`` mapping so a systemd unit with a different
    ``HERMES_HOME`` (or a ``.yml`` sibling) cannot mask the file
    onboarding wrote. Returns the first existing candidate when none
    contain the block. When nothing exists yet (first-time login), the
    preferred fallback is ``$HERMES_HOME/config.yaml`` if the env var is
    set, so the new file lands where Hermes will actually read it.

    Args:
        explicit: An operator-supplied path, which wins unconditionally.

    Returns:
        The path the plugin will read or create.
    """
    if explicit is not None:
        return explicit
    candidates = _candidate_config_paths()
    existing = [path for path in candidates if path.exists()]
    for path in existing:
        if _control_block_from_path(path) is not None:
            return path
    if existing:
        return existing[0]
    hermes_home = os.environ.get("HERMES_HOME")
    if hermes_home:
        return Path(hermes_home) / "config.yaml"
    return Path.home() / ".hermes" / "config.yaml"


def _config_search_summary(explicit: Path | None = None) -> str:
    """Build a human-readable list of config paths that were tried.

    Args:
        explicit: An operator-supplied path, which is the only try.

    Returns:
        Comma-separated candidate paths.
    """
    return ", ".join(str(path) for path in _candidate_config_paths(explicit))


def main() -> None:
    """CLI helper used by marketplace verification commands."""
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["login", "run", "verify"])
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--base-url", default="https://app.preloop.ai")
    args = parser.parse_args()

    config_path = _discover_config_path(args.config)

    # login creates the config file; the other commands need it to exist.
    if args.command != "login" and not config_path.exists():
        tried = _config_search_summary(args.config)
        raise SystemExit(
            f"Hermes config not found (tried: {tried}); pass --config <path>"
        )

    instance = HermesPreloopPlugin(config_path)
    if args.command == "login":
        instance.login(args.base_url)
        return
    if args.command == "verify":
        instance.verify()
        print("preloop-hermes-plugin verified")
        return

    asyncio.run(instance.start())


def _build_url(
    base_url: str,
    path: str,
    query: dict[str, str] | None = None,
) -> str:
    url = base_url.rstrip("/") + path
    if query:
        url += "?" + parse.urlencode(query)
    return url


def _websocket_url(base_url: str) -> str:
    parsed = parse.urlparse(base_url.rstrip() + "/api/v1/agents/control/ws")
    scheme = "ws" if parsed.scheme == "http" else "wss"
    return parse.urlunparse(parsed._replace(scheme=scheme))


def _permission_check_url(control_ws_url: str) -> str:
    """Derive the permission-check HTTP URL from the control WebSocket URL."""
    parsed = parse.urlparse(control_ws_url)
    if parsed.scheme not in {"ws", "wss", "http", "https"} or not parsed.netloc:
        raise ValueError("Control endpoint must be an absolute HTTP(S) or WS(S) URL")
    scheme = "https" if parsed.scheme in {"wss", "https"} else "http"
    control_path = "/api/v1/agents/control/ws"
    path = parsed.path.rstrip("/")
    prefix = path.removesuffix(control_path) if path.endswith(control_path) else ""
    return f"{scheme}://{parsed.netloc}{prefix}{PERMISSION_CHECK_PATH}"


def _block(reason: str) -> dict[str, Any]:
    """Build the Hermes block envelope vetoing a tool call.

    Upstream Hermes (``get_pre_tool_call_block_message``) requires
    ``{"action": "block", "message": <non-empty str>}``. The plan-era
    ``decision``/``reason`` aliases are included for compatibility with older
    docs and tests; Hermes ignores unknown keys.
    """
    return {
        "action": "block",
        "message": reason,
        "decision": "block",
        "reason": reason,
    }


def _validate_approval_settings(approval: dict[str, Any]) -> None:
    """Reject ambiguous booleans instead of treating strings as consent."""
    for key in ("enabled", "fail_open"):
        if key in approval and type(approval[key]) is not bool:
            raise ValueError(f"tool_approval.{key} must be a boolean")


def _is_availability_failure(exc: Exception) -> bool:
    """Fail-open covers transport/timeouts and server availability only."""
    if isinstance(exc, aiohttp.ClientResponseError):
        return 500 <= exc.status < 600
    return isinstance(exc, (aiohttp.ClientConnectionError, TimeoutError, OSError))


def _resolve_permission_timeout(approval: dict[str, Any]) -> float:
    """Validate the workflow wait budget and add HTTP completion headroom."""
    value = approval.get("timeout_seconds", MAX_APPROVAL_WAIT_SECONDS)
    if type(value) is not int or not 30 <= value <= MAX_APPROVAL_WAIT_SECONDS:
        raise ValueError(
            "tool_approval.timeout_seconds must be an integer from 30 to 86400"
        )
    return value + PERMISSION_HTTP_HEADROOM_SECONDS


def _resolve_fail_open(approval: dict[str, Any]) -> bool:
    """Decide fail-open behavior from env override or the config flag."""
    _validate_approval_settings(approval)
    env = os.getenv("PRELOOP_TOOL_APPROVAL_FAIL_OPEN")
    if env is not None:
        return env.strip().lower() in {"1", "true", "yes", "on"}
    return approval.get("fail_open", False) is True


def _coerce_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    resolved = str(value).strip()
    return resolved or None


def _post_form(url: str, fields: dict[str, str]) -> dict[str, Any]:
    data = parse.urlencode(fields).encode()
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with request.urlopen(req, timeout=30) as response:
        return json.loads(response.read())


def _post_json(url: str, body: dict[str, Any], access_token: str) -> dict[str, Any]:
    req = request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
    )
    with request.urlopen(req, timeout=30) as response:
        return json.loads(response.read())


if __name__ == "__main__":
    main()

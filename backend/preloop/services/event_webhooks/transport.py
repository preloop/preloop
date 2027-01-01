"""Bind guarded requests to checked addresses without changing their identity.

Webhooks use :class:`WebhookTransport`. Every other request to an address that an
account member can choose uses the clients in :mod:`preloop.services.outbound`,
which are built on the transports here.
"""

import asyncio
import ssl
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType
from typing import Any, Optional

import httpx
import httpx2
from preloop.config import settings
from preloop.services.event_webhooks.targets import (
    INTERNAL_ADDRESS_MESSAGE,
    BlockedTargetError,
    IPNetwork,
    allowed_networks,
    checked_target_addresses,
    outbound_targets_guarded,
    webhook_targets_guarded,
)

# Failover across a couple of checked addresses is enough; a long DNS answer
# must not multiply the per-attempt timeout.
MAX_ADDRESS_ATTEMPTS = 3

#: Origins a process-wide client keeps connections for.
MAX_POOLED_ORIGINS = 128

Origin = tuple[str, str, int | None]


class OutboundBlockedError(Exception):
    """Marks a connection error as a refusal by the address guard.

    The concrete errors are also the HTTP library's ``ConnectError``, so callers
    that handle an unreachable server handle this one too.
    """


class HttpxBlockedError(OutboundBlockedError, httpx.ConnectError):
    """The guard refused an address for an httpx client."""


class Httpx2BlockedError(OutboundBlockedError, httpx2.ConnectError):
    """The guard refused an address for an httpx2 client."""


_BLOCKED_ERRORS: dict[ModuleType, type[OutboundBlockedError]] = {
    httpx: HttpxBlockedError,
    httpx2: Httpx2BlockedError,
}


def _origin(request: Any) -> Origin:
    return request.url.scheme, request.url.host, request.url.port


def _ascii_host(request: Any) -> str:
    # The ASCII form: another encoding of the name could be another host.
    return str(request.url.raw_host.decode("ascii"))


def _pinned(lib: ModuleType, request: Any, address: str, connect: float | None) -> Any:
    """Copy a request to a checked address, keeping its Host and TLS name."""
    headers = request.headers.copy()
    headers["Host"] = request.url.netloc.decode("ascii")
    extensions = {**request.extensions, "sni_hostname": _ascii_host(request)}
    if connect is not None:
        extensions["timeout"] = {**extensions.get("timeout", {}), "connect": connect}
    return lib.Request(
        request.method,
        request.url.copy_with(host=address),
        headers=headers,
        stream=request.stream,
        extensions=extensions,
    )


class _Budget:
    """The connect timeout, shared by resolution and every address tried."""

    def __init__(self, lib: ModuleType, request: Any, label: str) -> None:
        self.seconds: float | None = request.extensions.get("timeout", {}).get(
            "connect"
        )
        self._deadline: float | None = (
            None if self.seconds is None else time.monotonic() + self.seconds
        )
        self._lib, self._request, self._label = lib, request, label

    def remaining(self) -> float | None:
        """Seconds left to connect, or None without a limit."""
        if self._deadline is None:
            return None
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise self._lib.ConnectTimeout(
                f"{self._label} connect budget exhausted", request=self._request
            )
        return left


class _PinnedAsyncTransport:
    """Resolve and validate each attempt, preserving Host and TLS verification.

    Pools are separated by the original origin so two hostnames resolving to
    the same IP cannot reuse one another's TLS connections. The caller owns
    this transport for one bounded batch or session. Environment proxies are
    disabled because their DNS resolution would bypass the destination check.

    Resolution runs on a bounded executor owned by the transport, so a slow
    resolver that outlives its timeout cannot occupy the process-wide default
    executor. The connect timeout bounds resolution plus every connect try.
    """

    lib: ModuleType = httpx
    label = "Target"
    thread_prefix = "outbound-resolve"
    resolver_workers = 2

    def __init__(
        self, *, verify: bool | str | ssl.SSLContext = True, **options: Any
    ) -> None:
        self.verify = verify
        self.options = {"trust_env": False, **options}
        self.resolver = ThreadPoolExecutor(
            max_workers=self.resolver_workers, thread_name_prefix=self.thread_prefix
        )
        self.transports: dict[Origin, Any] = {}

    def guarded(self) -> bool:
        """Whether addresses are checked at all."""
        raise NotImplementedError

    def resolve(self, host: str) -> list[str]:
        """Return the addresses that may be used for ``host``."""
        return checked_target_addresses(host)

    def refusal(self, request: Any, error: ValueError) -> Exception:
        """Turn a refused or unresolvable host into the library's error."""
        raise NotImplementedError

    async def handle_async_request(self, request: Any) -> Any:
        """Send a request to a checked address of its host."""
        if request.url.scheme not in {"http", "https"}:
            raise self.lib.UnsupportedProtocol(f"{self.label} URLs must use http(s)")
        origin = _origin(request)
        transport = self.transports.get(origin)
        if transport is None:
            transport = self.lib.AsyncHTTPTransport(verify=self.verify, **self.options)
            self.transports[origin] = transport
        if not self.guarded():
            return await transport.handle_async_request(request)
        budget = _Budget(self.lib, request, self.label)
        loop = asyncio.get_running_loop()
        try:
            addresses = await asyncio.wait_for(
                loop.run_in_executor(self.resolver, self.resolve, _ascii_host(request)),
                timeout=budget.seconds,
            )
        except TimeoutError as exc:
            raise self.lib.ConnectTimeout(
                f"{self.label} resolution timed out", request=request
            ) from exc
        except ValueError as exc:
            raise self.refusal(request, exc) from exc
        addresses = addresses[:MAX_ADDRESS_ATTEMPTS]
        for index, address in enumerate(addresses):
            pinned = _pinned(self.lib, request, address, budget.remaining())
            try:
                return await transport.handle_async_request(pinned)
            except (self.lib.ConnectError, self.lib.ConnectTimeout):
                # Try another checked address only before the HTTP request is
                # sent. Read/write failures must not duplicate a delivery.
                if index == len(addresses) - 1:
                    raise
        raise AssertionError("Target validation returned no addresses")

    async def aclose(self) -> None:
        """Close every pool and stop resolving."""
        self.resolver.shutdown(wait=False, cancel_futures=True)
        for transport in self.transports.values():
            await transport.aclose()


class WebhookTransport(_PinnedAsyncTransport, httpx.AsyncBaseTransport):
    """Deliver webhooks. Guarded by either operator switch.

    Args:
        verify: TLS verification, as for httpx.
        public_only: Check whatever the operator chose, and open no exceptions.
    """

    label = "Webhook target"
    thread_prefix = "webhook-resolve"

    def __init__(
        self, *, verify: bool | ssl.SSLContext = True, public_only: bool = False
    ) -> None:
        self.public_only = public_only
        self.resolver_workers = max(1, settings.webhook_delivery_concurrency)
        super().__init__(verify=verify)

    def guarded(self) -> bool:
        """Whether webhook addresses are checked."""
        return self.public_only or webhook_targets_guarded()

    def resolve(self, host: str) -> list[str]:
        """Return the addresses that may receive a delivery."""
        if self.public_only:
            return checked_target_addresses(host, ())
        return checked_target_addresses(host)

    def refusal(self, request: Any, error: ValueError) -> Exception:
        """Name the reason: only the account's own delivery log shows it."""
        return httpx.ConnectError(f"Webhook target blocked: {error}", request=request)


class _OutboundPolicy:
    """Options shared by the async and sync outbound transports."""

    lib: ModuleType = httpx

    def _set_policy(self, extra: Sequence[IPNetwork], always: bool) -> None:
        self._extra = tuple(extra)
        self._always = always

    def guarded(self) -> bool:
        """Whether addresses are checked."""
        return self._always or outbound_targets_guarded()

    def resolve(self, host: str) -> list[str]:
        """Return the addresses a connection to ``host`` may use."""
        if self._always and not outbound_targets_guarded():
            # A caller with its own stricter rule. The operator's list belongs to
            # the shared setting and must not open anything here.
            return checked_target_addresses(host, self._extra)
        return checked_target_addresses(host, (*allowed_networks(), *self._extra))

    def refusal(self, request: Any, error: ValueError) -> Exception:
        """Use fixed words: no address, no reason, no hint that a host exists."""
        if isinstance(error, BlockedTargetError):
            kind: Callable[..., Exception] = _BLOCKED_ERRORS[self.lib]
            return kind(INTERNAL_ADDRESS_MESSAGE, request=request)
        unresolved: Exception = self.lib.ConnectError(
            "Could not resolve the host", request=request
        )
        return unresolved


class OutboundTransport(
    _OutboundPolicy, _PinnedAsyncTransport, httpx.AsyncBaseTransport
):
    """Async httpx transport for an address an account member can choose.

    Args:
        extra: Networks a feature's own operator setting already opens.
        always: Check even while the shared setting is off, for callers that
            never allow internal addresses.
        verify: TLS verification, as for httpx.
        **options: Passed to ``httpx.AsyncHTTPTransport``.
    """

    def __init__(
        self,
        *,
        extra: Sequence[IPNetwork] = (),
        always: bool = False,
        verify: bool | str | ssl.SSLContext = True,
        **options: Any,
    ) -> None:
        self._set_policy(extra, always)
        # trust_env here only reads SSL_CERT_FILE, the operator's private CA.
        super().__init__(verify=verify, **{"trust_env": True, **options})


class Httpx2OutboundTransport(
    _OutboundPolicy, _PinnedAsyncTransport, httpx2.AsyncBaseTransport
):
    """The same guard for the MCP SDK, which uses httpx2."""

    lib = httpx2

    def __init__(
        self,
        *,
        extra: Sequence[IPNetwork] = (),
        always: bool = False,
        verify: bool | str | ssl.SSLContext = True,
        **options: Any,
    ) -> None:
        self._set_policy(extra, always)
        super().__init__(verify=verify, **{"trust_env": True, **options})


class SyncOutboundTransport(_OutboundPolicy, httpx.BaseTransport):
    """The same guard for synchronous httpx clients, also process-wide ones.

    A pooled connection is reused only for the origin it was opened for and only
    after that origin's current addresses passed the check again.
    """

    label = "Target"

    def __init__(
        self,
        *,
        extra: Sequence[IPNetwork] = (),
        always: bool = False,
        verify: bool | str | ssl.SSLContext = True,
        limits: Optional[httpx.Limits] = None,
    ) -> None:
        self._set_policy(extra, always)
        self._verify = verify
        self._limits = limits or httpx.Limits(
            max_connections=100, max_keepalive_connections=20
        )
        self._transports: OrderedDict[Origin, httpx.HTTPTransport] = OrderedDict()
        self._lock = threading.Lock()

    def _transport(self, origin: Origin) -> httpx.HTTPTransport:
        with self._lock:
            transport = self._transports.get(origin)
            if transport is None:
                transport = httpx.HTTPTransport(
                    verify=self._verify, limits=self._limits
                )
                self._transports[origin] = transport
                if len(self._transports) > MAX_POOLED_ORIGINS:
                    # Not closed here: a response may still be streaming from it.
                    # Its sockets close once nothing refers to the pool.
                    self._transports.popitem(last=False)
            self._transports.move_to_end(origin)
            return transport

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send a request to a checked address of its host."""
        if request.url.scheme not in {"http", "https"}:
            raise httpx.UnsupportedProtocol("Target URLs must use http(s)")
        transport = self._transport(_origin(request))
        if not self.guarded():
            return transport.handle_request(request)
        budget = _Budget(httpx, request, self.label)
        try:
            addresses = self.resolve(_ascii_host(request))[:MAX_ADDRESS_ATTEMPTS]
        except ValueError as exc:
            raise self.refusal(request, exc) from exc
        for index, address in enumerate(addresses):
            pinned = _pinned(httpx, request, address, budget.remaining())
            try:
                return transport.handle_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(addresses) - 1:
                    raise
        raise AssertionError("Target validation returned no addresses")

    def close(self) -> None:
        """Close every pool."""
        with self._lock:
            transports = list(self._transports.values())
            self._transports.clear()
        for transport in transports:
            transport.close()

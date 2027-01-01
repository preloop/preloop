"""Clients for requests to an address that an account member can choose.

With ``outbound_block_private_targets`` off, everything here behaves like the
library it wraps. With it on, the host is resolved once, every answer is checked
and the connection goes to a checked address, again for each redirect and each
request on a pooled connection. HTTP proxies from the environment are not used
then, because a proxy would resolve the name itself.

Use :func:`async_client` and :func:`sync_client` for httpx, :func:`guard_session`
for ``requests``, :func:`guarded_call` for a library that opens its own
connections, and :func:`git_network_options` for a git command.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, ParamSpec, TypeVar
from urllib.parse import urlsplit

import httpx
import requests
from preloop.services.event_webhooks.targets import (
    INTERNAL_ADDRESS_MESSAGE,
    BlockedTargetError,
    IPNetwork,
    allowed_networks,
    checked_target_addresses,
    outbound_targets_guarded,
)
from preloop.services.event_webhooks.transport import (
    OutboundBlockedError,
    OutboundTransport,
    SyncOutboundTransport,
)
from preloop.services.tracker_probe import TrackerTargetRefusedError, address_guard
from requests.adapters import HTTPAdapter

P = ParamSpec("P")
T = TypeVar("T")


def async_client(*, extra: Sequence[IPNetwork] = (), **kwargs: Any) -> Any:
    """Build an ``httpx.AsyncClient`` that follows the outbound policy.

    Args:
        extra: Networks a feature's own operator setting already opens.
        **kwargs: Arguments of ``httpx.AsyncClient``. A ``transport`` given by
            the caller is used as it is.
    """
    if outbound_targets_guarded() and kwargs.get("transport") is None:
        options = {k: kwargs.pop(k) for k in ("verify", "limits") if k in kwargs}
        kwargs.update(
            transport=OutboundTransport(extra=extra, **options), trust_env=False
        )
    return httpx.AsyncClient(**kwargs)


def sync_client(*, extra: Sequence[IPNetwork] = (), **kwargs: Any) -> httpx.Client:
    """Build an ``httpx.Client`` that follows the outbound policy.

    Args:
        extra: Networks a feature's own operator setting already opens.
        **kwargs: Arguments of ``httpx.Client``.
    """
    if outbound_targets_guarded() and kwargs.get("transport") is None:
        options = {k: kwargs.pop(k) for k in ("verify", "limits") if k in kwargs}
        kwargs.update(
            transport=SyncOutboundTransport(extra=extra, **options), trust_env=False
        )
    return httpx.Client(**kwargs)


def model_networks() -> tuple[IPNetwork, ...]:
    """Networks opened for model servers with MODEL_ENDPOINT_ALLOWED_CIDRS."""
    from preloop.services.ai_model_provider import _allowed_endpoint_networks

    return tuple(_allowed_endpoint_networks())


def sdk_client_options(*, asynchronous: bool = False) -> dict[str, Any]:
    """``http_client`` for an OpenAI or Anthropic SDK client, while guarded.

    Empty while the guard is off, so the SDK keeps its own client.
    """
    if not outbound_targets_guarded():
        return {}
    build: Callable[..., Any] = async_client if asynchronous else sync_client
    return {"http_client": build(extra=model_networks(), follow_redirects=True)}


def guarded_call(
    function: Callable[P, T],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    """Run a blocking library call whose connections must pass the policy.

    Every name the call resolves on this thread is checked and pinned.
    """
    if not outbound_targets_guarded():
        return function(*args, **kwargs)
    with address_guard(allowed_networks()):
        return function(*args, **kwargs)


def model_call(
    function: Callable[P, T],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    """Run a litellm call whose connections must pass the policy.

    Networks opened with MODEL_ENDPOINT_ALLOWED_CIDRS stay reachable.
    """
    if not outbound_targets_guarded():
        return function(*args, **kwargs)
    with address_guard((*allowed_networks(), *model_networks())):
        result = function(*args, **kwargs)
        # litellm opens some streams on the first read, after this block ended.
        if type(result).__name__ == "CustomStreamWrapper":
            result.fetch_sync_stream()  # type: ignore[attr-defined]
        return result


class GuardedAdapter(HTTPAdapter):
    """Check and pin every connection of a ``requests`` session."""

    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        """Send one request or one redirect hop without a proxy."""
        kwargs["proxies"] = None
        with address_guard(allowed_networks()):
            return super().send(request, *args, **kwargs)


def guard_session(client: Any, attribute: str = "session") -> None:
    """Apply the outbound policy to the session that a library client created.

    The client is not touched while the setting is off.

    Args:
        client: The library's client.
        attribute: Where it keeps its ``requests.Session``.
    """
    if not outbound_targets_guarded():
        return
    session: requests.Session = getattr(client, attribute)
    for prefix in ("https://", "http://"):
        retries = getattr(session.adapters.get(prefix), "max_retries", 0)
        session.mount(prefix, GuardedAdapter(max_retries=retries))


def git_network_options(url: str) -> list[str]:
    """Options that keep one git command on checked addresses.

    Empty while the guard is off. Git then resolves nothing itself, follows no
    redirect and uses no proxy. Blocks on DNS.

    Args:
        url: Remote the command contacts.

    Raises:
        BlockedTargetError: The remote is internal or is not an http(s) URL.
        ValueError: The host does not resolve.
    """
    if not outbound_targets_guarded():
        return []
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in {"http", "https"} or host.endswith("."):
        raise BlockedTargetError("unsupported remote")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    addresses = ",".join(
        f"[{address}]" if ":" in address else address
        for address in checked_target_addresses(host)
    )
    options = ["http.followRedirects=false", "http.proxy="]
    if ":" not in host:
        options.append(f"http.curloptResolve={host}:{port}:{addresses}")
    return [part for option in options for part in ("-c", option)]


def is_blocked(error: BaseException | None) -> bool:
    """Whether the address guard caused an error, also through library wrappers."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(
            error,
            (OutboundBlockedError, BlockedTargetError, TrackerTargetRefusedError),
        ):
            return True
        error = error.__cause__ or error.__context__
    return False


__all__ = [
    "GuardedAdapter",
    "INTERNAL_ADDRESS_MESSAGE",
    "async_client",
    "git_network_options",
    "guard_session",
    "guarded_call",
    "is_blocked",
    "model_call",
    "model_networks",
    "sdk_client_options",
    "sync_client",
]

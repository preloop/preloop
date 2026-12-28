"""Shared Sentry/GlitchTip filters for benign operational noise."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import re
from typing import TYPE_CHECKING, Any, Iterator, Optional
from urllib.parse import urlsplit

from preloop.utils.credential_scrubbing import scrub_credentials

if TYPE_CHECKING:
    from sentry_sdk.scrubber import EventScrubber

# Names whose values never belong in an error report, at any depth: request
# headers and bodies of outgoing calls, and the codes and tokens of a sign-in
# that is in progress.
SCRUBBED_NAMES = (
    "headers",
    "data",
    "device",
    "device_code",
    "user_code",
    "grant",
    "access_token",
    "refresh_token",
    "client_secret",
    "bearer",
    "x-contribution-secret",
)


def event_scrubber() -> EventScrubber:
    """Scrub sensitive names from every level of an error report.

    The default scrubber looks at the top level only, so a credential inside
    a dictionary held in a local variable would be reported as it is. Values
    that look like a credential go first, while the names that announce one
    are still in the report: the same value may stand elsewhere without one.
    """
    # Imported here so that an SDK without this module costs the reports, not
    # the start of the server.
    from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber

    class CredentialScrubber(EventScrubber):
        """Scrub by the shape of a value, then by name."""

        def scrub_event(self, event: Any) -> None:
            """Scrub one report in place."""
            scrub_credentials(event)
            super().scrub_event(event)

    return CredentialScrubber(
        denylist=[*DEFAULT_DENYLIST, *SCRUBBED_NAMES], recursive=True
    )


# Only automatic SDK captures made synchronously inside an attempt owned by the
# gateway are noise: the gateway handles, classifies and records their outcome.
_GATEWAY_UPSTREAM_CALL: ContextVar[bool] = ContextVar(
    "gateway_upstream_call", default=False
)


@contextmanager
def gateway_upstream_call() -> Iterator[None]:
    """Scope automatic SDK error filtering to one gateway-owned attempt."""
    token = _GATEWAY_UPSTREAM_CALL.set(True)
    try:
        yield
    finally:
        _GATEWAY_UPSTREAM_CALL.reset(token)


_PRIVATE_CALLBACK_PREFIXES: set[str] = set()

# Inbound flow webhooks carry their shared secret as the last path segment.
_FLOW_WEBHOOK_SECRET = re.compile(r"(/api/v1/webhooks/flows/[^/?\s\"']+/)[^/?\s\"']+")


def redact_flow_webhook_secret(value: str) -> str:
    """Replace the secret segment of any flow webhook path in ``value``.

    Args:
        value: Text that may contain a flow webhook URL or path.

    Returns:
        The text with each webhook secret replaced by ``[redacted]``.
    """
    return _FLOW_WEBHOOK_SECRET.sub(r"\1[redacted]", value)


def scrub_event_urls(event: dict[str, Any]) -> dict[str, Any]:
    """Redact flow webhook secrets from the URL fields an event reports.

    Args:
        event: Sentry event or transaction payload, modified in place.

    Returns:
        The same event.
    """
    request = event.get("request")
    if isinstance(request, dict) and isinstance(request.get("url"), str):
        request["url"] = redact_flow_webhook_secret(request["url"])
    if isinstance(event.get("transaction"), str):
        event["transaction"] = redact_flow_webhook_secret(event["transaction"])
    tags = event.get("tags")
    if isinstance(tags, dict):
        for key in ("url", "transaction"):
            if isinstance(tags.get(key), str):
                tags[key] = redact_flow_webhook_secret(tags[key])
    return event


def register_private_callback_prefix(prefix: str) -> None:
    """Exclude an installed signed callback route from errors and traces."""
    if not prefix.startswith("/") or not prefix.endswith("/"):
        raise ValueError("Callback prefix must be an absolute directory path")
    segments = prefix.strip("/").split("/")
    if (
        len(segments) < 3
        or any(segment in {"", ".", ".."} for segment in segments)
        or urlsplit(prefix).path != prefix
    ):
        raise ValueError("Callback prefix must identify a specific route namespace")
    _PRIVATE_CALLBACK_PREFIXES.add(prefix)


def unregister_private_callback_prefix(prefix: str) -> None:
    """Drop one registered prefix so tests do not leak exclusions."""
    _PRIVATE_CALLBACK_PREFIXES.discard(prefix)


def _callback_paths(event: dict[str, Any]) -> list[str]:
    """Paths a callback event might carry, including off-request captures."""
    paths: list[str] = []
    request = event.get("request") or {}
    url = str(request.get("url") or "")
    if url:
        paths.append(urlsplit(url).path)
    transaction = event.get("transaction")
    if isinstance(transaction, str) and transaction:
        path = urlsplit(transaction).path
        paths.append(path or (transaction if transaction.startswith("/") else ""))
    tags = event.get("tags") or {}
    if isinstance(tags, dict):
        tagged = tags.get("url") or tags.get("transaction")
        if isinstance(tagged, str) and tagged:
            path = urlsplit(tagged).path
            paths.append(path or (tagged if tagged.startswith("/") else ""))
    return paths


def is_private_callback_event(event: dict[str, Any]) -> bool:
    """Recognize private callback requests without reading their bodies."""
    paths = _callback_paths(event)
    if any(
        path.startswith("/api/v1/mcp-servers/") and "/oauth/" in path for path in paths
    ):
        return True
    return any(
        path == prefix.rstrip("/") or path.startswith(prefix)
        for path in paths
        for prefix in _PRIVATE_CALLBACK_PREFIXES
    )


def sentry_before_send_transaction(
    event: dict[str, Any], hint: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """Drop callback performance traces as well as exception events."""
    if is_private_callback_event(event):
        return None
    return scrub_credentials(scrub_event_urls(event))


_BENIGN_LOG_PHRASES = (
    "unclosed client session",
    "unclosed connector",
    "issue data missing from payload",
    "could not find stripe price for plan",
    "error finding stripe price",
)

_TRANSIENT_DB_PHRASES = (
    "ssl connection has been closed",
    "connection reset by peer",
    "server closed the connection unexpectedly",
    "connection already closed",
)


def _event_message(event: dict[str, Any]) -> str:
    logentry = event.get("logentry") or {}
    message = (
        event.get("message") or logentry.get("formatted") or logentry.get("message")
    )
    return str(message or "")


def _exception_values(event: dict[str, Any]) -> list[dict[str, Any]]:
    values = (event.get("exception") or {}).get("values") or []
    return values if isinstance(values, list) else []


def _is_benign_exception(exc_type: Any, exc_value: BaseException | None) -> bool:
    if exc_type is None:
        return False

    type_name = getattr(exc_type, "__name__", str(exc_type))
    message = str(exc_value or "").lower()

    if type_name in {"WebSocketDisconnect", "ClientDisconnected"}:
        return True

    if type_name in {"OperationalError", "InterfaceError", "PendingRollbackError"}:
        return any(phrase in message for phrase in _TRANSIENT_DB_PHRASES)

    if type_name in {"ResourceWarning"}:
        return any(phrase in message for phrase in _BENIGN_LOG_PHRASES[:2])

    return False


def should_drop_sentry_event(
    event: dict[str, Any],
    hint: Optional[dict[str, Any]] = None,
) -> bool:
    """Return True when an event should be kept out of GlitchTip."""
    if is_private_callback_event(event):
        return True
    hint = hint or {}

    if "exc_info" in hint:
        exc_type, exc_value, _ = hint["exc_info"]
        if _is_benign_exception(exc_type, exc_value):
            return True

    if _GATEWAY_UPSTREAM_CALL.get():
        # A mechanism/name string alone is not evidence of an upstream failure.
        # Keep local SDK/adapter bugs and every call outside this owned context.
        from openai import APIConnectionError, APIStatusError

        exc_info = hint.get("exc_info")
        exc_value = exc_info[1] if exc_info else None
        if isinstance(exc_value, (APIConnectionError, APIStatusError)) and any(
            (entry.get("mechanism") or {}).get("type") == "openai"
            for entry in _exception_values(event)
        ):
            return True

    message = _event_message(event).lower()
    if any(phrase in message for phrase in _BENIGN_LOG_PHRASES):
        return True

    for entry in _exception_values(event):
        exc_type_name = entry.get("type") or ""
        exc_value = (entry.get("value") or "").lower()
        if exc_type_name in {"WebSocketDisconnect", "ClientDisconnected"}:
            return True
        if exc_type_name in {"OperationalError", "InterfaceError"}:
            if any(phrase in exc_value for phrase in _TRANSIENT_DB_PHRASES):
                return True
        if exc_type_name == "ResourceWarning" and any(
            phrase in exc_value for phrase in _BENIGN_LOG_PHRASES[:2]
        ):
            return True

    return False


def sentry_before_send(
    event: dict[str, Any],
    hint: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Drop benign events before they reach GlitchTip."""
    if should_drop_sentry_event(event, hint):
        return None
    # Objects became text after the event scrubber ran, so look again.
    return scrub_credentials(scrub_event_urls(event))

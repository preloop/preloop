"""Subscription quota windows observed on gateway responses.

Subscription logins (Claude Code, ChatGPT/Codex) answer every proxied request
with headers describing how much of each usage window the login has spent.
This module turns those headers into a provider-neutral list of windows the
console can show, and records the latest observation per stored credential.

Only headers the gateway already receives are read. Nothing here calls a
provider endpoint. The header families are not part of either vendor's
public API reference; their meaning is taken from how each vendor's own
client renders them, so every window keeps the header values it came from
and the console labels the source as "gateway headers".

Families handled:

- Anthropic ``anthropic-ratelimit-unified-<window>-{utilization,reset,status}``
  where ``utilization`` is a 0..1 fraction and ``reset`` is epoch seconds.
  Windows seen in practice are ``5h`` and ``7d``, plus model-scoped weekly
  windows such as ``7d_opus``. Unknown spans keep the provider key as the label.
- Codex ``x-codex-{primary,secondary}-{used-percent,window-minutes,reset-at,
  reset-after-seconds}`` where ``used-percent`` is 0..100.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

SOURCE_GATEWAY_HEADERS = "gateway_headers"

_ANTHROPIC_PREFIX = "anthropic-ratelimit-unified-"
_ANTHROPIC_WINDOW_RE = re.compile(
    r"^anthropic-ratelimit-unified-(?P<window>[a-z0-9_]+)-"
    r"(?P<field>utilization|reset|status|surpassed-threshold|at-limit|usage-scope)$"
)
_CODEX_WINDOW_RE = re.compile(
    r"^x-codex-(?P<slot>primary|secondary)-"
    r"(?P<field>used-percent|window-minutes|reset-at|reset-after-seconds)$"
)

_ANTHROPIC_WINDOW_LABELS = {
    "5h": ("5-hour", 300),
    "7d": ("Weekly", 10080),
    "7d_opus": ("Weekly (Opus)", 10080),
    "7d_sonnet": ("Weekly (Sonnet)", 10080),
}

# Top-level Anthropic fields worth showing next to the windows.
_ANTHROPIC_DETAIL_KEYS = {
    "anthropic-ratelimit-unified-status": "status",
    "anthropic-ratelimit-unified-representative-claim": "representative_claim",
    "anthropic-ratelimit-unified-overage-status": "overage_status",
    "anthropic-ratelimit-unified-reset": "reset",
}

# Minimum gap between two stored observations for one credential when the
# windows did not change. Every proxied response carries these headers, so
# writing each one would add a row update to every request for no new fact.
_UNCHANGED_WRITE_INTERVAL_S = 60.0


@dataclass
class QuotaObservation:
    """Quota windows parsed from one upstream response.

    Attributes:
        provider: ``anthropic`` or ``openai-codex``.
        windows: One dict per window: ``key``, ``label``, ``used_percent``,
            ``resets_at`` (ISO 8601 or None), ``window_minutes`` (or None),
            ``status``, ``scope_ref`` and ``at_limit`` (or None).
        status: The provider's overall verdict when it sends one.
        details: Other provider fields shown next to the windows.
    """

    provider: str
    windows: List[Dict[str, Any]] = field(default_factory=list)
    status: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def fingerprint(self) -> Tuple[Any, ...]:
        """Return a hashable summary used to skip unchanged writes."""
        # Resets are compared to the minute: a reset derived from a
        # relative "reset after N seconds" moves with every response.
        return (
            self.provider,
            self.status,
            tuple(
                (
                    w["key"],
                    w.get("used_percent"),
                    (w.get("resets_at") or "")[:16],
                    w.get("status"),
                )
                for w in self.windows
            ),
        )


def _lower(headers: Any) -> Dict[str, str]:
    if headers is None:
        return {}
    items = headers.items() if hasattr(headers, "items") else []
    try:
        return {str(k).strip().lower(): str(v).strip() for k, v in items}
    except Exception:  # noqa: BLE001 - tolerate exotic mappings
        return {}


def _float(value: Optional[str]) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _epoch_iso(value: Optional[str]) -> Optional[str]:
    seconds = _float(value)
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _minutes_label(minutes: Optional[int]) -> str:
    if minutes == 300:
        return "5-hour"
    if minutes == 10080:
        return "Weekly"
    if minutes and minutes % 1440 == 0:
        return f"{minutes // 1440}-day"
    if minutes and minutes % 60 == 0:
        return f"{minutes // 60}-hour"
    if minutes:
        return f"{minutes}-minute"
    return "Window"


def anthropic_window_label(key: str) -> tuple[str, int | None]:
    """Return the window label and duration for an Anthropic header key."""
    if key in _ANTHROPIC_WINDOW_LABELS:
        return _ANTHROPIC_WINDOW_LABELS[key]
    span, _, suffix = key.partition("_")
    if suffix and span in _ANTHROPIC_WINDOW_LABELS:
        label, minutes = _ANTHROPIC_WINDOW_LABELS[span]
        return f"{label} (some models)", minutes
    return key, None


def _parse_anthropic(headers: Mapping[str, str]) -> Optional[QuotaObservation]:
    by_window: Dict[str, Dict[str, str]] = {}
    for key, value in headers.items():
        match = _ANTHROPIC_WINDOW_RE.match(key)
        if match:
            by_window.setdefault(match["window"], {})[match["field"]] = value
    details: Dict[str, Any] = {
        name: headers[key]
        for key, name in _ANTHROPIC_DETAIL_KEYS.items()
        if key in headers
    }
    if not by_window and not details:
        return None
    windows: List[Dict[str, Any]] = []
    for key, fields in by_window.items():
        utilization = _float(fields.get("utilization"))
        if utilization is None and "reset" not in fields:
            continue
        label, minutes = anthropic_window_label(key)
        windows.append(
            {
                "key": key,
                "label": label,
                "used_percent": (
                    round(utilization * 100, 1) if utilization is not None else None
                ),
                "resets_at": _epoch_iso(fields.get("reset")),
                "window_minutes": minutes,
                "status": fields.get("status") or None,
                "scope_ref": fields.get("usage-scope") or None,
                "at_limit": {"true": True, "false": False}.get(
                    fields.get("at-limit", "").lower()
                ),
            }
        )
    windows.sort(key=lambda w: (w["window_minutes"] or 10**9, w["key"]))
    status = details.pop("status", None)
    if "reset" in details:
        reset_iso = _epoch_iso(details.pop("reset"))
        if reset_iso is not None:
            details["reset"] = reset_iso
    return QuotaObservation(
        provider="anthropic", windows=windows, status=status, details=details
    )


def _parse_codex(
    headers: Mapping[str, str], now: datetime
) -> Optional[QuotaObservation]:
    slots: Dict[str, Dict[str, str]] = {}
    for key, value in headers.items():
        match = _CODEX_WINDOW_RE.match(key)
        if match:
            slots.setdefault(match["slot"], {})[match["field"]] = value
    windows: List[Dict[str, Any]] = []
    for slot in ("primary", "secondary"):
        fields = slots.get(slot)
        if not fields:
            continue
        used = _float(fields.get("used-percent"))
        minutes_f = _float(fields.get("window-minutes"))
        minutes = int(minutes_f) if minutes_f and minutes_f > 0 else None
        resets_at = _epoch_iso(fields.get("reset-at"))
        if not minutes and resets_at is None:
            continue
        if resets_at is None:
            after = _float(fields.get("reset-after-seconds"))
            if after is not None and after > 0:
                resets_at = (now + timedelta(seconds=after)).isoformat()
        windows.append(
            {
                "key": slot,
                "label": _minutes_label(minutes),
                "used_percent": round(used, 1) if used is not None else None,
                "resets_at": resets_at,
                "window_minutes": minutes,
                "status": None,
                "scope_ref": None,
                "at_limit": None,
            }
        )
    if not windows:
        return None
    return QuotaObservation(provider="openai-codex", windows=windows)


def is_quota_header(name: str) -> bool:
    """Whether a lowercase header name belongs to a quota-window family.

    Args:
        name: Lowercase header name.

    Returns:
        True for the Anthropic unified and Codex window headers.
    """
    return name.startswith(_ANTHROPIC_PREFIX) or bool(_CODEX_WINDOW_RE.match(name))


def parse_quota_headers(
    headers: Any, *, now: Optional[datetime] = None
) -> Optional[QuotaObservation]:
    """Parse subscription quota windows from upstream response headers.

    Args:
        headers: Any headers-like object.
        now: Clock used to turn relative resets into timestamps.

    Returns:
        The observation, or None when no quota header is present. Never raises.
    """
    try:
        lowered = _lower(headers)
        if not lowered:
            return None
        return _parse_anthropic(lowered) or _parse_codex(
            lowered, now or datetime.now(timezone.utc)
        )
    except Exception:  # noqa: BLE001 - telemetry must never break a request
        logger.debug("Failed to parse quota headers", exc_info=True)
        return None


_write_lock = threading.Lock()
_last_writes: Dict[str, Tuple[Tuple[Any, ...], float]] = {}


def should_record(secret_id: str, observation: QuotaObservation) -> bool:
    """Decide whether this observation is worth a database write.

    Changed windows are always written; an unchanged observation is written
    at most once per minute per credential, so ``observed_at`` stays fresh
    without adding a write to every request.

    Args:
        secret_id: The credential's secret reference id.
        observation: The parsed observation.

    Returns:
        True when the caller should store the observation.
    """
    fingerprint = observation.fingerprint()
    now = time.monotonic()
    with _write_lock:
        previous = _last_writes.get(secret_id)
        if (
            previous is not None
            and previous[0] == fingerprint
            and now - previous[1] < _UNCHANGED_WRITE_INTERVAL_S
        ):
            return False
        _last_writes[secret_id] = (fingerprint, now)
        if len(_last_writes) > 10_000:
            _last_writes.clear()
        return True


def reset_write_cache() -> None:
    """Forget throttle state (tests)."""
    with _write_lock:
        _last_writes.clear()

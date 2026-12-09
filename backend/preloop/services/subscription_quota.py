"""Subscription quota windows observed on gateway responses.

Subscription logins (Claude Code, ChatGPT/Codex) answer every proxied request
with headers describing how much of each usage window the login has spent.
This module turns those headers into a provider-neutral list of windows the
console can show, and records the latest observation per provider seat.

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

from concurrent.futures import ThreadPoolExecutor
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Final, List, Mapping, Optional, Tuple
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from preloop.models.crud import provider_seat_quota, provider_subscription
from preloop.services.claude_profile import SeatProfile

logger = logging.getLogger(__name__)

SOURCE_GATEWAY_HEADERS: Final = "gateway_headers"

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

# Minimum gap between two stored observations for one seat when the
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
            tuple(sorted(self.details.items())),
            tuple(
                (
                    w["key"],
                    w.get("used_percent"),
                    (w.get("resets_at") or "")[:16],
                    w.get("status"),
                    w.get("window_minutes"),
                    w.get("scope_ref"),
                    w.get("at_limit"),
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
# Route aliases are hints for skipping work only. Every write resolves the live
# binding so moving a login cannot redirect a write to its former seat.
_last_writes: dict[str, tuple[tuple[Any, ...], float, datetime]] = {}
_route_seats: dict[tuple[Any, ...], tuple[str, float]] = {}
_pending_writes: dict[str, tuple[tuple[Any, ...], float, datetime]] = {}


def recently_recorded(
    route: tuple[Any, ...],
    fingerprint: tuple[Any, ...],
    observed_at: datetime,
    *,
    seat_id: str | None = None,
    reserve: bool = False,
) -> bool:
    """Suppress duplicate readings, including simultaneous writes on sibling routes."""
    now = time.monotonic()
    with _write_lock:
        if seat_id is None:
            alias = _route_seats.get(route)
            if alias is None or now - alias[1] >= _UNCHANGED_WRITE_INTERVAL_S:
                return False
            seat_id = alias[0]
        else:
            if len(_route_seats) >= 10_000:
                _route_seats.clear()
            _route_seats[route] = (seat_id, now)
        previous = _pending_writes.get(seat_id) or _last_writes.get(seat_id)
        duplicate = bool(
            previous
            and previous[0] == fingerprint
            and now - previous[1] < _UNCHANGED_WRITE_INTERVAL_S
            and (observed_at - previous[2]).total_seconds()
            < _UNCHANGED_WRITE_INTERVAL_S
        )
        if reserve and not duplicate:
            _pending_writes[seat_id] = (fingerprint, now, observed_at)
        return duplicate


def remember_write(
    seat_id: str,
    fingerprint: tuple[Any, ...],
    observed_at: datetime,
    routes: tuple[tuple[Any, ...], ...] = (),
) -> None:
    """Remember committed readings; an out-of-order arrival cannot mask a change."""
    with _write_lock:
        previous = _last_writes.get(seat_id)
        if previous is None or previous[2] <= observed_at:
            if len(_last_writes) >= 10_000:
                _last_writes.clear()
            now = time.monotonic()
            _last_writes[seat_id] = (fingerprint, now, observed_at)
            if len(_route_seats) + len(routes) >= 10_000:
                _route_seats.clear()
            for route in routes:
                _route_seats[route] = (seat_id, now)


def reset_write_cache() -> None:
    """Forget throttle state (tests)."""
    with _write_lock:
        _last_writes.clear()
        _route_seats.clear()
        _pending_writes.clear()


@dataclass(frozen=True)
class GatewayQuotaReading:
    """Scalar request facts safe to retain after the gateway returns."""

    account_id: UUID
    model_id: UUID | None
    user_id: UUID | None
    agent_name: str | None
    observed_at: datetime
    observation: QuotaObservation
    profile: SeatProfile | None
    secret_id: UUID | None
    secret_version: int | None

    @property
    def route(self) -> tuple[Any, ...]:
        """Identify the credential route without retaining any bearer material."""
        if self.profile:
            return (
                self.account_id,
                "anthropic",
                self.profile.organization_uuid,
                self.profile.account_uuid,
            )
        return (self.account_id, "login", self.secret_id, self.secret_version)

    def persist(self, db: Session) -> None:
        """Resolve the live binding and commit or roll back the whole reading."""
        reservation = None
        try:
            fingerprint = self.observation.fingerprint()
            if recently_recorded(self.route, fingerprint, self.observed_at):
                return
            siblings: list[tuple[UUID, int]] = []
            if self.profile:
                identity = provider_subscription.ProviderIdentity(
                    "anthropic",
                    self.profile.organization_uuid,
                    self.profile.account_uuid,
                    self.profile.email or None,
                    "provider_profile",
                    self.profile.plan_label,
                )
                seat = provider_subscription.attach_seat_identity(
                    db, self.account_id, identity
                )
                seat_id = seat.id
            elif self.secret_id:
                provider = (
                    "openai"
                    if self.observation.provider == "openai-codex"
                    else self.observation.provider
                )
                seat_id, siblings = provider_subscription.quota_seat_for_login(
                    db, self.account_id, self.secret_id, provider
                )
            else:
                return
            if recently_recorded(
                self.route,
                fingerprint,
                self.observed_at,
                seat_id=str(seat_id),
                reserve=True,
            ):
                return
            reservation = str(seat_id)
            accepted = provider_seat_quota.record(
                db,
                self.account_id,
                seat_id,
                self.observation.windows,
                SOURCE_GATEWAY_HEADERS,
                self.observed_at,
                status=self.observation.status,
                details=self.observation.details,
                model_id=self.model_id,
                user_id=self.user_id,
                agent_name=self.agent_name,
            )
            db.commit()
            if not accepted:
                return
            aliases = tuple(
                (self.account_id, "login", key, version) for key, version in siblings
            )
            remember_write(
                str(seat_id), fingerprint, self.observed_at, (self.route, *aliases)
            )
        except Exception as exc:
            logger.warning(
                "Could not record subscription quota: error_type=%s", type(exc).__name__
            )
            db.rollback()
        finally:
            if reservation is not None:
                with _write_lock:
                    pending = _pending_writes.get(reservation)
                    if (
                        pending
                        and pending[0] == fingerprint
                        and pending[2] == self.observed_at
                    ):
                        del _pending_writes[reservation]


_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="seat-quota")
_slots = threading.BoundedSemaphore(256)


def submit(bind: Engine, reading: GatewayQuotaReading) -> None:
    """Persist HTTP observations off the response path with bounded memory."""
    if recently_recorded(
        reading.route, reading.observation.fingerprint(), reading.observed_at
    ):
        return
    if not _slots.acquire(blocking=False):
        logger.debug("Skipping quota observation while the quota queue is full")
        return

    def write() -> None:
        try:
            with Session(bind) as db:
                reading.persist(db)
        finally:
            _slots.release()

    try:
        _executor.submit(write)
    except RuntimeError:
        _slots.release()
        raise

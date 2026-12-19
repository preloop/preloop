"""Public historical gateway facts, independent of today's model settings."""

import re
from typing import Any

from preloop.models.gateway_usage import GATEWAY_USAGE_PURPOSES
from preloop.schemas.openrouter import validate_provider_preferences
from preloop.services.model_route import _PUBLIC_HOSTS

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,199}")
_PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ./_\-]{0,199}")
_HOST = re.compile(r"[a-z0-9.:-]{1,253}")
_REQUEST_ID = re.compile(r"[0-9a-f]{32}")
_REFERENCE = re.compile(r"cred-[a-f0-9]{20}")


def _identifier(value: Any, pattern: re.Pattern[str] = _IDENTIFIER) -> str | None:
    """Reject diagnostics, credentials and URLs in legacy identifier fields."""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        return None
    if "://" in value or value.lower().startswith(("sk-", "bearer ", "ghp_", "glpat-")):
        return None
    return value


def gateway_request_id(value: Any) -> str | None:
    """Expose only canonical gateway correlation IDs."""
    return _identifier(value, _REQUEST_ID)


def public_credential_reference(value: Any) -> str | None:
    """Restrict persisted credential labels to non-secret display references."""
    return _identifier(value, _REFERENCE)


def _preferences(value: Any) -> dict[str, Any] | None:
    """Return bounded provider controls, never arbitrary extra parameters."""
    if not isinstance(value, dict):
        return None
    try:
        controls = validate_provider_preferences(value)
    except ValueError:
        return None
    if len(controls.get("quantizations", [])) > 64:
        return None
    for field in ("order", "only", "ignore"):
        providers = controls.get(field, [])
        if len(providers) > 64 or any(not _identifier(name) for name in providers):
            return None
    return controls


def public_request(row: dict[str, Any]) -> dict[str, Any]:
    """Separate what was requested, sent and reported by the provider."""
    snapshot = row["snapshot"]
    if not isinstance(snapshot, dict):
        snapshot = {}
    managed = snapshot.get("managed")
    managed = managed if type(managed) is bool else None
    host = _identifier(snapshot.get("host"), _HOST)
    attempt = row["gateway_attempt"]
    strict = snapshot.get("strict")
    count = row.get("transport_attempts")
    return {
        "id": row["id"],
        "gateway_request_id": gateway_request_id(row.get("gateway_request_id")),
        "transport_attempts": count
        if strict is True and type(count) is int and 0 <= count < 10**9
        else None,
        "timestamp": row["timestamp"],
        "purpose": row["purpose"]
        if row["purpose"] in GATEWAY_USAGE_PURPOSES
        else "gateway",
        "model_alias": _identifier(row["model_alias"]),
        "requested_model": _identifier(row["requested_model"]),
        "model": _identifier(row["model"]),
        "store": row.get("store") if type(row.get("store")) is bool else None,
        "provider": _identifier(row["provider_name"], _PROVIDER),
        "upstream_provider": _identifier(row["upstream_provider"], _PROVIDER),
        "upstream_request_id": _identifier(row["upstream_request_id"]),
        "status_code": row["status_code"],
        "is_retry": row["is_retry"],
        "gateway_attempt": attempt
        if type(attempt) is int and 0 < attempt < 10**9
        else None,
        "upstream_retries": row["upstream_retries"],
        "endpoint_host": host
        if managed is False or host in _PUBLIC_HOSTS.values()
        else None,
        "managed": managed,
        "credential_reference": public_credential_reference(
            snapshot.get("credential_ref")
        ),
        "strict": strict if type(strict) is bool else None,
        "preferences": _preferences(row["preferences"]) if managed is False else None,
    }

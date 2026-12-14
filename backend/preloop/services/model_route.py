"""Public, configuration-only model routing details. Never resolves credentials."""

import hashlib
import re
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from preloop.schemas.ai_model import ModelRoute
from preloop.schemas.openrouter import validate_provider_preferences
from preloop.services.litellm_routing import is_openrouter_model, to_litellm_model

_PUBLIC_HOSTS = {
    "openrouter": "openrouter.ai",
    "deepseek": "api.deepseek.com",
    "openai": "api.openai.com",
    "anthropic": "api.anthropic.com",
    "google": "generativelanguage.googleapis.com",
    "gemini": "generativelanguage.googleapis.com",
}


def credential_reference(secret_id: object) -> str | None:
    """Derive a stable display label from a credential row UUID, never key material."""
    if not isinstance(secret_id, (UUID, str)):
        return None
    try:
        identifier = UUID(str(secret_id))
    except ValueError:
        return None
    digest = hashlib.sha256(b"preloop:model-credential:v1:" + identifier.bytes)
    return "cred-" + digest.hexdigest()[:20]


def route_host(model: Any) -> str | None:
    """Return only the configured HTTP host or a known public provider default."""
    endpoint = getattr(model, "api_endpoint", None)
    if not endpoint:
        provider = str(getattr(model, "provider_name", "")).strip().lower()
        return _PUBLIC_HOSTS.get(provider)
    if not isinstance(endpoint, str) or "\\" in endpoint:
        return None
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not host:
            return None
        if not re.fullmatch(r"[a-z0-9.:-]+", host) or parsed.port == 0:
            return None
    except ValueError:
        return None
    if (
        getattr(model, "account_id", None) is None
        and host not in _PUBLIC_HOSTS.values()
    ):
        return None
    return host


def model_route(model: Any) -> ModelRoute:
    """Describe the configured request without exposing operator routing policy."""
    managed = model.account_id is None
    reference = credential_reference(getattr(model, "credentials_secret_id", None))
    openrouter = is_openrouter_model(model)
    preferences = None
    if openrouter and not managed:
        params = getattr(model, "model_parameters", None) or {}
        if isinstance(params, dict):
            try:
                preferences = validate_provider_preferences(params.get("provider", {}))
            except ValueError:
                # A legacy, unsupported policy is unknown, not an empty policy.
                pass
    return ModelRoute(
        requested_model=to_litellm_model(model).partition("/")[2]
        if openrouter
        else model.model_identifier,
        credential_source="managed"
        if managed
        else "account"
        if reference
        else "ambient"
        if getattr(model, "uses_ambient_credentials", False)
        else "missing",
        credential_reference=reference,
        endpoint_host=route_host(model),
        openrouter=openrouter,
        openrouter_preferences=preferences,
    )

"""Resolve model runtime settings for agents and gateway routing."""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any, Dict, Optional
from urllib.parse import urlsplit, urlunsplit

from preloop.models.models.ai_model import AIModel
from preloop.services.model_api_protocol import model_api_protocol
from preloop.services.secret_service import get_secret_service
from preloop.services.service_roles import ALL_ROLES


DEFAULT_GATEWAY_PROVIDER = "preloop"
DEFAULT_GATEWAY_TRANSPORT_MODE = "preloop_gateway"
DEFAULT_GATEWAY_URL = "http://host.docker.internal:8000/openai/v1"
API_SERVICE_HOST_SUFFIX = "-api"
GATEWAY_SERVICE_HOST_SUFFIX = "-gateway"
GATEWAY_API_PATHS = {
    "openai": "/openai/v1",
    "anthropic": "/anthropic/v1",
    "gemini": "/gemini/v1beta",
}


@dataclass
class ResolvedModelRuntime:
    """Resolved runtime configuration for model access."""

    model_identifier: Optional[str]
    model_provider: Optional[str]
    model_endpoint: Optional[str]
    model_api_key: Optional[str]
    model_api_key_backend: Optional[str]
    model_auth_type: Optional[str]
    model_auth_payload: Optional[Dict[str, Any]]
    model_parameters: Optional[Dict[str, Any]]
    model_transport_mode: str
    model_gateway_enabled: bool
    model_gateway_url: Optional[str]
    model_gateway_model_alias: Optional[str]
    model_gateway_provider: Optional[str]

    model_api_protocol: str = "chat_completions"
    #: The model row's own identifier and provider. A gateway run names the
    #: model by its alias and the gateway adapter; these keep the row's
    #: identity for lookups keyed by it, such as the context-window catalog.
    model_upstream_identifier: Optional[str] = None
    model_upstream_provider: Optional[str] = None

    def to_execution_context(
        self, gateway_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """Convert the resolved runtime to execution-context fields."""
        return {
            "model_identifier": self.model_identifier,
            "model_api_protocol": self.model_api_protocol,
            "model_provider": self.model_provider,
            "model_endpoint": self.model_endpoint,
            "model_api_key": self.model_api_key,
            "model_api_key_backend": self.model_api_key_backend,
            "model_auth_type": self.model_auth_type,
            "model_auth_payload": self.model_auth_payload,
            "model_parameters": self.model_parameters,
            "model_transport_mode": self.model_transport_mode,
            "model_gateway_enabled": self.model_gateway_enabled,
            "model_gateway_url": self.model_gateway_url,
            "model_gateway_token": gateway_token,
            "model_gateway_model_alias": self.model_gateway_model_alias,
            "model_gateway_provider": self.model_gateway_provider,
            "model_upstream_identifier": self.model_upstream_identifier,
            "model_upstream_provider": self.model_upstream_provider,
        }


def _build_default_gateway_alias(ai_model: AIModel) -> str:
    provider = (ai_model.provider_name or "openai").strip().lower()
    model_identifier = (ai_model.model_identifier or "").strip()
    return f"{provider}/{model_identifier}" if model_identifier else provider


def _get_gateway_config(ai_model: AIModel) -> Dict[str, Any]:
    meta_data = ai_model.meta_data or {}
    gateway_config = meta_data.get("gateway") if isinstance(meta_data, dict) else None
    return gateway_config if isinstance(gateway_config, dict) else {}


def effective_gateway_alias(ai_model: AIModel) -> Optional[str]:
    """Return the single alias a gateway-enabled model answers to.

    This is the value alias-uniqueness is enforced against: the configured
    ``meta_data.gateway.model_alias`` when set, otherwise the default
    ``provider/model_identifier`` spelling. ``None`` for models that are not
    gateway-enabled (they cannot collide because they are never resolved).
    """
    gateway_config = _get_gateway_config(ai_model)
    if not gateway_config.get("enabled"):
        return None
    return configured_or_default_alias(ai_model)


def previous_gateway_aliases(ai_model: AIModel) -> list[str]:
    """Return the names a renamed model still answers to, oldest use included.

    ``meta_data.gateway.previous_aliases`` holds them. They keep existing
    clients, budgets and allowlists working after a rename and are never shown
    as the model's name. The current alias is left out, and anything that is
    not a non-empty string is ignored. Empty for a model that is not
    gateway-enabled.
    """
    if effective_gateway_alias(ai_model) is None:
        return []
    return renamed_from(ai_model)


def renamed_from(ai_model: AIModel) -> list[str]:
    """Return the stored previous aliases, also for a model that is turned off.

    Usage history outlives the gateway switch, so readers of past usage use
    this and routing uses :func:`previous_gateway_aliases`.
    """
    stored = _get_gateway_config(ai_model).get("previous_aliases")
    if not isinstance(stored, list):
        return []
    current = configured_or_default_alias(ai_model)
    names = (name.strip() for name in stored if isinstance(name, str))
    return list(dict.fromkeys(name for name in names if name and name != current))


def configured_or_default_alias(ai_model: AIModel) -> str:
    """Return the model's current alias, whether or not its gateway is on."""
    configured = _get_gateway_config(ai_model).get("model_alias")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return _build_default_gateway_alias(ai_model)


def is_agent_managed_model(ai_model: AIModel) -> bool:
    """True when the model row was imported/managed by agent tooling.

    Agent onboarding (``preloop agents onboard``) and gateway autoregistration
    stamp ``meta_data.managed_by``; explicitly user-created models never carry
    it. Collision handling prefers user-created rows over these imports.
    """
    meta_data = ai_model.meta_data if isinstance(ai_model.meta_data, dict) else {}
    return bool(str(meta_data.get("managed_by") or "").strip())


def gateway_url_for_api(gateway_url: Optional[str], api: str) -> Optional[str]:
    """Return the sibling gateway URL for the requested client API shape."""
    if not gateway_url:
        return gateway_url

    api_path = GATEWAY_API_PATHS.get(api)
    if not api_path:
        raise ValueError(f"Unsupported gateway API: {api}")

    parsed = urlsplit(gateway_url.rstrip("/"))
    current_path = parsed.path.rstrip("/")
    base_path = current_path
    for known_path in GATEWAY_API_PATHS.values():
        if current_path.endswith(known_path):
            base_path = current_path[: -len(known_path)].rstrip("/")
            break

    return urlunsplit(parsed._replace(path=f"{base_path}{api_path}"))


def _gateway_sibling_endpoint(api_service_endpoint: str) -> str:
    """Return the gateway Service endpoint that sits beside an API Service.

    The chart names the two Services ``<release>-api`` and
    ``<release>-gateway``, so the gateway is reachable by swapping the
    hostname's trailing ``-api``. An endpoint that does not follow that
    convention is returned unchanged: guessing further would only trade one
    wrong host for another.
    """
    parsed = urlsplit(api_service_endpoint)
    host, separator, port = parsed.netloc.partition(":")
    if not host.endswith(API_SERVICE_HOST_SUFFIX):
        return api_service_endpoint

    gateway_host = host[: -len(API_SERVICE_HOST_SUFFIX)] + GATEWAY_SERVICE_HOST_SUFFIX
    return urlunsplit(parsed._replace(netloc=f"{gateway_host}{separator}{port}"))


def default_model_gateway_url() -> str:
    """Resolve the default gateway URL for the current runtime environment.

    Precedence, highest first:

    1. ``PRELOOP_EXECUTION_GATEWAY_URL`` - the endpoint reachable from the
       dedicated execution cluster.
    2. ``PRELOOP_MODEL_GATEWAY_URL`` - an explicit URL for every environment.
    3. ``PRELOOP_MODEL_GATEWAY_URL_K8S`` - the in-cluster URL; the chart sets
       it on the API and worker pods to the gateway Service.
    4. Under Kubernetes, ``PRELOOP_API_SERVICE_HTTP_ENDPOINT`` with
       ``/openai/v1`` appended. A split deployment runs the API pods with
       ``PRELOOP_SERVICE_ROLE=api``, and those pods never mount the gateway
       routes, so the API Service would answer 404 for them: the sibling
       ``-gateway`` Service is used instead. Only an explicit
       ``PRELOOP_SERVICE_ROLE=all`` (one process serving both surfaces) keeps
       the API Service as the gateway host.
    5. ``DEFAULT_GATEWAY_URL`` - the compose/single-node host default.

    Returns:
        The base URL agents and execution contexts should call for OpenAI
        shaped gateway traffic.
    """
    configured_url = os.getenv("PRELOOP_EXECUTION_GATEWAY_URL") or os.getenv(
        "PRELOOP_MODEL_GATEWAY_URL"
    )
    if configured_url:
        return configured_url

    configured_k8s_url = os.getenv("PRELOOP_MODEL_GATEWAY_URL_K8S")
    if configured_k8s_url:
        return configured_k8s_url

    if os.getenv("KUBERNETES_SERVICE_HOST"):
        api_service_endpoint = os.getenv("PRELOOP_API_SERVICE_HTTP_ENDPOINT")
        if api_service_endpoint:
            # Workers leave PRELOOP_SERVICE_ROLE unset, so "unset" cannot be
            # read as "this deployment is combined"; only the explicit
            # all-in-one role is.
            combined_role = (
                os.getenv("PRELOOP_SERVICE_ROLE", "").strip().lower() == ALL_ROLES
            )
            gateway_endpoint = (
                api_service_endpoint
                if combined_role
                else _gateway_sibling_endpoint(api_service_endpoint)
            )
            return (
                gateway_url_for_api(gateway_endpoint, "openai") or DEFAULT_GATEWAY_URL
            )

    return DEFAULT_GATEWAY_URL


def _resolve_direct_ai_model_runtime(ai_model: AIModel) -> ResolvedModelRuntime:
    """Resolve direct-provider runtime settings for an AI model."""
    resolved_credentials = get_secret_service().resolve_ai_model_credentials(ai_model)
    return ResolvedModelRuntime(
        model_identifier=ai_model.model_identifier,
        model_api_protocol=model_api_protocol(ai_model),
        model_provider=ai_model.provider_name,
        model_endpoint=ai_model.api_endpoint,
        model_api_key=(
            resolved_credentials.value
            if resolved_credentials
            and resolved_credentials.credential_type == "api_key"
            else None
        ),
        model_api_key_backend=(
            resolved_credentials.backend_type if resolved_credentials else None
        ),
        model_auth_type=(
            resolved_credentials.credential_type if resolved_credentials else None
        ),
        model_auth_payload=resolved_credentials.payload
        if resolved_credentials
        else None,
        model_parameters=ai_model.model_parameters,
        model_transport_mode="direct_provider",
        model_gateway_enabled=False,
        model_gateway_url=None,
        model_gateway_model_alias=None,
        model_gateway_provider=None,
        model_upstream_identifier=ai_model.model_identifier,
        model_upstream_provider=ai_model.provider_name,
    )


def gateway_model_alias_candidates(ai_model: AIModel) -> set[str]:
    """Return every alias spelling that addresses one model on the gateway.

    The gateway's model resolver accepts both a model's canonical alias
    (``anthropic/claude-opus-4-1``) and its bare provider-suffix form
    (``claude-opus-4-1``), and it keeps accepting the names a renamed model had
    before. Governance decisions must therefore treat all of those spellings as
    one model rather than as distinct policy keys.

    Args:
        ai_model: The already-resolved model to describe.

    Returns:
        The spellings that resolve to ``ai_model``; empty only for a model
        that carries no identifier and no configured alias.
    """
    candidates: set[str] = set()
    gateway_config = _get_gateway_config(ai_model)

    if gateway_config.get("enabled"):
        # Only resolve the full runtime for gateway models: the direct-provider
        # branch resolves secrets, which the budget preflight must not trigger.
        runtime_alias = resolve_ai_model_runtime(ai_model).model_gateway_model_alias
        if runtime_alias:
            candidates.add(runtime_alias.strip())

    configured_alias = gateway_config.get("model_alias")
    if isinstance(configured_alias, str) and configured_alias.strip():
        candidates.add(configured_alias.strip())
    candidates.update(previous_gateway_aliases(ai_model))

    model_identifier = (ai_model.model_identifier or "").strip()
    if model_identifier:
        candidates.add(model_identifier)
        candidates.add(_build_default_gateway_alias(ai_model))

    # The resolver's suffix match means a prefixed alias is also reachable by
    # its bare tail, so both halves name the same model.
    for alias in list(candidates):
        _, separator, tail = alias.partition("/")
        if separator and tail.strip():
            candidates.add(tail.strip())

    return {candidate for candidate in candidates if candidate}


def resolve_ai_model_runtime(
    ai_model: AIModel, *, allow_gateway: bool = True
) -> ResolvedModelRuntime:
    """Resolve the runtime configuration for an AI model."""
    gateway_config = _get_gateway_config(ai_model)
    gateway_enabled = bool(gateway_config.get("enabled")) and allow_gateway
    model_parameters = ai_model.model_parameters

    if gateway_enabled:
        gateway_url = gateway_config.get("url") or default_model_gateway_url()
        # effective_gateway_alias is the single definition of the alias a
        # binding answers to (it strips whitespace); using it here keeps
        # runtime resolution in agreement with write-time uniqueness
        # validation and the collision audit. The fallback is defensive:
        # inside this branch the gateway is enabled, so the helper cannot
        # return None.
        gateway_model_alias = effective_gateway_alias(
            ai_model
        ) or _build_default_gateway_alias(ai_model)
        gateway_provider = (
            gateway_config.get("provider_adapter") or DEFAULT_GATEWAY_PROVIDER
        )

        return ResolvedModelRuntime(
            model_identifier=gateway_model_alias,
            model_api_protocol=model_api_protocol(ai_model),
            model_provider=gateway_provider,
            model_endpoint=gateway_url,
            model_api_key=None,
            model_api_key_backend=None,
            model_auth_type=None,
            model_auth_payload=None,
            model_parameters=model_parameters,
            model_transport_mode=gateway_config.get("transport_mode")
            or DEFAULT_GATEWAY_TRANSPORT_MODE,
            model_gateway_enabled=True,
            model_gateway_url=gateway_url,
            model_gateway_model_alias=gateway_model_alias,
            model_gateway_provider=gateway_provider,
            model_upstream_identifier=ai_model.model_identifier,
            model_upstream_provider=ai_model.provider_name,
        )

    return _resolve_direct_ai_model_runtime(ai_model)

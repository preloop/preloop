"""Shared litellm model-string routing for AIModel rows.

Every service that hands an ``AIModel`` to litellm must build the
``provider/model`` string the same way — this module is the single
implementation (the gateway, policy generation, approval summaries, and
session-explorer analysis previously carried divergent copies).

Resolution order:

1. An OpenRouter ``api_endpoint`` (or the ``openrouter`` provider) routes via
   litellm's OpenRouter adapter, keeping the vendor-prefixed upstream id
   intact (``openrouter/deepseek/deepseek-v4-flash-0731`` is sent upstream as
   ``deepseek/deepseek-v4-flash-0731``).
2. An explicit OpenAI-compatible provider with its own ``api_endpoint``
   dispatches via litellm's generic OpenAI-compatible adapter, with the
   stored identifier forwarded verbatim.
3. An identifier that already carries a routable prefix (``azure/gpt-5.4``)
   passes through untouched when the prefix agrees with the model's
   ``provider_name``, or when the provider is generic (``openai``,
   ``openai-compatible``, ``custom``).  When a SPECIFIC provider like
   ``moonshot`` disagrees with the embedded prefix (e.g. a stale
   ``nvidia_nim/`` left over from a provider edit), the prefix is stripped
   and the provider-based rules below take over.
4. The local prefix map translates Preloop provider names to litellm ones
   (``google`` -> ``gemini``, ``qwen`` -> ``openai``).
5. Providers litellm routes natively (``mistral``, ``groq``, ...) pass
   through by name.
6. Unknown provider names with their own endpoint — arbitrary
   OpenAI-compatible providers imported from agent configs, e.g. Hermes
   ``model.provider: custom`` entries like ``kimi-for-coding`` — dispatch via
   litellm's generic OpenAI-compatible adapter (``openai/<model>``); callers
   pass the model's ``api_endpoint`` as ``api_base``. litellm rejects unknown
   prefixes outright ("LLM Provider NOT provided") even when ``api_base`` is
   set, so the name must not be forwarded verbatim.
   ``kimi-for-coding`` has one public address, used when none is stored.
7. A ``litellm`` provider name is not a vendor. With an endpoint the name is
   forwarded whole to that proxy; without one, ``openrouter/vendor/model``
   routes by its own prefix, as it does for the LiteLLM SDK.
8. Unknown provider names without an endpoint keep the name so the litellm
   error stays attributable instead of silently hitting api.openai.com.

Rules 1 and 2 exist because the vendor prefix inside a model id is not a
routing instruction: ``deepseek/deepseek-v4-flash-0731`` on
``https://openrouter.ai/api/v1`` is an OpenRouter model id, not a request to
call api.deepseek.com. Inferring the provider from that prefix (rule 3) ahead
of the stored provider/endpoint sent live traffic to the wrong vendor with a
truncated model id (issue #172).
"""

import os
from functools import lru_cache
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import litellm

from preloop.models.models.ai_model import AIModel
from preloop.services.tls_verify import ssl_verify_setting
from preloop.services.upstream_identity import (
    USER_AGENT_HEADER,
    preloop_user_agent,
)

# Providers LiteLLM does not know that serve an OpenAI-compatible API at one
# public address. Agents name them without repeating the address (Hermes says
# ``kimi-coding``, OpenCode ``kimi-for-coding``), so a stored model may lack it.
PUBLIC_PROVIDER_ENDPOINTS: Dict[str, str] = {
    "kimi-for-coding": "https://api.kimi.com/coding/v1",
    "kimi-coding": "https://api.kimi.com/coding/v1",
}

# A LiteLLM proxy (or its SDK naming) is not a model vendor: everything after
# the name is LiteLLM's own ``provider/model`` string.
LITELLM_PROXY_PROVIDERS = frozenset({"litellm", "litellm_proxy", "litellm-proxy"})

BEDROCK_PROVIDERS = frozenset({"bedrock", "amazon-bedrock", "aws"})

# Vendor heads on Claude Code / OpenClaw slash ids that Bedrock stores as a
# dotted prefix (``anthropic/claude-sonnet-4-5`` -> ``anthropic.claude-sonnet-4-5``).
BEDROCK_MODEL_VENDORS = frozenset(
    {"anthropic", "amazon", "meta", "mistral", "cohere", "ai21", "stability"}
)

PROVIDER_PREFIX: Dict[str, str] = {
    "openai": "openai",
    "openai-codex": "openai",
    "anthropic": "anthropic",
    "google": "gemini",
    "gemini": "gemini",
    "bedrock": "bedrock",
    "amazon-bedrock": "bedrock",
    "qwen": "openai",
    "deepseek": "deepseek",
    "mistral": "mistral",
    # moonshot and zai match their litellm provider names, so they would
    # also resolve through known_litellm_providers(); pinned here so routing
    # and pricing-candidate generation do not depend on litellm's provider
    # list contents across versions.
    "moonshot": "moonshot",
    "zai": "zai",
    "openrouter": "openrouter",
    "azure": "azure",
    "aws": "bedrock",
    "vertex": "vertex_ai",
    "vertex_ai": "vertex_ai",
}


# Provider names that mean "an OpenAI-compatible endpoint I configured myself".
# For these the stored ``api_endpoint`` is the routing authority, never the
# vendor prefix inside the model id.
OPENAI_COMPATIBLE_PROVIDERS = frozenset({"openai-compatible", "custom"})

# Hosts served by OpenRouter. Matched on the endpoint host, not a substring of
# the whole URL, so "https://evil.test/?x=openrouter.ai" is not treated as
# OpenRouter.
OPENROUTER_HOSTS = frozenset({"openrouter.ai"})

OPENROUTER_PREFIX = "openrouter/"

# LiteLLM's HTTP client defaults User-Agent to ``litellm/{version}`` (overridable
# via ``LITELLM_USER_AGENT``). Its OpenRouter adapter also defaults
# ``HTTP-Referer`` / ``X-Title`` to ``https://litellm.ai`` / ``liteLLM``
# (``OR_SITE_URL`` / ``OR_APP_NAME``). Provider dashboards attribute traffic
# from those headers, so Preloop must replace them on every completion.
PRELOOP_APP_NAME = "Preloop"
PRELOOP_SITE_URL = "https://preloop.ai"
OPENROUTER_APP_NAME = PRELOOP_APP_NAME
OPENROUTER_SITE_URL = PRELOOP_SITE_URL


def preloop_client_headers() -> Dict[str, str]:
    """LiteLLM-default client headers replaced on every upstream."""
    return {USER_AGENT_HEADER: preloop_user_agent()}


def openrouter_app_headers() -> Dict[str, str]:
    """OpenRouter app-attribution headers (HTTP-Referer / X-Title)."""
    return {
        "HTTP-Referer": PRELOOP_SITE_URL,
        "X-Title": PRELOOP_APP_NAME,
    }


def is_openrouter_model(ai_model: Any) -> bool:
    """Whether this model's traffic terminates at OpenRouter.

    True for the explicit ``openrouter`` provider and for any model whose
    ``api_endpoint`` points at openrouter.ai (e.g. an ``openai-compatible``
    provider with an OpenRouter base URL). Mirrors the routing decision in
    :func:`to_litellm_model`.
    """
    provider = (getattr(ai_model, "provider_name", None) or "").strip().lower()
    if provider == "openrouter":
        return True
    return is_openrouter_endpoint(getattr(ai_model, "api_endpoint", None))


def apply_preloop_client_headers(
    kwargs: Dict[str, Any], ai_model: Any = None
) -> Dict[str, Any]:
    """Replace LiteLLM client branding on every completion kwargs dict.

    User-Agent is always Preloop (not gated on OpenRouter). OpenRouter
    attribution headers are added when the request terminates there.
    Merges into existing ``extra_headers`` so provider-specific headers
    (Claude Code OAuth betas, etc.) are kept.
    """
    extra = dict(kwargs.get("extra_headers") or {})
    extra.update(preloop_client_headers())
    if ai_model is not None and is_openrouter_model(ai_model):
        extra.update(openrouter_app_headers())
    kwargs["extra_headers"] = extra
    # Honor SSL_CERT_FILE / REQUESTS_CA_BUNDLE / PRELOOP_SSL_VERIFY only
    # for custom OpenAI-compatible upstreams. httpx treats a verify path
    # as the sole trust store, so applying a private-CA-only bundle to
    # public OpenAI/Anthropic/OpenRouter would break those completions.
    if "ssl_verify" not in kwargs and _ssl_verify_applies_to_upstream(ai_model, kwargs):
        verify = ssl_verify_setting()
        if verify is not None:
            kwargs["ssl_verify"] = verify
    return kwargs


def _ssl_verify_applies_to_upstream(ai_model: Any, kwargs: Dict[str, Any]) -> bool:
    """True when this completion targets a custom api_base / compatible provider.

    Known-public endpoints (OpenRouter) keep the default trust store even
    when stored as ``openai-compatible`` or ``custom``.
    """
    if ai_model is not None and is_openrouter_model(ai_model):
        return False
    api_base = kwargs.get("api_base")
    if isinstance(api_base, str) and api_base.strip():
        return not is_openrouter_endpoint(api_base)
    if ai_model is None:
        return False
    provider = (getattr(ai_model, "provider_name", None) or "").strip().lower()
    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        return True
    endpoint = getattr(ai_model, "api_endpoint", None)
    return bool(isinstance(endpoint, str) and endpoint.strip())


@lru_cache(maxsize=1)
def ensure_preloop_client_identity() -> None:
    """Fill LiteLLM env defaults once so new HTTP clients are not ``litellm/...``.

    ``LITELLM_USER_AGENT`` is the supported override for the default
    ``User-Agent: litellm/{version}`` header baked into LiteLLM's httpx
    client. ``OR_SITE_URL`` / ``OR_APP_NAME`` override the OpenRouter
    adapter's ``liteLLM`` attribution. Does not clobber an operator-set
    value.

    Call this at process startup, not per request. Cached so later calls
    are a no-op. LiteLLM caches httpx clients, so an env change after the
    first client is created is also a no-op.
    ``apply_preloop_client_headers`` is the source of truth for branding
    on every completion.
    """
    if "LITELLM_USER_AGENT" not in os.environ:
        os.environ["LITELLM_USER_AGENT"] = preloop_user_agent()
    os.environ.setdefault("OR_SITE_URL", OPENROUTER_SITE_URL)
    os.environ.setdefault("OR_APP_NAME", OPENROUTER_APP_NAME)


@lru_cache(maxsize=1)
def known_litellm_providers() -> frozenset:
    """Provider names litellm can route natively (mistral, groq, ...)."""
    try:
        return frozenset(
            str(getattr(entry, "value", entry)) for entry in litellm.provider_list
        )
    except Exception:  # pragma: no cover - defensive against litellm changes
        return frozenset()


def endpoint_host(endpoint: Optional[str]) -> str:
    """Return the lowercase hostname of an endpoint URL, or "" if unparseable."""
    if not isinstance(endpoint, str):
        return ""
    raw = endpoint.strip()
    if not raw:
        return ""
    if "//" not in raw:
        # Tolerate host-only endpoints such as "openrouter.ai/api/v1".
        raw = f"//{raw}"
    try:
        return (urlsplit(raw).hostname or "").lower()
    except ValueError:  # pragma: no cover - malformed URLs (bad IPv6 literal)
        return ""


def is_openrouter_endpoint(endpoint: Optional[str]) -> bool:
    """Whether an api_endpoint points at OpenRouter."""
    host = endpoint_host(endpoint)
    if not host:
        return False
    return any(
        host == known or host.endswith(f".{known}") for known in OPENROUTER_HOSTS
    )


def _openrouter_model(identifier: str) -> str:
    """Build the litellm string for an identifier that is an OpenRouter model id.

    litellm strips the ``openrouter/`` prefix before calling upstream, so the
    prefix has to be added on top of the id OpenRouter itself expects:

    * ``deepseek/deepseek-v4-flash-0731`` -> ``openrouter/deepseek/...``
    * ``openrouter/auto-beta`` (the Auto Router lives in OpenRouter's own
      first-party namespace) -> ``openrouter/openrouter/auto-beta``

    An identifier of the form ``openrouter/<vendor>/<model>`` is the manual
    workaround people applied before this fix, where the prefix is a routing
    hint rather than part of the upstream id. It is already the correct
    litellm string, so it passes through unchanged.
    """
    if identifier.startswith(OPENROUTER_PREFIX):
        remainder = identifier[len(OPENROUTER_PREFIX) :]
        if "/" in remainder:
            return identifier
    return f"{OPENROUTER_PREFIX}{identifier}"


def strip_claude_context_window_suffix(identifier: str) -> str:
    """Drop a trailing Claude Code context-window marker such as ``[1m]``.

    Same rule as ``OpenAIGatewayService._strip_claude_variant_marker``: any
    trailing ``[...]`` is a client variant, not part of the upstream id.
    Keep these copies in lockstep; Claude Code today only emits ``[1m]``.
    """
    trimmed = (identifier or "").strip()
    open_idx = trimmed.rfind("[")
    if open_idx > 0 and trimmed.endswith("]"):
        base = trimmed[:open_idx].strip()
        if base:
            return base
    return trimmed


def bedrock_litellm_model(identifier: str) -> str:
    """Build LiteLLM's Bedrock Converse model string.

    Claude 4.x inference profiles (``us.anthropic.claude-sonnet-4-5-...``)
    and application-inference-profile ARNs fail LiteLLM's Invoke parser with
    ``Unknown provider=None``. Converse accepts those ids. An explicit
    ``bedrock/invoke/...`` identifier is preserved. Slash-form vendor names
    such as ``anthropic/claude-sonnet-4-5`` are rewritten to the dotted
    Bedrock id ``anthropic.claude-sonnet-4-5``. Dated inference profiles
    still require re-onboarding when only a family alias was stored.
    """
    ident = strip_claude_context_window_suffix((identifier or "").strip())
    lower = ident.lower()
    if lower.startswith("arn:aws:bedrock:"):
        return f"bedrock/converse/{ident}"

    explicit_route = ""
    for prefix, route in (
        ("bedrock/converse/", "converse"),
        ("bedrock/invoke/", "invoke"),
        ("bedrock/", ""),
        ("amazon-bedrock/", ""),
        ("aws/", ""),
    ):
        if lower.startswith(prefix):
            ident = ident[len(prefix) :]
            explicit_route = route
            lower = ident.lower()
            break

    if "/" in ident and not lower.startswith("arn:"):
        head, rest = ident.split("/", 1)
        head_lower = head.lower()
        if head_lower == "converse":
            explicit_route = "converse"
            ident = rest
        elif head_lower == "invoke":
            explicit_route = "invoke"
            ident = rest
        elif head_lower in BEDROCK_MODEL_VENDORS:
            # Claude Code slash names (``anthropic/claude-sonnet-4-5``) become
            # Bedrock dotted ids (``anthropic.claude-sonnet-4-5``). A bare
            # remainder is not a catalog id.
            ident = f"{head_lower}.{rest}"
        elif head_lower in known_litellm_providers() or head_lower in set(
            PROVIDER_PREFIX.values()
        ):
            ident = rest

    route = explicit_route or "converse"
    return f"bedrock/{route}/{ident}"


def _litellm_named_model(provider: str, identifier: str, *, has_endpoint: bool) -> str:
    """Build the litellm string for a model that is already named LiteLLM's way.

    With an endpoint the proxy resolves the name, so it is forwarded whole.
    Without one the name itself says where to go
    (``openrouter/vendor/model``), as it does for the LiteLLM SDK.
    """
    head, _, rest = identifier.partition("/")
    if rest and head.lower() in LITELLM_PROXY_PROVIDERS:
        identifier = rest
    if has_endpoint:
        return f"openai/{identifier}"
    head = identifier.partition("/")[0].lower()
    if "/" in identifier and (
        head in known_litellm_providers() or head in set(PROVIDER_PREFIX.values())
    ):
        return identifier
    return f"{provider}/{identifier}"


def to_litellm_model(ai_model: AIModel) -> str:
    """Build the litellm model string for an AI model row."""
    provider = (ai_model.provider_name or "openai").strip().lower()
    identifier = (ai_model.model_identifier or "").strip()
    endpoint = getattr(ai_model, "api_endpoint", None)

    if provider in BEDROCK_PROVIDERS:
        return bedrock_litellm_model(identifier)

    # The user's explicit provider/endpoint choice outranks any vendor prefix
    # inside the model id (issue #172).
    if provider == "openrouter" or is_openrouter_endpoint(endpoint):
        return _openrouter_model(identifier)

    if provider in LITELLM_PROXY_PROVIDERS:
        return _litellm_named_model(provider, identifier, has_endpoint=bool(endpoint))

    if provider in OPENAI_COMPATIBLE_PROVIDERS and endpoint:
        return f"openai/{identifier}"

    if "/" in identifier:
        head = identifier.split("/", 1)[0].strip().lower()
        if head in known_litellm_providers() or head in set(PROVIDER_PREFIX.values()):
            # Honour the embedded prefix when it agrees with the model's
            # provider_name, or when the provider is generic/default
            # (``openai``, ``openai-compatible``, ``custom``).  Generic
            # providers mean "route however the identifier/endpoint says",
            # so the embedded prefix IS the routing instruction.
            #
            # When a SPECIFIC provider (e.g. ``moonshot``) disagrees with
            # the embedded prefix (e.g. ``nvidia_nim/kimi-k3``), the admin
            # edited the provider and the prefix is stale -- strip it and
            # fall through to the provider-based rules below.
            mapped = PROVIDER_PREFIX.get(provider, provider)
            if head == provider or head == mapped:
                return identifier
            # Generic / default providers: the identifier prefix is the
            # routing truth, not a stale leftover.
            if provider in OPENAI_COMPATIBLE_PROVIDERS or provider == "openai":
                return identifier
            # Specific provider disagrees with embedded prefix -- strip it.
            identifier = identifier.split("/", 1)[1].strip()

    prefix = PROVIDER_PREFIX.get(provider)
    if prefix is None:
        if provider in known_litellm_providers():
            prefix = provider
        elif model_api_base(ai_model):
            prefix = "openai"
            if identifier.lower().startswith(f"{provider}/"):
                identifier = identifier[len(provider) + 1 :]
        else:
            prefix = provider
    return f"{prefix}/{identifier}"


def model_api_base(ai_model: Any) -> Optional[str]:
    """Use the configured base, or the provider's one public address.

    Qwen uses LiteLLM's OpenAI-compatible adapter, which otherwise defaults
    to OpenAI when the optional stored endpoint is absent.
    """
    endpoint = getattr(ai_model, "api_endpoint", None)
    provider = str(getattr(ai_model, "provider_name", "") or "").strip().lower()
    if not endpoint and provider in PUBLIC_PROVIDER_ENDPOINTS:
        return PUBLIC_PROVIDER_ENDPOINTS[provider]
    if provider == "qwen":
        from preloop.services.ai_model_provider import QWEN_DEFAULT_BASE_URL

        return (endpoint or "").strip() or QWEN_DEFAULT_BASE_URL
    return endpoint

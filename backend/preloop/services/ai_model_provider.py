"""Service for fetching available models from AI providers.

Every provider lists live when credentials (and an endpoint where required)
are present. There is no bundled picker catalog: a failed or impossible live
attempt returns an empty list with provenance. ``source`` is ``live`` when
the provider's own listing endpoint answered, ``fallback`` when the list is
empty, with a short machine-readable ``error`` reason. The reason is drawn
from a fixed vocabulary and never contains raw exception text, which can
carry endpoint URLs and key material (2026-08-04 key-leak incident).
"""

import asyncio
import ipaddress
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlsplit

from preloop.services.tls_verify import ssl_verify_setting

logger = logging.getLogger(__name__)

ModelKind = Literal["llm", "stt", "tts"]


class ProviderAuthError(ValueError):
    """The provider rejected the caller's API key.

    Subclasses ValueError so existing callers that catch ValueError keep
    working; the endpoint layer maps this to HTTP 401.
    """


class ProviderValidationError(ValueError):
    """The request was invalid before any provider was contacted.

    Covers bad model_kind values and rejected discovery endpoints (including
    SSRF blocks). Subclasses ValueError so existing callers that catch
    ValueError keep working; the endpoint layer maps this to HTTP 400.
    """


# Upper bound, in seconds, on any single live model-listing HTTP call so a
# hung provider endpoint cannot stall the discovery request indefinitely.
MODEL_DISCOVERY_TIMEOUT_SECONDS = 15.0

# Provider names that mean "an OpenAI-compatible endpoint the user configured".
# These have no fixed catalog: the model list has to come from the endpoint's
# own GET /models (issue #171).
OPENAI_COMPATIBLE_PROVIDERS = {"openai-compatible", "custom", "openrouter"}

# Default endpoints for providers whose base URL we know, used when the caller
# did not supply one.
DEFAULT_PROVIDER_ENDPOINTS = {
    "openrouter": "https://openrouter.ai/api/v1",
}

# Upper bound on models returned from an arbitrary endpoint. OpenRouter alone
# lists 300+ and the picker is a dropdown, so an unbounded list is a UI and
# payload hazard rather than a feature.
MAX_DISCOVERED_MODELS = 1000

# ---------------------------------------------------------------------------
# Discovery result with provenance
# ---------------------------------------------------------------------------

DiscoverySource = Literal["live", "fallback"]

# Fixed vocabulary for the ``error`` field. These are the ONLY values the
# field may carry: raw exception text is never surfaced because it can embed
# the queried URL or the API key (2026-08-04 access-log key leak).
ERROR_TIMEOUT = "timeout"
ERROR_NETWORK = "network"
ERROR_EMPTY_RESPONSE = "empty_response"
ERROR_UNSUPPORTED = "unsupported"
ERROR_MISSING_ENDPOINT = "missing_endpoint"
ERROR_SDK_MISSING = "sdk_missing"
ERROR_MISSING_KEY = "missing_key"
ERROR_AUTH = "auth"
ERROR_UNKNOWN = "unknown"
# The stored credential is a principal-bound subscription-OAuth bundle
# (Claude Code / Codex). The server never initiates its own provider calls
# with such a token: Anthropic fingerprints Claude Code OAuth traffic and can
# invalidate the subscription (see the error-code-1010 note in
# secret_service.py), so listing is answered from the local catalog instead.
ERROR_SUBSCRIPTION_OAUTH = "subscription_oauth"

FALLBACK_ERROR_REASONS = frozenset(
    {
        ERROR_TIMEOUT,
        ERROR_NETWORK,
        ERROR_EMPTY_RESPONSE,
        ERROR_UNSUPPORTED,
        ERROR_MISSING_ENDPOINT,
        ERROR_SDK_MISSING,
        ERROR_MISSING_KEY,
        ERROR_AUTH,
        ERROR_UNKNOWN,
        ERROR_SUBSCRIPTION_OAUTH,
    }
)


@dataclass(frozen=True)
class ModelDiscoveryResult:
    """A provider model listing plus how it was obtained.

    Attributes:
        models: Model identifiers to offer in the picker.
        source: ``live`` when the provider's listing endpoint answered,
            ``fallback`` when the list is empty because live listing failed
            or was impossible.
        error: Short safe reason from FALLBACK_ERROR_REASONS when a live
            attempt failed or was impossible; None for a clean live result.
        warnings: Safe codes for a partial listing that needs user guidance.
    """

    models: List[str] = field(default_factory=list)
    source: DiscoverySource = "fallback"
    error: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.error is not None and self.error not in FALLBACK_ERROR_REASONS:
            raise ValueError(f"error must be one of {sorted(FALLBACK_ERROR_REASONS)}")


def _live(models: List[str]) -> ModelDiscoveryResult:
    return ModelDiscoveryResult(models=models, source="live")


def _fallback(models: List[str], error: Optional[str] = None) -> ModelDiscoveryResult:
    return ModelDiscoveryResult(models=models, source="fallback", error=error)


def _classify_fetch_error(exc: Exception) -> str:
    """Map a live-fetch failure to a short safe reason.

    Classification is by exception TYPE NAME only: the message is never
    inspected for output purposes because provider SDK messages embed URLs
    (and, for query-string keys, credentials).
    """
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return ERROR_TIMEOUT
    if "connect" in name or isinstance(exc, (ConnectionError, OSError)):
        return ERROR_NETWORK
    return ERROR_UNKNOWN


SUPPORTED_AUDIO_PROVIDER_KINDS: dict[str, set[ModelKind]] = {
    "openai": {"llm", "stt", "tts"},
    "custom": {"llm", "stt", "tts"},
    "openai-compatible": {"llm", "stt", "tts"},
    "anthropic": {"llm"},
    "google": {"llm", "stt"},
    "qwen": {"llm"},
    "deepseek": {"llm"},
    "moonshot": {"llm"},
    "zai": {"llm"},
    "mistral": {"llm"},
    "bedrock": {"llm"},
}


async def get_available_models_for_provider(
    provider: str,
    api_key: Optional[str] = None,
    model_kind: ModelKind = "llm",
    api_endpoint: Optional[str] = None,
    *,
    aws_auth: Optional[Dict[str, Any]] = None,
) -> ModelDiscoveryResult:
    """
    Fetch available models from the specified AI provider, with provenance.

    Args:
        provider: The provider name (openai, anthropic, google, qwen,
            deepseek, moonshot, zai, mistral, bedrock, openai-compatible,
            custom, openrouter)
        api_key: Optional API key for authentication
        model_kind: Service kind to fetch (llm, stt, or tts)
        api_endpoint: Base URL of an OpenAI-compatible endpoint. Required for
            the openai-compatible/custom providers, which have no fixed
            catalog; defaulted for providers in DEFAULT_PROVIDER_ENDPOINTS.
        aws_auth: Optional AWS credential mapping for the bedrock provider,
            with any of the keys ``aws_access_key_id``,
            ``aws_secret_access_key``, ``aws_session_token`` and
            ``aws_region_name``. Typed or stored credentials are required;
            ambient instance-profile listing is not used for the picker.

    Returns:
        ModelDiscoveryResult with the model identifiers, whether they came
        from a live listing, and a short safe error reason when a live
        attempt failed or credentials were missing.

    Raises:
        ValueError: On an invalid model_kind, an invalid discovery endpoint,
            or when the provider rejected the API key (so the user learns the
            key is bad instead of silently seeing an empty picker).
    """
    provider = provider.lower()
    normalized_model_kind = model_kind.lower()
    if normalized_model_kind not in {"llm", "stt", "tts"}:
        raise ProviderValidationError("model_kind must be one of llm, stt, or tts")

    supported_kinds = SUPPORTED_AUDIO_PROVIDER_KINDS.get(provider, {"llm"})
    if normalized_model_kind not in supported_kinds:
        return _fallback([], ERROR_UNSUPPORTED)

    if provider == "openai":
        return await _get_openai_models(api_key, model_kind=normalized_model_kind)
    elif provider == "anthropic":
        return await _get_anthropic_models(api_key)
    elif provider == "google":
        if normalized_model_kind == "stt":
            return _get_google_stt_models(api_key)
        return await _get_google_models(api_key)
    elif provider == "qwen":
        return await _get_qwen_models(api_key, api_endpoint)
    elif provider == "deepseek":
        return await _get_deepseek_models(api_key)
    elif provider == "moonshot":
        return await _get_moonshot_models(api_key)
    elif provider == "zai":
        return await _get_zai_models(api_key)
    elif provider == "mistral":
        return await _get_mistral_models(api_key)
    elif provider == "bedrock":
        return await _get_bedrock_models(aws_auth)
    elif provider in OPENAI_COMPATIBLE_PROVIDERS:
        endpoint = (api_endpoint or "").strip() or DEFAULT_PROVIDER_ENDPOINTS.get(
            provider
        )
        if not endpoint:
            # Nothing to query. Previously every openai-compatible provider
            # landed here and silently returned [] (issue #171).
            logger.info(
                "No api_endpoint supplied for provider %s; cannot list models",
                provider,
            )
            return _fallback([], ERROR_MISSING_ENDPOINT)
        if provider == "openrouter" and not (api_key or "").strip():
            return _fallback([], ERROR_MISSING_KEY)
        return await _get_openai_compatible_models(
            endpoint, api_key, model_kind=normalized_model_kind
        )
    else:
        # Unknown provider with no endpoint convention to follow.
        return _fallback([], ERROR_UNSUPPORTED)


def _discovery_http_client(
    *, required: bool = False, protect_endpoint: bool = False
) -> Optional[Any]:
    """Return an httpx client that trusts a mounted private CA, if configured.

    The OpenAI SDK uses certifi by default and ignores SSL_CERT_FILE.
    Operators mount a CA via Helm extraVolumes and set SSL_CERT_FILE;
    that path is passed as httpx ``verify``.

    SDK-backed paths only need a client when a private CA is configured, so
    the default is to return None and let the SDK build its own. Paths that
    speak plain HTTPS themselves (Google) pass ``required=True`` and always
    get a client, with the private CA applied when one is configured.
    """
    verify = ssl_verify_setting()
    if verify is None and not required and not protect_endpoint:
        return None
    import httpx

    client_kwargs: Dict[str, Any] = {"timeout": MODEL_DISCOVERY_TIMEOUT_SECONDS}
    if verify is not None:
        client_kwargs["verify"] = verify
    if protect_endpoint:
        from preloop.services.discovery_transport import DiscoveryTransport

        client_kwargs["transport"] = DiscoveryTransport(
            verify=verify if verify is not None else True
        )
        client_kwargs["follow_redirects"] = False
        client_kwargs["trust_env"] = False
    return httpx.AsyncClient(**client_kwargs)


_LOOPBACK_HOSTS = frozenset({"localhost", "localhost.localdomain"})
_NUMERIC_HOST = re.compile(r"^[0-9.xa-fA-F]+$")


def _unwrap_mapped(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Return the IPv4 address embedded in an IPv4-mapped IPv6 literal."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _parse_ip_literal(
    host: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse a host that is an IP, including non-canonical IPv4 spellings.

    ``ipaddress`` rejects ``127.1``, decimal ``2130706433`` and hex
    ``0x7f000001``, but the OS resolver still maps those to loopback.
    """
    try:
        return _unwrap_mapped(ipaddress.ip_address(host))
    except ValueError:
        pass
    if _NUMERIC_HOST.fullmatch(host) is None:
        return None
    import socket

    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.ip_address(packed)


def _allowed_endpoint_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """CIDRs an operator has opted in for loopback or private model servers."""
    from preloop.config import settings

    raw = str(getattr(settings, "model_endpoint_allowed_cidrs", "") or "")
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning(
                "Ignoring invalid MODEL_ENDPOINT_ALLOWED_CIDRS entry %r", token
            )
    return networks


#: Seconds a successful endpoint resolution is reused. Bounds how often the
#: request path (CRUD and every upstream call) blocks on the system resolver.
_ENDPOINT_RESOLUTION_TTL_SECONDS = 30.0
#: Upper bound on cached hostnames. Expired entries are purged when it is
#: reached, and the oldest entries go if every entry is still fresh.
_ENDPOINT_RESOLUTION_CACHE_MAX = 512
_endpoint_resolution_cache: dict[
    str, tuple[float, list[ipaddress.IPv4Address | ipaddress.IPv6Address]]
] = {}
_endpoint_resolution_lock = threading.Lock()


def _clear_endpoint_resolution_cache() -> None:
    """Drop cached endpoint resolutions (tests, or after a DNS change)."""
    with _endpoint_resolution_lock:
        _endpoint_resolution_cache.clear()


def _resolve_endpoint_host(
    host: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve every address a hostname dials, unwrapping IPv4-mapped answers.

    Successful answers are cached for ``_ENDPOINT_RESOLUTION_TTL_SECONDS`` so
    a hostname endpoint does not hit the blocking resolver on every call.
    Failures are not cached.

    This is a policy check on what the name points at, not a DNS-rebinding
    barrier: litellm/httpx resolve the name again when they connect, and
    nothing pins that connection to the address checked here. A name that
    answers publicly now and with loopback later is caught on a later call
    once the cached answer expires, not on the connection that races it.
    """
    now = time.monotonic()
    with _endpoint_resolution_lock:
        cached = _endpoint_resolution_cache.get(host)
    if cached is not None and now - cached[0] < _ENDPOINT_RESOLUTION_TTL_SECONDS:
        return list(cached[1])
    found = _resolve_endpoint_host_uncached(host)
    if found:
        with _endpoint_resolution_lock:
            _store_endpoint_resolution(host, now, found)
    return found


def _store_endpoint_resolution(
    host: str,
    now: float,
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> None:
    """Cache one answer, keeping the cache bounded. Caller holds the lock."""
    cache = _endpoint_resolution_cache
    cache.pop(host, None)
    if len(cache) >= _ENDPOINT_RESOLUTION_CACHE_MAX:
        for key in [
            key
            for key, (stamp, _ips) in cache.items()
            if now - stamp >= _ENDPOINT_RESOLUTION_TTL_SECONDS
        ]:
            del cache[key]
        while len(cache) >= _ENDPOINT_RESOLUTION_CACHE_MAX:
            del cache[next(iter(cache))]
    cache[host] = (now, list(found))


def _resolve_endpoint_host_uncached(
    host: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """One system-resolver lookup for :func:`_resolve_endpoint_host`."""
    import socket

    from preloop.services.event_webhooks.targets import resolver_name

    name = resolver_name(host, _allowed_endpoint_networks())
    try:
        infos = socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        # Nothing to dial means nothing to refuse. Failing closed here would
        # turn a transient DNS error into a 400 (and block saving an endpoint
        # whose server is not up yet) without adding protection: the check
        # runs again immediately before the upstream call, against whatever
        # the name resolves to then.
        return []
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            ip = _unwrap_mapped(ipaddress.ip_address(raw_ip))
        except ValueError:
            continue
        if ip not in seen:
            seen.add(ip)
            found.append(ip)
    return found


LOCAL_MODEL_ROUTE_HINT = (
    "To use a model on your own machine, run `preloop runner setup` there, then "
    "`preloop runner models --register`."
)


INTERNAL_MODEL_ADDRESS = (
    "This is an internal address, so Preloop cannot connect to it. "
    + LOCAL_MODEL_ROUTE_HINT
)


def _endpoint_address_error(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> Optional[str]:
    """Why this address cannot be a model endpoint, or None when it can.

    Link-local and unspecified addresses stay refused even when listed in
    ``MODEL_ENDPOINT_ALLOWED_CIDRS``. Loopback and private addresses are
    refused unless the operator listed a CIDR that contains them. While the
    backend is kept away from internal addresses, one sentence covers every
    refusal, and ranges that are neither private nor public are refused too.
    """
    from preloop.services.event_webhooks.targets import (
        blocked_reason_for_address,
        outbound_targets_guarded,
    )

    if outbound_targets_guarded():
        refused = blocked_reason_for_address(str(ip), networks)
        return INTERNAL_MODEL_ADDRESS if refused else None
    if ip.is_unspecified or ip.is_link_local or ip.is_multicast or ip.is_reserved:
        return "api_endpoint must not use a link-local or unspecified address"
    if ip.is_loopback or ip.is_private:
        if any(ip in network for network in networks):
            return None
        if ip.is_loopback:
            return (
                "api_endpoint must not use localhost. That address is the "
                "Preloop process, not the machine running your model server. "
                + LOCAL_MODEL_ROUTE_HINT
            )
        return (
            "api_endpoint must not use a private address. "
            + LOCAL_MODEL_ROUTE_HINT
            + " On a self-hosted instance you can add its CIDR to "
            "MODEL_ENDPOINT_ALLOWED_CIDRS instead."
        )
    return None


def validate_gateway_api_endpoint(
    api_endpoint: Optional[str],
    *,
    resolve: Optional[Any] = None,
) -> Optional[str]:
    """Reject an endpoint the gateway must not dial.

    Empty means the provider default and is left alone. A hostname is
    resolved, and every answer is checked, so a name that points at a
    private or loopback address is refused the same way as the address
    itself. The check runs again immediately before the upstream call.
    A name that does not resolve has nothing to dial and is not refused.
    The hostname check is best-effort against DNS rebinding: the upstream
    client resolves again and the connection is not pinned (see
    :func:`_resolve_endpoint_host`).

    Args:
        api_endpoint: Stored or submitted base URL.
        resolve: Hostname resolver, used by tests. Defaults to DNS.

    Returns:
        The stripped URL when it is safe to dial.

    Raises:
        ProviderValidationError: The URL is not http(s), or it targets a
            refused address.
    """
    raw = (api_endpoint or "").strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"}:
        raise ProviderValidationError("api_endpoint must be an http(s) URL")
    host = (parts.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise ProviderValidationError("api_endpoint must include a host")
    networks = _allowed_endpoint_networks()
    if host in _LOOPBACK_HOSTS or host.endswith(".localhost"):
        addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [
            ipaddress.ip_address("127.0.0.1")
        ]
    else:
        from preloop.services.event_webhooks.targets import (
            is_internal_host_name,
            outbound_targets_guarded,
        )

        literal = _parse_ip_literal(host)
        if literal is not None:
            addresses = [literal]
        elif (
            outbound_targets_guarded() and not networks and is_internal_host_name(host)
        ):
            # Before the lookup, so the answer does not tell which names exist.
            raise ProviderValidationError(INTERNAL_MODEL_ADDRESS)
        else:
            addresses = (resolve or _resolve_endpoint_host)(host)
    for ip in addresses:
        reason = _endpoint_address_error(_unwrap_mapped(ip), networks)
        if reason is not None:
            raise ProviderValidationError(reason)
    return raw


def validate_discovery_endpoint(api_endpoint: str) -> str:
    """Apply the operator's model endpoint policy to discovery as well as calls."""
    if not (api_endpoint or "").strip():
        raise ProviderValidationError("api_endpoint is required for this provider")
    return validate_gateway_api_endpoint(api_endpoint) or ""


# Regional DashScope hosts shown in the add-provider UI, plus workspace
# Model Studio hosts under *.maas.aliyuncs.com. Both sit under *.aliyuncs.com.
QWEN_ALLOWED_HOSTS = frozenset(
    {
        "dashscope.aliyuncs.com",
        "dashscope-intl.aliyuncs.com",
        "dashscope-us.aliyuncs.com",
    }
)
QWEN_ALLOWED_HOST_SUFFIXES = (".aliyuncs.com", ".maas.aliyuncs.com")


def _is_qwen_allowed_host(host: str) -> bool:
    """Return True if host is a DashScope / Model Studio hostname."""
    hostname = (host or "").strip().lower().rstrip(".")
    if not hostname:
        return False
    if hostname in QWEN_ALLOWED_HOSTS:
        return True
    return any(hostname.endswith(suffix) for suffix in QWEN_ALLOWED_HOST_SUFFIXES)


def validate_qwen_endpoint(api_endpoint: str) -> str:
    """Validate a Qwen discovery or chat endpoint, or raise ValueError.

    Applies the shared SSRF guard, then restricts the host to known
    DashScope / Model Studio names (``*.aliyuncs.com``, including the
    Beijing / Singapore / US hosts in the UI and workspace
    ``*.maas.aliyuncs.com`` endpoints). Other providers keep using
    ``validate_discovery_endpoint`` alone.
    """
    raw = validate_discovery_endpoint(api_endpoint)
    host = (urlsplit(raw).hostname or "").strip()
    if not _is_qwen_allowed_host(host):
        raise ProviderValidationError(
            "Qwen api_endpoint must be a DashScope or Model Studio host "
            "(*.aliyuncs.com)"
        )
    return raw


async def _get_openai_compatible_models(
    api_endpoint: str,
    api_key: Optional[str] = None,
    model_kind: ModelKind = "llm",
) -> ModelDiscoveryResult:
    """List models from an OpenAI-compatible endpoint's ``GET /models``.

    Works for OpenRouter, vLLM, LM Studio, Together, Groq and anything else
    that implements the OpenAI list-models shape ``{"data": [{"id": ...}]}``.
    Some servers (OpenRouter included) return a bare list, which is accepted
    too. There is no bundled catalog for arbitrary endpoints, so a failed
    fetch yields an empty fallback with a reason rather than a stale guess.

    ``stt``/``tts`` narrow the live ids by the same name markers OpenAI ids
    use, which needs no catalog. The ``llm`` kind keeps the full live list:
    the LLM filter is an exclusion list tuned to OpenAI's naming, and markers
    like ``instruct`` are ordinary chat models on a self-hosted endpoint
    (``Llama-3-8B-Instruct``), so applying it here would hide real models.
    """
    try:
        from openai import AsyncOpenAI, AuthenticationError
    except ImportError:
        # Same guard as _get_anthropic_models/_get_google_models: a missing
        # SDK is a named fallback reason, not an unhandled ImportError
        # escaping into the endpoint layer.
        logger.warning("OpenAI package not installed, cannot list models")
        return _fallback([], ERROR_SDK_MISSING)

    base_url = (
        await asyncio.to_thread(validate_discovery_endpoint, api_endpoint)
    ).rstrip("/")
    http_client = _discovery_http_client(protect_endpoint=True)
    try:
        client_kwargs: Dict[str, Any] = {
            "api_key": api_key or "placeholder",
            "base_url": base_url,
            "max_retries": 1,
            "timeout": MODEL_DISCOVERY_TIMEOUT_SECONDS,
        }
        if http_client is not None:
            client_kwargs["http_client"] = http_client
        client = AsyncOpenAI(**client_kwargs)
        # The SDK's __aenter__ returns the client itself; the context manager
        # closes the underlying HTTP connection pool on exit. A custom
        # http_client is owned here and closed in finally.
        async with asyncio.timeout(MODEL_DISCOVERY_TIMEOUT_SECONDS):
            async with client:
                model_ids = await _list_compatible_model_ids(client)
    except AuthenticationError as e:
        # Do not log the key or the full request URL: a key passed as a query
        # param would otherwise land in logs (see the api_key handling in the
        # endpoint layer).
        logger.warning("Authentication failed listing models")
        raise ProviderAuthError(
            "Invalid API key for this endpoint. Please check your API key and "
            "try again."
        ) from e
    except Exception as e:
        logger.warning("Failed to list models: error_type=%s", type(e).__name__)
        return _fallback([], _classify_fetch_error(e))
    finally:
        if http_client is not None:
            await http_client.aclose()

    if model_kind in ("stt", "tts"):
        model_ids = _openai_ids_for_kind(model_ids, model_kind)
        if not model_ids:
            return _fallback([], ERROR_EMPTY_RESPONSE)
    return _live(model_ids)


async def _list_compatible_model_ids(client: Any) -> List[str]:
    """Read bounded SDK or has_more/last_id pages within the caller's timeout."""
    model_ids: set[str] = set()
    seen_cursors: set[str] = set()
    seen_pages: set[tuple[str, ...]] = set()
    response = await client.models.list()
    for _ in range(50):
        page_ids = _extract_model_ids(response)
        page_key = tuple(page_ids)
        if page_key in seen_pages:
            raise ValueError("Repeated model discovery page")
        seen_pages.add(page_key)
        model_ids.update(page_ids)
        if len(model_ids) >= MAX_DISCOVERED_MODELS:
            break
        has_more = (
            response.get("has_more")
            if isinstance(response, dict)
            else getattr(response, "has_more", None)
        )
        if has_more is True:
            cursor = (
                response.get("last_id")
                if isinstance(response, dict)
                else getattr(response, "last_id", None)
            )
            if (
                not page_ids
                or not isinstance(cursor, str)
                or not cursor
                or cursor in seen_cursors
            ):
                raise ValueError("Invalid model discovery cursor")
            seen_cursors.add(cursor)
            # The SDK models AsyncPage has no pagination implementation, but
            # compatible endpoints may provide this cursor envelope.
            response = await client.models.list(extra_query={"after": cursor})
        else:
            has_next = getattr(response, "has_next_page", None)
            if callable(has_next) and has_next() is True:
                response = await response.get_next_page()
            else:
                break
    else:
        raise ValueError("Model discovery page limit exceeded")
    return sorted(model_ids)[:MAX_DISCOVERED_MODELS]


def _extract_model_ids(response: object) -> List[str]:
    """Pull model ids out of an OpenAI-compatible list-models response."""
    entries = getattr(response, "data", None)
    if entries is None and isinstance(response, dict):
        entries = response.get("data")
    if entries is None and isinstance(response, list):
        entries = response
    if not entries:
        return []

    model_ids: List[str] = []
    for entry in entries:
        model_id = getattr(entry, "id", None)
        if model_id is None and isinstance(entry, dict):
            model_id = entry.get("id")
        if isinstance(model_id, str) and model_id.strip():
            model_ids.append(model_id.strip())

    # Stable, de-duplicated, alphabetical: the picker is a flat dropdown and
    # upstream ordering is neither stable nor meaningful.
    return sorted(set(model_ids))[:MAX_DISCOVERED_MODELS]


def _get_google_stt_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """Google Cloud Speech-to-Text has no API-key list-models resource.

    Recognition uses POST https://speech.googleapis.com/v1/speech:recognize
    (see ``audio_model.GOOGLE_SPEECH_RECOGNIZE_URL``). The v2 models list
    (https://cloud.google.com/speech-to-text/docs/reference/rest/v2/projects.locations.models/list)
    requires ``projects/{project}/locations/{location}``, which the API-key
    flow does not have. Return empty rather than a stale guess.
    """
    if not (api_key or "").strip():
        return _fallback([], ERROR_MISSING_KEY)
    return _fallback([], ERROR_MISSING_ENDPOINT)


# Model-id substrings that mark an OpenAI model as NOT a chat completion
# model (embeddings, audio, image, moderation, legacy completions). This is
# an exclusion list on purpose: the previous allow-list of "gpt-*" silently
# hid the o-series reasoning models and any future chat family, and the
# additional [:10] cap hid everything below the first ten ids.
_OPENAI_NON_CHAT_MARKERS = (
    "instruct",
    "search",
    "similarity",
    "edit",
    "insert",
    "audio",
    "realtime",
    "transcribe",
    "whisper",
    "tts",
    "dall-e",
    "image",
    "sora",
    "embed",
    "moderation",
    "davinci",
    "babbage",
    "curie",
    "computer-use",
)


_OPENAI_STT_MARKERS = ("transcribe", "whisper")
_OPENAI_TTS_MARKERS = ("tts",)


def _openai_ids_for_kind(model_ids: List[str], model_kind: ModelKind) -> List[str]:
    """Keep OpenAI ids that match the requested service kind."""
    if model_kind == "stt":
        return [
            model_id
            for model_id in model_ids
            if any(marker in model_id.lower() for marker in _OPENAI_STT_MARKERS)
        ]
    if model_kind == "tts":
        return [
            model_id
            for model_id in model_ids
            if any(marker in model_id.lower() for marker in _OPENAI_TTS_MARKERS)
        ]
    return [
        model_id
        for model_id in model_ids
        if not any(marker in model_id for marker in _OPENAI_NON_CHAT_MARKERS)
    ]


async def _get_openai_models(
    api_key: Optional[str] = None,
    model_kind: ModelKind = "llm",
) -> ModelDiscoveryResult:
    """Fetch available models from OpenAI ``GET https://api.openai.com/v1/models``.

    LLM ids exclude known non-chat families. STT/TTS ids are the same live
    list filtered to transcribe/whisper and tts families.
    """
    if not (api_key or "").strip():
        return _fallback([], ERROR_MISSING_KEY)

    try:
        from openai import AsyncOpenAI, AuthenticationError
    except ImportError:
        # The import must be guarded separately: if it stayed inside the main
        # try below, an ImportError would make the interpreter evaluate
        # ``except AuthenticationError`` against an unbound name and raise
        # NameError instead of returning a fallback.
        logger.warning("OpenAI package not installed, cannot list models")
        return _fallback([], ERROR_SDK_MISSING)

    try:
        client = AsyncOpenAI(
            api_key=api_key,
            max_retries=1,
            timeout=MODEL_DISCOVERY_TIMEOUT_SECONDS,
        )
        async with client:
            models_response = await client.models.list()
        models = models_response.data

        model_ids = [model.id for model in models if getattr(model, "id", None)]
        filtered = _openai_ids_for_kind(model_ids, model_kind)
        filtered.sort(reverse=True)
        if not filtered:
            return _fallback([], ERROR_EMPTY_RESPONSE)
        return _live(filtered)
    except AuthenticationError:
        logger.warning("OpenAI authentication failed: %s", "AuthenticationError")
        # Re-raise authentication errors so the user knows their API key is invalid
        raise ProviderAuthError(
            "Invalid OpenAI API key. Please check your API key and try again."
        )
    except Exception as e:
        logger.warning("Failed to fetch OpenAI models: %s", type(e).__name__)
        return _fallback([], _classify_fetch_error(e))


async def _get_anthropic_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """List Anthropic models live via ``GET https://api.anthropic.com/v1/models``.

    Replaces the previous paid ``messages.create`` validation ping: the
    models listing both validates the key (401 on a bad key) and returns the
    actual catalog, for free. Only the first page is fetched, with
    ``limit=1000``; Anthropic serves far fewer models than that, so
    pagination is not followed.
    """
    if not api_key:
        return _fallback([], ERROR_MISSING_KEY)

    try:
        from anthropic import AsyncAnthropic
    except ImportError:
        logger.warning("Anthropic package not installed, cannot list models")
        return _fallback([], ERROR_SDK_MISSING)

    try:
        client = AsyncAnthropic(
            api_key=api_key,
            timeout=MODEL_DISCOVERY_TIMEOUT_SECONDS,
            max_retries=1,
        )
        # The SDK's __aenter__ returns the client itself; the context manager
        # closes the underlying HTTP connection pool on exit.
        async with client:
            page = await client.models.list(limit=1000)
    except Exception as e:
        error_msg = str(e).lower()
        error_type = type(e).__name__.lower()
        # AuthenticationError from the SDK, plus keyword matching for
        # proxy-wrapped errors that lose the exception type.
        if any(
            keyword in error_msg
            for keyword in [
                "401",
                "unauthorized",
                "authentication",
                "invalid_api_key",
            ]
        ) or any(
            keyword in error_type
            for keyword in ["authentication", "permission", "unauthorized"]
        ):
            logger.warning("Anthropic authentication failed: %s", type(e).__name__)
            raise ProviderAuthError(
                "Invalid Anthropic API key. Please check your API key and try again."
            )
        logger.warning(
            "Failed to list Anthropic models: %s",
            type(e).__name__,
        )
        return _fallback([], _classify_fetch_error(e))

    model_ids = _extract_model_ids(page)
    if not model_ids:
        logger.info("Anthropic returned no models")
        return _fallback([], ERROR_EMPTY_RESPONSE)

    logger.info("Listed %d Anthropic models", len(model_ids))
    return _live(model_ids)


GOOGLE_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# Page size for the Google listing call. The API caps a page at 1000 entries
# and Google serves far fewer chat models than that, so one page is normally
# enough; nextPageToken is still followed, bounded by GOOGLE_MAX_LIST_PAGES so
# a misbehaving upstream cannot make this loop forever.
GOOGLE_LIST_PAGE_SIZE = 200
GOOGLE_MAX_LIST_PAGES = 10


def _extract_google_model_ids(payload: Any) -> List[str]:
    """Pull bare Gemini ids out of one v1beta ``models.list`` page.

    Names arrive as ``models/gemini-2.5-pro``; the picker and the gateway use
    the bare ``gemini-...`` form, so the prefix is stripped (this matches what
    the old SDK path produced). Entries are kept only when
    ``supportedGenerationMethods`` includes ``generateContent``: the same
    listing also carries embedding and token-counting-only models, which are
    not usable as chat models. An entry with no methods field at all is kept,
    as it was on the SDK path, so a future response shape does not empty the
    picker.
    """
    if not isinstance(payload, dict):
        return []
    entries = payload.get("models")
    if not isinstance(entries, list):
        return []

    model_ids: List[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        methods = entry.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        model_id = name.strip().removeprefix("models/").strip()
        if model_id:
            model_ids.append(model_id)
    return model_ids


async def _get_google_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """List Google Gemini models live via the REST listing endpoint.

    ``GET https://generativelanguage.googleapis.com/v1beta/models``, paginated
    on ``nextPageToken``. This is plain HTTPS on purpose: the SDK
    (google-generativeai) is an optional ``ai-providers`` extra that the
    hash-pinned runtime lock the image installs does not carry, so every
    container answered ``sdk_missing`` for Google while every other provider
    listed fine.

    The key travels in the ``x-goog-api-key`` HEADER, never the documented
    ``?key=`` query parameter: query strings are written to access logs and
    proxy logs in plaintext (2026-08-04 key-leak incident; the same rule is
    stated for our own API in the endpoint docstring).

    The listing itself authenticates, so no separate paid ``generateContent``
    validation ping is made.
    """
    if not (api_key or "").strip():
        return _fallback([], ERROR_MISSING_KEY)

    # required=True never returns None, hence the plain Any annotation.
    client: Any = _discovery_http_client(required=True)
    fetched_models: List[str] = []
    try:
        page_token: Optional[str] = None
        for _ in range(GOOGLE_MAX_LIST_PAGES):
            params: Dict[str, str] = {"pageSize": str(GOOGLE_LIST_PAGE_SIZE)}
            if page_token:
                params["pageToken"] = page_token
            response = await client.get(
                GOOGLE_MODELS_URL,
                params=params,
                headers={"x-goog-api-key": api_key},
            )
            status = int(getattr(response, "status_code", 0) or 0)
            if status in (401, 403):
                # Never log or surface the provider body: it can echo the
                # request URL and, on some proxies, the credential.
                logger.warning("Google authentication failed listing models")
                raise ProviderAuthError(
                    "Invalid Google API key. Please check your API key and try again."
                )
            if status >= 400:
                logger.warning("Google model listing failed with HTTP %d", status)
                return _fallback([], ERROR_UNKNOWN)

            payload = response.json()
            fetched_models.extend(_extract_google_model_ids(payload))

            next_token = (
                payload.get("nextPageToken") if isinstance(payload, dict) else None
            )
            page_token = next_token.strip() if isinstance(next_token, str) else None
            if not page_token:
                break
    except ProviderAuthError:
        raise
    except Exception as e:
        # Type name only: provider messages embed URLs and can embed keys.
        logger.warning("Failed to list Google models: %s", type(e).__name__)
        return _fallback([], _classify_fetch_error(e))
    finally:
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()

    if not fetched_models:
        logger.info("Google returned no models")
        return _fallback([], ERROR_EMPTY_RESPONSE)

    logger.info("Listed %d Google models", len(fetched_models))
    # Same shape as before: de-duplicated, newest-looking ids first.
    return _live(sorted(set(fetched_models), reverse=True)[:MAX_DISCOVERED_MODELS])


async def _get_catalog_provider_models(
    *,
    provider_label: str,
    base_url: str,
    api_key: Optional[str] = None,
) -> ModelDiscoveryResult:
    """List models from an OpenAI-compatible ``GET {base_url}/models``.

    Without a key there is nothing to query. With a key we return what the
    provider actually serves. Authentication failures still raise so the
    user knows the key is bad. Any other failure returns an empty list with
    a safe reason rather than a stale guess.
    """
    if not api_key:
        return _fallback([], ERROR_MISSING_KEY)

    try:
        from openai import AsyncOpenAI, AuthenticationError
    except ImportError:
        logger.warning(
            "OpenAI package not installed, cannot list %s models", provider_label
        )
        return _fallback([], ERROR_SDK_MISSING)

    http_client = _discovery_http_client(protect_endpoint=True)
    try:
        client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=1,
            timeout=MODEL_DISCOVERY_TIMEOUT_SECONDS,
            http_client=http_client,
        )
        # The SDK's __aenter__ returns the client itself; the context manager
        # closes the underlying HTTP connection pool on exit.
        async with asyncio.timeout(MODEL_DISCOVERY_TIMEOUT_SECONDS):
            async with client:
                live_models = await _list_compatible_model_ids(client)
    except AuthenticationError as e:
        logger.warning("%s authentication failed: %s", provider_label, type(e).__name__)
        raise ProviderAuthError(
            f"Invalid {provider_label} API key. Please check your API key and "
            "try again."
        ) from e
    except Exception as e:
        logger.warning(
            "Failed to list %s models: %s",
            provider_label,
            type(e).__name__,
        )
        return _fallback([], _classify_fetch_error(e))
    finally:
        if http_client is not None:
            await http_client.aclose()

    if not live_models:
        logger.info("%s returned no models", provider_label)
        return _fallback([], ERROR_EMPTY_RESPONSE)

    logger.info("Listed %d %s models", len(live_models), provider_label)
    return _live(live_models)


# China (Beijing) DashScope compatible-mode host. Existing keys target this
# URL; do not rename or replace it. International and US Model Studio hosts
# are accepted via the stored api_endpoint (keys are per-region).
QWEN_DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
QWEN_INTL_BASE_URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
QWEN_US_BASE_URL = "https://dashscope-us.aliyuncs.com/compatible-mode/v1"


async def _get_qwen_native_models(api_key: str) -> ModelDiscoveryResult:
    """List the documented Singapore native catalog with bounded pagination.

    This endpoint is documented on the classic Singapore host. Do not derive
    an undocumented native route from an account's workspace endpoint or send
    its credentials to a different host. Native tariffs are separate from this
    picker result and never inferred from model identifiers.
    """
    import httpx

    model_ids: set[str] = set()
    seen_pages: set[tuple[str, ...]] = set()
    page_size = 20
    try:
        async with asyncio.timeout(MODEL_DISCOVERY_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(
                timeout=MODEL_DISCOVERY_TIMEOUT_SECONDS, follow_redirects=False
            ) as client:
                for page_no in range(1, MAX_DISCOVERED_MODELS // page_size + 1):
                    response = await client.get(
                        "https://dashscope-intl.aliyuncs.com/api/v1/models",
                        headers={"Authorization": f"Bearer {api_key}"},
                        params={
                            "capabilities": "TG",
                            "service_site": "international",
                            "language": "en-US",
                            "page_no": page_no,
                            "page_size": page_size,
                        },
                    )
                    if response.status_code in {401, 403}:
                        raise ProviderAuthError(
                            "Invalid Qwen API key. Please check your API key and try again."
                        )
                    response.raise_for_status()
                    body = response.json()
                    if not isinstance(body, dict) or body.get("success") is not True:
                        return _fallback([], ERROR_UNKNOWN)
                    output = body.get("output")
                    if not isinstance(output, dict) or not isinstance(
                        output.get("models"), list
                    ):
                        return _fallback([], ERROR_EMPTY_RESPONSE)
                    entries = output["models"]
                    try:
                        from preloop.services.alibaba_price_catalog import (
                            ingest_native_models,
                        )

                        ingest_native_models(entries, region="singapore-international")
                    except Exception:  # noqa: BLE001 - listing must not fail
                        logger.debug(
                            "Alibaba native price ingest skipped", exc_info=True
                        )
                    page_ids = tuple(
                        str(entry.get("model", ""))
                        for entry in entries
                        if isinstance(entry, dict)
                    )
                    if page_ids in seen_pages:
                        return _fallback([], ERROR_UNKNOWN)
                    seen_pages.add(page_ids)
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        model_id = entry.get("model")
                        capabilities = entry.get("capabilities")
                        if isinstance(capabilities, list) and "TG" not in capabilities:
                            continue
                        if isinstance(model_id, str) and _is_qwen_chat_model(model_id):
                            model_ids.add(model_id.strip())
                    total = output.get("total")
                    if not entries or (
                        type(total) is int and page_no * page_size >= total
                    ):
                        break
                    if len(entries) < page_size and type(total) is not int:
                        break
    except ProviderAuthError:
        raise
    except Exception as exc:
        logger.warning(
            "Failed to list Model Studio native models: %s", type(exc).__name__
        )
        return _fallback([], _classify_fetch_error(exc))
    return (
        _live(sorted(model_ids)[:MAX_DISCOVERED_MODELS])
        if model_ids
        else _fallback([], ERROR_EMPTY_RESPONSE)
    )


def _is_qwen_chat_model(model_id: str) -> bool:
    """Keep chat/completions SKUs; drop dedicated media, audio, and NSFW ids.

    Multimodal chat flagships (``qwen3.8-max``) stay. Dedicated Wan video,
    Qwen-Image, Qwen-VL product lines, audio/TTS, Happy Horse, Z-Image,
    hyphen-delimited omni/MT/s2s families, live-translate SKUs, and any id
    carrying ``nsfw`` are excluded from the picker.
    """
    lowered = (model_id or "").strip().lower()
    if not lowered:
        return False
    blocked_prefixes = (
        "wan",
        "happy-horse",
        "z-image",
        "qwen-image",
        "qwen-vl",
        "qwen-audio",
        "qwen-tts",
        "qwen2.5-vl",
        "qvq-",
        "tongyi-tingwu",
    )
    blocked_substrings = (
        "nsfw",
        "-tts",
        "-asr",
        "-stt",
        "-embedding",
        "-rerank",
        "-vl-",
        "livetranslate",
    )
    # Hyphen-delimited families so a qwen4-omni / qwen3-mt-plus bump stays
    # hidden without another prefix edit. Tokens, not bare substrings, so
    # a third-party id like omnilingual-chat would still list.
    blocked_family_tokens = frozenset({"omni", "mt", "s2s"})
    if any(lowered.startswith(prefix) for prefix in blocked_prefixes):
        return False
    if any(token in lowered for token in blocked_substrings):
        return False
    if any(part in blocked_family_tokens for part in lowered.split("-")):
        return False
    return True


async def _get_qwen_models(
    api_key: Optional[str] = None,
    api_endpoint: Optional[str] = None,
) -> ModelDiscoveryResult:
    """Return Qwen / Model Studio models via DashScope compatible-mode
    ``GET {base}/models``.

    Default base URL is the China (Beijing) DashScope compatible-mode host so
    existing keys keep working. A caller-supplied endpoint (Singapore intl,
    US Virginia, or a workspace-specific ``*.maas.aliyuncs.com`` host) is
    used instead after DashScope host allowlisting. Region keys are not
    interchangeable.
    """
    raw = (api_endpoint or "").strip()
    if raw:
        base_url = (await asyncio.to_thread(validate_qwen_endpoint, raw)).rstrip("/")
    else:
        base_url = QWEN_DEFAULT_BASE_URL

    if api_key and base_url == QWEN_INTL_BASE_URL:
        native = await _get_qwen_native_models(api_key)
        if native.source == "live":
            return native

    result = await _get_catalog_provider_models(
        provider_label="Qwen",
        base_url=base_url,
        api_key=api_key,
    )
    if result.source != "live":
        return result

    filtered = [model_id for model_id in result.models if _is_qwen_chat_model(model_id)]
    if not filtered:
        logger.info("Qwen live list had no chat models after media/NSFW filter")
        return _fallback([], ERROR_EMPTY_RESPONSE)
    return _live(filtered)


async def _get_deepseek_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """Return DeepSeek models via ``GET https://api.deepseek.com/v1/models``."""
    return await _get_catalog_provider_models(
        provider_label="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        api_key=api_key,
    )


async def _get_moonshot_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """Return Moonshot (Kimi) models via ``GET https://api.moonshot.ai/v1/models``."""
    return await _get_catalog_provider_models(
        provider_label="Moonshot (Kimi)",
        base_url="https://api.moonshot.ai/v1",
        api_key=api_key,
    )


async def _get_zai_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """Return Z.ai (GLM) models via ``GET https://api.z.ai/api/paas/v4/models``."""
    return await _get_catalog_provider_models(
        provider_label="Z.ai (GLM)",
        base_url="https://api.z.ai/api/paas/v4",
        api_key=api_key,
    )


async def _get_mistral_models(api_key: Optional[str] = None) -> ModelDiscoveryResult:
    """Return Mistral models via ``GET https://api.mistral.ai/v1/models``."""
    return await _get_catalog_provider_models(
        provider_label="Mistral",
        base_url="https://api.mistral.ai/v1",
        api_key=api_key,
    )


# ClientError codes (and HTTP statuses) that mean the AWS credentials were
# rejected or are missing permissions, mapped to ProviderAuthError so the
# user learns their key is bad instead of seeing a stale catalog.
_BEDROCK_AUTH_ERROR_CODES = frozenset(
    {
        "unrecognizedclientexception",
        "invalidclienttokenid",
        "invalidsignatureexception",
        "expiredtoken",
        "expiredtokenexception",
        "accessdeniedexception",
        "unauthorizedoperation",
        "accessdenied",
    }
)


def _is_bedrock_auth_error(exc: Exception) -> bool:
    """Whether a botocore exception represents rejected AWS credentials."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        http_status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if http_status in (401, 403):
            return True
        code = str(response.get("Error", {}).get("Code") or "").lower()
        if code in _BEDROCK_AUTH_ERROR_CODES:
            return True
    # NoCredentialsError and friends carry no response payload at all.
    name = type(exc).__name__.lower()
    return "nocredentials" in name or "credential" in name


def _attr_or_key(obj: Any, name: str) -> Any:
    """Read ``name`` from a boto3 dict response or an attribute-shaped stub."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _attr_or_key_str(obj: Any, name: str) -> str:
    return str(_attr_or_key(obj, name) or "").strip()


def _is_bedrock_chat_model(summary: Any) -> bool:
    """Keep ACTIVE foundation models that emit text; drop the rest.

    ``list_foundation_models`` also returns embedding, image and video
    generation models, which the LLM picker cannot use. A summary without an
    ``outputModalities`` field predates modality reporting and is kept rather
    than guessed away. Live boto3 returns plain dicts; tests may pass
    attribute-shaped stubs.
    """
    lifecycle = _attr_or_key(summary, "modelLifecycle")
    if lifecycle is not None:
        status = _attr_or_key_str(lifecycle, "status").upper()
        if status and status != "ACTIVE":
            return False

    modalities = _attr_or_key(summary, "outputModalities") or []
    if not modalities:
        return True
    return any(str(m).upper() == "TEXT" for m in modalities)


def _is_bedrock_inference_profile(summary: Any) -> bool:
    """Keep ACTIVE inference profiles that can serve chat.

    Geo ids such as ``us.anthropic.claude-sonnet-4-5-20250929-v1:0`` are what
    Claude Code stores. Foundation-model listing does not include them.
    """
    status = _attr_or_key_str(summary, "status").upper()
    profile_id = _attr_or_key_str(summary, "inferenceProfileId")
    if status and status != "ACTIVE":
        return False
    if not profile_id:
        return False
    lower = profile_id.lower()
    if any(
        token in lower
        for token in ("embed", "image", "stable-diffusion", "titan-embed", "video")
    ):
        return False
    return True


def _list_attr_or_key(obj: Any, name: str) -> list[Any]:
    value = _attr_or_key(obj, name) or []
    return value if isinstance(value, list) else []


def _collect_bedrock_model_ids(
    client: Any, warnings: Optional[list[str]] = None
) -> list[str]:
    """List actual profiles and foundations explicitly supporting direct calls.

    Use profile model ARNs to replace profile-only or ambiguous foundation IDs.
    Explicit ON_DEMAND models remain selectable alongside profiles, so users
    can keep direct regional invocation when AWS supports it. Omitting the
    profile type filter includes both SYSTEM_DEFINED and APPLICATION profiles; opaque
    application profiles use their returned ARN as the invocation identifier.
    Older summaries without inference-type metadata remain compatible.
    """
    warnings = warnings if warnings is not None else []
    response = client.list_foundation_models()
    foundations = {
        _attr_or_key_str(summary, "modelId"): summary
        for summary in _list_attr_or_key(response, "modelSummaries")
        if _attr_or_key_str(summary, "modelId")
    }
    model_ids: set[str] = set()
    covered: set[str] = set()
    next_token = ""
    seen_tokens: set[str] = set()
    try:
        while True:
            kwargs: dict[str, Any] = {"maxResults": 1000}
            if next_token:
                kwargs["nextToken"] = next_token
            profiles = client.list_inference_profiles(**kwargs)
            for summary in _list_attr_or_key(profiles, "inferenceProfileSummaries"):
                if not _is_bedrock_inference_profile(summary):
                    continue
                targets = {
                    arn.split(":foundation-model/", 1)[1]
                    for model in _list_attr_or_key(summary, "models")
                    if ":foundation-model/"
                    in (arn := _attr_or_key_str(model, "modelArn"))
                }
                # Match modalities via ARNs, since APPLICATION ids are opaque.
                known = [
                    foundations[target] for target in targets if target in foundations
                ]
                if known and not any(_is_bedrock_chat_model(model) for model in known):
                    continue
                profile_id = _attr_or_key_str(summary, "inferenceProfileId")
                if _attr_or_key_str(summary, "type").upper() == "APPLICATION":
                    profile_id = (
                        _attr_or_key_str(summary, "inferenceProfileArn") or profile_id
                    )
                model_ids.add(profile_id)
                covered.update(targets)
            token = _attr_or_key(profiles, "nextToken")
            next_token = token.strip() if isinstance(token, str) else ""
            if not next_token:
                break
            if next_token in seen_tokens or len(seen_tokens) >= 100:
                raise ValueError("Invalid or excessive Bedrock pagination")
            seen_tokens.add(next_token)
    except Exception as exc:
        logger.warning(
            "Bedrock inference-profile listing failed (%s); grant "
            "bedrock:ListInferenceProfiles to discover invocation targets.",
            type(exc).__name__,
        )
        warnings.append("bedrock_inference_profiles_unavailable")

    for model_id, summary in foundations.items():
        if not _is_bedrock_chat_model(summary):
            continue
        inference_types = _attr_or_key(summary, "inferenceTypesSupported")
        direct_supported = (
            isinstance(inference_types, list) and "ON_DEMAND" in inference_types
        )
        if model_id in covered and not direct_supported:
            continue
        if isinstance(inference_types, list) and "ON_DEMAND" not in inference_types:
            if (
                "INFERENCE_PROFILE" in inference_types
                and "bedrock_inference_profile_required" not in warnings
            ):
                warnings.append("bedrock_inference_profile_required")
            continue
        model_ids.add(model_id)
    return sorted(model_ids)


async def _get_bedrock_models(
    aws_auth: Optional[Dict[str, Any]] = None,
) -> ModelDiscoveryResult:
    """List AWS Bedrock chat models via foundation models and inference profiles.

    Control-plane APIs:
    https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListFoundationModels.html
    https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListInferenceProfiles.html
    Uses boto3's ``bedrock`` client. Explicit API keys or IAM keys (typed or stored)
    are required for the picker; ambient instance-profile listing is not
    used. A bad key fails the call with an auth error, which raises
    ProviderAuthError. Inference-profile listing is best-effort: a
    permission miss returns eligible foundation ids with a safe warning code.
    The caller also needs ``bedrock:ListInferenceProfiles`` to surface geo
    ids such as ``us.anthropic.claude-sonnet-4-5-...``.

    Args:
        aws_auth: Mapping with ``aws_bearer_token_bedrock`` or
            ``aws_access_key_id`` and ``aws_secret_access_key``, plus optional
            ``aws_session_token`` and
            ``aws_region_name``.

    Returns:
        ModelDiscoveryResult with sorted text-output model ids, including
        geo inference profiles such as ``us.anthropic.claude-sonnet-4-5-...``.

    Raises:
        ProviderValidationError: When no region can be resolved.
        ProviderAuthError: When AWS rejects the credentials.
    """
    auth = {key: str(value).strip() for key, value in (aws_auth or {}).items() if value}
    bearer_token = auth.get("aws_bearer_token_bedrock")
    if not bearer_token and (
        not auth.get("aws_access_key_id") or not auth.get("aws_secret_access_key")
    ):
        return _fallback([], ERROR_MISSING_KEY)

    try:
        import boto3  # type: ignore[import-untyped]
        from botocore import UNSIGNED  # type: ignore[import-untyped]
        from botocore.config import Config  # type: ignore[import-untyped]
    except ImportError:
        logger.warning("boto3 package not installed, cannot list Bedrock models")
        return _fallback([], ERROR_SDK_MISSING)

    session_kwargs = {
        key: auth[key]
        for key in ("aws_access_key_id", "aws_secret_access_key", "aws_session_token")
        if auth.get(key) and not bearer_token
    }

    try:
        session = boto3.Session(**session_kwargs)
        region = auth.get("aws_region_name") or session.region_name
        if not region:
            raise ProviderValidationError(
                "AWS region is required. Enter a region (e.g. us-east-1) "
                "or set AWS_DEFAULT_REGION."
            )
        client_config = {"signature_version": UNSIGNED} if bearer_token else {}
        client = session.client(
            "bedrock",
            region_name=region,
            config=Config(
                connect_timeout=MODEL_DISCOVERY_TIMEOUT_SECONDS,
                read_timeout=MODEL_DISCOVERY_TIMEOUT_SECONDS,
                retries={"max_attempts": 1},
                **client_config,
            ),
        )
        if bearer_token:
            # Per-client headers avoid shared environment mutation and IAM lookup.
            def authorize(request: Any, **kwargs: Any) -> None:
                request.headers["Authorization"] = f"Bearer {bearer_token}"

            client.meta.events.register("before-send.bedrock.*", authorize)
        # Control-plane listing is synchronous; keep it off the event loop.
        warnings: list[str] = []
        model_ids = await asyncio.to_thread(
            _collect_bedrock_model_ids, client, warnings
        )
    except ProviderValidationError:
        raise
    except Exception as e:
        from botocore.exceptions import (  # type: ignore[import-untyped]
            BotoCoreError,
            ClientError,
        )

        if isinstance(e, (ClientError, BotoCoreError)) and _is_bedrock_auth_error(e):
            logger.warning("Bedrock authentication failed: %s", type(e).__name__)
            raise ProviderAuthError(
                "Invalid AWS credentials. Check the Bedrock API key or IAM keys "
                "and region, then try again."
            ) from e
        logger.warning(
            "Failed to list Bedrock models: %s",
            type(e).__name__,
        )
        return _fallback([], _classify_fetch_error(e))

    model_ids = model_ids[:MAX_DISCOVERED_MODELS]
    if not model_ids:
        logger.info("Bedrock returned no chat models")
        return ModelDiscoveryResult(error=ERROR_EMPTY_RESPONSE, warnings=warnings)

    logger.info("Listed %d Bedrock models", len(model_ids))
    return ModelDiscoveryResult(models=model_ids, source="live", warnings=warnings)

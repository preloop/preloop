"""Upstream MCP OAuth discovery and HTTP boundaries (independent of inbound OAuth).

Only metadata reads are retried. POSTs never follow redirects or retry: a code
or rotating refresh token might have been consumed even when no reply arrives.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import math
import os
import re
import socket
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import parse_http_list

import httpx

from preloop.services.event_webhooks.targets import (
    blocked_reason_for_address,
    is_internal_host_name,
    outbound_targets_guarded,
    resolver_name,
)


_DECODED_BODY_HEADERS = ("content-encoding", "content-length", "transfer-encoding")

GOOGLE_ISSUER = "https://accounts.google.com"
CLIENT_REJECTION_ERRORS = frozenset(
    {"invalid_client", "invalid_client_metadata", "unauthorized_client"}
)

#: Protocol codes that may be stored or shown. Free-form provider text may hold
#: secrets or details about another person.
PROTOCOL_ERRORS = frozenset(
    {
        "invalid_request",
        "unauthorized_client",
        "access_denied",
        "unsupported_response_type",
        "invalid_scope",
        "server_error",
        "temporarily_unavailable",
        "interaction_required",
        "login_required",
        "account_selection_required",
        "consent_required",
        "invalid_client",
        "invalid_redirect_uri",
        "invalid_grant",
        "invalid_target",
    }
)

#: Marks a configuration whose client Preloop registered itself. It travels with
#: the attempt and is never stored in a grant or in the server configuration.
REGISTERED_CLIENT = "client_registered_by_preloop"

#: Advertised issuer spellings mapped to the issuer the authorization server
#: metadata actually reports. Google's protected-resource metadata lists
#: ``https://accounts.google.com/`` while its metadata says
#: ``https://accounts.google.com`` (#2699). Exact issuer matching stays in force
#: for every other value; trailing slashes are never stripped in general.
ISSUER_ALIASES = {GOOGLE_ISSUER + "/": GOOGLE_ISSUER}

#: Authorization request parameters owned by the PKCE flow itself.
PROTECTED_AUTHORIZATION_PARAMS = frozenset(
    {
        "response_type",
        "client_id",
        "redirect_uri",
        "state",
        "code_challenge",
        "code_challenge_method",
        "resource",
        "scope",
    }
)

#: Per-issuer defaults; Google returns a refresh token only for offline access.
DEFAULT_AUTHORIZATION_PARAMS = {
    GOOGLE_ISSUER: {"access_type": "offline", "prompt": "consent"},
}


#: Credential attempts in progress. The event loop alone keeps weak references.
_refreshes: set[asyncio.Task[Any]] = set()


def _finish_refresh(task: asyncio.Task[Any]) -> None:
    """Forget a finished attempt and mark an error nobody waited for as handled."""
    _refreshes.discard(task)
    if not task.cancelled():
        task.exception()


class OAuthError(ValueError):
    """A fixed, credential-free error safe for API responses and logs."""


class OAuthHostError(OAuthError):
    """The hostname could not be resolved before making a request."""


class OAuthPrivateAddressError(OAuthError):
    """The address is private and the operator has not allowed its network."""


class OAuthDiscoveryError(OAuthError):
    """Report a fixed discovery reason without forwarding provider text or URLs."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"OAuth discovery failed. {message}")
        self.reason = reason


class OAuthRedirectRejectedError(OAuthError):
    """The provider rejected the callback URL during client registration."""


class OAuthTokenError(OAuthError):
    """Token failure; ambiguous responses require a fresh authorization."""

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        provider_error: str | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        #: A ``PROTOCOL_ERRORS`` code, ``refused`` for a refusal without one, or
        #: None when the provider did not answer.
        self.provider_error = provider_error


class OAuthClientRejectedError(OAuthTokenError):
    """The issuer explicitly rejected the client."""


async def resolve_addresses(host: str, port: int) -> list[str]:
    """Resolve off the event loop; the transport dials only a checked address."""
    entries = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return list(dict.fromkeys(str(entry[4][0]) for entry in entries))


def _origin(url: str) -> tuple[str, str, int | None]:
    """Compare HTTP origins after normalizing host case and default ports."""
    parsed = httpx.URL(url)
    return parsed.scheme, parsed.host, parsed.port


class OAuthHTTP:
    """Bounded, DNS-pinned HTTP with no ambient credentials or proxy settings."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Callable[[str, int], Awaitable[list[str]]] = resolve_addresses,
    ) -> None:
        self.transport = transport
        self.resolver = resolver
        self.deadline = time.monotonic() + 45
        self.retries = 0

    async def validate(self, url: str) -> tuple[httpx.URL, str]:
        """Validate all DNS answers and return one pinned address with TLS SNI."""
        try:
            if not isinstance(url, str):
                raise ValueError
            parsed = urlsplit(url)
            if (
                parsed.scheme not in {"https", "http"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.fragment
                or "\\" in url
                or any(ord(char) <= 32 for char in url)
            ):
                raise ValueError
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            networks = [
                ipaddress.ip_network(part.strip())
                for part in os.getenv("MCP_OAUTH_ALLOWED_CIDRS", "").split(",")
                if part.strip()
            ]
            guarded = outbound_targets_guarded()
            if guarded and not networks and is_internal_host_name(parsed.hostname):
                # Before the lookup, so the answer does not tell which names exist.
                raise OAuthPrivateAddressError(
                    "OAuth URL is invalid or targets a blocked network."
                )
            answers = await self.resolver(
                resolver_name(parsed.hostname, networks), port
            )
            if not answers:
                raise ValueError
            if guarded and any(
                blocked_reason_for_address(answer, networks) for answer in answers
            ):
                raise OAuthPrivateAddressError(
                    "OAuth URL is invalid or targets a blocked network."
                )
            private = False
            for answer in answers:
                address = ipaddress.ip_address(answer)
                address = getattr(address, "ipv4_mapped", None) or address
                allowed = any(address in network for network in networks)
                if (
                    address.is_link_local
                    or address.is_multicast
                    or address.is_unspecified
                    or address.is_reserved
                ):
                    raise ValueError
                if (not address.is_global and not allowed) or (
                    parsed.scheme != "https" and not allowed
                ):
                    # The same refusal as before. Only its reason is kept, for
                    # the one case an operator can change in the settings.
                    private = private or not address.is_global
                    if not private:
                        raise ValueError
            if private:
                raise OAuthPrivateAddressError(
                    "OAuth URL is invalid or targets a blocked network."
                )
            return httpx.URL(url), answers[0]
        except socket.gaierror:
            raise OAuthHostError("Could not resolve the server hostname.") from None
        except OAuthPrivateAddressError:
            raise
        except (ValueError, TypeError, OSError):
            raise OAuthError(
                "OAuth URL is invalid or targets a blocked network."
            ) from None

    async def _request(
        self,
        method: str,
        url: str,
        *,
        timeout: float = 15,
        probe: bool = False,
        data: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return await self._send(
                method,
                url,
                timeout=timeout,
                probe=probe,
                data=data,
                body=body,
                headers=headers,
            )
        except httpx.TransportError:
            raise  # Callers own retry policy for transport failures.
        except httpx.HTTPError:
            # e.g. DecodingError on a corrupt compressed body (#2249).
            raise OAuthError("OAuth response could not be decoded.") from None

    async def _send(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        probe: bool,
        data: dict[str, str] | None,
        body: dict[str, Any] | None,
        headers: dict[str, str] | None,
        public_only: bool = False,
    ) -> httpx.Response:
        async with asyncio.timeout(timeout):
            original, address = await self.validate(url)
            if public_only and (
                original.scheme != "https"
                or not ipaddress.ip_address(address).is_global
            ):
                raise OAuthError("Client metadata requires a public HTTPS address.")
            # Pin DNS without changing certificate validation or HTTP authority.
            async with httpx.AsyncClient(
                transport=self.transport,
                timeout=timeout,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                request = client.build_request(
                    method,
                    original.copy_with(host=address),
                    data=data,
                    json=body,
                    headers={"Host": original.netloc.decode(), **(headers or {})},
                    extensions={"sni_hostname": original.host},
                )
                response = await client.send(request, stream=True)
                try:
                    if probe:
                        return httpx.Response(
                            response.status_code, headers=response.headers
                        )
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > 262144:
                            raise OAuthError("OAuth response is too large.")
                    # The body is already decoded and buffered: drop framing
                    # headers so httpx does not decompress it a second time.
                    decoded = response.headers.copy()
                    for name in _DECODED_BODY_HEADERS:
                        decoded.pop(name, None)
                    return httpx.Response(
                        response.status_code, headers=decoded, content=bytes(chunks)
                    )
                finally:
                    await response.aclose()

    async def get(self, url: str, *, probe: bool = False) -> httpx.Response:
        """Read metadata with a shared 45s budget, two retries, three redirects."""
        seen: set[str] = set()
        redirects = 0
        while True:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise OAuthError("OAuth discovery deadline exceeded.")
            try:
                response = await self._request(
                    "GET", url, timeout=min(15, remaining), probe=probe
                )
            except (httpx.TransportError, TimeoutError, OSError):
                response = None
            if response is None or response.status_code in {429, 500, 502, 503, 504}:
                delay = retry_delay(response) if response is not None else 0.2
                if self.retries >= 2 or delay >= self.deadline - time.monotonic():
                    raise OAuthError("OAuth discovery is temporarily unavailable.")
                self.retries += 1
                await asyncio.sleep(delay)
                continue
            if probe:
                return response
            if response.is_redirect:
                location = response.headers.get("location")
                if not location or url in seen or redirects >= 3:
                    raise OAuthError("OAuth metadata redirect loop or limit exceeded.")
                try:
                    target = urljoin(url, location)
                    if _origin(target) != _origin(url):
                        return response
                except (ValueError, httpx.InvalidURL):
                    raise OAuthError("Invalid OAuth metadata redirect.") from None
                seen.add(url)
                url = target
                redirects += 1
                continue
            # Expose the final public URL, never the pinned socket address.
            response.request = httpx.Request("GET", url)
            return response

    async def challenge(self, url: str) -> str:
        """Check for a 401 without following redirects or sending credentials."""
        response = await self.get(url, probe=True)
        if response.status_code == 405:
            # POST-only transports can challenge an empty request. Send it
            # once, without an MCP message or any registration/token data.
            try:
                response = await self._request("POST", url, probe=True)
            except (httpx.TransportError, TimeoutError, OSError):
                raise OAuthError("OAuth challenge unavailable.") from None
        if response.status_code != 401:
            return ""
        return str(response.headers.get("www-authenticate", ""))

    async def public_client_document(self, url: str) -> dict[str, Any]:
        """Read the exact public URL once without credentials or redirects."""
        if not url.startswith("https://"):
            return {}
        try:
            response = await self._send(
                "GET",
                url,
                timeout=5,
                probe=False,
                data=None,
                body=None,
                headers={"Accept": "application/json"},
                public_only=True,
            )
            media_type = response.headers.get("content-type", "").partition(";")[0]
            if (
                response.status_code == 200
                and media_type.strip().lower() == "application/json"
            ):
                return metadata_object(response)
        except (OAuthError, httpx.HTTPError, TimeoutError, OSError):
            pass
        return {}

    async def post(
        self,
        url: str,
        *,
        data: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send once. Never include provider error bodies in exceptions."""
        step = "registration" if body is not None else "token exchange"
        try:
            response = await self._request(
                "POST", url, data=data, body=body, headers=headers
            )
        except (httpx.TransportError, TimeoutError, OSError):
            raise OAuthTokenError(
                f"OAuth {step} response was not received. Reconnect the account."
            ) from None
        if response.status_code == 429:
            raise OAuthTokenError(
                f"OAuth {step} was rate limited. Try again later.",
                retry_after=max(1, retry_delay(response)),
            )
        if response.status_code not in {200, 201}:
            try:
                error = response.json()
            except (ValueError, UnicodeError):
                error = None
            reason = error.get("error") if isinstance(error, dict) else None
            if not isinstance(reason, str):
                reason = None
            if (
                body is None
                and response.status_code in {400, 401}
                and reason in CLIENT_REJECTION_ERRORS
            ):
                raise OAuthClientRejectedError(
                    "OAuth client rejected.",
                    provider_error=reason if reason in PROTOCOL_ERRORS else "refused",
                )
            if body is not None and reason == "invalid_redirect_uri":
                raise OAuthRedirectRejectedError(
                    "OAuth registration failed. Register the Preloop callback URI "
                    "with the provider, then reconnect using that client ID."
                )
            raise OAuthTokenError(
                f"OAuth {step} failed (HTTP {response.status_code}). "
                + (
                    "Check the registered client and redirect URI."
                    if body is not None
                    else "Reconnect the account."
                ),
                provider_error=(
                    reason
                    if reason in PROTOCOL_ERRORS
                    else "refused"
                    if 400 <= response.status_code < 500
                    else None
                ),
            )
        return metadata_object(response)


def retry_delay(response: httpx.Response) -> float:
    """Honor Retry-After only when it fits the caller's deadline."""
    value = response.headers.get("retry-after", "0.2")
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = (
                parsedate_to_datetime(value) - datetime.now(timezone.utc)
            ).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = 0.2
    return max(0.0, min(delay, 86400)) if math.isfinite(delay) else 86400


def metadata_object(response: httpx.Response) -> dict[str, Any]:
    """Reject non-object or malformed JSON with a redacted message."""
    try:
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except (ValueError, UnicodeError):
        raise OAuthError("OAuth metadata or response is malformed.") from None


def well_known(url: str, name: str) -> list[str]:
    """RFC 8414/9728 path-aware location followed by origin fallback."""
    parsed = urlsplit(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return list(
        dict.fromkeys(
            [
                f"{origin}/.well-known/{name}{parsed.path.rstrip('/')}",
                f"{origin}/.well-known/{name}",
            ]
        )
    )


def authorization_locations(issuer: str) -> list[str]:
    """Try RFC 8414 insertion, OpenID insertion, then OpenID appending."""
    parsed = urlsplit(issuer)
    base = urlunsplit((*parsed[:2], parsed.path.rstrip("/"), "", ""))
    return list(
        dict.fromkeys(
            [
                well_known(base, "oauth-authorization-server")[0],
                well_known(base, "openid-configuration")[0],
                base + "/.well-known/openid-configuration",
            ]
        )
    )


async def _first_metadata(urls: list[str], http: OAuthHTTP) -> dict[str, Any] | None:
    for url in urls:
        response = await http.get(url)
        if response.status_code == 200:
            return metadata_object(response)
        if response.status_code not in {404, 405}:
            raise OAuthError("OAuth metadata could not be read.")
    return None


async def discover(
    resource: str, config: dict[str, Any], http: OAuthHTTP
) -> dict[str, Any]:
    """Bound the entire discovery, including DNS and endpoint validation."""
    try:
        async with asyncio.timeout(max(0, http.deadline - time.monotonic())):
            return await _discover(resource, config, http)
    except OAuthDiscoveryError:
        raise
    except OAuthHostError as exc:
        raise OAuthDiscoveryError("metadata_dns", str(exc)) from None
    except OAuthError as exc:
        raise OAuthError(f"OAuth discovery failed. {exc}") from None
    except (TimeoutError, OSError):
        raise OAuthError(
            "OAuth discovery deadline exceeded or DNS is unavailable."
        ) from None


def _matches_resource(endpoint: str, metadata_url: str, advertised: str) -> bool:
    """Bind the audience to the fetched RFC 9728 location and transport path."""
    transport = httpx.URL(endpoint)
    server = urlsplit(str(transport))
    location = urlsplit(metadata_url)
    prefix = "/.well-known/oauth-protected-resource"
    if (
        location[:2] != server[:2]
        or (location.query and location.query != server.query)
        or location.fragment
        or not location.path.startswith(prefix)
    ):
        return False
    path = location.path[len(prefix) :]
    if path and not path.startswith("/"):
        return False
    # A well-known document can name the exact transport, even at the root.
    # Normalize the authority but keep the path and query bound byte for byte.
    try:
        audience = urlsplit(advertised)
        if (
            audience.path == server.path
            and audience.query == server.query
            and httpx.URL(advertised) == transport
        ):
            return True
    except (ValueError, httpx.InvalidURL):
        return False
    origin = f"{location.scheme}://{location.netloc}"
    query = "?" + location.query if location.query else ""
    if path in {"", "/"}:
        # HTTP sends "/" for either spelling of an origin.
        return advertised in {origin + query, origin + "/" + query}
    return advertised == origin + path + query and (
        server.path == path or server.path.startswith(path + "/")
    )


async def _protected_metadata(
    endpoint: str, http: OAuthHTTP, header: str
) -> dict[str, Any] | None:
    """Use an explicit location exclusively, otherwise try the path then root."""
    match = re.search(
        r'\bresource_metadata\s*=\s*(?:"([^"\\]+)"|([^\s,]+))', header, re.I
    )
    if match:
        urls = [match.group(1) or match.group(2)]
    elif "resource_metadata" in header.lower():
        raise OAuthError("OAuth protected resource challenge is malformed.")
    else:
        urls = well_known(endpoint, "oauth-protected-resource")
    for url in urls:
        response = await http.get(url)
        if response.status_code != 200:
            if match:
                raise OAuthDiscoveryError(
                    "advertised", "Advertised OAuth resource metadata is unavailable."
                )
            if response.status_code in {404, 405} or response.is_redirect:
                continue
            raise OAuthError("OAuth metadata could not be read.")
        protected = metadata_object(response)
        advertised = protected.get("resource")
        if not advertised or not isinstance(advertised, str):
            raise OAuthDiscoveryError(
                "resource", "Resource metadata is missing resource."
            )
        if not _matches_resource(endpoint, str(response.url), advertised):
            raise OAuthDiscoveryError(
                "resource_mismatch",
                "OAuth resource metadata does not match the configured resource.",
            )
        return protected
    return None


def _challenge_scope(header: str, protected: dict[str, Any]) -> str | None:
    """Read one RFC 6750 Bearer scope, respecting quotes and scheme boundaries."""
    bearer = False
    seen = False
    scope = None
    for part in parse_http_list(header):
        # A scheme precedes the first auth-param. Subsequent parameters can
        # have whitespace around '=' and commas inside quoted strings.
        if not re.match(r"[^\s=]+\s*=", part):
            scheme, _, part = part.partition(" ")
            bearer = scheme.lower() == "bearer"
            if bearer and seen:
                return None
            seen |= bearer
        name, _, value = part.partition("=")
        if not bearer or name.strip().lower() != "scope":
            continue
        if scope is not None:
            return None
        scope = value.strip()
        if scope.startswith('"') and scope.endswith('"'):
            scope = scope[1:-1]
        # RFC 6749 §3.3 excludes quotes, backslashes and whitespace.
        if not all(
            re.fullmatch(r"[\x21\x23-\x5B\x5D-\x7E]+", token)
            and _supports(protected, "scopes_supported", token)
            for token in scope.split(" ")
        ):
            return None
    return scope


async def _discover(
    resource: str, config: dict[str, Any], http: OAuthHTTP
) -> dict[str, Any]:
    """Discover the protected resource, then its explicitly selected issuer."""
    endpoint = resource
    try:
        header = await http.challenge(endpoint)
        parsed = urlsplit(endpoint)
        if not header and parsed.path.endswith("/") and parsed.path != "/":
            candidate = urlunsplit(parsed._replace(path=parsed.path[:-1]))
            header = await http.challenge(candidate)
            if header:
                endpoint = candidate
    except OAuthHostError as exc:
        raise OAuthDiscoveryError("dns", str(exc)) from None
    protected = await _protected_metadata(endpoint, http, header)
    if protected is not None:
        resource = protected["resource"]
        issuers = protected.get("authorization_servers")
        if (
            not isinstance(issuers, list)
            or not issuers
            or not all(isinstance(item, str) and item for item in issuers)
        ):
            raise OAuthDiscoveryError(
                "authorization_servers",
                "Resource metadata is missing authorization_servers or has invalid entries.",
            )
        issuers = [ISSUER_ALIASES.get(item, item) for item in issuers]
        issuer = config.get("issuer")
        if isinstance(issuer, str):
            issuer = ISSUER_ALIASES.get(issuer, issuer)
        if issuer and issuer not in issuers:
            raise OAuthError("Configured OAuth issuer contradicts resource metadata.")
        if not issuer and len(issuers) != 1:
            raise OAuthError(
                "Several OAuth authorization servers are advertised. Configure an issuer explicitly."
            )
        issuer = issuer or issuers[0]
        parsed = urlsplit(issuer)
        if parsed.query or parsed.fragment:
            raise OAuthError("OAuth issuer must not contain a query or fragment.")
        await http.validate(issuer)
        urls = authorization_locations(issuer)
        metadata = await _first_metadata(urls, http)
        if metadata is None:
            # Paths can contain credentials. Describe the probes without exposing
            # any provider-controlled portion of the issuer in errors or redirects.
            if len(urls) == 2:
                raise OAuthDiscoveryError(
                    "issuer_root",
                    "No authorization server metadata at /.well-known/oauth-authorization-server "
                    "or /.well-known/openid-configuration.",
                )
            raise OAuthDiscoveryError(
                "issuer_path",
                "No authorization server metadata at /.well-known/oauth-authorization-server/{path}, "
                "/.well-known/openid-configuration/{path} or /{path}/.well-known/openid-configuration.",
            )
    else:
        resource = endpoint
        # Legacy MCP servers may publish AS metadata directly. Never try this
        # after an explicit challenge or contradictory resource metadata.
        origin = urlunsplit((*urlsplit(resource)[:2], "", "", ""))
        # Preserve the existing path and root OAuth probes before trying
        # additional OpenID locations on a legacy transport.
        urls = list(
            dict.fromkeys(
                well_known(resource, "oauth-authorization-server")
                + authorization_locations(resource)[1:]
                + authorization_locations(origin)[1:]
            )
        )
        metadata = await _first_metadata(urls, http)
        if metadata is None:
            raise OAuthDiscoveryError(
                "no_metadata",
                "No metadata found at the server path or root for "
                "/.well-known/oauth-protected-resource, /.well-known/oauth-authorization-server "
                "or /.well-known/openid-configuration.",
            )
    reported = metadata.get("issuer")
    if not isinstance(reported, str) or not reported:
        raise OAuthDiscoveryError("issuer", "Authorization metadata is missing issuer.")
    if protected is not None:
        if reported != issuer:
            raise OAuthDiscoveryError(
                "issuer_mismatch", "OAuth authorization metadata issuer mismatch."
            )
    else:
        if reported not in {resource, origin} or (
            config.get("issuer") and config["issuer"] != reported
        ):
            raise OAuthDiscoveryError(
                "issuer_mismatch", "Legacy OAuth metadata issuer mismatch."
            )
        issuer = reported
    for field in ("authorization_endpoint", "token_endpoint"):
        if not isinstance(metadata.get(field), str) or not metadata[field]:
            raise OAuthDiscoveryError(
                field, f"Authorization metadata is missing {field}."
            )
        await http.validate(metadata[field])
    for field in ("registration_endpoint", "revocation_endpoint"):
        if metadata.get(field):
            await http.validate(metadata[field])
    if not _supports(metadata, "code_challenge_methods_supported", "S256"):
        raise OAuthError("OAuth provider does not support S256 PKCE.")
    if not _supports(metadata, "response_types_supported", "code"):
        raise OAuthError("OAuth provider does not support authorization code flow.")
    if not _supports(metadata, "grant_types_supported", "authorization_code"):
        raise OAuthError("OAuth provider does not support authorization code grants.")
    return {
        **metadata,
        "issuer": issuer,
        "resource": resource,
        "server_url": endpoint,
        "challenge_scope": _challenge_scope(header, protected) if protected else None,
    }


def _supports(metadata: dict[str, Any], key: str, value: str) -> bool:
    values = metadata.get(key, [value])
    return (
        isinstance(values, list)
        and all(isinstance(item, str) for item in values)
        and value in values
    )


def client_metadata_url(redirect_uri: str) -> str:
    """Locate the public client document next to the configured callback."""
    return redirect_uri.rsplit("/", 1)[0] + "/client.json"


async def _register_client(
    config: dict[str, Any],
    metadata: dict[str, Any],
    redirect_uri: str,
    method: str,
    http: OAuthHTTP,
) -> dict[str, Any]:
    """Prefer an advertised public client document, then dynamic registration."""
    if (
        not config.get("client_secret")
        and method == "none"
        and metadata.get("client_id_metadata_document_supported") is True
        and _supports(metadata, "token_endpoint_auth_methods_supported", "none")
    ):
        client_id = client_metadata_url(redirect_uri)
        document = await http.public_client_document(client_id)
        if (
            document.get("client_id") == client_id
            and document.get("redirect_uris") == [redirect_uri]
            and document.get("token_endpoint_auth_method") == "none"
            and isinstance(document.get("client_name"), str)
            and document["client_name"].strip()
            and "client_secret" not in document
        ):
            return document

    endpoint = metadata.get("registration_endpoint")
    if endpoint:
        requested_method = next(
            (
                candidate
                for candidate in ("none", "client_secret_basic", "client_secret_post")
                if _supports(
                    metadata, "token_endpoint_auth_methods_supported", candidate
                )
            ),
            None,
        )
        if requested_method is None:
            raise OAuthError(
                "OAuth registration has no supported token_endpoint_auth_method."
            )
        return await http.post(
            endpoint,
            body={
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": requested_method,
                "client_name": "Preloop MCP Proxy",
            },
        )
    raise OAuthError(
        "Dynamic client registration is unavailable. Configure a client_id explicitly."
    )


async def configure_client(
    config: dict[str, Any], metadata: dict[str, Any], redirect_uri: str, http: OAuthHTTP
) -> dict[str, Any]:
    """Use an explicit client, published client metadata, or dynamic registration."""
    result = dict(config)
    if (
        "scope" not in result
        and "scopes" not in result
        and metadata.get("challenge_scope")
    ):
        result["scope"] = metadata["challenge_scope"]
    if result.get("client_id") and not isinstance(result["client_id"], str):
        raise OAuthError("OAuth client_id must be a string.")
    scopes = result.get("scope", result.get("scopes", ""))
    if not isinstance(scopes, str) and not (
        isinstance(scopes, list) and all(isinstance(item, str) for item in scopes)
    ):
        raise OAuthError("OAuth scopes must be a string or a list of strings.")
    method = result.get(
        "token_endpoint_auth_method",
        "client_secret_post" if result.get("client_secret") else "none",
    )
    if not result.get("client_id"):
        registered = await _register_client(
            result, metadata, redirect_uri, method, http
        )
        client_id = registered.get("client_id")
        if not isinstance(client_id, str) or not client_id.strip():
            raise OAuthError("OAuth registration returned an invalid client_id.")
        redirects = registered.get("redirect_uris")
        if (
            not isinstance(redirects, list)
            or not all(isinstance(uri, str) and uri for uri in redirects)
            or redirect_uri not in redirects
        ):
            raise OAuthError("OAuth registration returned incompatible redirect_uris.")

        secret = registered.get("client_secret")
        if "client_secret" in registered and (
            not isinstance(secret, str) or not secret.strip()
        ):
            raise OAuthError("OAuth registration returned an invalid client_secret.")
        # RFC 7591 defaults confidential clients to HTTP Basic when omitted.
        method = registered.get(
            "token_endpoint_auth_method", "client_secret_basic" if secret else "none"
        )
        if (
            method not in ("none", "client_secret_basic", "client_secret_post")
            or not _supports(metadata, "token_endpoint_auth_methods_supported", method)
            or (method == "none" and secret is not None)
        ):
            raise OAuthError(
                "OAuth registration returned an incompatible token_endpoint_auth_method."
            )
        if method != "none" and secret is None:
            raise OAuthError(
                "OAuth registration did not return a required client_secret."
            )
        result["client_id"] = client_id
        result.pop(REGISTERED_CLIENT, None)
        if client_id != client_metadata_url(redirect_uri):
            result[REGISTERED_CLIENT] = True
        result.pop("client_secret", None)
        if secret is not None:
            result["client_secret"] = secret
    if (
        not isinstance(method, str)
        or method
        not in {
            "none",
            "client_secret_post",
            "client_secret_basic",
        }
        or not _supports(metadata, "token_endpoint_auth_methods_supported", method)
    ):
        raise OAuthError("OAuth client authentication method is unsupported.")
    if method != "none" and not result.get("client_secret"):
        raise OAuthError("The configured OAuth client requires a client secret.")
    result.update(
        {
            key: metadata[key]
            for key in (
                "issuer",
                "resource",
                "authorization_endpoint",
                "token_endpoint",
                "revocation_endpoint",
                "authorization_response_iss_parameter_supported",
            )
            if key in metadata
        }
    )
    result["token_endpoint_auth_method"] = method
    result["redirect_uri"] = redirect_uri
    return result


def validate_authorization_params(value: Any) -> dict[str, str]:
    """Return extra authorization query parameters after validating them.

    Args:
        value: ``auth_config.authorization_params`` (may be None).

    Returns:
        The parameters as a string-to-string mapping.

    Raises:
        OAuthError: If the value is not a mapping of non-empty string keys to
            string values, or names a parameter owned by the PKCE flow.
    """
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and key and isinstance(item, str)
        for key, item in value.items()
    ):
        raise OAuthError(
            "OAuth authorization_params must map parameter names to strings."
        )
    reserved = sorted(PROTECTED_AUTHORIZATION_PARAMS.intersection(value))
    if reserved:
        raise OAuthError(
            "OAuth authorization_params must not set: " + ", ".join(reserved) + "."
        )
    return dict(value)


def authorization_url(config: dict[str, Any], state: str, verifier: str) -> str:
    """Bind S256, exact redirect, scopes and resource to the selected issuer."""
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    scope = config.get("scope", config.get("scopes", ""))
    if isinstance(scope, list):
        scope = " ".join(scope)
    params = {
        "response_type": "code",
        "client_id": config["client_id"],
        "redirect_uri": config["redirect_uri"],
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": config["resource"],
    }
    if scope:
        params["scope"] = scope
    extra = {
        **DEFAULT_AUTHORIZATION_PARAMS.get(str(config.get("issuer", "")), {}),
        **validate_authorization_params(config.get("authorization_params")),
    }
    params.update(extra)
    endpoint = str(config["authorization_endpoint"])
    if any(key in params for key, _ in parse_qsl(urlsplit(endpoint).query)):
        raise OAuthError(
            "OAuth authorization endpoint contains conflicting parameters."
        )
    return endpoint + ("&" if "?" in endpoint else "?") + urlencode(params)


async def request_tokens(
    config: dict[str, Any],
    http: OAuthHTTP,
    *,
    code: str | None = None,
    verifier: str | None = None,
) -> dict[str, Any]:
    """Exchange once; validate the entire token pair before persisting either."""
    data = {"client_id": config["client_id"], "resource": config["resource"]}
    if code is not None:
        data.update(
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier or "",
            redirect_uri=config["redirect_uri"],
        )
    else:
        data.update(grant_type="refresh_token", refresh_token=config["refresh_token"])
    headers = {}
    method = config.get("token_endpoint_auth_method", "none")
    if method == "client_secret_post":
        data["client_secret"] = config["client_secret"]
    elif method == "client_secret_basic":
        from urllib.parse import quote_plus

        pair = (
            quote_plus(config["client_id"]) + ":" + quote_plus(config["client_secret"])
        )
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        del data["client_id"]
    token = await http.post(config["token_endpoint"], data=data, headers=headers)
    if (
        not isinstance(token.get("access_token"), str)
        or not token["access_token"]
        or str(token.get("token_type", "Bearer")).lower() != "bearer"
    ):
        raise OAuthTokenError(
            "OAuth provider returned an invalid access token. Reconnect the account."
        )
    result = {**config, "access_token": token["access_token"], "token_type": "Bearer"}
    identity = token.get("preferred_username") or token.get("username")
    if isinstance(identity, str) and identity.strip():
        result["provider_identity"] = identity[:255]
    if "refresh_token" in token:
        if not isinstance(token["refresh_token"], str) or not token["refresh_token"]:
            raise OAuthTokenError(
                "OAuth provider returned an invalid refresh token. Reconnect the account."
            )
        result["refresh_token"] = token["refresh_token"]
    # An omitted expiry means unknown, not the old (already expired) value.
    result.pop("expires_at", None)
    if "expires_in" in token:
        expiry = token["expires_in"]
        if (
            isinstance(expiry, bool)
            or not isinstance(expiry, (int, float))
            or not 0 < expiry < 315360000
        ):
            raise OAuthTokenError(
                "OAuth provider returned an invalid expiry. Reconnect the account."
            )
        result["expires_at"] = time.time() + expiry
    if isinstance(token.get("scope"), str):
        result["scope"] = token["scope"]
    return result


class UpstreamMCPOAuthService:
    """Runtime resolver; each CRUD operation owns and closes its DB session."""

    def __init__(
        self,
        *,
        session_factory: Any = None,
        http_factory: Callable[[], OAuthHTTP] = OAuthHTTP,
    ) -> None:
        self.session_factory = session_factory
        self.http_factory = http_factory

    async def _db(self, operation: str, *args: Any, **kwargs: Any) -> Any:
        from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth
        from preloop.models.db.session import get_session_factory

        def run() -> Any:
            factory = self.session_factory or get_session_factory()
            with factory() as db:
                return getattr(crud_upstream_mcp_oauth, operation)(db, *args, **kwargs)

        return await asyncio.to_thread(run)

    async def credentials(
        self,
        server_id: Any,
        *,
        force_version: int | None = None,
        connection_id: Any = None,
    ) -> Any:
        """Read before every session; serialize refresh without caching grants.

        Each attempt runs to its end even if the caller is cancelled. A provider
        that rotates refresh tokens has already retired the old one when it
        answers, so stopping between the claim and the stored result would sign
        the member out. Waiting for another request's refresh ends with the
        caller.

        Args:
            server_id: Upstream MCP server.
            force_version: Refresh if this version is still current.
            connection_id: Member or machine connection; None for the server's.

        Returns:
            The current credential snapshot.
        """
        deadline = time.monotonic() + 17
        while time.monotonic() < deadline:
            attempt = asyncio.create_task(
                self._read_or_refresh(server_id, force_version, connection_id)
            )
            _refreshes.add(attempt)
            attempt.add_done_callback(_finish_refresh)
            snapshot, refreshed = await asyncio.shield(attempt)
            if snapshot is not None:
                return snapshot
            if refreshed:
                # Re-read the winning version, including any concurrent disconnect.
                force_version = None
            else:
                await asyncio.sleep(0.05)
        error = OAuthError("OAuth refresh is in progress. Try the request again later.")
        error.reason = "retry_later"  # type: ignore[attr-defined]
        raise error

    async def _read_or_refresh(
        self, server_id: Any, force_version: int | None, connection_id: Any
    ) -> tuple[Any, bool]:
        """Read the credential once, refreshing it if this call claims the lease.

        Args:
            server_id: Upstream MCP server.
            force_version: Refresh if this version is still current.
            connection_id: Member or machine connection; None for the server's.

        Returns:
            The usable snapshot or None, and whether a refresh was stored. None
            without a refresh means another request holds the lease.
        """
        from preloop.models.crud.upstream_mcp_oauth import OAuthContextError

        snapshot = await self._db(
            "prepare",
            server_id,
            force_version=force_version,
            **({"connection_id": connection_id} if connection_id is not None else {}),
        )
        if snapshot is None or snapshot.lease_id is None:
            return snapshot, False
        try:
            config = await request_tokens(snapshot.config, self.http_factory())
        except (OAuthError, KeyError) as error:
            retry_after = (
                error.retry_after if isinstance(error, OAuthTokenError) else None
            )
            await self._db(
                "fail",
                snapshot,
                retry_after=retry_after,
                provider_error=error.provider_error
                if isinstance(error, OAuthTokenError)
                else None,
            )
            raise OAuthError(
                "OAuth refresh failed. Reconnect the account or retry after the provider rate limit."
            ) from None
        if not await self._db("complete", snapshot, config):
            raise OAuthContextError(
                "OAuth configuration changed during refresh. Start a new connection."
            )
        return None, True

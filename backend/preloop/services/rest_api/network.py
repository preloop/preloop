"""Where a REST API service may connect, and the connection itself.

The host is resolved once, every answer is checked, and the checked address is
dialled. A name cannot pass the check and then point somewhere else.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import zlib
from urllib.parse import urljoin, urlsplit

import httpx

from preloop.config import settings
from preloop.services.rest_api.errors import RestApiError, RestApiUnreachableError
from preloop.services.rest_api.openapi import MAX_DOCUMENT_BYTES

logger = logging.getLogger(__name__)

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

#: Request extension with a query that must not be logged. The transport adds it
#: below the client, where logging and error reporting record the address.
PRIVATE_QUERY = "preloop_private_query"

#: Ranges in which cloud providers run metadata, credential and platform services
#: outside the link-local range. The whole range is closed, because a provider may
#: add services next to the known one.
_METADATA = tuple(
    ipaddress.ip_network(network)
    for network in (
        "100.100.100.0/24",  # Alibaba Cloud
        "168.63.129.16/32",  # Azure
        "192.0.0.0/24",  # Oracle Cloud, in a block reserved for protocols
        "fd00:42::/64",  # Scaleway
        "fd00:100::100:0/112",  # Alibaba Cloud
        "fd00:a9fe::/32",  # Akamai
        "fd00:c1::/64",  # Oracle Cloud
        "fd00:ec2::/32",  # AWS, including EKS credentials
        "fd20:ce::/64",  # Google Cloud
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")

#: A document address may redirect, for example to a versioned file.
_MAX_REDIRECTS = 3
_DOCUMENT_SECONDS = 30


def allowed_networks() -> list[IPNetwork]:
    """Ranges the operator opened for REST APIs besides the public internet."""
    networks: list[IPNetwork] = []
    for part in settings.rest_api_allowed_cidrs.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring an invalid REST_API_ALLOWED_CIDRS entry")
    return networks


def check_url(url: str) -> httpx.URL:
    """Validate the form of an address without resolving it.

    Args:
        url: Absolute http or https address.

    Returns:
        The parsed address.

    Raises:
        RestApiError: If it is not a plain http or https address.
    """
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and "\\" not in url
            and not any(ord(char) <= 32 or ord(char) == 127 for char in url)
            and (parts.port is None or parts.port > 0)
        )
        parsed = httpx.URL(url) if valid else None
    except (ValueError, httpx.InvalidURL):
        parsed = None
    if parsed is None or not parsed.host:
        raise RestApiError("Enter a full https address without a user name or spaces.")
    return parsed


def normalize_base_url(url: str) -> str:
    """Validate a base URL that operation paths are appended to.

    Args:
        url: Address entered by an administrator.

    Returns:
        The address without a trailing slash.

    Raises:
        RestApiError: If the address carries a query or fragment, or is invalid.
    """
    check_url(url)
    parts = urlsplit(url)
    if "?" in url or "#" in url:
        raise RestApiError("The base URL cannot have a query or a fragment.")
    if any(segment in {".", ".."} for segment in parts.path.split("/")):
        raise RestApiError("The base URL cannot have dot segments.")
    literal = _literal(parts.hostname or "")
    if literal is not None:
        _check_address(literal, parts.scheme, allowed_networks())
    elif parts.scheme != "https" and not allowed_networks():
        raise RestApiError("Use https. A credential must not travel unencrypted.")
    return url.rstrip("/")


def origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port, with default ports made equal."""
    parsed = httpx.URL(url)
    return parsed.scheme, parsed.host, parsed.port


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        return None


def _is_metadata(address: IPAddress) -> bool:
    """Whether a cloud provider may answer here with credentials of the machine.

    Providers often repeat 169.254 (a9fe) in a private IPv6 address, so every
    such address counts, also of a provider that is not listed.
    """
    if any(address in network for network in _METADATA):
        return True
    return (
        isinstance(address, ipaddress.IPv6Address)
        and address.is_private
        and "a9fe" in address.exploded.split(":")
    )


def _check_address(address: IPAddress, scheme: str, networks: list[IPNetwork]) -> None:
    """Refuse an address outside the public internet and the opened ranges."""
    if isinstance(address, ipaddress.IPv6Address):
        # The IPv4 address a translated IPv6 address leads to.
        address = (
            address.ipv4_mapped
            or address.sixtofour
            or (
                ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
                if address in _NAT64
                else address
            )
        )
    if (
        address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or _is_metadata(address)
        # ::1 is in a reserved range. It is private, like 127.0.0.1.
        or (address.is_reserved and not address.is_loopback)
    ):
        raise RestApiError("This address is not allowed for a REST API.")
    if any(address in network for network in networks):
        return
    # Site-local addresses are the older form of private ones.
    if not address.is_global or getattr(address, "is_site_local", False):
        raise RestApiError(
            "This address is on a private network. On a self-hosted instance an "
            "operator can allow it with REST_API_ALLOWED_CIDRS."
        )
    if scheme != "https":
        raise RestApiError("Use https. A credential must not travel unencrypted.")


async def _resolve(host: str, port: int) -> list[IPAddress]:
    literal = _literal(host)
    if literal is not None:
        return [literal]
    try:
        entries = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError):
        raise RestApiUnreachableError("Could not resolve the host name.") from None
    return [
        ipaddress.ip_address(str(entry[4][0]).split("%", 1)[0]) for entry in entries
    ]


class PinnedTransport(httpx.AsyncBaseTransport):
    """Dial only an address that passed the policy, keeping Host and TLS name."""

    def __init__(self) -> None:
        self._transport = httpx.AsyncHTTPTransport(trust_env=False)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Check every resolved address, then send to the first one."""
        # The ASCII form: another encoding of the name could be another host.
        url = request.url
        host = url.raw_host.decode("ascii")
        extensions = dict(request.extensions)
        private = extensions.pop(PRIVATE_QUERY, "")
        port = url.port or (443 if url.scheme == "https" else 80)
        addresses = await _resolve(host, port)
        networks = allowed_networks()
        for address in addresses:
            _check_address(address, url.scheme, networks)
        if not addresses:
            raise RestApiUnreachableError("Could not resolve the host name.")
        pinned_url = url.copy_with(host=str(addresses[0]), fragment=None)
        if private:
            separator = "&" if url.query else "?"
            pinned_url = httpx.URL(f"{pinned_url}{separator}{private}")
        pinned = httpx.Request(
            request.method,
            pinned_url,
            headers=request.headers,
            stream=request.stream,
            extensions={**extensions, "sni_hostname": host},
        )
        return await self._transport.handle_async_request(pinned)

    async def aclose(self) -> None:
        """Close the wrapped transport."""
        await self._transport.aclose()


def http_client(timeout: float) -> httpx.AsyncClient:
    """A client without proxies, cookies from the environment or redirects."""
    return httpx.AsyncClient(
        transport=PinnedTransport(),
        timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
        follow_redirects=False,
        trust_env=False,
    )


async def read_limited(response: httpx.Response, limit: int) -> bytes | None:
    """Read and decompress a body, or return None when it exceeds the limit.

    Decompression is bounded too, so a small answer cannot fill the memory.

    Raises:
        RestApiError: If the body uses an unknown or broken compression.
    """
    raw = bytearray()
    async for chunk in response.aiter_raw():
        raw.extend(chunk)
        if len(raw) > limit:
            return None
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding in {"", "identity"} or not raw:
        return bytes(raw)
    if encoding not in {"gzip", "x-gzip", "deflate"}:
        raise RestApiError("The answer uses an unsupported compression.")
    try:
        # 32 detects a gzip or zlib header.
        body = zlib.decompressobj(zlib.MAX_WBITS | 32).decompress(bytes(raw), limit + 1)
    except zlib.error:
        raise RestApiError("The answer could not be decompressed.") from None
    return None if len(body) > limit else body


async def fetch_document(url: str) -> tuple[str, str]:
    """Download an OpenAPI document. No credential is sent.

    Args:
        url: Address of the document.

    Returns:
        The text and the address it was finally read from.

    Raises:
        RestApiError: If the address is refused or has no readable document.
    """
    try:
        async with asyncio.timeout(_DOCUMENT_SECONDS):
            async with http_client(15.0) as client:
                for _ in range(_MAX_REDIRECTS + 1):
                    target = check_url(url)
                    async with client.stream(
                        "GET",
                        target.copy_with(query=None),
                        headers={
                            "Accept": "application/json, application/yaml, */*;q=0.5",
                            "Accept-Encoding": "gzip",
                            "User-Agent": "Preloop",
                        },
                        # A redirect may lead to a signed address.
                        extensions={PRIVATE_QUERY: target.query.decode("ascii")},
                    ) as response:
                        if response.has_redirect_location:
                            url = urljoin(url, response.headers["location"])
                            continue
                        if response.status_code != 200:
                            raise RestApiError(
                                "The OpenAPI address answered with HTTP "
                                f"{response.status_code}. If it needs a sign-in, "
                                "download the document and upload it."
                            )
                        body = await read_limited(response, MAX_DOCUMENT_BYTES)
                    if body is None:
                        raise RestApiError("The OpenAPI document is larger than 5 MB.")
                    try:
                        return body.decode("utf-8-sig"), url
                    except UnicodeDecodeError:
                        raise RestApiError(
                            "The OpenAPI document is not UTF-8 text."
                        ) from None
                raise RestApiError("The OpenAPI address redirects too often.")
    except RestApiUnreachableError as error:
        raise RestApiError(str(error)) from None
    except (httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError):
        raise RestApiError("Could not read the OpenAPI address.") from None

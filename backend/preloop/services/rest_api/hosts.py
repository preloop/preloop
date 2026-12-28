"""Compare the host that receives requests with the servers of the API document."""

from __future__ import annotations

from collections.abc import Sequence

import httpx


def host_of(url: str) -> str:
    """Host and port of an address, without a default port.

    Args:
        url: Any address.

    Returns:
        The host in its ASCII form, or nothing for an unusable address.
    """
    try:
        return httpx.URL(url).netloc.decode("ascii")
    except (httpx.InvalidURL, ValueError):
        return ""


def _is_plain(url: str) -> bool:
    return url.strip().lower().startswith("http://")


def host_warnings(base_url: str, document_urls: Sequence[str] | None) -> list[str]:
    """Say when requests go to a host that the API document does not name.

    Plain http to a host that the document names only with https counts as well.

    Args:
        base_url: Address that receives the requests and the credential.
        document_urls: Base URLs of the document, or None when they are unknown.

    Returns:
        One warning, or nothing when the document names the host.
    """
    host = host_of(base_url)
    if document_urls is None:
        return [
            f"Requests go to {host}. The servers of the OpenAPI document are not "
            "known yet. Refresh the document to compare them."
        ]
    named = list(dict.fromkeys(filter(None, map(host_of, document_urls))))
    if host in named:
        if not _is_plain(base_url) or any(
            _is_plain(url) for url in document_urls if host_of(url) == host
        ):
            return []
        return [
            f"Requests go to http://{host} unencrypted, but the OpenAPI document "
            f"points to https://{host}. Check the base URL."
        ]
    if not named:
        return [
            f"Requests go to {host}. The OpenAPI document names no server, so "
            "check the base URL."
        ]
    return [
        f"Requests go to {host}, but the OpenAPI document points to "
        f"{', '.join(named)}. Check the base URL."
    ]

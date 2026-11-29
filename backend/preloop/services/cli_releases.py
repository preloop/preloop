"""Find published GitHub releases that an installed CLI can download."""

import asyncio
import logging
import re
from time import monotonic
from weakref import WeakValueDictionary

import httpx

logger = logging.getLogger(__name__)

_RELEASES_URL = "https://api.github.com/repos/preloop/preloop/releases"
# The CLI constructs its download URL by prepending "v" to the version.
_STABLE_TAG = re.compile(
    r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
# One target is advertised to every platform. The updater verifies SHA256SUMS.
_CLI_ASSETS = {
    "SHA256SUMS",
    "preloop-darwin-amd64",
    "preloop-darwin-arm64",
    "preloop-linux-amd64",
    "preloop-linux-arm64",
    "preloop-windows-amd64.exe",
    "preloop-windows-arm64.exe",
}
_cached_version = ""
_expires_at = 0.0
# A contended asyncio.Lock belongs to its loop. Keep it only while in use so
# closed event loops can be collected after their refresh completes.
_refresh_locks: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    WeakValueDictionary()
)


def _stable_tag(release: object) -> str:
    """Return the stable tag when the release and its CLI assets are published."""
    if not isinstance(release, dict) or not release.get("published_at"):
        return ""
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return ""
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not _STABLE_TAG.fullmatch(tag):
        return ""
    assets = release.get("assets")
    if not isinstance(assets, list):
        return ""
    uploaded = {
        asset["name"]
        for asset in assets
        if isinstance(asset, dict)
        and asset.get("state") == "uploaded"
        and isinstance(asset.get("name"), str)
    }
    return tag if _CLI_ASSETS <= uploaded else ""


async def _fetch_latest_cli_version() -> str:
    """Find the highest stable version, including releases beyond the first page."""
    latest = ""
    latest_parts: tuple[int, ...] = ()
    async with httpx.AsyncClient() as client:
        page = 1
        while True:
            response = await client.get(
                _RELEASES_URL, params={"per_page": 100, "page": page}
            )
            response.raise_for_status()
            releases = response.json()
            if not isinstance(releases, list):
                return ""
            for release in releases:
                tag = _stable_tag(release)
                if tag:
                    version = tag[1:]
                    parts = tuple(map(int, version.partition("+")[0].split(".")))
                    if parts > latest_parts:
                        latest_parts, latest = parts, version
            if "next" not in response.links:
                return latest
            page += 1


async def get_latest_cli_version() -> str:
    """Return a cached installable CLI version, or an empty string on failure."""
    global _cached_version, _expires_at
    if monotonic() < _expires_at:
        return _cached_version
    lock = _refresh_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    async with lock:
        if monotonic() >= _expires_at:
            try:
                # Legacy CLI checks have a five-second deadline for the whole GET.
                async with asyncio.timeout(3):
                    _cached_version = await _fetch_latest_cli_version()
            except (httpx.HTTPError, TimeoutError, ValueError):
                logger.debug("CLI release lookup failed", exc_info=True)
                _cached_version = ""
            _expires_at = monotonic() + (3600 if _cached_version else 60)
        return _cached_version

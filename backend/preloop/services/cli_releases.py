"""Published GitHub releases usable by the standalone CLI updater."""

import asyncio
import logging
import re
from time import monotonic

import httpx
from pydantic import BaseModel, ValidationError

from preloop.config import MAX_CLIENT_VERSION, MIN_CLIENT_VERSION

logger = logging.getLogger(__name__)
_RELEASES_URL = "https://api.github.com/repos/preloop/preloop/releases"
# Release binaries and checksum manifest consumed by cli/internal/version.
_REQUIRED_ASSETS = {"SHA256SUMS"} | {
    f"preloop-{platform}-{arch}{'.exe' if platform == 'windows' else ''}"
    for platform in ("linux", "darwin", "windows")
    for arch in ("amd64", "arm64")
}
_RELEASE_VERSION = re.compile(
    r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
    re.ASCII,
)
# A compact Python tag like v1.2.3b10 denotes the same stage as v1.2.3-beta.10.
_COMPACT_PRE = re.compile(
    r"^(\d+\.\d+\.\d+)[._-]?([ab])(?:[._-]?(\d+))?(?=\+|\Z)", re.I | re.ASCII
)
_ALPHA_BETA = re.compile(r"(?:^|[.-])(?:alpha|beta)\d*(?:$|[.-])", re.I | re.ASCII)


# Cache the release catalog, never a per-request version or a deployment version.
_refresh_lock = asyncio.Lock()
_expires_at = 0.0
_catalog: tuple[tuple[str, bool], ...] = ()


def _semver_spelling(version: str) -> str:
    """Expand compact alpha/beta tags for comparison, keeping download tags intact."""
    match = _COMPACT_PRE.match(version)
    if not match:
        return version
    core, stage, number = match.groups()
    label = "alpha" if stage.lower() == "a" else "beta"
    return f"{core}-{label}.{number or '0'}{version[match.end() :]}"


def _version_order(
    version: str,
) -> tuple[tuple[int, ...], bool, tuple[tuple[bool, int | str], ...]]:
    """Order SemVer cores and prerelease identifiers, ignoring build metadata."""
    core, _, pre = _semver_spelling(version).partition("+")[0].partition("-")
    identifiers = tuple(
        (False, int(part)) if part.isdigit() else (True, part)
        for part in pre.split(".")
    )
    return tuple(map(int, core.split("."))), not pre, identifiers


async def _published_releases() -> tuple[tuple[str, bool], ...]:
    """Read complete releases and order them by version, preserving tag spelling."""
    eligible: dict[str, bool] = {}
    async with httpx.AsyncClient(timeout=3) as client:
        page = 1
        while True:
            response = await client.get(
                _RELEASES_URL, params={"per_page": 100, "page": page}
            )
            response.raise_for_status()
            releases = response.json()
            if not isinstance(releases, list):
                raise ValueError("Expected a GitHub releases list")
            for release in releases:
                candidate = _eligible_release(release)
                if candidate:
                    version, default_channel = candidate
                    eligible[version] = default_channel
            if "next" not in response.links:
                break
            page += 1
    return tuple(
        sorted(eligible.items(), key=lambda item: _version_order(item[0]), reverse=True)
    )


class _Asset(BaseModel):
    name: str
    size: int
    state: str


class _Release(BaseModel):
    tag_name: str
    draft: bool
    published_at: str | None
    assets: list[_Asset]


def _eligible_release(record: object) -> tuple[str, bool] | None:
    """Return the downloadable tag version and whether it can be offered by default."""
    try:
        release = _Release.model_validate(record, strict=True)
    except ValidationError:
        return None
    if (
        release.draft
        or not release.published_at
        or not release.tag_name.startswith("v")
    ):
        return None
    version = release.tag_name.removeprefix("v")
    semver = _semver_spelling(version)
    if not _RELEASE_VERSION.fullmatch(semver):
        return None
    assets = {
        asset.name
        for asset in release.assets
        if asset.state == "uploaded" and asset.size > 0
    }
    if not _REQUIRED_ASSETS.issubset(assets):
        return None
    pre = semver.partition("+")[0].partition("-")[2]
    return version, _ALPHA_BETA.search(pre) is None


async def cli_release_version(*, pre: bool = False, version: str = "") -> str:
    """Select the newest downloadable CLI, skipping alpha and beta by default.

    Args:
        pre: Include alpha and beta releases when selecting the newest version.
        version: Select this exact release, with or without its tag prefix.

    Returns:
        Public version string, or an empty string if an update cannot be verified.
    """
    global _catalog, _expires_at
    async with _refresh_lock:
        if monotonic() >= _expires_at:
            try:
                async with asyncio.timeout(3):
                    _catalog = await _published_releases()
                _expires_at = monotonic() + 600
            except (httpx.HTTPError, ValueError, TimeoutError) as exc:
                logger.warning("CLI release lookup failed: %s", type(exc).__name__)
                _catalog = ()
                _expires_at = monotonic() + 60
    bounds = [
        _semver_spelling(v) if v else ""
        for v in (MIN_CLIENT_VERSION, MAX_CLIENT_VERSION)
    ]
    if not all(_RELEASE_VERSION.fullmatch(v) for v in bounds if v):
        return ""
    minimum, maximum = (_version_order(v) if v else None for v in bounds)
    for candidate, default_channel in _catalog:
        order = _version_order(candidate)
        if (minimum is not None and order < minimum) or (
            maximum is not None and order > maximum
        ):
            continue
        if version:
            if version.removeprefix("v") == candidate:
                return candidate
        elif pre or default_channel:
            return candidate
    return ""

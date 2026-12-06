"""The CLI manifest this instance pins (#2867).

The release workflow renders ``preloop/static/installers/cli-manifest.json``
from the release's ``SHA256SUMS`` before the images are built, so an instance
serves the hashes of the CLI it shipped with and never fetches them at run
time from the host the binary is downloaded from. A development build has no
file and serves 404; the organization bootstrap then reports
``failed: no_manifest``.

An operator can pin a different CLI (a hotfix) without an instance release by
pointing ``PRELOOP_CLI_MANIFEST_FILE`` at a file with the same schema. A file
that does not validate is never served.
"""

from __future__ import annotations

import json
import logging
import os
import re
from importlib.resources import files
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

SCHEMA = "preloop.cli-manifest.v1"
OVERRIDE_ENV = "PRELOOP_CLI_MANIFEST_FILE"
#: The six platforms every release builds; the manifest must list them all.
PLATFORMS = (
    "darwin-arm64",
    "darwin-amd64",
    "linux-amd64",
    "linux-arm64",
    "windows-amd64",
    "windows-arm64",
)
_MAX_BYTES = 64 * 1024
_HEX64 = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?")
_SIGNATURE_KINDS = {"apple-notarized", "authenticode"}


class ManifestError(ValueError):
    """The manifest file does not match the schema."""


def _validate_asset(platform: str, asset: Any) -> None:
    if not isinstance(asset, dict):
        raise ManifestError(f"{platform}: not an object")
    unknown = set(asset) - {"url", "sha256", "size", "signature"}
    if unknown:
        raise ManifestError(f"{platform}: unknown fields {sorted(unknown)}")
    url = asset.get("url")
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 512:
        raise ManifestError(f"{platform}: url must be https")
    if not isinstance(asset.get("sha256"), str) or not _HEX64.fullmatch(
        asset["sha256"]
    ):
        raise ManifestError(f"{platform}: sha256 must be 64 lowercase hex")
    size = asset.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ManifestError(f"{platform}: size must be a positive integer")
    signature = asset.get("signature")
    if signature is not None:
        # Optional until platform signing exists (#1343): when present, the
        # starter and the runner's self-update verify it with the platform
        # tool and refuse an asset that fails.
        if not isinstance(signature, dict) or signature.get("kind") not in (
            _SIGNATURE_KINDS
        ):
            raise ManifestError(f"{platform}: unknown signature kind")
        identity = signature.get("identity")
        if not isinstance(identity, str) or not 0 < len(identity) <= 256:
            raise ManifestError(f"{platform}: signature identity required")
        if set(signature) - {"kind", "identity"}:
            raise ManifestError(f"{platform}: unknown signature fields")


def validate(document: Any) -> dict[str, Any]:
    """Check a manifest document against ``preloop.cli-manifest.v1``.

    Args:
        document: Parsed JSON.

    Returns:
        The document, unchanged.

    Raises:
        ManifestError: When any field is missing, malformed or unknown.
    """
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ManifestError("schema must be " + SCHEMA)
    if set(document) - {"schema", "version", "min_version", "assets"}:
        raise ManifestError("unknown top-level fields")
    for key in ("version", "min_version"):
        if not isinstance(document.get(key), str) or not _VERSION.fullmatch(
            document[key]
        ):
            raise ManifestError(f"{key} must be a release version")
    assets = document.get("assets")
    if not isinstance(assets, dict) or set(assets) != set(PLATFORMS):
        raise ManifestError("assets must list exactly the six release platforms")
    for platform in PLATFORMS:
        _validate_asset(platform, assets[platform])
    return document


def _bundled_path() -> Path:
    return Path(str(files("preloop").joinpath("static", "installers"))) / (
        "cli-manifest.json"
    )


def manifest_path() -> Path:
    """The file served: the operator override when set, else the bundled one."""
    override = os.getenv(OVERRIDE_ENV, "").strip()
    return Path(override) if override else _bundled_path()


def load() -> Optional[dict[str, Any]]:
    """Read and validate the manifest.

    Returns:
        The manifest, or None when there is no file or it does not validate
        (logged as an error, since devices then cannot bootstrap).
    """
    path = manifest_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.error("CLI manifest unreadable: %s", type(exc).__name__)
        return None
    try:
        if len(raw) > _MAX_BYTES:
            raise ManifestError("file too large")
        return validate(json.loads(raw))
    except (ManifestError, ValueError) as exc:
        logger.error("CLI manifest rejected: %s", exc)
        return None

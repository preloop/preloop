"""Lockfiles stay off the December 2026 minimatch, ws, and tar advisories.

Dependabot alerts 493, 494, and 499 were minimatch 11.0.3 in the Pi
harness install. Alert 498 was ws 8.21.3 in the DeepSeek harness install.
Alert 495 was tar 7.5.22 in the ClawHub publish CLI. The frontend dev
server also resolved ws 7.5.13, which is the same ws advisory.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _lockfile_versions(package: str) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for path in ROOT.rglob("package-lock.json"):
        if "node_modules" in path.parts:
            continue
        packages = json.loads(path.read_text()).get("packages") or {}
        for name, meta in packages.items():
            if name == f"node_modules/{package}" or name.endswith(
                f"/node_modules/{package}"
            ):
                found.append((path.relative_to(ROOT), meta["version"]))
    return found


def _vulnerable_minimatch(version: tuple[int, ...]) -> bool:
    # GHSA-c859-jr93-m5j4, and the 11.0.x cache and compile advisories,
    # are all fixed in 11.0.8. 11.0.10 also fixes GHSA-3924-r96c-gp9w.
    return (7, 4, 0) <= version < (11, 0, 8)


def _vulnerable_ws(version: tuple[int, ...]) -> bool:
    # GHSA-37g9-w4hg-h9qr. Fixed in 5.2.8, 6.2.7, 7.5.14, and 8.23.0.
    if version < (5, 2, 8):
        return True
    if (6, 0, 0) <= version < (6, 2, 7):
        return True
    if (7, 0, 0) <= version < (7, 5, 14):
        return True
    if (8, 0, 0) <= version < (8, 23, 0):
        return True
    return False


def _vulnerable_tar(version: tuple[int, ...]) -> bool:
    # GHSA-25mm-r35j-6hgm. Introduced in 7.5.22 and fixed in 8.0.0.
    return (7, 5, 22) <= version < (8, 0, 0)


def test_lockfiles_resolve_patched_minimatch() -> None:
    """protects=minimatch stays at 11.0.8 or newer wherever it is installed;
    fails_when=the Pi harness lock resolves 11.0.3 again.
    """
    found = _lockfile_versions("minimatch")
    assert found, "no lockfile depends on minimatch"
    vulnerable = [
        f"{path} resolves minimatch {version}"
        for path, version in found
        if _vulnerable_minimatch(_version(version))
    ]
    assert vulnerable == []


def test_lockfiles_resolve_patched_ws() -> None:
    """protects=ws stays on a release that bounds automatic pong replies;
    fails_when=a lockfile resolves 8.21.3 or 7.5.13 again.
    """
    found = _lockfile_versions("ws")
    assert found, "no lockfile depends on ws"
    vulnerable = [
        f"{path} resolves ws {version}"
        for path, version in found
        if _vulnerable_ws(_version(version))
    ]
    assert vulnerable == []


def test_lockfiles_resolve_patched_tar() -> None:
    """protects=tar stays off 7.5.22 through 7.5.x;
    fails_when=the ClawHub lock resolves tar 7.5.22 again.
    """
    found = _lockfile_versions("tar")
    assert found, "no lockfile depends on tar"
    vulnerable = [
        f"{path} resolves tar {version}"
        for path, version in found
        if _vulnerable_tar(_version(version))
    ]
    assert vulnerable == []

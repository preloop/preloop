"""Lockfiles stay on the patched cross-spawn release.

GHSA-ghv9-86vm-4v8m (cross-spawn before 7.1.0) is a Windows batch-file
argument breakout. Dependabot alerts 488-492 were that pin at 7.0.6.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MINIMUM = (7, 1, 0)


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def test_lockfiles_resolve_patched_cross_spawn() -> None:
    """protects=cross-spawn stays at 7.1.0 or newer in every lockfile;
    fails_when=a package-lock resolves 7.0.x again.
    """
    found = False
    for path in ROOT.rglob("package-lock.json"):
        if "node_modules" in path.parts:
            continue
        packages = json.loads(path.read_text()).get("packages") or {}
        for name, meta in packages.items():
            if not (
                name == "node_modules/cross-spawn"
                or name.endswith("/node_modules/cross-spawn")
            ):
                continue
            found = True
            version = _version(meta["version"])
            relative = path.relative_to(ROOT)
            assert version >= MINIMUM, (
                f"{relative} resolves cross-spawn {meta['version']}"
            )
    assert found, "no lockfile depends on cross-spawn"

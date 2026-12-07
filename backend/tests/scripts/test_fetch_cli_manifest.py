"""scripts/fetch-cli-manifest.sh: a downstream image pins its release's CLI.

An image built outside the release workflow ships no manifest unless its
build renders one for the release it was cut from. Cards: protects /
fails_when / no_claim.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from preloop.services import cli_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]
FETCH = REPO_ROOT / "scripts" / "fetch-cli-manifest.sh"
RENDER = REPO_ROOT / "scripts" / "render-cli-manifest.sh"
VERSION = "1.2.3-rc.4"
NAMES = [
    f"preloop-{p}" + (".exe" if p.startswith("win") else "")
    for p in cli_manifest.PLATFORMS
]


@pytest.fixture
def mirror(tmp_path: Path) -> Path:
    """A release download tree: <base>/v<version>/<asset>."""
    release = tmp_path / "mirror" / f"v{VERSION}"
    release.mkdir(parents=True)
    lines = []
    for i, name in enumerate(NAMES):
        payload = f"synthetic cli {i}\n".encode() * (i + 1)
        (release / name).write_bytes(payload)
        lines.append(f"{hashlib.sha256(payload).hexdigest()}  {name}\n")
    (release / "SHA256SUMS").write_text("".join(lines))
    return release.parent


def _env(mirror: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LC_ALL": "C",
        "PRELOOP_RELEASE_DOWNLOAD_BASE": mirror.as_uri(),
    }


def test_fetch_renders_the_same_manifest_as_the_release(
    mirror: Path, tmp_path: Path
) -> None:
    """protects=the downstream manifest is byte-identical to the one the
    release workflow renders from the same SHA256SUMS and binaries;
    fails_when=it differs; no_claim=GitHub availability (a file:// mirror
    stands in, so the https URL rule is checked by the live run only)."""
    out = tmp_path / "cli-manifest.json"
    run = subprocess.run(
        ["sh", str(FETCH), f"v{VERSION}", str(out)],
        capture_output=True,
        text=True,
        env=_env(mirror),
        check=False,
    )
    assert run.returncode == 0, run.stderr
    release = mirror / f"v{VERSION}"
    check = subprocess.run(
        [
            "sh",
            str(RENDER),
            "--check",
            str(out),
            str(release / "SHA256SUMS"),
            VERSION,
            str(release),
        ],
        capture_output=True,
        text=True,
        env=_env(mirror),
        check=False,
    )
    assert check.returncode == 0, check.stderr
    document = json.loads(out.read_text())
    assert document["version"] == document["min_version"] == VERSION
    assert set(document["assets"]) == set(cli_manifest.PLATFORMS)


def test_fetch_refuses_a_binary_that_does_not_match_sha256sums(
    mirror: Path, tmp_path: Path
) -> None:
    """protects=a tampered or missing download never yields a manifest;
    fails_when=OUT is written; no_claim=none beyond protects."""
    (mirror / f"v{VERSION}" / "preloop-linux-amd64").write_bytes(b"tampered\n")
    out = tmp_path / "cli-manifest.json"
    run = subprocess.run(
        ["sh", str(FETCH), VERSION, str(out)],
        capture_output=True,
        text=True,
        env=_env(mirror),
        check=False,
    )
    assert run.returncode != 0
    assert not out.exists()
    (mirror / f"v{VERSION}" / "preloop-linux-amd64").unlink()
    run = subprocess.run(
        ["sh", str(FETCH), VERSION, str(out)],
        capture_output=True,
        text=True,
        env=_env(mirror),
        check=False,
    )
    assert run.returncode != 0 and "cannot download" in run.stderr
    assert not out.exists()

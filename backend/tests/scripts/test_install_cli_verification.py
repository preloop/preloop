"""install-cli.sh stops on a failed SHA-256 check (#2867).

Runs the real installer with a fake ``curl`` on PATH that serves a fixture
release, so no network is used. Cards: protects / fails_when / no_claim.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER = REPO_ROOT / "scripts" / "install-cli.sh"
SERVED = REPO_ROOT / "backend" / "preloop" / "static" / "installers" / "install-cli.sh"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX installer")

FAKE_CURL = """#!/bin/sh
# Serves $FIXTURE/<last URL path segment>; exit 22 (HTTP error) when absent.
out="" url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out=$2; shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
name=${url##*/}
[ -f "$FIXTURE/$name" ] || exit 22
if [ -n "$out" ]; then cat "$FIXTURE/$name" > "$out"; else cat "$FIXTURE/$name"; fi
"""

# The installed "CLI": answers the post-install calls and records nothing.
FAKE_CLI = b"#!/bin/sh\nexit 0\n"


def _asset() -> str:
    system = {"Darwin": "darwin", "Linux": "linux"}[platform.system()]
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
    return f"preloop-{system}-{arch}"


class Release:
    """A fixture release directory and an install target."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.fixture = root / "release"
        self.fixture.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        self.install_dir = root / "install"
        self.home = root / "home"
        self.home.mkdir()
        curl = self.bin / "curl"
        curl.write_text(FAKE_CURL)
        curl.chmod(0o755)
        self.asset = _asset()
        (self.fixture / self.asset).write_bytes(FAKE_CLI)
        self.write_sums(hashlib.sha256(FAKE_CLI).hexdigest())

    def write_sums(self, digest: str, name: str | None = None) -> None:
        (self.fixture / "SHA256SUMS").write_text(
            f"{digest}  {name or self.asset}\n{'0' * 64}  other-asset\n"
        )

    def path_without(self, *tools: str) -> str:
        """A PATH with the fake curl and the system tools, minus ``tools``."""
        if not tools:
            return f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin"
        shadow = self.root / "shadow"
        shadow.mkdir(exist_ok=True)
        for directory in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
            for entry in Path(directory).iterdir():
                if entry.name in tools or (shadow / entry.name).exists():
                    continue
                try:
                    (shadow / entry.name).symlink_to(entry)
                except OSError:
                    continue
        return f"{self.bin}:{shadow}"

    def install(
        self, script: Path = INSTALLER, path: str | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(script)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
            env={
                "PATH": path or self.path_without(),
                "HOME": str(self.home),
                "FIXTURE": str(self.fixture),
                "PRELOOP_VERSION": "1.1.0",
                "INSTALL_DIR": str(self.install_dir),
                "PRELOOP_DISABLE_TELEMETRY": "true",
                "LC_ALL": "C",
                **env,
            },
            check=False,
        )

    @property
    def installed(self) -> Path:
        return self.install_dir / "preloop"


@pytest.fixture
def release(tmp_path: Path) -> Release:
    return Release(tmp_path)


def test_verified_download_installs(release: Release) -> None:
    """protects=a download matching SHA256SUMS installs and says so
    (criterion 15, no degradation); fails_when=a good release is refused;
    no_claim=the release is a fixture served by a fake curl."""
    result = release.install()
    assert result.returncode == 0, result.stderr
    assert "SHA256 verified" in result.stdout
    assert release.installed.read_bytes() == FAKE_CLI


@pytest.mark.parametrize("script", [INSTALLER, SERVED], ids=["scripts", "served"])
def test_tampered_download_stops(release: Release, script: Path) -> None:
    """protects=a download whose hash differs from SHA256SUMS exits 1, leaves
    no file at the install path and deletes the download, even with the
    override set, in the script and the copy the instance serves
    (criterion 10); fails_when=the tampered file is installed or the exit is
    0; no_claim=the served copy is the same file through a symlink."""
    (release.fixture / release.asset).write_bytes(b"#!/bin/sh\necho tampered\n")
    for env in ({}, {"PRELOOP_INSTALL_ALLOW_UNVERIFIED": "1"}):
        result = release.install(script, **env)
        assert result.returncode == 1, result.stdout
        assert "SHA256 verification failed" in result.stderr
        assert not release.installed.exists()
    assert not list(release.root.glob("tmp.*/preloop"))


@pytest.mark.parametrize("case", ["no_sums", "no_entry", "no_tool"])
def test_unverifiable_download_stops_unless_overridden(
    release: Release, case: str
) -> None:
    """protects=with SHA256SUMS unreachable, without an entry for the asset,
    or without a hash tool the installer exits 1 and names the override;
    with PRELOOP_INSTALL_ALLOW_UNVERIFIED=1 it installs and prints the
    warning (criterion 10); fails_when=an unverified file is installed
    without the override, or the override does not install; no_claim=none
    beyond protects."""
    path = None
    if case == "no_sums":
        (release.fixture / "SHA256SUMS").unlink()
    elif case == "no_entry":
        release.write_sums("1" * 64, name="preloop-plan9-mips")
    else:
        path = release.path_without("sha256sum", "shasum")
        if shutil.which("sha256sum", path=path) or shutil.which("shasum", path=path):
            pytest.skip("cannot hide the hash tools on this host")
    result = release.install(path=path)
    assert result.returncode == 1, result.stdout
    assert "PRELOOP_INSTALL_ALLOW_UNVERIFIED=1" in result.stderr
    assert not release.installed.exists()

    result = release.install(path=path, PRELOOP_INSTALL_ALLOW_UNVERIFIED="1")
    assert result.returncode == 0, result.stderr
    assert "Warning:" in result.stderr
    assert "without verification" in result.stderr
    assert release.installed.read_bytes() == FAKE_CLI

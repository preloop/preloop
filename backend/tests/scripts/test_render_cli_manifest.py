"""scripts/render-cli-manifest.sh: the manifest baked into the image (#2867).

Runs the release workflow's script on fixture assets. Cards: protects /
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
SCRIPT = REPO_ROOT / "scripts" / "render-cli-manifest.sh"
NAMES = {
    platform: f"preloop-{platform}" + (".exe" if platform.startswith("win") else "")
    for platform in cli_manifest.PLATFORMS
}


@pytest.fixture
def release(tmp_path: Path) -> Path:
    """Six fake CLI binaries, two other payloads and their SHA256SUMS."""
    assets = tmp_path / "release-assets"
    assets.mkdir()
    lines = []
    for i, name in enumerate([*NAMES.values(), "install-cli.sh", "preloop.tgz"]):
        payload = f"synthetic payload {i} {name}\n".encode() * (i + 1)
        (assets / name).write_bytes(payload)
        lines.append(f"{hashlib.sha256(payload).hexdigest()}  {name}\n")
    (assets / "SHA256SUMS").write_text("".join(lines))
    return assets


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
        check=False,
    )


def sums(release: Path) -> dict[str, str]:
    return {
        name: digest
        for digest, name in (
            line.split("  ")
            for line in (release / "SHA256SUMS").read_text().split("\n")
            if line
        )
    }


def test_rendered_manifest_matches_sha256sums(release: Path, tmp_path: Path) -> None:
    """protects=the rendered manifest lists exactly the six release platforms
    with the hash SHA256SUMS gives each binary, its size and its release URL,
    and passes the server's validator (criterion 8); fails_when=a hash, a size,
    a URL or a platform differs, or the server would refuse the file;
    no_claim=the binaries are synthetic bytes, not a real release."""
    out = tmp_path / "cli-manifest.json"
    result = run(str(release / "SHA256SUMS"), "1.1.0", str(release), str(out))
    assert result.returncode == 0, result.stderr
    manifest = json.loads(out.read_text())
    cli_manifest.validate(manifest)
    assert manifest["version"] == manifest["min_version"] == "1.1.0"
    published = sums(release)
    assert set(manifest["assets"]) == set(cli_manifest.PLATFORMS)
    for platform, name in NAMES.items():
        asset = manifest["assets"][platform]
        assert asset["sha256"] == published[name]
        assert asset["size"] == (release / name).stat().st_size
        assert asset["url"] == (
            f"https://github.com/preloop/preloop/releases/download/v1.1.0/{name}"
        )
    check = run("--check", str(out), str(release / "SHA256SUMS"), "1.1.0", str(release))
    assert check.returncode == 0, check.stderr


@pytest.mark.parametrize("platform", ["darwin-arm64", "windows-arm64"])
def test_missing_asset_fails(release: Path, tmp_path: Path, platform: str) -> None:
    """protects=a release missing one of the six assets fails the job, from
    SHA256SUMS or from the directory, and writes no manifest (criterion 8);
    fails_when=the script renders five assets or exits 0; no_claim=none beyond
    protects."""
    out = tmp_path / "cli-manifest.json"
    sums_path = release / "SHA256SUMS"
    original = sums_path.read_text()
    sums_path.write_text(
        "".join(
            line + "\n"
            for line in original.splitlines()
            if not line.endswith("  " + NAMES[platform])
        )
    )
    result = run(str(sums_path), "1.1.0", str(release), str(out))
    assert result.returncode == 1
    assert f"no entry for {NAMES[platform]}" in result.stderr
    assert not out.exists()
    sums_path.write_text(original)
    (release / NAMES[platform]).unlink()
    result = run(str(sums_path), "1.1.0", str(release), str(out))
    assert result.returncode == 1
    assert "missing asset" in result.stderr
    assert not out.exists()


def test_binary_differing_from_sums_fails(release: Path, tmp_path: Path) -> None:
    """protects=a binary whose bytes differ from its SHA256SUMS line (a file
    swapped after hashing) fails the job; fails_when=the manifest pins a hash
    of bytes that are not published; no_claim=none beyond protects."""
    (release / NAMES["linux-amd64"]).write_bytes(b"tampered")
    out = tmp_path / "cli-manifest.json"
    result = run(str(release / "SHA256SUMS"), "1.1.0", str(release), str(out))
    assert result.returncode == 1
    assert "does not match" in result.stderr
    assert not out.exists()


def test_check_detects_a_drifted_manifest(release: Path, tmp_path: Path) -> None:
    """protects=create-release's --check fails when the manifest baked into
    the image differs from the published SHA256SUMS; fails_when=a stale or
    edited manifest passes; no_claim=none beyond protects."""
    out = tmp_path / "cli-manifest.json"
    assert (
        run(str(release / "SHA256SUMS"), "1.1.0", str(release), str(out)).returncode
        == 0
    )
    drifted = json.loads(out.read_text())
    drifted["assets"]["linux-arm64"]["sha256"] = "0" * 64
    out.write_text(json.dumps(drifted, indent=2) + "\n")
    result = run(
        "--check", str(out), str(release / "SHA256SUMS"), "1.1.0", str(release)
    )
    assert result.returncode == 1
    assert "differs" in result.stderr


def test_rejects_a_non_release_version(release: Path, tmp_path: Path) -> None:
    """protects=the version string is a release version (it becomes part of
    every URL); fails_when=a path or a quote reaches the JSON; no_claim=none
    beyond protects."""
    out = tmp_path / "cli-manifest.json"
    result = run(str(release / "SHA256SUMS"), '1.1.0"/../x', str(release), str(out))
    assert result.returncode == 1
    assert not out.exists()

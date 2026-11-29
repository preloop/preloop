"""Exercise the release chart publisher against a simulated OCI registry."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]
VERSION = "1.2.3-rc.4"


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install Helm and ORAS stand-ins, including a first-push visibility lag."""
    commands = {
        "sleep": "exit 0",
        "oras": """
if [[ $1 == manifest ]]; then
  ref=${3##*:}
  if [[ -f "$REGISTRY/$ref" ]]; then cat "$REGISTRY/$ref"; exit 0; fi
  echo "$3: not found" >&2
  exit 1
fi
[[ $1 == push && $2 == ghcr.io/preloop/charts/preloop:artifacthub.io ]]
echo metadata >> "$REGISTRY/pushes"
cp "$REGISTRY/metadata.json" "$REGISTRY/artifacthub.io"
""",
        "helm": """
[[ $1 == push && $3 == oci://ghcr.io/preloop/charts ]]
echo chart >> "$REGISTRY/pushes"
if [[ ! -f "$REGISTRY/digest" ]]; then
  touch "$REGISTRY/digest"
  echo 'failed to perform "Tag" on destination: digest not found' >&2
  exit 1
fi
cp "$REGISTRY/chart.json" "$REGISTRY/1.2.3-rc.4"
""",
    }
    for name, body in commands.items():
        path = tmp_path / name
        path.write_text("#!/usr/bin/env bash\nset -eu\n" + body)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REGISTRY", str(tmp_path))
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
    chart = tmp_path / f"preloop-{VERSION}.tgz"
    chart.write_bytes(b"release chart")
    for name, file, media in (
        ("chart", chart, "application/vnd.cncf.helm.chart.content.v1.tar+gzip"),
        (
            "metadata",
            ROOT / "helm/artifacthub-repo.yml",
            "application/vnd.cncf.artifacthub.repository-metadata.layer.v1.yaml",
        ),
    ):
        digest = "sha256:" + hashlib.sha256(file.read_bytes()).hexdigest()
        (tmp_path / f"{name}.json").write_text(
            json.dumps({"layers": [{"mediaType": media, "digest": digest}]})
        )
    return chart


def publish(chart: Path) -> subprocess.CompletedProcess[str]:
    """Run the same script as the release workflow with the fixture clients."""
    return subprocess.run(
        ["bash", "scripts/publish-release-chart.sh", VERSION, str(chart)],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


def test_retry_and_repeat(registry: Path) -> None:
    """A retry completes the tag and a subsequent run performs no writes."""
    for _ in range(2):
        result = publish(registry)
        assert result.returncode == 0, result.stderr
    assert (registry.parent / "pushes").read_text().splitlines() == [
        "chart",
        "chart",
        "metadata",
    ]


def test_conflicting_chart(registry: Path) -> None:
    """A version already pointing at other content must never be overwritten."""
    (registry.parent / VERSION).write_text('{"layers":[]}')
    result = publish(registry)
    assert result.returncode != 0
    assert "different chart content" in result.stderr
    assert not (registry.parent / "pushes").exists()

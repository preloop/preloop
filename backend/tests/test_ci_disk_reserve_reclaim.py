"""The backend shard disk reserve check reclaims CI space before it fails."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.ci_workflow import load_ci_jobs, step_script

RESERVE_KIB = 3145728


def _fake_bin(tmp_path: Path, free_after_prune: int) -> Path:
    """Write fake ``df`` and ``docker`` commands that model a prune freeing space.

    Args:
        tmp_path: Test scratch directory.
        free_after_prune: KiB that ``df`` reports once ``docker`` pruned.

    Returns:
        Directory to prepend to ``PATH``.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "pruned"
    calls = tmp_path / "docker-calls"
    (bin_dir / "df").write_text(
        "#!/bin/sh\n"
        f'if [ -e "{state}" ]; then free={free_after_prune}; else free=1024; fi\n'
        'echo "Filesystem 1024-blocks Used Available Capacity Mounted"\n'
        'echo "/dev/x 100 1 $free 1% /"\n'
    )
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{calls}"\n'
        f'case "$1" in image) touch "{state}" ;; esac\n'
    )
    for tool in ("df", "docker"):
        (bin_dir / tool).chmod(0o755)
    return bin_dir


def _run(tmp_path: Path, free_after_prune: int) -> subprocess.CompletedProcess:
    script = step_script(load_ci_jobs()["test-backend"], "Check runner disk reserve")
    runner_temp = tmp_path / "temp"
    runner_temp.mkdir()
    stale = runner_temp / "stale"
    stale.mkdir()
    os.utime(stale, (0, 0))
    (runner_temp / "fresh").mkdir()
    bin_dir = _fake_bin(tmp_path, free_after_prune)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner_temp),
    }
    return subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, check=False
    )


def test_low_disk_reclaims_then_passes(tmp_path: Path) -> None:
    """A prune that restores the reserve lets the shard run instead of failing."""
    result = _run(tmp_path, RESERVE_KIB + 1)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "docker-calls").read_text()
    assert "container prune -f --filter until=1h" in calls
    assert "image prune -af --filter until=6h" in calls
    assert "builder prune -af --filter until=6h" in calls
    assert not (tmp_path / "temp/stale").exists()
    assert (tmp_path / "temp/fresh").exists()
    assert "volume prune -f" in calls
    assert "::error::" not in result.stdout


@pytest.mark.parametrize("free_after_prune", [0, RESERVE_KIB - 1])
def test_low_disk_still_fails_after_reclaim(
    tmp_path: Path, free_after_prune: int
) -> None:
    """When reclaiming is not enough the job fails with the recovery step name."""
    result = _run(tmp_path, free_after_prune)
    assert result.returncode == 1
    assert "CI disk reserve below 3 GiB after reclaim" in result.stdout

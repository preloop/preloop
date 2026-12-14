"""Test shared placement against synthetic runner and queue snapshots."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pick_runners as picker  # noqa: E402


def test_private_queue_does_not_consume_hosted_slots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get(path: str, token: str) -> dict[str, Any]:
        if path.startswith("runs?"):
            return {"total_count": 1, "workflow_runs": [{"id": 1}]}
        jobs = [
            {"status": "queued", "labels": [picker.HOSTED]},
            {"status": "queued", "labels": picker.PRIVATE},
            {"status": "in_progress", "labels": picker.PRIVATE},
        ]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(picker, "get", get)
    assert picker.queue_estimate("actions-token") == (1, False)


def test_queue_estimate_keeps_other_runs_when_one_job_page_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get(path: str, token: str) -> dict[str, Any]:
        if path.startswith("runs?"):
            return {"total_count": 2, "workflow_runs": [{"id": 1}, {"id": 2}]}
        if path.startswith("runs/2/"):
            raise TimeoutError("job page unavailable")
        jobs = [
            {"status": "queued", "labels": [picker.HOSTED]},
            {"status": "queued", "labels": picker.PRIVATE},
        ]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(picker, "get", get)
    assert picker.queue_estimate("actions-token") == (1, True)


def test_overflow_stays_hosted_when_load_lookup_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unavailable(token: str) -> tuple[int, bool]:
        raise TimeoutError("hosted demand unavailable")

    output = tmp_path / "outputs"
    monkeypatch.setenv("TRUSTED_SOURCE", "true")
    monkeypatch.setenv("GH_TOKEN", "actions-token")
    monkeypatch.setenv("CI_RUNNER_READ_TOKEN", "runner-token")
    monkeypatch.setenv("CI_HOSTED_MAX", "1")
    monkeypatch.setenv("CI_BATCH", '{"backend": 3}')
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(picker, "queue_estimate", unavailable)
    picker.main()
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(values["routes"]) == {"backend": [picker.HOSTED] * 3}


def test_no_pool_affinity_for_fast_jobs_or_matrix() -> None:
    batch = {"requirements": 1, "lint": 1, "backend": 8, "frontend": 5}
    assert picker.routes(batch, 0, private=True) == {
        key: [["self-hosted", "preloop-ci"]] * count for key, count in batch.items()
    }

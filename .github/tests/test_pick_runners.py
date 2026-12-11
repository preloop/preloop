"""Test local-first placement against synthetic runner and queue snapshots."""

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pick_runners as picker  # noqa: E402

DIP, LOCAL = picker.LOCAL_POOLS


def test_hosted_then_each_idle_local_slot_then_shared_overflow() -> None:
    batch = {"backend": 3, "frontend": 2}
    assert picker.routes(batch, 1, private=True, local_free={DIP: 1, LOCAL: 2}) == {
        "backend": [picker.HOSTED, [*picker.PRIVATE, DIP], [*picker.PRIVATE, LOCAL]],
        "frontend": [[*picker.PRIVATE, LOCAL], picker.PRIVATE],
    }
    assert picker.routes(
        {"backend": 2}, 0, private=False, local_free={DIP: 1, LOCAL: 2}
    ) == {"backend": [picker.HOSTED, picker.HOSTED]}


def runner(
    ident: int, labels: list[str], *, status: str = "online", busy: bool = False
) -> dict[str, Any]:
    """Return a synthetic GitHub runner registration."""
    return {
        "id": ident,
        "labels": [{"name": label} for label in labels],
        "status": status,
        "busy": busy,
    }


def test_only_idle_online_eligible_registrations_count_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        runner(1, [*picker.PRIVATE, DIP]),
        runner(2, [*picker.PRIVATE, DIP, LOCAL]),
        runner(3, [*picker.PRIVATE, DIP], busy=True),
        runner(4, [*picker.PRIVATE, LOCAL], status="offline"),
        runner(5, [*picker.PRIVATE, LOCAL]),
        runner(6, ["self-hosted", LOCAL]),
        runner(7, [*picker.PRIVATE, "preloop-ci-pool-asg"]),
    ]

    def get(path: str, token: str) -> dict[str, Any]:
        assert path == "runners?per_page=100&page=1"
        return {"runners": rows, "total_count": len(rows)}

    monkeypatch.setattr(picker, "get", get)
    assert picker.idle_local("read-token", Counter({DIP: 1})) == {DIP: 1, LOCAL: 1}
    assert picker.idle_local("read-token", Counter({DIP: 2, LOCAL: 2})) == {}


def test_queue_reserves_local_slots_for_unassigned_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get(path: str, token: str) -> dict[str, Any]:
        if path.startswith("runs?"):
            return {"total_count": 1, "workflow_runs": [{"id": 1}]}
        jobs = [
            {"status": "queued", "labels": [picker.HOSTED]},
            {"status": "queued", "labels": [*picker.PRIVATE, DIP]},
            {"status": "in_progress", "labels": [*picker.PRIVATE, LOCAL]},
        ]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(picker, "get", get)
    assert picker.queue_estimate("actions-token") == (1, Counter({DIP: 1}), False)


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
            {"status": "queued", "labels": [*picker.PRIVATE, DIP]},
        ]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(picker, "get", get)
    assert picker.queue_estimate("actions-token") == (1, Counter({DIP: 1}), True)


def test_overflow_uses_fixed_capacity_when_hosted_load_lookup_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unavailable(token: str) -> tuple[int, Counter[str], bool]:
        raise TimeoutError("hosted demand unavailable")

    def inventory(token: str, queued: Counter[str]) -> dict[str, int]:
        assert token == "runner-token" and queued == Counter()
        return {LOCAL: 1}

    output = tmp_path / "outputs"
    monkeypatch.setenv("TRUSTED_SOURCE", "true")
    monkeypatch.setenv("GH_TOKEN", "actions-token")
    monkeypatch.setenv("CI_RUNNER_READ_TOKEN", "runner-token")
    monkeypatch.setenv("CI_HOSTED_MAX", "1")
    monkeypatch.setenv("CI_BATCH", '{"backend": 3}')
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(picker, "queue_estimate", unavailable)
    monkeypatch.setattr(picker, "idle_local", inventory)
    picker.main()
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(values["routes"]) == {
        "backend": [picker.HOSTED, [*picker.PRIVATE, LOCAL], picker.PRIVATE]
    }

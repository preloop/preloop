"""Exercise the closed PR cancellation workflow against synthetic run data."""

import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"


@pytest.mark.parametrize("merged", ["true", "false"])
def test_preserve_workflows_triggered_by_pr_close(merged: str) -> None:
    """Keep every close-triggered workflow out of the cancellation requests."""
    head_sha = "a" * 40
    close_runs = []
    for path in WORKFLOWS.iterdir():
        if path.suffix not in {".yml", ".yaml"}:
            continue
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        triggers = workflow["on"]
        if not isinstance(triggers, dict):
            continue
        for event in ("pull_request", "pull_request_target"):
            trigger = triggers.get(event)
            if isinstance(trigger, dict) and "closed" in trigger.get("types", []):
                close_runs.append(
                    {
                        "id": 100 + len(close_runs),
                        "event": event,
                        "name": "Close handler",
                        "path": path.relative_to(ROOT).as_posix(),
                        "pull_requests": [],
                        "head_sha": head_sha,
                    }
                )

    ordinary_run = {
        "id": 1,
        "event": "pull_request",
        "name": "CI",
        "path": ".github/workflows/ci.yml",
        "pull_requests": [{"number": 7}],
        "head_sha": head_sha,
    }
    runs = [
        *close_runs,
        ordinary_run,
        dict(ordinary_run, id=2, pull_requests=[]),
        dict(ordinary_run, id=3, pull_requests=[{"number": 8}]),
        dict(ordinary_run, id=4, pull_requests=[], head_sha="b" * 40),
        dict(ordinary_run, id=5, name="CodeQL", path=".github/workflows/codeql.yml"),
    ]
    canceller = yaml.load(
        (WORKFLOWS / "cancel-closed-pr-runs.yml").read_text(), Loader=yaml.BaseLoader
    )
    script = canceller["jobs"]["cancel"]["steps"][0]["run"]
    fake_gh = """
gh() {
  case "$1 $2" in
    "api --paginate") printf '%s\\n' "$RUNS" ;;
    "api -X") printf '%s\\n' "$4" >&2 ;;
    *) return 1 ;;
  esac
}
"""
    result = subprocess.run(
        ["bash", "-c", fake_gh + script],
        env={
            "PATH": os.environ["PATH"],
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "RUNS": json.dumps({"workflow_runs": runs}),
            "GITHUB_RUN_ID": "99",
            "REPO": "example/project",
            "HEAD_REF": "feature",
            "HEAD_SHA": head_sha,
            "PR_NUMBER": "7",
            "MERGED": merged,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    expected_ids = [1, 2] if merged == "true" else [1, 2, 5]
    assert result.stderr.splitlines() == [
        f"repos/example/project/actions/runs/{run_id}/cancel" for run_id in expected_ids
    ]

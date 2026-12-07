"""Verify that the CI workflow and its reusable jobs have time limits."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def test_ci_jobs_have_at_most_ten_minutes() -> None:
    """Check runner jobs, following each local reusable workflow once."""
    pending = {
        WORKFLOWS / "ci.yml",
        WORKFLOWS / "ci-aws-backend-canary.yml",
        WORKFLOWS / "runner-image.yml",
    }
    visited: set[Path] = set()
    errors: list[str] = []
    while pending:
        path = pending.pop()
        visited.add(path)
        jobs = yaml.safe_load(path.read_text())["jobs"]
        for name, job in jobs.items():
            if "runs-on" in job:
                timeout = job.get("timeout-minutes")
                if type(timeout) is not int or not 1 <= timeout <= 10:
                    errors.append(f"{path.name}:{name} has timeout {timeout!r}")
            else:
                target = job["uses"]
                if target.startswith("./.github/workflows/"):
                    reusable = ROOT / target
                    if reusable not in visited:
                        pending.add(reusable)
    assert not errors, "\n".join(sorted(errors))

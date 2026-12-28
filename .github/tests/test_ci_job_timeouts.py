"""Verify that the CI workflow and its reusable jobs have time limits."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def test_ci_jobs_keep_their_time_budgets() -> None:
    """Check runner jobs, following each local reusable workflow once."""
    exceptions = {
        # The hosted gate waits for quiet main and busy manual CI without tests.
        ("ci.yml", "main-settle"): 360,
        # Whole-suite shards are planned past ten minutes; a pull request push
        # keeps its nine-minute plan (run_backend_shard.FULL_JOB_BUDGET).
        ("ci.yml", "test-backend"): 40,
        # Existing budgets of the product checks now called from settled CI.
        **{
            ("claude-org-plugin.yml", name): 20
            for name in ("posix", "busybox", "image")
        },
    }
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
                limit = exceptions.get((path.name, name), 10)
                if type(timeout) is not int or not 1 <= timeout <= limit:
                    errors.append(f"{path.name}:{name} has timeout {timeout!r}")
            else:
                target = job["uses"]
                if target.startswith("./.github/workflows/"):
                    reusable = ROOT / target
                    if reusable not in visited:
                        pending.add(reusable)
    assert not errors, "\n".join(sorted(errors))

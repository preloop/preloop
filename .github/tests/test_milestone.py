"""Exercise release milestone automation against a fake GitHub API."""

from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import milestone  # noqa: E402
from ci_control import GitHub  # noqa: E402

SINCE = datetime(2026, 1, 2, tzinfo=timezone.utc)
UNTIL = "2026-01-03T00:00:00Z"
AFTER_RELEASE = "2026-01-03T00:00:01Z"
CURRENT = {"title": "1.2.0", "number": 2, "state": "open"}
LATER = {"title": "1.10.0", "number": 3, "state": "open"}
SHIPPED = {"title": "1.0.0", "number": 1, "state": "closed"}
BACKLOG = {"title": "Backlog", "number": 4, "state": "open"}


def closed_item(number: int, **fields: Any) -> dict[str, Any]:
    """Build a completed issue with optional GitHub field overrides."""
    return {
        "number": number,
        "state": "closed",
        "closed_at": "2026-01-02T00:00:00Z",
        "state_reason": "completed",
        "milestone": None,
        **fields,
    }


class Forge(GitHub):
    """Serve fixtures and capture mutations while exercising real pagination."""

    def __init__(self) -> None:
        super().__init__("example/project")
        self.milestones = [LATER, BACKLOG, CURRENT, SHIPPED]
        self.items: list[dict[str, Any]] = []
        self.live_items: dict[int, dict[str, Any]] = {}
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def request(
        self, path: str, data: dict[str, Any] | None = None, *, method: str = "GET"
    ) -> Any:
        """Return synthetic responses and record requests in order."""
        self.requests.append((method, path, data))
        if method == "POST":
            assert path == "milestones"
            assert data is not None
            return {"title": data["title"], "number": 5, "state": "open"}
        if method == "PATCH":
            return None
        if path.startswith("issues/"):
            number = int(path[7:])
            if number in self.live_items:
                return self.live_items[number]
            return next(row for row in self.items if row["number"] == number)
        if path == "git/ref/tags/v1.0.0":
            return {"object": {"type": "tag", "sha": "abc"}}
        if path == "git/tags/abc":
            return {"tagger": {"date": SINCE.isoformat()}}
        if path in ("git/ref/tags/v1.1.0", "git/ref/tags/v1.2.0"):
            return {"object": {"type": "tag", "sha": "def"}}
        if path == "git/tags/def":
            return {"tagger": {"date": UNTIL}}

        endpoint = urlsplit(path)
        query = parse_qs(endpoint.query)
        if endpoint.path == "milestones":
            state = query["state"][0]
            rows = [row for row in self.milestones if state in ("all", row["state"])]
        else:
            assert endpoint.path == "issues"
            assert query["since"] == ["2026-01-01T23:59:59Z"]
            rows = self.items
        offset = (int(query["page"][0]) - 1) * 100
        return rows[offset : offset + 100]


def test_selects_lowest_open_semantic_version() -> None:
    """Compare numeric components and skip closed or non-release milestones."""
    api = Forge()
    assert milestone.current_milestone(api) == CURRENT
    api.milestones.remove(CURRENT)
    assert milestone.current_milestone(api) == LATER
    api.milestones.remove(LATER)
    assert milestone.current_milestone(api) is None


@pytest.mark.parametrize(
    ("fields", "changes"),
    [
        ({}, True),
        ({"milestone": LATER}, True),
        ({"milestone": SHIPPED}, False),
        ({"milestone": {**LATER, "state": "closed"}}, False),
        ({"milestone": BACKLOG}, False),
        ({"milestone": CURRENT}, False),
        ({"state_reason": "not_planned"}, False),
        ({"state_reason": "duplicate"}, False),
        ({"pull_request": {"merged_at": None}}, False),
        ({"pull_request": {"merged_at": SINCE.isoformat()}}, True),
    ],
)
def test_stamps_only_eligible_event_items(
    fields: dict[str, Any], changes: bool
) -> None:
    """Check that event writes use the issues endpoint for both item types."""
    api = Forge()
    api.items = [closed_item(1, **fields)]
    milestone.stamp(api, CURRENT, number=1, dry_run=False)
    assert api.requests == [
        ("GET", "issues/1", None),
        *([("PATCH", "issues/1", {"milestone": 2})] if changes else []),
    ]


def test_sweep_paginates_and_dry_run_prints_candidates(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Find a hit on each page and ignore items closed before the window."""
    api = Forge()
    api.items = [
        closed_item(1),
        *(
            closed_item(number, closed_at="2026-01-01T23:59:59Z")
            for number in range(2, 101)
        ),
        closed_item(
            101, pull_request={"merged_at": SINCE.isoformat()}, milestone=LATER
        ),
    ]
    milestone.stamp(api, CURRENT, since=SINCE, dry_run=True)
    assert len(api.requests) == 2
    assert [urlsplit(path).query.rsplit("&", 1)[-1] for _, path, _ in api.requests] == [
        "page=1",
        "page=2",
    ]
    assert all(method == "GET" for method, _, _ in api.requests)
    assert capsys.readouterr().out.splitlines() == [
        "Would stamp Issue #1: (none) -> 1.2.0",
        "Would stamp PR #101: 1.10.0 -> 1.2.0",
        "Would stamp 2 item(s) for milestone 1.2.0.",
    ]


def test_release_creates_sweeps_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stamp the window between final tags and recheck when an issue closed."""

    def git(
        command: list[str], *, check: bool, capture_output: bool, text: bool
    ) -> subprocess.CompletedProcess[str]:
        """Simulate tags reachable from this release."""
        assert command == ["git", "tag", "--merged", "refs/tags/v1.1.0"]
        return subprocess.CompletedProcess(
            command, 0, stdout="v0.9.0\nv1.0.0\nv1.1.0-rc.1\nv1.1.0\n"
        )

    monkeypatch.setattr(milestone.subprocess, "run", git)
    api = Forge()
    api.items = [
        closed_item(1, closed_at=UNTIL),
        closed_item(2, closed_at=AFTER_RELEASE),
        closed_item(3, closed_at=UNTIL),
    ]
    api.live_items[3] = closed_item(3, closed_at=AFTER_RELEASE)
    milestone.finish_release(api, "v1.1.0")
    assert ("GET", "git/ref/tags/v1.0.0", None) in api.requests
    assert ("GET", "issues/2", None) not in api.requests
    assert ("GET", "issues/3", None) in api.requests
    assert [row for row in api.requests if row[0] != "GET"] == [
        ("POST", "milestones", {"title": "1.1.0"}),
        ("PATCH", "issues/1", {"milestone": 5}),
        ("PATCH", "milestones/5", {"state": "closed"}),
    ]


def test_release_candidate_and_closed_milestone_are_idempotent() -> None:
    """Skip RCs entirely and leave a previously finalized release alone."""
    api = Forge()
    milestone.finish_release(api, "v1.2.0-rc.1")
    assert not api.requests
    milestone.finish_release(api, "v1.0.0")
    assert len(api.requests) == 1
    assert api.requests[0][0] == "GET"


def test_release_leaves_milestone_open_if_sweep_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep an open milestone available for retry after a failed item write."""

    def fail_stamp(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("GitHub API unavailable")

    monkeypatch.setattr(milestone, "previous_final_tag", lambda tag: "v1.0.0")
    monkeypatch.setattr(milestone, "stamp", fail_stamp)
    api = Forge()
    with pytest.raises(RuntimeError, match="API unavailable"):
        milestone.finish_release(api, "v1.2.0")
    assert all(method == "GET" for method, _, _ in api.requests)


def test_workflow_uses_public_repo_triggers() -> None:
    """Keep automatic triggers compatible with GitHub's public repo policy."""
    workflow = yaml.load(
        (ROOT / ".github/workflows/milestone.yml").read_text(), Loader=yaml.BaseLoader
    )
    triggers = workflow["on"]
    assert set(triggers) == {"pull_request", "issues", "schedule", "workflow_dispatch"}
    assert triggers["pull_request"] == {"types": ["closed"]}
    assert triggers["issues"] == {"types": ["closed"]}
    assert "github.event.pull_request.merged == true" in workflow["jobs"]["stamp"]["if"]
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in workflow["jobs"]["stamp"]["if"]
    )


def test_workflow_uses_default_branch_and_job_scoped_token() -> None:
    """Give the trusted script the permissions needed to stamp milestones."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/milestone.yml").read_text())
    job = workflow["jobs"]["stamp"]
    assert workflow["permissions"] == {"contents": "read"}
    assert job["permissions"] == {
        "contents": "read",
        "issues": "write",
        "pull-requests": "write",
    }
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {
        "ref": "refs/heads/${{ github.event.repository.default_branch }}",
        "persist-credentials": False,
    }

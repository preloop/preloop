"""Test trusted control decisions with synthetic forge responses only."""

import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from ci_control import (
    approve_full,
    approved_head,
    failing_tests,
    follow_up_nightly,
    nightly_issue,
)  # noqa: E402

HEAD, BASE, MERGE = "a" * 40, "b" * 40, "c" * 40
PR = {
    "number": 1,
    "state": "open",
    "user": {"login": "author"},
    "head": {"sha": HEAD, "ref": "feature", "repo": {"id": 123}},
    "base": {"sha": BASE},
    "merge_commit_sha": MERGE,
}
REVIEW = {
    "id": 1,
    "user": {"login": "reviewer"},
    "state": "APPROVED",
    "commit_id": HEAD,
}


@pytest.fixture(autouse=True)
def selection_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use synthetic metadata while testing approval state transitions."""
    monkeypatch.setattr(
        "ci_control.read_selection",
        lambda api, run_id: {
            "head_sha": HEAD,
            "base_sha": BASE,
            "tested_sha": MERGE,
            "full": False,
            "backend_full": False,
            "approval_full": True,
        },
    )


def test_approval_is_tied_to_current_head_and_latest_review() -> None:
    """Old approvals and later change requests cannot admit a full run."""
    assert approved_head(PR, [REVIEW])
    assert not approved_head(PR, [dict(REVIEW, commit_id="d" * 40)])
    assert not approved_head(
        PR, [REVIEW, dict(REVIEW, id=2, state="CHANGES_REQUESTED")]
    )
    assert not approved_head(PR, [REVIEW, dict(REVIEW, id=2, state="DISMISSED")])
    assert not approved_head(PR, [dict(REVIEW, user={"login": "author"})])


class Forge:
    """Small deterministic forge with mutation capture and race injection."""

    repository = "example/project"

    def __init__(self) -> None:
        self.pr = copy.deepcopy(PR)
        self.fast = "success"
        self.aggregate = "success"
        self.status = "completed"
        self.conclusion = "success"
        self.head_repo = 123
        self.dispatches: list[dict] = []
        self.pr_reads = 0
        self.race = False
        self.history: list[str | None] = []
        self.parents = [BASE, HEAD]
        self.planner = "success"

    def request(
        self, path: str, data: dict | None = None, *, method: str = "GET"
    ) -> dict | None:
        """Return fixtures or capture a structured dispatch."""
        if method == "POST":
            self.dispatches.append({"path": path, "data": data})
            return None
        if path.startswith("actions/runs/2/attempts/"):
            attempt = int(path.rsplit("/", 1)[1])
            return {
                "run_attempt": attempt,
                "status": "completed",
                "conclusion": self.history[attempt - 1],
            }
        if path == "actions/runs/2":
            return {
                "run_attempt": len(self.history) + 1,
                "status": self.status,
                "conclusion": self.conclusion,
            }
        if path == "pulls/1":
            self.pr_reads += 1
            pr = copy.deepcopy(self.pr)
            if self.race and self.pr_reads > 1:
                pr["head"]["sha"] = "d" * 40
            return pr
        if path == f"git/commits/{MERGE}":
            return {"parents": [{"sha": sha} for sha in self.parents]}
        raise AssertionError(path)

    def pages(self, path: str, key: str = "") -> list[dict]:
        """Supply reviews, current run and idempotency evidence."""
        if path.endswith("/reviews"):
            return [REVIEW]
        if "event=pull_request" in path:
            return [
                {
                    "id": 2,
                    "run_attempt": len(self.history) + 1,
                    "status": self.status,
                    "conclusion": self.conclusion,
                    "head_sha": HEAD,
                    "head_branch": "feature",
                    "head_repository": {"id": self.head_repo},
                    "pull_requests": [{"number": 1, "base": {"sha": BASE}}],
                }
            ]
        if path.endswith("/jobs"):
            return [
                {"name": "CI Fast", "conclusion": self.fast},
                {"name": "CI", "conclusion": self.aggregate},
                {"id": 77, "name": "Plan backend shards", "conclusion": self.planner},
            ]
        if "event=workflow_dispatch" in path:
            return (
                [{"display_title": f"Full PR #1 {HEAD} {BASE}"}] if self.history else []
            )
        raise AssertionError(path)


def test_approved_green_reruns_only_backend_tests_once() -> None:
    """Approval re-runs only the shard planner (tests-only) in the PR context."""
    forge = Forge()
    assert "full backend suite" in approve_full(forge, 1)
    assert forge.dispatches == [{"path": "actions/jobs/77/rerun", "data": {}}]
    forge.history = ["success"]
    approve_full(forge, 1)
    assert len(forge.dispatches) == 1


@pytest.mark.parametrize(
    ("history", "expected"),
    [
        (["failure"], True),
        (["failure", "failure"], True),
        (["failure", "success"], False),
        (["success", "failure"], False),
        (["cancelled"], False),
        ([None], False),
    ],
)
def test_approval_after_job_retry(history: list[str | None], expected: bool) -> None:
    """Only the first green attempt after known failures can request full CI."""
    forge = Forge()
    forge.history = history
    approve_full(forge, 1)
    assert forge.dispatches == (
        [{"path": "actions/jobs/77/rerun", "data": {}}] if expected else []
    )


def test_approval_rechecks_candidate_after_job_retry() -> None:
    """A changed head must still block dispatch after a successful retry."""
    forge = Forge()
    forge.history = ["failure"]
    forge.race = True
    assert approve_full(forge, 1) == "candidate changed before full rerun"
    assert not forge.dispatches


@pytest.mark.parametrize(
    ("receipt", "dispatch"),
    [({"approval_full": False}, False), ({"approval_full": True}, True), ({}, True)],
)
def test_approval_runs_the_full_suite_only_for_marked_changes(
    monkeypatch: pytest.MonkeyPatch, receipt: dict, dispatch: bool
) -> None:
    """Ordinary PRs merge on selected tests; an older receipt stays strict."""
    base = {"head_sha": HEAD, "base_sha": BASE, "tested_sha": MERGE}
    monkeypatch.setattr("ci_control.read_selection", lambda *_: {**base, **receipt})
    forge = Forge()
    assert ("ci:full" in approve_full(forge, 1)) is not dispatch
    assert bool(forge.dispatches) is dispatch


@pytest.mark.parametrize(
    ("planner", "reason"),
    [
        ("skipped", "no backend tests are selected"),
        ("failure", "backend shard plan is not green"),
    ],
)
def test_approval_without_backend_plan_reruns_nothing(
    planner: str, reason: str
) -> None:
    """A change with no backend selection has nothing to repeat at approval."""
    forge = Forge()
    forge.planner = planner
    assert reason in approve_full(forge, 1)
    assert not forge.dispatches


@pytest.mark.parametrize(
    ("full", "backend_full", "dispatch"),
    [(True, True, False), (True, False, True), (False, True, False)],
)
def test_approval_reuses_only_complete_selection(
    monkeypatch: pytest.MonkeyPatch, full: bool, backend_full: bool, dispatch: bool
) -> None:
    """Only the backend selection decides: every other job ran on this SHA."""
    monkeypatch.setattr(
        "ci_control.read_selection",
        lambda api, run_id: {
            "head_sha": HEAD,
            "base_sha": BASE,
            "tested_sha": MERGE,
            "full": full,
            "backend_full": backend_full,
        },
    )
    forge = Forge()
    approve_full(forge, 1)
    assert bool(forge.dispatches) is dispatch


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("conclusion", "failure"),
        ("aggregate", "failure"),
        ("status", "in_progress"),
        ("head_repo", 456),
    ],
)
def test_approval_requires_green_ci_in_the_original_pr_scope(
    field: str, value: str | int
) -> None:
    """A red, pending or different-repository run cannot admit approval work."""
    forge = Forge()
    setattr(forge, field, value)
    approve_full(forge, 1)
    assert not forge.dispatches


def test_follow_up_needs_no_jobs_api_for_known_red_ci() -> None:
    """The completed run already rules out full admission."""

    class FailedRunForge(Forge):
        def pages(self, path: str, key: str = "") -> list[dict]:
            """Fail if the controller fetches irrelevant job details."""
            assert not path.endswith("/jobs")
            return super().pages(path, key)

    forge = FailedRunForge()
    forge.conclusion = "failure"
    assert approve_full(forge, 1) == "current CI is not green"
    assert not forge.dispatches


def test_follow_up_reports_unavailable_github_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Availability failures stay explicit and stop approval admission."""
    from subprocess import CompletedProcess

    from ci_control import GitHub

    # Exercise the gh path even on a runner without the gh CLI.
    monkeypatch.setattr("ci_control.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(
        "ci_control.subprocess.run",
        lambda *args, **kwargs: CompletedProcess(
            args, 1, "", "gh: Bad Gateway (HTTP 502)"
        ),
    )
    with pytest.raises(RuntimeError, match=r"GitHub API unavailable: .* HTTP 502"):
        GitHub("example/project").pages("actions/runs/2/jobs", "jobs")


@pytest.mark.parametrize("fast", ["failure", "skipped", "cancelled", None])
def test_non_green_fast_never_dispatches(fast: str | None) -> None:
    """Missing, skipped, cancelled and failed gates remain closed."""
    forge = Forge()
    forge.fast = fast
    approve_full(forge, 1)
    assert not forge.dispatches


def test_new_push_racing_dispatch_is_rejected() -> None:
    """Approval and fast evidence cannot carry over to another head."""
    forge = Forge()
    forge.race = True
    approve_full(forge, 1)
    assert not forge.dispatches


@pytest.mark.parametrize("field", ["head_sha", "base_sha"])
def test_stale_selection_receipt_never_dispatches(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An otherwise green run cannot reuse evidence from another head or base."""
    forge = Forge()
    receipt = {"head_sha": HEAD, "base_sha": BASE, "tested_sha": MERGE, field: "d" * 40}
    monkeypatch.setattr("ci_control.read_selection", lambda api, run_id: receipt)

    assert "no receipt for the current head/base" in approve_full(forge, 1)
    assert not forge.dispatches


@pytest.mark.parametrize("parents", [[HEAD], [HEAD, BASE], [BASE, "d" * 40]])
def test_wrong_merge_parents_never_dispatch(parents: list[str]) -> None:
    """Even a current receipt must identify the exact base-then-head merge."""
    forge = Forge()
    forge.parents = parents

    assert "tested candidate does not contain" in approve_full(forge, 1)
    assert not forge.dispatches


def test_nightly_issue_preserves_first_failure_range() -> None:
    """Later failures update the same job without moving its first range."""
    job = {"name": "Backend Tests (1/18)", "html_url": "https://example.com/job"}
    run = {
        "head_sha": HEAD,
        "html_url": "https://example.com/run",
        "id": 1,
        "run_attempt": 1,
    }
    first = nightly_issue(job, run, BASE, "test:TestExample", None)
    later = nightly_issue(
        job, dict(run, head_sha=MERGE), HEAD, "test:TestExample", first
    )
    assert later["title"] == first["title"]
    assert f"{BASE}...{HEAD}" in later["body"]
    assert "TestExample" in later["body"]
    assert f"{HEAD}...{MERGE}" not in later["body"]


def test_only_test_identifiers_are_copied_from_logs() -> None:
    """Do not paste arbitrary captured output into public tracking issues."""
    assert failing_tests(
        "secret=value\nFAILED tests/test_a.py::test_a - detail\n--- FAIL: TestExample (1s)"
    ) == ["TestExample", "tests/test_a.py::test_a"]


class NightlyForge:
    """Offline main run history, issue writes and job logs."""

    repository = "example/project"
    case = "tests/test_example.py::test_example"

    def __init__(self) -> None:
        self.issues: list[dict] = []
        self.labels: list[dict] = []
        self.comments: list[str] = []
        self.runs: list[dict] = []
        self.jobs: dict[int, list[dict]] = {}
        self.logs: dict[int, str] = {}
        self.pr: dict = {}
        self.timeline: list[dict] = []

    def advance(self, outcome: str = "success", log: str = "") -> int:
        number = len(self.runs) + 1
        self.runs.insert(
            0,
            {
                "id": number,
                "run_attempt": 1,
                "path": ".github/workflows/ci.yml",
                "event": "schedule",
                "head_branch": "main",
                "status": "completed",
                "conclusion": outcome,
                "head_sha": BASE if number == 1 else HEAD,
                "head_repository": {"full_name": self.repository},
                "created_at": f"2026-01-{number:02}T00:00:00Z",
                "html_url": f"https://example.com/run/{number}",
            },
        )
        self.jobs[number] = [
            {
                "id": number,
                "name": "Backend Tests (1/1)",
                "conclusion": outcome,
                "html_url": f"https://example.com/job/{number}",
            }
        ]
        self.logs[number] = log
        return number

    def request(
        self, path: str, data: dict | None = None, *, method: str = "GET"
    ) -> dict:
        if path == "pulls/42":
            return self.pr
        if path.startswith("actions/runs/"):
            return self.runs[-int(path.split("/")[-1])]
        if path.startswith("actions/workflows/ci.yml/runs?branch=main"):
            return {"workflow_runs": self.runs}
        if method == "POST" and path == "issues":
            issue = dict(
                data,
                number=len(self.issues) + 1,
                state="open",
                user={"login": "github-actions[bot]"},
            )
            self.issues.append(issue)
            return issue
        if path.endswith("/labels"):
            self.labels.append(data)
            return {}
        if path.endswith("/comments"):
            self.comments.append(data["body"])
            return {}
        if method == "PATCH":
            self.issues[int(path.split("/")[-1]) - 1].update(data)
            return {}
        raise AssertionError(path)

    def pages(self, path: str, key: str = "") -> list[dict]:
        if path.startswith("issues?"):
            return self.issues.copy()
        if path.endswith("/jobs"):
            return self.jobs[int(path.split("/")[2])]
        if path.endswith("/timeline"):
            return self.timeline
        raise AssertionError(path)


@pytest.fixture
def nightly(monkeypatch: pytest.MonkeyPatch) -> NightlyForge:
    from types import SimpleNamespace

    forge = NightlyForge()
    monkeypatch.delenv("CI_NIGHTLY_ISSUE_LABEL", raising=False)
    monkeypatch.setattr(
        "ci_control.subprocess.run",
        lambda args, **kwargs: SimpleNamespace(
            returncode=0, stdout=forge.logs[int(args[-1].split("/")[-2])]
        ),
    )
    forge.advance(log=f"PASSED {forge.case}")
    forge.advance("failure", f"FAILED {forge.case}")
    return forge


def test_nightly_upserts_each_case_across_shards(
    nightly: NightlyForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    nightly.jobs[2].append({"name": "CI", "conclusion": "failure", "id": 99})
    nightly.logs[2] += "\nFAILED tests/test_example.py::test_other"
    follow_up_nightly(nightly, 2)
    assert len(nightly.issues) == 2
    assert not nightly.labels
    assert all("1/1" not in issue["title"] + issue["body"] for issue in nightly.issues)
    assert any("1/1" in comment and "/run/2" in comment for comment in nightly.comments)
    monkeypatch.setenv("CI_NIGHTLY_ISSUE_LABEL", "synthetic-flow-entry")
    nightly.advance("failure", f"FAILED {nightly.case}")
    nightly.jobs[3][0]["name"] = "Backend Tests (2/5)"
    follow_up_nightly(nightly, 3)
    follow_up_nightly(nightly, 3)
    assert len(nightly.issues) == 2
    assert f"{BASE}...{HEAD}" in nightly.issues[0]["body"]
    assert len(nightly.comments) == 3
    assert nightly.labels[-1] == {"labels": ["synthetic-flow-entry"]}


@pytest.mark.parametrize("gap", ["", "SKIPPED", "PASSED_OTHER", "unobserved"])
def test_nightly_requires_five_consecutive_exact_passes(
    nightly: NightlyForge, gap: str
) -> None:
    follow_up_nightly(nightly, 2)
    issue = nightly.issues[0]

    def green() -> None:
        run = nightly.advance(log=f"PASSED {nightly.case}")
        follow_up_nightly(nightly, run)
        follow_up_nightly(nightly, run)

    for _ in range(4):
        green()
    run = nightly.advance(
        log={
            "": "",
            "SKIPPED": f"SKIPPED {nightly.case}",
            "PASSED_OTHER": f"PASSED {nightly.case}_other",
            "unobserved": "",
        }[gap]
    )
    if gap != "unobserved":
        follow_up_nightly(nightly, run)
    for _ in range(4):
        green()
    assert issue["state"] == "open"
    green()
    assert issue["state"] == "closed"
    assert "5 consecutive" in nightly.comments[-1]
    follow_up_nightly(nightly, nightly.advance("failure", f"FAILED {nightly.case}"))
    assert issue["state"] == "open" and len(nightly.issues) == 1


def test_nightly_step_failure_needs_all_browser_shards(nightly: NightlyForge) -> None:
    """A successful sibling cannot prove a failed step ran in the whole suite."""
    job = nightly.jobs[2][0]
    job.update(
        name="Frontend Tests (Browser 3/5)",
        steps=[{"name": "Install", "conclusion": "failure"}],
    )
    nightly.logs[2] = ""
    follow_up_nightly(nightly, 2)
    issue = nightly.issues[0]
    assert issue["title"] == "Nightly CI: Frontend Tests (Browser)/Install"
    for state in ("missing", "skipped", "success"):
        run = nightly.advance()
        sibling = nightly.jobs[run][0]
        sibling.update(
            name="Frontend Tests (Browser 1/2)",
            steps=[{"name": "Install", "conclusion": "success"}],
        )
        if state != "missing":
            nightly.jobs[run].append(
                dict(
                    sibling,
                    name="Frontend Tests (Browser 2/2)",
                    steps=[{"name": "Install", "conclusion": state}],
                )
            )
        follow_up_nightly(nightly, run)
        assert ("ci-passes:" in issue["body"]) == (state == "success")


def test_untrusted_marker_does_not_authorize_an_issue_edit(
    nightly: NightlyForge,
) -> None:
    """A user-created lookalike cannot authorize reopening or closing it."""
    follow_up_nightly(nightly, 2)
    original = nightly.issues[0]
    original.update(user={"login": "example"}, state="closed")
    follow_up_nightly(nightly, nightly.advance("failure", f"FAILED {nightly.case}"))
    assert original["state"] == "closed"
    assert len(nightly.issues) == 2


@pytest.mark.parametrize(
    "source,destination",
    [("Backend Fast", "Backend Tests (1/1)"), ("Backend Tests (1/1)", "Backend Fast")],
)
def test_backend_case_moves_between_suites(
    nightly: NightlyForge, source: str, destination: str
) -> None:
    """The selector may move a file out of or into the fast job."""
    nightly.jobs[2][0]["name"] = source
    follow_up_nightly(nightly, 2)
    for _ in range(5):
        run = nightly.advance(log=f"PASSED {nightly.case}")
        nightly.jobs[run][0]["name"] = destination
        follow_up_nightly(nightly, run)
    assert nightly.issues[0]["state"] == "closed"


def test_changed_attempt_breaks_a_streak(nightly: NightlyForge) -> None:
    """A rerun invalidates proof for the original attempt."""
    follow_up_nightly(nightly, 2)
    for _ in range(4):
        follow_up_nightly(nightly, nightly.advance(log=f"PASSED {nightly.case}"))
    nightly.runs[1]["run_attempt"] += 1
    follow_up_nightly(nightly, nightly.advance(log=f"PASSED {nightly.case}"))
    assert nightly.issues[0]["state"] == "open"


def test_repair_needs_merge_and_positive_post_merge_evidence(
    nightly: NightlyForge,
) -> None:
    """A linked PR cannot waive the exact test requirement."""
    follow_up_nightly(nightly, 2)
    issue = nightly.issues[0]
    nightly.timeline.append(
        {
            "event": "cross-referenced",
            "source": {
                "issue": {
                    "number": 42,
                    "pull_request": {"url": "https://example.com/pulls/42"},
                    "repository_url": "https://example.com/repos/example/project",
                }
            },
        }
    )
    nightly.pr = {"merged_at": None, "base": {"ref": "main"}, "body": "Repairs #1"}
    follow_up_nightly(nightly, nightly.advance(log=f"PASSED {nightly.case}"))
    assert issue["state"] == "open"
    nightly.pr["merged_at"] = "2026-01-03T08:00:00Z"
    follow_up_nightly(nightly, nightly.advance(log=f"SKIPPED {nightly.case}"))
    assert issue["state"] == "open"
    run = nightly.advance(log=f"PASSED {nightly.case}")
    nightly.runs[0]["event"] = "push"
    follow_up_nightly(nightly, run)
    assert issue["state"] == "closed"
    assert "linked repair" in nightly.comments[-1]


def test_auto_closed_issue_is_not_reported_as_verified(nightly: NightlyForge) -> None:
    """GitHub owns closing keywords. Document the non-closing link instead."""
    from ci_control import merged_repair

    follow_up_nightly(nightly, 2)
    issue = nightly.issues[0]
    issue["state"] = "closed"
    nightly.timeline.append(
        {
            "event": "cross-referenced",
            "source": {
                "issue": {
                    "number": 42,
                    "pull_request": {"url": "https://example.com/pulls/42"},
                    "repository_url": "https://example.com/repos/example/project",
                }
            },
        }
    )
    nightly.pr = {
        "merged_at": "2026-01-02T03:00:00Z",
        "base": {"ref": "main"},
        "body": "Fixes #1",
    }
    follow_up_nightly(nightly, nightly.advance(log=f"PASSED {nightly.case}"))
    assert len(nightly.comments) == 1
    assert not merged_repair(
        nightly, 1, nightly.runs[1]["created_at"], nightly.runs[0]["created_at"]
    )
    assert "Repairs #" in issue["body"]


def test_github_client_uses_https_without_the_gh_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The CI aggregator can run on a private runner that has no gh CLI."""
    import io
    import json
    import urllib.error

    import ci_control

    calls: list[tuple[str, str, bytes | None, str | None]] = []

    def urlopen(request, timeout):  # noqa: ANN001, ANN202 - urllib signature
        calls.append(
            (
                request.full_url,
                request.get_method(),
                request.data,
                request.get_header("Authorization"),
            )
        )
        if request.full_url.endswith(("/missing", "/down")):
            code = 404 if request.full_url.endswith("/missing") else 502
            raise urllib.error.HTTPError(
                request.full_url, code, "error", {}, io.BytesIO(b"")
            )
        body = b'{"jobs": []}' if request.get_method() == "GET" else b""
        return io.BytesIO(body)

    monkeypatch.setattr(ci_control.shutil, "which", lambda name: None)
    monkeypatch.setattr(ci_control.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("GH_TOKEN", "synthetic-token")
    monkeypatch.setenv("GITHUB_API_URL", "https://api.example.test")
    api = ci_control.GitHub("example/repository")

    assert api.request("actions/runs/1/jobs") == {"jobs": []}
    assert api.request("actions/runs/1/cancel", {"a": 1}, method="POST") is None
    with pytest.raises(RuntimeError, match=r"failed \(404\)"):
        api.request("missing")
    with pytest.raises(RuntimeError, match=r"GitHub API unavailable: .* HTTP 502"):
        api.request("down")
    assert calls[0] == (
        "https://api.example.test/repos/example/repository/actions/runs/1/jobs",
        "GET",
        None,
        "Bearer synthetic-token",
    )
    assert calls[1][1:3] == ("POST", json.dumps({"a": 1}).encode())
    monkeypatch.setenv("GITHUB_GRAPHQL_URL", "https://api.example.test/graphql")
    api.request("graphql", {"query": "{viewer{login}}"}, method="POST")
    assert calls[-1][:2] == ("https://api.example.test/graphql", "POST")
    monkeypatch.setenv("GITHUB_GRAPHQL_URL", "https://api.example.test/down")
    with pytest.raises(RuntimeError, match="GitHub API unavailable"):
        api.request("graphql", {}, method="POST")


def test_automerge_checks_current_approval_and_exact_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only explicit same-repository candidates with green current checks may merge."""
    from unittest.mock import Mock

    forge = Forge()
    forge.pr.update(
        draft=False, mergeable_state="clean", labels=[{"name": "ci:automerge"}]
    )
    forge.pr["base"]["ref"] = "main"
    forge.pr["head"]["repo"]["full_name"] = forge.repository
    pr = copy.deepcopy(forge.pr)
    detail = {
        "reviewDecision": "APPROVED",
        "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}},
        "commits": {
            "nodes": [
                {"commit": {"oid": HEAD, "statusCheckRollup": {"state": "SUCCESS"}}}
            ]
        },
    }
    events = [
        {
            "id": 1,
            "event": "labeled",
            "label": {"name": "ci:automerge"},
            "actor": {"login": "maintainer"},
        }
    ]
    original_pages = forge.pages
    permission = "write"

    def pages(path: str, key: str = "") -> list[dict]:
        if path == "issues/1/events":
            return events
        return original_pages(path, key)

    monkeypatch.setattr(forge, "pages", pages)
    original = forge.request
    merge = Mock(return_value={"merged": True})

    def request(
        path: str, data: dict | None = None, *, method: str = "GET"
    ) -> dict | None:
        if path == "graphql":
            assert method == "POST" and data is not None
            if data["variables"]["cursor"] is None:
                page = copy.deepcopy(detail)
                page["reviewThreads"] = {
                    "nodes": [],
                    "pageInfo": {"hasNextPage": True, "endCursor": "next"},
                }
            else:
                assert data["variables"]["cursor"] == "next"
                page = detail
            return {"data": {"repository": {"pullRequest": page}}}
        if path == "collaborators/maintainer/permission":
            return {"permission": permission}
        if method == "PUT":
            return merge(path, data)
        return original(path, data, method=method)

    monkeypatch.setattr(forge, "request", request)
    monkeypatch.setenv("CI_AUTOMERGE", "1")
    assert "existing PR checks" in approve_full(forge, 1)
    assert not forge.dispatches
    # Main moved after CI. Merging must not load artifacts or rerun shards.
    monkeypatch.setattr("ci_control.read_selection", lambda *_: pytest.fail("artifact"))
    pr["base"] = {**pr["base"], "sha": "e" * 40}
    forge.pr = pr
    forge.status = "in_progress"
    assert "waiting" in approve_full(forge, 1, merge=True)
    forge.status = "completed"
    forge.aggregate = "failure"
    assert "not green" in approve_full(forge, 1, merge=True)
    forge.aggregate = "success"
    assert "head changed" in approve_full(forge, 1, merge=True, expected_head=BASE)
    assert not forge.dispatches
    for overrides in (
        {"draft": True},
        {"labels": []},
        {"mergeable_state": "blocked"},
        {"head": {**pr["head"], "repo": {"id": 123, "full_name": "fork/project"}}},
        {"base": {**pr["base"], "ref": "feature"}},
        *(
            {"labels": [{"name": "ci:automerge"}, {"name": label}]}
            for label in ("do-not-merge", "dont-merge", "do_not_merge/wip")
        ),
        {"labels": [{"name": "ci:automerge"}, {"name": "hold"}]},
    ):
        forge.pr = {**pr, **overrides}
        assert "not eligible" in approve_full(forge, 1, merge=True)
    forge.pr = pr
    permission = "read"
    assert "write access" in approve_full(forge, 1, merge=True)
    permission = "write"
    events.append({**events[0], "id": 2, "event": "unlabeled"})
    assert "missing active" in approve_full(forge, 1, merge=True)
    events.pop()
    forge.race = True
    assert "no approval" in approve_full(forge, 1, merge=True)
    forge.race = False
    detail["reviewThreads"]["nodes"] = [{"isResolved": False}]
    assert "waiting" in approve_full(forge, 1, merge=True)
    detail["reviewThreads"]["nodes"] = []
    rollup = detail["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    rollup["state"] = "PENDING"
    assert "waiting" in approve_full(forge, 1, merge=True)
    merge.assert_not_called()
    rollup["state"] = "SUCCESS"

    # Advance main again between the initial PR read and the final one.
    def advance_main(
        path: str, data: dict | None = None, *, method: str = "GET"
    ) -> dict | None:
        if path == "graphql":
            forge.pr["base"]["sha"] = "f" * 40
        return request(path, data, method=method)

    monkeypatch.setattr(forge, "request", advance_main)
    assert "merged approved" in approve_full(forge, 1, merge=True)
    merge.assert_called_once_with(
        "pulls/1/merge", {"sha": HEAD, "merge_method": "merge"}
    )


def test_merge_workflow_uses_only_trusted_dispatch() -> None:
    """The review listener has no merge credential or influence over checkout."""
    workflows = Path(__file__).resolve().parents[1] / "workflows"
    merge = (workflows / "ci-automerge.yml").read_text()
    follow = (workflows / "ci-follow-up.yml").read_text()
    assert "workflow_dispatch:" in merge and "workflow_run:" not in merge
    assert "github.ref == 'refs/heads/main'" in merge
    assert "ref: ${{ github.sha }}" in merge
    assert "environment: ci-automerge" in merge
    assert "CI_AUTOMERGE_APP_PRIVATE_KEY" not in follow
    assert "secrets.CI_AUTOMERGE_APP_PRIVATE_KEY" in merge
    assert "permission-contents: write" in merge
    assert "permission-actions: read" in merge
    assert "permission-checks: read" in merge
    assert "workflows: [CI, CI full label, CodeQL]" in follow
    assert "branches: [main]" in follow
    group = next(line for line in follow.splitlines() if "group: ci-follow-up" in line)
    assert (
        "github.event_name == 'pull_request_review' && 'CI' || github.event.workflow_run.name"
        in group
    )
    assert (
        "github.event.pull_request.head.sha || github.event.workflow_run.head_sha"
        in group
    )
    assert (
        'gh workflow run ci-automerge.yml --repo "$GITHUB_REPOSITORY" --ref main'
        in follow
    )


def test_merge_operation_stops_after_first_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ignore issues and stop before evaluating a stale second merge."""
    from unittest.mock import Mock, call
    import ci_control

    api = Mock()
    api.pages.return_value = [
        {"number": 1},
        *({"pull_request": {}, "number": n} for n in (2, 3, 4)),
    ]
    api.request.return_value = {"head": {"sha": HEAD}}
    evaluate = Mock(side_effect=["waiting", "merged approved commit " + HEAD])
    monkeypatch.setattr(ci_control, "GitHub", lambda repo: api)
    monkeypatch.setattr(ci_control, "approve_full", evaluate)
    monkeypatch.setattr(sys, "argv", ["ci_control.py", "merge"])
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/project")
    ci_control.main()
    api.pages.assert_called_once_with("issues?labels=ci%3Aautomerge&state=open")
    assert evaluate.call_args_list == [
        call(api, 2, merge=True, expected_head=HEAD),
        call(api, 3, merge=True, expected_head=HEAD),
    ]


def test_merge_reason_is_informational(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the checks token can publish the neutral result for this head."""
    import json
    from unittest.mock import Mock
    import ci_control

    run = Mock()
    run.return_value.returncode = 0
    monkeypatch.setattr(ci_control.subprocess, "run", run)
    monkeypatch.setenv("REPORT_TOKEN", "report")
    monkeypatch.setenv("GH_TOKEN", "merge")
    ci_control.report_merge(Forge(), 1, HEAD, "waiting for approval")
    args = run.call_args.kwargs
    assert args["env"]["GH_TOKEN"] == "report"
    check = json.loads(args["input"])
    assert check["head_sha"] == HEAD
    assert check["conclusion"] == "neutral"
    assert check["output"]["title"] == "waiting for approval"


@pytest.mark.parametrize("kind", ["draft", "fork", "other-base", "held"])
def test_ineligible_opt_in_keeps_approval_validation(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A label alone cannot suppress approval validation for an ineligible PR."""
    forge = Forge()
    forge.pr.update(draft=kind == "draft", labels=[{"name": "ci:automerge"}])
    if kind == "held":
        forge.pr["labels"].append({"name": "hold"})
    forge.pr["base"]["ref"] = "next" if kind == "other-base" else "main"
    forge.pr["head"]["repo"]["full_name"] = (
        "fork/project" if kind == "fork" else forge.repository
    )
    monkeypatch.setenv("CI_AUTOMERGE", "1")
    monkeypatch.setattr("ci_control.opt_in_problem", lambda *_: "")
    assert "full backend suite" in approve_full(forge, 1)
    assert len(forge.dispatches) == 1

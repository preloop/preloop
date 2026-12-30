"""GitLab pre-checks driven by synthetic REST responses."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from preloop.services import flow_precheck as engine
from preloop.services.flow_precheck_checks.default_branch_ci import branch_state
from preloop.services.flow_precheck_checks.pull_requests import pull_request_reasons
from preloop.services.flow_precheck_reader import (
    CAUSE_RATE_LIMITED,
    CAUSE_REQUEST_BUDGET,
    ETAG_CACHE,
    MAX_ISSUE_PAGES,
    RESULT_CACHE,
    PrecheckBudget,
    PrecheckError,
    build_reader,
)
from tests.services.test_flow_precheck_engine import NOW, flow_with

REPO = "example-team/tools/app"
ROOT = "/gitlab/api/v4/projects/example-team%2Ftools%2Fapp"
ORIGIN = "https://forge.example.com"
STAMP = NOW.isoformat()
TRACKER = SimpleNamespace(
    id="tracker-gitlab",
    tracker_type="gitlab",
    auth_type="api_token",
    connection_details={"url": f"{ORIGIN}/gitlab/api/v4"},
    resolved_api_key="synthetic-token",
    credentials_secret=SimpleNamespace(
        id="secret-gitlab", backend_type="local_encrypted", version=1
    ),
)


@pytest.fixture
def gitlab_api(monkeypatch: pytest.MonkeyPatch) -> tuple[dict, list]:
    """Mock the existing GitLab client's HTTP session."""
    ETAG_CACHE.clear()
    RESULT_CACHE.clear()
    routes: dict[tuple[str, int], Any] = {}
    calls: list[tuple[str, dict, dict]] = []

    def send(
        session: requests.Session, request: requests.PreparedRequest, **kwargs: Any
    ) -> requests.Response:
        url = urlsplit(request.url)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        assert url.netloc == "forge.example.com"
        assert request.method == "GET"
        assert request.headers["PRIVATE-TOKEN"] in ("synthetic-token", "rotated-token")
        assert kwargs["allow_redirects"] is False
        assert 0 < kwargs["timeout"] <= 10
        assert url.path.startswith(ROOT)
        path = url.path[len(ROOT) :]
        calls.append((path, query, dict(request.headers)))
        status, body, headers = routes[(path, int(query.get("page", 1)))]
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        response.headers.update(headers)
        response.request = request
        response.url = request.url
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    return routes, calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("author_id", "decision"), [(2, "APPROVED"), ("3", None), (None, None)]
)
@pytest.mark.parametrize("verdict", [{"approvals_left": 0}, {"approved": True}])
async def test_open_merge_requests(
    verdict: dict[str, Any],
    gitlab_api: tuple[dict, list],
    author_id: object,
    decision: str | None,
) -> None:
    """Map all four attention reasons, approvals, and claim timestamps."""
    routes, calls = gitlab_api
    row = {
        "iid": 11,
        "state": "opened",
        "web_url": f"{ORIGIN}/gitlab/{REPO}/-/merge_requests/11",
        "title": "Fix check",
        "author": {"username": "jane-doe", "id": author_id},
        "labels": ["in-progress"],
        "sha": "abc",
        "target_branch": "main",
        "updated_at": STAMP,
        "user_notes_count": 1,
        "reviewers": [{"username": "reviewer"}],
    }
    routes[("/merge_requests", 1)] = (
        200,
        [row, {**row, "iid": 12, "draft": True}],
        {"X-Next-Page": "2"},
    )
    routes[("/merge_requests", 2)] = (
        200,
        [{**row, "iid": 13, "user_notes_count": 0, "reviewers": [], "labels": []}],
        {"X-Next-Page": ""},
    )
    mr = "/merge_requests/11"
    routes[(mr, 1)] = (
        200,
        {
            **row,
            "has_conflicts": True,
            "head_pipeline": {"status": "failed", "sha": "abc"},
        },
        {},
    )
    routes[(f"{mr}/reviewers", 1)] = (200, [{"state": "requested_changes"}], {})
    routes[(f"{mr}/discussions", 1)] = (
        200,
        [{"notes": [{"resolvable": True, "resolved": False}]}],
        {},
    )
    routes[(f"{mr}/resource_label_events", 1)] = (
        200,
        [{"action": "add", "label": {"name": "in-progress"}, "created_at": STAMP}],
        {},
    )
    routes[("/merge_requests/13", 1)] = (
        200,
        {
            **row,
            "iid": 13,
            "user_notes_count": 0,
            "reviewers": [],
            "detailed_merge_status": "mergeable",
            "labels": [],
        },
        {},
    )
    routes[("/merge_requests/13/approvals", 1)] = (
        200,
        {**verdict, "approved_by": [{"user": {"id": 3}}]},
        {},
    )

    budget = PrecheckBudget()
    reader = await build_reader(TRACKER, budget)
    read = await reader.list_open_pull_requests_with_state(
        REPO, include_drafts=False, claim_labels=["in-progress"]
    )

    first, approved = read.items
    assert (first.number, first.author, first.head_sha, first.base_branch) == (
        11,
        "jane-doe",
        "abc",
        "main",
    )
    assert pull_request_reasons(first) == [
        "failing_checks",
        "merge_conflict",
        "unresolved_review_threads",
        "changes_requested",
    ]
    assert first.label_applied_at == {"in-progress": NOW}
    assert (approved.review_decision, approved.mergeable) == (decision, "MERGEABLE")
    assert [query["page"] for path, query, _ in calls if path == "/merge_requests"] == [
        "1",
        "2",
    ]
    assert budget.requests == len(calls)


@pytest.mark.parametrize(
    ("pipeline_status", "required_state"),
    [("success", "passing"), ("failed", "failing"), (None, "none")],
)
@pytest.mark.asyncio
async def test_gitlab_default_branch_checks(
    gitlab_api: tuple[dict, list], pipeline_status: str | None, required_state: str
) -> None:
    """Select the branch head and distinguish optional failures and missing CI."""
    routes, calls = gitlab_api
    routes[("", 1)] = (200, {"default_branch": "release/main"}, {})
    routes[("/repository/branches/release%2Fmain", 1)] = (
        200,
        {"commit": {"id": "abc"}},
        {},
    )
    routes[("/pipelines", 1)] = (
        200,
        [{"id": 42, "sha": "abc", "status": pipeline_status}]
        if pipeline_status
        else [],
        {},
    )
    routes[("/pipelines/42/jobs", 1)] = (
        200,
        [
            {
                "name": "tests",
                "status": pipeline_status,
                "allow_failure": False,
                "web_url": f"{ORIGIN}/gitlab/{REPO}/-/jobs/2",
            },
            {"name": "example lint", "status": "failed", "allow_failure": True},
        ],
        {},
    )
    reader = await build_reader(TRACKER, PrecheckBudget())
    required = await reader.default_branch_check_state(
        REPO, branch="", required_only=True
    )
    all_checks = await reader.default_branch_check_state(
        REPO, branch="", required_only=False
    )
    assert required.branch == "release/main"
    assert required.head_sha == "abc"
    assert branch_state(required) == required_state
    assert branch_state(all_checks) == ("failing" if pipeline_status else "none")
    if required_state == "failing":
        (check,) = required.checks
        assert check.name == "tests"
        assert check.url == f"{ORIGIN}/gitlab/{REPO}/-/jobs/2"
    assert (
        next(query for path, query, _ in calls if path == "/pipelines")["sha"] == "abc"
    )


@pytest.mark.asyncio
async def test_failed_pipelines_are_paginated(gitlab_api: tuple[dict, list]) -> None:
    """Read failed runs created in the window, including MR pipelines."""
    routes, calls = gitlab_api
    row = {
        "id": 42,
        "status": "failed",
        "sha": "abc",
        "ref": "topic",
        "source": "merge_request_event",
        "name": "Tests",
        "created_at": STAMP,
        "web_url": f"{ORIGIN}/gitlab/{REPO}/-/pipelines/42",
    }
    routes[("/pipelines", 1)] = (
        200,
        [{**row, "id": 43, "created_at": "2025-01-01T10:00:00Z"}],
        {"Link": '<https://other.example.com/page>; rel="next"'},
    )
    routes[("/pipelines", 2)] = (200, [row], {"X-Next-Page": ""})

    reader = await build_reader(TRACKER, PrecheckBudget())
    page = await reader.list_failed_ci_runs(REPO, since=NOW, branches=[], limit=100)
    assert [run.id for run in page.items] == [42]
    assert page.items[0].event == "merge_request_event"
    assert page.items[0].workflow == "Tests"
    assert [query["status"] for _, query, _ in calls] == ["failed", "failed"]
    assert [query["page"] for _, query, _ in calls] == ["1", "2"]


@pytest.mark.asyncio
async def test_failed_pipeline_scope_deduplicates_default_and_mr_queries(
    gitlab_api: tuple[dict, list],
) -> None:
    """Use the default ref and source filters, with union semantics."""
    routes, calls = gitlab_api
    routes[("", 1)] = (200, {"default_branch": "trunk"}, {})
    routes[("/pipelines", 1)] = (200, [{"id": 9, "created_at": STAMP}], {})
    reader = await build_reader(TRACKER, PrecheckBudget())
    page = await reader.list_failed_ci_runs(
        REPO,
        since=NOW,
        branches=[],
        limit=100,
        default_branch_and_pull_requests=True,
    )
    assert calls[1][1]["ref"] == "trunk"
    assert calls[2][1]["source"] == "merge_request_event"
    assert [(run.id, run.event) for run in page.items] == [(9, "merge_request_event")]


@pytest.mark.asyncio
async def test_open_issues(gitlab_api: tuple[dict, list]) -> None:
    """Translate GitLab issue filters and expose local issue identifiers."""
    routes, calls = gitlab_api
    routes[("/issues", 1)] = (
        200,
        [
            {
                "iid": 7,
                "title": "Example issue",
                "labels": ["ready", "P1"],
                "milestone": {"title": "1.1.0"},
                "assignees": [],
                "created_at": STAMP,
                "web_url": f"{ORIGIN}/gitlab/{REPO}/-/issues/7",
            }
        ],
        {},
    )
    reader = await build_reader(TRACKER, PrecheckBudget())
    page = await reader.list_issues(
        REPO, labels_all=["ready", "P1"], milestone="1.1.0", unassigned=True
    )
    (issue,) = page.items
    assert (issue.number, issue.milestone, issue.labels) == (
        7,
        "1.1.0",
        ("ready", "P1"),
    )
    _, query, _ = calls[0]
    assert query["state"] == "opened"
    assert query["labels"] == "ready,P1"
    assert query["milestone"] == "1.1.0"
    assert query["assignee_id"] == "None"


@pytest.mark.asyncio
async def test_issue_pages_are_capped_and_etag_preserves_pagination(
    gitlab_api: tuple[dict, list], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upstream next link never expands the page cap or changes the host."""
    routes, calls = gitlab_api
    monkeypatch.setenv("PRELOOP_PRECHECK_CACHE_TTL_SECONDS", "0")
    for page in range(1, MAX_ISSUE_PAGES + 1):
        routes[("/issues", page)] = (
            200,
            [{"iid": page}],
            {"X-Next-Page": str(page + 1), "ETag": '"v1"'},
        )
    reader = await build_reader(TRACKER, PrecheckBudget())
    first = await reader.list_issues(
        REPO, labels_all=[], milestone=None, unassigned=False
    )
    assert first.truncated and len(first.items) == MAX_ISSUE_PAGES
    routes[("/issues", 1)] = (304, None, {})
    second = await reader.list_issues(
        REPO, labels_all=[], milestone=None, unassigned=False
    )
    assert second == first
    assert calls[MAX_ISSUE_PAGES][2]["If-None-Match"] == '"v1"'

    limited = await build_reader(TRACKER, PrecheckBudget(max_requests=1))
    with pytest.raises(PrecheckError) as error:
        await limited.list_issues(REPO, labels_all=[], milestone=None, unassigned=False)
    assert error.value.cause == CAUSE_REQUEST_BUDGET


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False])
async def test_rotated_credential_cannot_reuse_an_old_response(
    gitlab_api: tuple[dict, list],
    versioned: bool,
) -> None:
    """Partition the TTL and ETag caches when a tracker changes credentials."""
    routes, calls = gitlab_api
    routes[("/issues", 1)] = (200, [{"iid": 1}], {"ETag": '"v1"'})
    tracker = SimpleNamespace(**vars(TRACKER))
    if not versioned:
        tracker.credentials_secret = None
    first = await build_reader(tracker, PrecheckBudget())
    await first.list_issues(REPO, labels_all=[], milestone=None, unassigned=False)

    tracker.resolved_api_key = "rotated-token"
    if versioned:
        tracker.credentials_secret = SimpleNamespace(
            **{**vars(tracker.credentials_secret), "version": 2}
        )
    routes[("/issues", 1)] = (200, [{"iid": 2}], {})
    second = await build_reader(tracker, PrecheckBudget())
    result = await second.list_issues(
        REPO, labels_all=[], milestone=None, unassigned=False
    )
    assert [issue.number for issue in result.items] == [2]
    assert calls[-1][2]["PRIVATE-TOKEN"] == "rotated-token"
    assert "If-None-Match" not in calls[-1][2]


@pytest.mark.parametrize(
    "status,headers",
    [
        (429, {"Retry-After": "5"}),
        (200, {"RateLimit-Remaining": "199"}),
    ],
)
@pytest.mark.asyncio
async def test_throttling_stops_without_retry(
    gitlab_api: tuple[dict, list], status: int, headers: dict[str, str]
) -> None:
    """Map provider throttling to the pre-check rate-limit cause."""
    routes, calls = gitlab_api
    routes[("/issues", 1)] = (status, [], headers)
    reader = await build_reader(TRACKER, PrecheckBudget())
    with pytest.raises(PrecheckError) as error:
        await reader.list_issues(REPO, labels_all=[], milestone=None, unassigned=False)
    assert error.value.cause == CAUSE_RATE_LIMITED
    assert len(calls) == 1


@pytest.mark.parametrize(("on_error", "action"), [("run", "run"), ("fail", "fail")])
@pytest.mark.asyncio
async def test_gitlab_api_error_follows_on_error(
    monkeypatch: pytest.MonkeyPatch,
    gitlab_api: tuple[dict, list],
    on_error: str,
    action: str,
) -> None:
    """An API error stops the read and uses the stored error policy."""
    routes, calls = gitlab_api
    routes[("/issues", 1)] = (503, {"message": "synthetic upstream error"}, {})
    repo = engine.PrecheckRepository(slug=REPO, tracker_type="gitlab", tracker=TRACKER)
    monkeypatch.setattr(engine, "resolve_flow_repositories", lambda *a, **kw: [repo])
    monkeypatch.setattr(
        engine,
        "_read_internal_facts",
        lambda *a, **kw: engine._InternalFacts(NOW, NOW, set()),
    )
    outcome = await engine.evaluate_precheck(
        None,
        flow_with(
            {"on_error": on_error, "checks": [{"id": "ready", "type": "issues"}]}
        ),
        {},
        trigger_kind="schedule",
        now=NOW,
    )
    assert outcome is not None
    assert outcome.action == action
    assert outcome.document["precheck_error"] == {
        "check": "ready",
        "cause": "server_error",
    }
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_open_fix_scan_ignores_forks_and_revalidates(
    gitlab_api: tuple[dict, list],
) -> None:
    """Read live same-project fixes with no MR detail or review requests."""
    routes, calls = gitlab_api
    row = {
        "iid": 11,
        "web_url": f"{ORIGIN}/gitlab/{REPO}/-/merge_requests/11",
        "title": "Fix the default branch: tests",
        "source_project_id": 171,
        "target_project_id": 171,
        "source_branch": "preloop/ci-health-123-red-deadbeef",
    }
    routes[("/merge_requests", 1)] = (200, [], {"X-Next-Page": ""})
    reader = await build_reader(TRACKER, PrecheckBudget())
    assert not (await reader.list_open_fix_candidates(REPO, base="main")).items
    routes[("/merge_requests", 1)] = (
        200,
        [row, {**row, "iid": 12, "source_project_id": 172}],
        {"X-Next-Page": ""},
    )
    page = await reader.list_open_fix_candidates(REPO, base="main")
    assert [candidate.number for candidate in page.items] == [11]
    assert len(calls) == 2
    assert {query["target_branch"] for _, query, _ in calls} == {"main"}


@pytest.mark.asyncio
async def test_busy_merge_requests_leave_budget_for_other_checks(
    gitlab_api: tuple[dict, list],
) -> None:
    """Truncate a busy MR scan and retain the items that finished enrichment."""
    routes, calls = gitlab_api
    rows = [
        {"iid": number, "reviewers": [{"username": "reviewer"}], "user_notes_count": 1}
        for number in range(1, 13)
    ]
    routes[("/merge_requests", 1)] = (200, rows, {"X-Next-Page": "2"})
    for row in rows:
        mr = f"/merge_requests/{row['iid']}"
        routes[(mr, 1)] = (200, row, {})
        routes[(f"{mr}/reviewers", 1)] = (200, [], {})
        routes[(f"{mr}/discussions", 1)] = (200, [], {})
    routes[("/issues", 1)] = (200, [{"iid": 50}], {})

    budget = PrecheckBudget()
    reader = await build_reader(TRACKER, budget)
    result = await reader.list_open_pull_requests_with_state(REPO, include_drafts=True)
    assert result.truncated and 0 < len(result.items) < len(rows)
    assert [query["page"] for path, query, _ in calls if path == "/merge_requests"] == [
        "1"
    ]
    issues = await reader.list_issues(
        REPO, labels_all=[], milestone=None, unassigned=False
    )
    assert [issue.number for issue in issues.items] == [50]
    assert budget.requests < budget.max_requests

"""Provider snapshots, gate freshness and trusted reviewer identities."""

from collections.abc import Iterator
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from preloop.utils.platform_review_marker import review_marker
from preloop.services.flow_feedback_provider import (
    FeedbackProvider,
    bounded_text,
    reviewer_is_trusted,
)
from preloop.sync.exceptions import TrackerResponseError


def binding(provider: str = "github") -> SimpleNamespace:
    return SimpleNamespace(
        provider=provider,
        repository_id="123",
        pr_number="7",
        policy={
            "required_checks": ["tests"],
            "trusted_reviewer_ids": [42],
            "implementer_actor_ids": [43],
        },
    )


def github_fixture(*, changed_head: bool = False) -> tuple[FeedbackProvider, list[str]]:
    paths: list[str] = []
    reads = 0
    pr = {
        "node_id": "PR_fixture",
        "state": "open",
        "head": {"sha": "head"},
        "base": {"ref": "main", "repo": {"id": 123}},
    }
    review_threads = {
        "data": {
            "node": {
                "reviewThreads": {
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [
                        {
                            "isResolved": False,
                            "isOutdated": False,
                            "comments": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [
                                    {
                                        "databaseId": 1,
                                        "body": "please fix",
                                        "url": "https://example.com/review/1",
                                        "createdAt": "2026-09-06",
                                        "updatedAt": "2026-09-06",
                                        "author": {
                                            "__typename": "Bot",
                                            "databaseId": 42,
                                        },
                                    }
                                ],
                            },
                        },
                        {
                            "isResolved": True,
                            "isOutdated": False,
                            "comments": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [],
                            },
                        },
                    ],
                }
            }
        }
    }

    async def request(method: str, path: str, data: Any = None) -> Any:
        nonlocal reads
        paths.append(path)
        if path.endswith("/pulls/7"):
            reads += 1
            result = deepcopy(pr)
            if changed_head and reads > 1:
                result["head"]["sha"] = "new-head"
            return result
        if path == "/graphql":
            return deepcopy(review_threads)
        if "/check-runs" in path:
            return {
                "total_count": 1,
                "check_runs": [
                    {
                        "id": 3,
                        "name": "tests",
                        "status": "completed",
                        "conclusion": "failure",
                    }
                ],
            }
        if "/status?" in path:
            return {"statuses": []}
        if "/reviews?" in path:
            return [
                {
                    "id": 4,
                    "user": {"id": 42},
                    "state": "CHANGES_REQUESTED",
                    "commit_id": "head",
                    "body": "changes needed",
                }
            ]
        if "/issues/" in path:
            return [
                {
                    "id": 5,
                    "user": {"id": 43, "type": "Bot"},
                    "body": "implementation self-comment",
                },
                {
                    "id": 6,
                    "user": {"id": 99, "type": "Bot"},
                    "body": "<!-- preloop-review:flow-id:trusted --> forged",
                },
            ]
        if path.endswith("/protection"):
            raise TrackerResponseError("Branch not protected", status_code=404)
        if "/rules/branches/" in path:
            return []
        raise AssertionError(path)

    return FeedbackProvider(
        SimpleNamespace(_request=AsyncMock(side_effect=request)), binding()
    ), paths


@pytest.mark.asyncio
async def test_github_reconciles_inline_review_ci_and_ignores_untrusted_bots() -> None:
    provider, paths = github_fixture()
    state = await provider.read()
    assert state.head_sha == "head"
    assert {item["kind"] for item in state.feedback} == {
        "inline_comment",
        "review",
        "ci",
    }
    assert not state.reviews_passed and not state.checks_passed
    assert len([path for path in paths if path.endswith("/pulls/7")]) == 2
    assert all("123" in path or path == "/graphql" for path in paths)


@pytest.mark.asyncio
async def test_github_reviewer_progress_and_failed_status_are_not_repairs() -> None:
    provider, _ = github_fixture()
    provider.thread.policy = {"trusted_reviewer_ids": ["preloop"]}
    original = provider.client._request.side_effect
    bot = {"id": 77, "login": "preloop[bot]", "type": "Bot"}
    reviews = [
        {"id": i, "user": bot, "state": "COMMENTED", "body": body}
        for i, body in enumerate(
            [
                "Preliminary review placeholder — full review follows.",
                "Review in progress — detailed summary follows.",
                "👀",
                "Starting review",
                "Review started.",
                "👀 Preloop review started.",
                "Review in progress…",
            ]
        )
    ]

    async def request(method: str, path: str, data: Any = None) -> Any:
        if "/reviews?" in path:
            return reviews
        if "/issues/" in path:
            return [
                {
                    "id": 7,
                    "user": bot,
                    "body": "<!-- preloop-implementation:summary -->",
                },
                {
                    "id": 8,
                    "user": bot,
                    "body": "<!-- preloop-review:reviewed-sha:abc -->",
                },
            ]
        if "/check-runs" in path:
            return {"check_runs": [{"name": "tests", "conclusion": "success"}]}
        if "/status?" in path:
            return {
                "statuses": [
                    {
                        "id": 55,
                        "context": "preloop",
                        "state": "failure",
                        "target_url": "https://preloop.ai/console/flows/executions/abc",
                    }
                ]
            }
        return await original(method, path, data)

    provider.client._request.side_effect = request
    state = await provider.read()
    assert not state.checks_passed
    assert state.feedback == []
    reviews.append(
        {
            "id": 5,
            "user": {"id": 123, "type": "User"},
            "state": "COMMENTED",
            "body": "Cover empty input",
        }
    )
    reviews.extend(
        [
            {"id": 9, "user": bot, "state": "COMMENTED", "body": "Review in progress…"},
            {
                "id": 10,
                "user": bot,
                "state": "COMMENTED",
                "body": "Review in progress… Please check the missing return.",
            },
        ]
    )
    state = await provider.read()
    assert [item["payload"]["id"] for item in state.feedback] == ["5", "10"]
    reviews.append(
        {
            "id": 6,
            "user": bot,
            "state": "CHANGES_REQUESTED",
            "body": "Handle the missing return",
        }
    )
    state = await provider.read()
    assert {item["payload"]["id"] for item in state.feedback} == {"5", "6", "10"}


@pytest.mark.asyncio
async def test_github_head_change_during_gate_reads_cannot_be_ready_or_repair() -> None:
    provider, _ = github_fixture(changed_head=True)
    state = await provider.read()
    assert state.head_sha == "new-head"
    assert not state.checks_passed and not state.reviews_passed
    assert not state.feedback
    assert state.blocked_reason == "head_changed_during_reconciliation"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "conclusion, repairs, infra",
    [("failure", 1, 0), ("timed_out", 0, 1)],
)
async def test_github_check_output_is_the_bounded_diagnostic(
    conclusion: str, repairs: int, infra: int
) -> None:
    provider, _ = github_fixture()
    original = provider.client._request.side_effect

    async def request(method: str, path: str, data: Any = None) -> Any:
        if "/check-runs" in path:
            return {
                "total_count": 1,
                "check_runs": [
                    {
                        "id": 3,
                        "name": "tests",
                        "status": "completed",
                        "conclusion": conclusion,
                        "output": {
                            "title": "2 failed",
                            "summary": "token=super-secret",
                            "text": "x" * 20000,
                        },
                    }
                ],
            }
        return await original(method, path, data)

    provider.client._request.side_effect = request
    state = await provider.read()
    ci = [event for event in state.feedback if event["kind"] == "ci"]
    assert len(ci) == repairs and len(state.infra_failures) == infra
    assert not state.checks_passed
    for event in ci:
        diagnostic = event["payload"]["diagnostic"]
        assert len(diagnostic) <= 4000 and "super-secret" not in diagnostic


class StreamedTrace:
    """The streamed response python-gitlab returns for a job log."""

    def __init__(self, body: str) -> None:
        self.body = body.encode()
        self.chunks = 0
        self.closed = False

    def iter_content(self, chunk_size: int = 8192) -> Iterator[bytes]:
        for start in range(0, len(self.body), chunk_size):
            self.chunks += 1
            yield self.body[start : start + chunk_size]

    def close(self) -> None:
        self.closed = True


def gitlab_fixture(
    *,
    statuses: list[dict[str, Any]] | None = None,
    notes: list[dict[str, Any]] | None = None,
    jobs: list[dict[str, Any]] | None = None,
    pipelines: list[dict[str, Any]] | None = None,
    traces: dict[int, Any] | None = None,
    head_pipeline: dict[str, Any] | None = None,
    errors: dict[str, Exception] | None = None,
    discussions_resolved: bool = True,
    approval_response: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> tuple[FeedbackProvider, list[str]]:
    """One MR on `head` with the pipeline, job and trace reads reconciliation uses."""
    paths: list[str] = []
    mr = {
        "project_id": 123,
        "sha": "head",
        "state": "opened",
        "blocking_discussions_resolved": discussions_resolved,
        "detailed_merge_status": "mergeable",
        "author": {"id": 19},
    }
    if head_pipeline is not None:
        mr["head_pipeline"] = head_pipeline

    async def request(method: Any, path: str, **options: Any) -> Any:
        paths.append(path)
        # A job log is unbounded, so it is only ever fetched as a stream.
        assert options.get("streamed", False) is ("/trace" in path)
        for fragment, error in (errors or {}).items():
            if fragment in path:
                raise error
        if path.endswith("/merge_requests/7"):
            return deepcopy(mr)
        if "/statuses?" in path:
            return deepcopy(
                statuses
                if statuses is not None
                else [{"id": 1, "name": "tests", "status": "success"}]
            )
        if "/notes?" in path:
            return deepcopy(notes if notes is not None else [])
        if path.endswith("/approvals"):
            if approval_response is not None:
                return deepcopy(approval_response)
            return {"approvals_left": 0, "approvals_required": 0}
        if "/pipelines?" in path:
            return deepcopy(pipelines if pipelines is not None else [])
        if "/jobs?" in path:
            return deepcopy(jobs if jobs is not None else [])
        if "/trace" in path:
            body = (traces or {})[int(path.split("/jobs/")[1].split("/")[0])]
            return StreamedTrace(body) if isinstance(body, str) else body
        raise AssertionError(path)

    client = SimpleNamespace(
        _make_request=AsyncMock(side_effect=request),
        gl=SimpleNamespace(http_get=object()),
    )
    from preloop.sync.trackers.utils import ConditionalResponse

    async def conditional_get(
        path: str, etag: str | None, **options: Any
    ) -> ConditionalResponse:
        body = await client._make_request(client.gl.http_get, path, **options)
        return ConditionalResponse(200, body, etag)

    client.conditional_get = conditional_get
    thread = binding("gitlab")
    thread.policy["required_checks"] = [] if required is None else required
    return FeedbackProvider(client, thread), paths


def gitlab_job(job_id: int, **changes: Any) -> dict[str, Any]:
    return {
        "id": job_id,
        "name": f"job-{job_id}",
        "status": "success",
        "stage": "test",
        "allow_failure": False,
        "failure_reason": None,
        "web_url": f"https://gitlab.example.com/jobs/{job_id}",
        "pipeline": {"id": 900, "sha": "head", "project_id": 123},
        **changes,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields,voters,minimum,reason",
    [
        ({"approved": False}, [], None, "independent_review_pending"),
        ({"approved": True}, [42], None, None),
        ({"approved": True}, [42, 43], 2, None),
        ({"approved": True}, [True, -1, "bad"], None, "independent_review_pending"),
        ({"approved": True}, [42], -1, "review_requirements_unknown"),
        ({"approved": True}, ["019"], None, "independent_review_pending"),
        ({"approved": True}, [], 0, "independent_review_pending"),
        ({"approved": True}, [42, 42], 2, "independent_review_pending"),
        ({"approved": False}, [42], None, "independent_review_pending"),
        ({}, [42], None, "review_requirements_unknown"),
        ({"approved": "true"}, [42], None, "review_requirements_unknown"),
        (
            {"approved": True, "approvals_left": None},
            [42],
            None,
            "review_requirements_unknown",
        ),
        (
            {"approved": True, "approvals_left": False},
            [42],
            None,
            "review_requirements_unknown",
        ),
        (
            {"approved": True, "approvals_left": 1},
            [42],
            None,
            "independent_review_pending",
        ),
        (
            {"approved": False, "approvals_left": 0},
            [42],
            None,
            "independent_review_pending",
        ),
        ({"approvals_left": 0}, [], None, "review_requirements_unknown"),
        ({"approvals_left": 0, "approvals_required": 0}, [], None, None),
        (
            {"approved": True, "approvals_required": 2},
            [42],
            None,
            "independent_review_pending",
        ),
    ],
)
async def test_gitlab_review_reason(
    fields: dict[str, Any], voters: list[Any], minimum: int | None, reason: str | None
) -> None:
    """Expose the outstanding gate without parking a thread awaiting a vote."""
    from preloop.services.flow_feedback import decide

    provider, _ = gitlab_fixture(
        approval_response={
            **fields,
            "approved_by": [{"user": {"id": actor}} for actor in voters],
        }
    )
    thread = provider.thread
    if minimum is not None:
        thread.policy["required_approvals"] = minimum
    now = datetime(2026, 1, 1)
    thread.expires_at = now + timedelta(days=1)
    thread.cost = thread.no_progress = thread.turns = 0
    state = await provider.read()
    assert state.checks_passed and state.blocked_reason is None
    assert state.reviews_passed is (reason is None)
    assert decide(thread, state, [], now=now) == (
        "waiting" if reason else "ready",
        reason,
    )
    finding = SimpleNamespace(kind="comment", head_sha=state.head_sha)
    assert decide(thread, state, [finding], now=now) == ("repair", None)


@pytest.mark.asyncio
async def test_gitlab_approval_does_not_clear_discussions() -> None:
    """An independent vote cannot resolve a blocking discussion."""
    provider, _ = gitlab_fixture(
        discussions_resolved=False,
        approval_response={"approved": True, "approved_by": [{"user": {"id": 42}}]},
    )
    state = await provider.read()
    assert not state.reviews_passed
    assert state.review_wait_reason == "review_discussions_pending"


@pytest.mark.asyncio
async def test_gitlab_notes_statuses_and_approval_policy() -> None:
    provider, paths = gitlab_fixture(
        notes=[
            {
                "id": 2,
                "author": {"id": 17},
                "body": "already resolved",
                "resolvable": True,
                "resolved": True,
            }
        ],
        required=["tests"],
    )
    state = await provider.read()
    assert state.checks_passed and state.reviews_passed
    assert state.feedback == []
    # A commit status without a pipeline is still read; no job requests are wasted.
    assert not [path for path in paths if "/jobs/" in path]


@pytest.mark.asyncio
async def test_gitlab_reads_head_pipeline_jobs_and_bounded_trace() -> None:
    provider, paths = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-2", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[
            gitlab_job(2, status="failed", failure_reason="script_failure"),
            gitlab_job(3),
        ],
        traces={2: "token=super-secret\n" + "x" * 20000 + "\nassert failed"},
    )
    state = await provider.read()
    assert not state.checks_passed and not state.infra_failures
    assert state.blocked_reason is None
    (item,) = [event for event in state.feedback if event["kind"] == "ci"]
    assert item["payload"]["failure_reason"] == "script_failure"
    assert item["payload"]["url"] == "https://gitlab.example.com/jobs/2"
    diagnostic = item["payload"]["diagnostic"]
    assert diagnostic.endswith("assert failed") and len(diagnostic) <= 4000
    assert "super-secret" not in diagnostic
    # The pipeline identity came from the MR; only the failing job is traced.
    assert not [path for path in paths if "/pipelines?" in path]
    assert [path for path in paths if "/trace" in path] == [
        "/projects/123/jobs/2/trace"
    ]


@pytest.mark.asyncio
async def test_gitlab_falls_back_to_current_head_pipeline_lookup() -> None:
    provider, paths = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-4", "status": "failed"}],
        head_pipeline={"id": 800, "sha": "stale-head", "project_id": 123},
        pipelines=[
            {"id": 700, "sha": "other-head"},
            {"id": 900, "sha": "head"},
        ],
        jobs=[gitlab_job(4, status="failed", failure_reason="script_failure")],
        traces={4: "boom"},
    )
    state = await provider.read()
    assert [event["payload"]["id"] for event in state.feedback] == ["4"]
    assert "/projects/123/pipelines/900/jobs" in "".join(paths)


@pytest.mark.asyncio
async def test_gitlab_ignores_retried_and_stale_job_attempts() -> None:
    provider, _ = gitlab_fixture(
        statuses=[
            {"id": 1, "name": "job-10", "status": "failed"},
            {"id": 2, "name": "job-11", "status": "failed"},
        ],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[
            # Same name retried: the newer successful attempt decides.
            gitlab_job(10, status="failed", failure_reason="script_failure"),
            gitlab_job(12, name="job-10"),
            gitlab_job(11, status="failed", retried=True),
            gitlab_job(
                13,
                name="job-11",
                status="failed",
                failure_reason="script_failure",
                pipeline={"id": 500, "sha": "stale-head", "project_id": 123},
            ),
        ],
    )
    state = await provider.read()
    # job-10's newest attempt passed; job-11 only has retried/stale evidence, so
    # its failing commit status has no readable job and cannot invite a repair.
    assert state.feedback == []
    assert state.blocked_reason == "ci_failure_unclassified"
    assert not state.checks_passed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason,expected_reason,repairs,infra",
    [
        ("script_failure", None, 1, 0),
        ("runner_system_failure", None, 0, 1),
        ("api_failure", None, 0, 1),
        ("stuck_or_timeout_failure", None, 0, 1),
        ("job_execution_timeout", None, 0, 1),
        ("insufficient_upstream_permissions", "ci_permission_required", 0, 0),
        ("ci_quota_exceeded", "ci_permission_required", 0, 0),
        ("unknown_failure", "ci_failure_unclassified", 0, 0),
        ("newly_invented_reason", "ci_failure_unclassified", 0, 0),
    ],
)
async def test_gitlab_failure_reasons_decide_who_acts(
    reason: str, expected_reason: str | None, repairs: int, infra: int
) -> None:
    provider, _ = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-2", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[gitlab_job(2, status="failed", failure_reason=reason)],
        traces={2: "trace"},
    )
    state = await provider.read()
    assert state.blocked_reason == expected_reason
    assert len([event for event in state.feedback if event["kind"] == "ci"]) == repairs
    assert len(state.infra_failures) == infra
    assert not state.checks_passed


@pytest.mark.asyncio
async def test_gitlab_allowed_failure_and_pending_jobs_follow_provider_semantics() -> (
    None
):
    provider, _ = gitlab_fixture(
        statuses=[],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[
            gitlab_job(
                2, status="failed", allow_failure=True, failure_reason="script_failure"
            ),
            gitlab_job(3, status="running"),
        ],
    )
    state = await provider.read()
    assert state.checks_pending and not state.checks_passed
    assert state.feedback == [] and not state.infra_failures


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["/jobs?", "/pipelines?"])
async def test_gitlab_unavailable_job_evidence_blocks_instead_of_repairing(
    missing: str,
) -> None:
    from preloop.sync.exceptions import TrackerResponseError

    provider, _ = gitlab_fixture(
        statuses=[{"id": 1, "name": "tests", "status": "failed"}],
        head_pipeline=None if missing == "/pipelines?" else {"id": 900, "sha": "head"},
        errors={missing: TrackerResponseError("GitLab API error: 404 - not found")},
    )
    state = await provider.read()
    assert state.blocked_reason == "ci_failure_unclassified"
    assert state.feedback == [] and not state.checks_passed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, pending, blocked",
    [
        ("running", True, None),
        ("failed", False, "ci_failure_unclassified"),
        ("success", False, None),
    ],
)
async def test_gitlab_pipeline_without_jobs_uses_its_own_status(
    status: str, pending: bool, blocked: str | None
) -> None:
    """A config error or an unreadable job list still reports the pipeline."""
    provider, _ = gitlab_fixture(
        statuses=[],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123, "status": status},
        jobs=[],
    )
    state = await provider.read()
    assert state.checks_pending is pending
    assert state.blocked_reason == blocked
    assert state.feedback == [] and not state.infra_failures


@pytest.mark.asyncio
async def test_gitlab_pipeline_of_another_project_is_not_read() -> None:
    provider, paths = gitlab_fixture(
        statuses=[{"id": 1, "name": "tests", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 999, "status": "failed"},
    )
    state = await provider.read()
    assert state.blocked_reason == "ci_failure_unclassified"
    assert not [path for path in paths if "/pipelines/" in path]


@pytest.mark.asyncio
async def test_gitlab_trace_credential_is_redacted_across_the_kept_boundary() -> None:
    """A secret split by the tail cut must not survive without its prefix."""
    secret = "S" * 100
    provider, _ = gitlab_fixture(
        statuses=[],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[gitlab_job(2, status="failed", failure_reason="script_failure")],
        traces={2: "z" * 5000 + f"\ntoken={secret}\n" + "y" * 3950},
    )
    state = await provider.read()
    (item,) = [event for event in state.feedback if event["kind"] == "ci"]
    diagnostic = item["payload"]["diagnostic"]
    assert len(diagnostic) == 4000
    assert "[REDACTED]" in diagnostic and "S" * 8 not in diagnostic


@pytest.mark.asyncio
async def test_gitlab_trace_stream_is_drained_in_chunks_and_closed() -> None:
    """The log is never buffered whole; only its tail reaches the receipt."""
    trace = StreamedTrace("x" * 400000 + "\nassert failed")
    provider, _ = gitlab_fixture(
        statuses=[],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[gitlab_job(2, status="failed", failure_reason="script_failure")],
        traces={2: trace},
    )
    state = await provider.read()
    (item,) = [event for event in state.feedback if event["kind"] == "ci"]
    assert item["payload"]["diagnostic"].endswith("assert failed")
    assert len(item["payload"]["diagnostic"]) == 4000
    assert trace.chunks > 1 and trace.closed


@pytest.mark.asyncio
async def test_gitlab_absent_evidence_is_decided_by_the_response_status() -> None:
    """Missing or denied reads come from the status, not from message text."""
    from preloop.sync.exceptions import TrackerResponseError

    missing = TrackerResponseError("GitLab API error", status_code=404)
    provider, _ = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-2", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[gitlab_job(2, status="failed", failure_reason="script_failure")],
        errors={"/trace": missing},
    )
    state = await provider.read()
    (item,) = [event for event in state.feedback if event["kind"] == "ci"]
    assert "diagnostic" not in item["payload"]

    served = TrackerResponseError(
        "GitLab API error: 500 - job 404 handler crashed", status_code=500
    )
    provider, _ = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-2", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        errors={"/jobs?": served},
    )
    with pytest.raises(TrackerResponseError):
        await provider.read()


@pytest.mark.asyncio
async def test_gitlab_missing_trace_still_reports_the_code_failure() -> None:
    from preloop.sync.exceptions import TrackerResponseError

    provider, _ = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-2", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[gitlab_job(2, status="failed", failure_reason="script_failure")],
        errors={"/trace": TrackerResponseError("GitLab API error: 404 - no trace")},
    )
    state = await provider.read()
    (item,) = [event for event in state.feedback if event["kind"] == "ci"]
    assert "diagnostic" not in item["payload"]
    assert item["payload"]["failure_reason"] == "script_failure"


@pytest.mark.asyncio
async def test_gitlab_provider_errors_other_than_missing_still_fail_closed() -> None:
    from preloop.sync.exceptions import TrackerResponseError

    provider, _ = gitlab_fixture(
        statuses=[{"id": 1, "name": "job-2", "status": "failed"}],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        errors={"/jobs?": TrackerResponseError("GitLab API error: 429 - slow down")},
    )
    with pytest.raises(TrackerResponseError):
        await provider.read()


@pytest.mark.asyncio
async def test_gitlab_job_page_limit_blocks_readiness() -> None:
    provider, _ = gitlab_fixture(
        statuses=[],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[gitlab_job(index) for index in range(100)],
    )
    state = await provider.read()
    assert state.blocked_reason == "provider_page_limit"


@pytest.mark.asyncio
async def test_gitlab_traces_are_bounded_per_reconciliation() -> None:
    provider, paths = gitlab_fixture(
        statuses=[],
        head_pipeline={"id": 900, "sha": "head", "project_id": 123},
        jobs=[
            gitlab_job(index, status="failed", failure_reason="script_failure")
            for index in range(1, 6)
        ],
        traces=dict.fromkeys(range(1, 6), SimpleNamespace(text="failed here")),
    )
    state = await provider.read()
    assert len([path for path in paths if "/trace" in path]) == 3
    diagnostics = [
        event["payload"].get("diagnostic")
        for event in state.feedback
        if event["kind"] == "ci"
    ]
    assert diagnostics.count("failed here") == 3 and len(diagnostics) == 5


@pytest.mark.asyncio
async def test_gitlab_head_change_during_gate_reads_blocks() -> None:
    provider, _ = gitlab_fixture(statuses=[{"id": 1, "name": "t", "status": "success"}])
    reads = 0
    original = provider.client._make_request.side_effect

    async def request(method: Any, path: str) -> Any:
        nonlocal reads
        result = await original(method, path)
        if path.endswith("/merge_requests/7"):
            reads += 1
            if reads > 1:
                result["sha"] = "new-head"
        return result

    provider.client._make_request.side_effect = request
    state = await provider.read()
    assert state.head_sha == "new-head"
    assert state.blocked_reason == "head_changed_during_reconciliation"


def test_untrusted_logs_are_bounded_and_redacted() -> None:
    result = bounded_text("api_key=do-not-copy " + "x" * 20000)
    assert "do-not-copy" not in result
    assert "[REDACTED]" in result
    assert len(result) <= 12000


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["protection", "rules"])
async def test_missing_repository_permission_allows_only_known_repairs(
    endpoint: str,
) -> None:
    from preloop.services.flow_feedback import decide
    from preloop.sync.exceptions import TrackerPermissionError

    provider, paths = github_fixture()
    provider.thread.policy.pop("required_checks")
    original = provider.client._request.side_effect

    async def request(method: str, path: str, data: Any = None) -> Any:
        if path.endswith("/protection"):
            if endpoint == "protection":
                raise TrackerPermissionError("permission denied")
            return {}
        if "/rules/branches/" in path and endpoint == "rules":
            raise TrackerPermissionError("permission denied")
        return await original(method, path, data)

    provider.client._request.side_effect = request
    state = await provider.read()
    assert state.blocked_reason == "repository_requirements_unavailable"
    assert state.checks_passed is False and state.reviews_passed is False
    assert {item["kind"] for item in state.feedback} == {
        "inline_comment",
        "review",
        "ci",
    }
    assert len([path for path in paths if path.endswith("/pulls/7")]) == 2
    now = datetime(2026, 9, 6)
    thread = SimpleNamespace(
        expires_at=now + timedelta(days=1),
        policy={},
        cursor={},
        turns=0,
        cost=0,
        no_progress=0,
    )
    pending = [SimpleNamespace(**item) for item in state.feedback]
    assert decide(thread, state, pending, now=now) == ("repair", None)
    assert decide(thread, state, [], now=now) == (
        "blocked",
        "repository_requirements_unavailable",
    )
    state.checks_pending = True
    assert decide(thread, state, pending, now=now) == ("waiting", "ci_pending")


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["protection", "checks", "comments"])
async def test_provider_generic_errors_never_authorize_partial_feedback(
    endpoint: str,
) -> None:
    from preloop.sync.exceptions import TrackerResponseError

    provider, _ = github_fixture()
    provider.thread.policy.pop("required_checks")
    original = provider.client._request.side_effect

    async def request(method: str, path: str, data: Any = None) -> Any:
        if (
            (endpoint == "protection" and path.endswith("/protection"))
            or (endpoint == "checks" and "/check-runs" in path)
            or (endpoint == "comments" and "/issues/" in path)
        ):
            raise TrackerResponseError("GitHub API error: 403 - rate limit")
        return await original(method, path, data)

    provider.client._request.side_effect = request
    with pytest.raises(TrackerResponseError):
        await provider.read()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,message,headers,permission",
    [
        (403, "Resource not accessible by integration", {}, True),
        (403, "Resource not accessible by personal access token", {}, True),
        (403, "Must have admin rights to Repository.", {}, True),
        (
            403,
            "Resource not accessible by integration",
            {"x-ratelimit-remaining": "0"},
            False,
        ),
        (403, "Resource not accessible by integration", {"retry-after": "60"}, False),
        (403, "API rate limit exceeded", {}, False),
        (429, "Resource not accessible by integration", {}, False),
        (500, "Resource not accessible by integration", {}, False),
    ],
)
async def test_github_classifies_only_explicit_permission_denials(
    status: int, message: str, headers: dict[str, str], permission: bool
) -> None:
    import httpx
    from unittest.mock import patch
    from preloop.sync.trackers.github import GitHubTracker
    from preloop.sync.exceptions import TrackerResponseError, TrackerPermissionError

    tracker = GitHubTracker("test", "synthetic", {})
    client = AsyncMock()
    client.request.return_value = httpx.Response(
        status, json={"message": message}, headers=headers
    )
    with patch("preloop.sync.trackers.github.httpx.AsyncClient", return_value=client):
        client.__aenter__.return_value = client
        with pytest.raises(TrackerResponseError) as error:
            await tracker._request("GET", "/repositories/123/branches/main/protection")
    assert isinstance(error.value, TrackerPermissionError) is permission


def test_provider_startup_failure_retries_infrastructure_not_code() -> None:
    from preloop.services.flow_feedback_provider import classify_checks

    result = classify_checks(
        [{"name": "tests", "conclusion": "startup_failure"}], ["tests"]
    )
    assert not result.failures
    assert len(result.infra_failures) == 1
    assert not result.passed


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["setup", "code", "missing", "stale", "wrong_check"])
async def test_github_actions_reads_bound_job_evidence(kind: str) -> None:
    provider, paths = github_fixture()
    original = provider.client._request.side_effect

    async def request(method: str, path: str, data: Any = None) -> Any:
        if "/actions/jobs/" in path:
            paths.append(path)
            if kind == "missing":
                from preloop.sync.exceptions import TrackerPermissionError

                raise TrackerPermissionError("unavailable")
            return {
                "head_sha": "stale" if kind == "stale" else "head",
                "check_run_url": "https://api.github.com/repos/example/repo/check-runs/"
                + ("99" if kind == "wrong_check" else "3"),
                "steps": [
                    {
                        "number": 1 if kind == "setup" else 3,
                        "name": "Set up job" if kind == "setup" else "Run tests",
                        "conclusion": "failure",
                    }
                ],
            }
        result = await original(method, path, data)
        if "/check-runs" in path:
            result["check_runs"][0].update(
                {
                    "app": {"slug": "github-actions"},
                    "head_sha": "head",
                    "details_url": "https://github.com/example/repo/actions/runs/4/job/5",
                }
            )
        return result

    provider.client._request.side_effect = request
    state = await provider.read()
    ci = [event for event in state.feedback if event["kind"] == "ci"]
    assert "/repositories/123/actions/jobs/5" in paths
    if kind == "setup":
        assert len(state.infra_failures) == 1
        assert not ci
    elif kind == "code":
        assert len(ci) == 1
        assert ci[0]["payload"]["failure_reason"] == "script_failure"
    else:
        assert not ci and not state.infra_failures
        assert state.blocked_reason == "ci_failure_unclassified"


@pytest.mark.asyncio
async def test_actions_detail_reads_are_bounded_and_missing_evidence_blocks() -> None:
    from preloop.services.flow_feedback_provider import classify_checks

    provider, _ = github_fixture()
    checks = [
        {
            "id": index,
            "name": f"job-{index}",
            "head_sha": "head",
            "app": {"slug": "github-actions"},
            "conclusion": "failure",
            "details_url": f"https://github.com/example/repo/actions/runs/1/job/{index}",
        }
        for index in range(1, 5)
    ]
    request = AsyncMock(return_value=None)
    enriched = await provider._github_job_details(
        request, "/repositories/123", checks, "head", []
    )
    assert request.await_count == 2
    result = classify_checks(enriched, [])
    assert result.blocked_reason == "ci_failure_unclassified"
    assert not result.failures


@pytest.mark.asyncio
async def test_unread_actions_jobs_do_not_veto_a_confirmed_script_failure() -> None:
    """A confirmed script failure still repairs when later jobs are unread.

    A pull request often fails lint, several test shards and a rollup job.
    Only two Actions jobs are read. The rest must not be classified as an
    unexplained failure, or the implementation thread blocks and a trusted
    review never resumes it. Unread job names still travel with the repair.
    """
    from preloop.services.flow_feedback_provider import classify_checks

    provider, _ = github_fixture()
    checks = [
        {
            "id": index,
            "name": f"job-{index}",
            "head_sha": "head",
            "app": {"slug": "github-actions"},
            "conclusion": "failure",
            "details_url": f"https://github.com/example/repo/actions/runs/1/job/{index}",
        }
        for index in range(1, 5)
    ]

    async def job(method: str, path: str, data: Any = None) -> dict[str, Any]:
        del method, data
        job_id = path.rsplit("/", 1)[-1]
        return {
            "head_sha": "head",
            "check_run_url": (
                "https://api.github.com/repos/example/repo/check-runs/" + job_id
            ),
            "steps": [
                {"number": 1, "name": "Set up job", "conclusion": "success"},
                {"number": 2, "name": "Run tests", "conclusion": "failure"},
            ],
        }

    request = AsyncMock(side_effect=job)
    enriched = await provider._github_job_details(
        request, "/repositories/123", checks, "head", []
    )
    assert request.await_count == 2
    result = classify_checks(enriched, [])
    assert result.blocked_reason is None
    assert not result.passed
    assert [item["name"] for item in result.failures] == [
        "job-1",
        "job-2",
        "job-3",
        "job-4",
    ]
    assert result.failures[0]["failure_reason"] == "script_failure"
    assert result.failures[1]["failure_reason"] == "script_failure"
    assert "failure_reason" not in result.failures[2]
    assert result.failures[2]["details_deferred"] is True
    assert "details_unavailable" not in result.failures[2]


@pytest.mark.asyncio
async def test_stale_actions_read_still_blocks_beside_a_script_failure() -> None:
    """One unreadable job vetoes the repair even when a sibling is code.

    A confirmed script failure lets unread-over-budget jobs ride along. A
    job whose detail read is missing or stale is different: it stays
    unexplained, blocks the thread, and the deferred names are not appended.
    """
    from preloop.services.flow_feedback_provider import classify_checks

    provider, _ = github_fixture()
    checks = [
        {
            "id": index,
            "name": f"job-{index}",
            "head_sha": "head",
            "app": {"slug": "github-actions"},
            "conclusion": "failure",
            "details_url": f"https://github.com/example/repo/actions/runs/1/job/{index}",
        }
        for index in range(1, 5)
    ]

    async def job(method: str, path: str, data: Any = None) -> dict[str, Any] | None:
        del method, data
        job_id = path.rsplit("/", 1)[-1]
        if job_id != "1":
            return {"head_sha": "stale", "steps": []}
        return {
            "head_sha": "head",
            "check_run_url": "https://api.github.com/repos/example/repo/check-runs/1",
            "steps": [
                {"number": 1, "name": "Set up job", "conclusion": "success"},
                {"number": 2, "name": "Run tests", "conclusion": "failure"},
            ],
        }

    request = AsyncMock(side_effect=job)
    enriched = await provider._github_job_details(
        request, "/repositories/123", checks, "head", []
    )
    assert request.await_count == 2
    unavailable = next(item for item in enriched if item["name"] == "job-2")
    assert unavailable["details_unavailable"] is True
    result = classify_checks(enriched, [])
    assert result.blocked_reason == "ci_failure_unclassified"
    assert [item["name"] for item in result.failures] == ["job-1"]
    assert result.failures[0]["failure_reason"] == "script_failure"


def test_deferred_actions_jobs_block_without_a_confirmed_script_failure() -> None:
    """Unread Actions jobs are not evidence for a repair on their own."""
    from preloop.services.flow_feedback_provider import classify_checks

    result = classify_checks(
        [
            {
                "name": "lint",
                "conclusion": "failure",
                "details_deferred": True,
            }
        ],
        [],
    )
    assert result.blocked_reason == "ci_failure_unclassified"
    assert not result.failures


@pytest.mark.asyncio
async def test_provider_job_urls_cannot_redirect_requests_or_launder_user_steps() -> (
    None
):
    provider, _ = github_fixture()
    check = {
        "id": 3,
        "name": "tests",
        "head_sha": "head",
        "app": {"slug": "github-actions"},
        "conclusion": "failure",
        "details_url": "https://evil.example.com/actions/runs/4/job/5",
    }
    request = AsyncMock()
    enriched = await provider._github_job_details(
        request, "/repositories/123", [check], "head", []
    )
    request.assert_not_awaited()
    assert enriched[0]["details_unavailable"]
    check["details_url"] = "https://github.com/example/repo/actions/runs/4/job/5"
    request.return_value = {
        "head_sha": "head",
        "check_run_url": "https://api.github.com/repos/example/repo/check-runs/3",
        "steps": [{"number": 3, "name": "Set up job", "conclusion": "failure"}],
    }
    enriched = await provider._github_job_details(
        request, "/repositories/123", [check], "head", []
    )
    assert enriched[0]["failure_reason"] == "script_failure"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["script_failure", "test_failure", " SCRIPT_FAILURE "]
)
@pytest.mark.parametrize("denied", [False, True])
async def test_pipeline_code_reason_without_job_evidence_blocks(
    reason: str, denied: bool
) -> None:
    from preloop.sync.exceptions import TrackerResponseError

    provider, _ = gitlab_fixture(
        statuses=[],
        head_pipeline={
            "id": 900,
            "sha": "head",
            "project_id": 123,
            "status": "failed",
            "failure_reason": reason,
        },
        jobs=[],
        errors={"/jobs?": TrackerResponseError("GitLab API error: 403 - denied")}
        if denied
        else {},
    )
    state = await provider.read()
    assert state.blocked_reason == "ci_failure_unclassified"
    assert not state.feedback
    assert not state.infra_failures
    assert not state.checks_passed


def test_pipeline_only_preserves_provider_infrastructure_reason() -> None:
    from preloop.services.flow_feedback_provider import _pipeline_only, classify_checks

    result = classify_checks(
        _pipeline_only(
            {"id": 1, "status": "failed", "failure_reason": "runner_system_failure"}
        ),
        [],
    )
    assert len(result.infra_failures) == 1
    assert not result.failures


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["closed", "merged"])
@pytest.mark.parametrize("head_changed", [False, True])
async def test_gitlab_close_during_gate_reads_stops_feedback(
    terminal: str, head_changed: bool
) -> None:
    provider, _ = gitlab_fixture()
    request = provider.client._make_request.side_effect
    reads = 0

    async def close_on_recheck(method: Any, path: str, **options: Any) -> Any:
        nonlocal reads
        result = await request(method, path, **options)
        if path.endswith("/merge_requests/7"):
            reads += 1
            if reads == 2:
                result["state"] = terminal
                if head_changed:
                    result["sha"] = "new-head"
        return result

    provider.client._make_request.side_effect = close_on_recheck
    assert (await provider.read()).closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "approved_ids, expected",
    [
        ([], False),
        ([17], False),
        ([17, 17], False),
        ([17, 18], True),
        ([17, 19], False),
    ],
)
async def test_gitlab_configured_approval_minimum_is_enforced(
    approved_ids: list[int], expected: bool
) -> None:
    provider, _ = gitlab_fixture()
    provider.thread.policy["required_approvals"] = 2
    request = provider.client._make_request.side_effect

    async def approvals(method: Any, path: str, **options: Any) -> Any:
        result = await request(method, path, **options)
        if path.endswith("/approvals"):
            result["approved_by"] = [{"user": {"id": actor}} for actor in approved_ids]
        return result

    provider.client._make_request.side_effect = approvals
    assert (await provider.read()).reviews_passed is expected


@pytest.mark.asyncio
async def test_github_status_page_limit_cannot_be_ready() -> None:
    provider, _ = github_fixture()
    request = provider.client._request.side_effect

    async def truncated(method: str, path: str, data: Any = None) -> Any:
        result = await request(method, path, data)
        if "/status?" in path:
            result["total_count"] = 101
            result["statuses"] = [
                {"id": i, "context": f"check-{i}", "state": "success"}
                for i in range(100)
            ]
        return result

    provider.client._request.side_effect = truncated
    assert (await provider.read()).blocked_reason == "provider_page_limit"


@pytest.mark.asyncio
async def test_github_close_and_head_change_during_gate_reads_stops_feedback() -> None:
    provider, _ = github_fixture(changed_head=True)
    request = provider.client._request.side_effect

    async def closed(method: str, path: str, data: Any = None) -> Any:
        result = await request(method, path, data)
        if path.endswith("/pulls/7") and result["head"]["sha"] == "new-head":
            result["state"] = "closed"
        return result

    provider.client._request.side_effect = closed
    state = await provider.read()
    assert state.closed
    assert state.head_sha == "new-head"
    assert not state.feedback


@pytest.mark.asyncio
async def test_github_flow_checks_cannot_weaken_repository_protection() -> None:
    provider, _ = github_fixture()
    provider.thread.policy["required_approvals"] = 0
    request = provider.client._request.side_effect

    async def protected(method: str, path: str, data: Any = None) -> Any:
        if path.endswith("/protection"):
            return {
                "required_status_checks": {"contexts": ["security"]},
                "required_pull_request_reviews": {"required_approving_review_count": 2},
            }
        result = await request(method, path, data)
        if "/check-runs?" in path:
            result["check_runs"][0]["conclusion"] = "success"
        if "/reviews?" in path:
            return [
                {"id": 50, "user": {"id": 42}, "state": "APPROVED", "commit_id": "head"}
            ]
        return result

    provider.client._request.side_effect = protected
    state = await provider.read()
    assert state.checks_pending
    assert state.blocked_reason == "required_checks_missing"
    assert not state.reviews_passed


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["APPROVED", "CHANGES_REQUESTED"])
async def test_github_commented_summary_preserves_previous_verdict(
    verdict: str,
) -> None:
    provider, _ = github_fixture()
    request = provider.client._request.side_effect

    async def summaries(method: str, path: str, data: Any = None) -> Any:
        if "/reviews?" in path:
            return [
                {
                    "id": 50,
                    "user": {"id": 42, "type": "Bot"},
                    "state": verdict,
                    "commit_id": "head",
                },
                {
                    "id": 51,
                    "user": {"id": 42, "type": "Bot"},
                    "state": "COMMENTED",
                    "commit_id": "head",
                    "body": "Please cover the empty input boundary",
                },
                {
                    "id": 52,
                    "user": {"id": 43, "type": "Bot"},
                    "state": "COMMENTED",
                    "body": "implementer self-summary",
                },
                {
                    # Trusted, but its findings are provisional: no repair.
                    "id": 54,
                    "user": {"id": 42, "type": "Bot"},
                    "state": "COMMENTED",
                    "commit_id": "head",
                    "body": review_marker("e1", "head", "f" * 32, incomplete=True)
                    + "\n\nIncomplete Preloop review",
                },
                {
                    "id": 53,
                    "user": {"id": 999, "type": "Bot"},
                    "state": "COMMENTED",
                    "body": "untrusted status chatter",
                },
            ]
        return await request(method, path, data)

    provider.client._request.side_effect = summaries
    state = await provider.read()
    assert state.reviews_passed is (verdict == "APPROVED")
    assert [
        item["payload"]["id"] for item in state.feedback if item["kind"] == "review"
    ] == (["51"] if verdict == "APPROVED" else ["50", "51"])
    repeated = await provider.read()
    assert [item["event_key"] for item in repeated.feedback] == [
        item["event_key"] for item in state.feedback
    ]


@pytest.mark.asyncio
async def test_github_complete_status_contexts_ignore_historical_count() -> None:
    provider, _ = github_fixture()
    request = provider.client._request.side_effect

    async def complete(method: str, path: str, data: Any = None) -> Any:
        result = await request(method, path, data)
        if "/check-runs?" in path:
            return {"total_count": 0, "check_runs": []}
        if "/status?" in path:
            return {
                "total_count": 1000,
                "statuses": [{"id": 8, "context": "tests", "state": "success"}],
            }
        return result

    provider.client._request.side_effect = complete
    state = await provider.read()
    assert state.checks_passed
    assert state.blocked_reason is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message, status, known_absence",
    [
        ('GitHub API error: 404 - {"message":"Branch not protected"}', 404, True),
        ('GitHub API error: 404 - {"message":"Not Found"}', 404, False),
        ('GitHub API error: 500 - {"message":"Branch not protected"}', 500, False),
    ],
)
async def test_github_unprotected_branch_is_known_absence_only(
    message: str, status: int, known_absence: bool
) -> None:
    from preloop.sync.exceptions import TrackerResponseError

    provider, _ = github_fixture()
    request = provider.client._request.side_effect

    async def unprotected(method: str, path: str, data: Any = None) -> Any:
        if path.endswith("/protection"):
            raise TrackerResponseError(message, status_code=status)
        return await request(method, path, data)

    provider.client._request.side_effect = unprotected
    if not known_absence:
        with pytest.raises(TrackerResponseError):
            await provider.read()
        return
    state = await provider.read()
    assert state.blocked_reason is None
    assert {item["kind"] for item in state.feedback} == {
        "inline_comment",
        "review",
        "ci",
    }


def test_reviewer_slug_matches_app_bot_and_not_a_sibling() -> None:
    policy = {"trusted_reviewer_ids": ["preloop"]}
    assert reviewer_is_trusted(
        policy, {"id": 1, "login": "preloop[bot]", "type": "Bot"}
    )
    assert reviewer_is_trusted(policy, {"id": 2, "username": "Preloop"})
    assert not reviewer_is_trusted(
        policy, {"id": 3, "login": "preloop-staging[bot]", "type": "Bot"}
    )
    assert not reviewer_is_trusted(
        policy, {"id": 4, "login": "preloop-fan", "type": "Bot"}
    )
    assert not reviewer_is_trusted(
        {"trusted_reviewer_ids": []},
        {"id": 1, "login": "preloop[bot]"},
    )
    assert reviewer_is_trusted(
        {"trusted_reviewer_ids": ["256972239"]},
        {"id": 256972239, "login": "preloop-staging[bot]", "type": "Bot"},
    )


# ----------------------------------------------------------------------
# Bitbucket Cloud
# ----------------------------------------------------------------------

BB_REPO_UUID = "22222222-2222-2222-2222-222222222222"
BB_REVIEWER_UUID = "9f4620ba-cf24-4b18-b9d1-12ff9ff9ff9f"
BB_IMPLEMENTER_UUID = "11111111-1111-1111-1111-111111111111"
BB_APPROVER_UUID = "33333333-3333-3333-3333-333333333333"


def bitbucket_binding() -> SimpleNamespace:
    return SimpleNamespace(
        provider="bitbucket",
        repository_id=f"ws/{BB_REPO_UUID}",
        pr_number="7",
        policy={
            "required_checks": ["ci/tests"],
            # Braces and case must not matter for a configured reviewer UUID.
            "trusted_reviewer_ids": ["{" + BB_REVIEWER_UUID.upper() + "}"],
            "implementer_actor_ids": [BB_IMPLEMENTER_UUID],
            "required_approvals": 1,
        },
    )


def _bb_pr() -> dict[str, Any]:
    return {
        "state": "OPEN",
        "source": {"commit": {"hash": "a" * 40}, "branch": {"name": "feat"}},
        "destination": {
            "branch": {"name": "main"},
            "repository": {
                "uuid": "{" + BB_REPO_UUID + "}",
                "full_name": "ws/repo",
            },
        },
        "links": {"html": {"href": "https://bitbucket.org/ws/repo/pull-requests/7"}},
        "participants": [
            {
                "user": {"uuid": "{" + BB_APPROVER_UUID + "}", "nickname": "ok"},
                "approved": True,
                "state": "approved",
            },
            {
                "user": {"uuid": "{" + BB_REVIEWER_UUID + "}", "nickname": "rev"},
                "approved": False,
                "state": "changes_requested",
                "participated_on": "2026-09-26",
            },
        ],
    }


def bitbucket_fixture(
    *,
    changed_head: bool = False,
    abbreviated: bool = False,
    closed: bool = False,
    statuses_next: bool = False,
    wrong_repo: bool = False,
    comments: list[dict[str, Any]] | None = None,
    approved: bool = False,
    checks_passed: bool = False,
) -> tuple[FeedbackProvider, list[str]]:
    paths: list[str] = []
    reads = 0

    async def request(method: str, path: str, params: Any = None) -> Any:
        nonlocal reads
        paths.append(path)
        if path.endswith("/pullrequests/7"):
            reads += 1
            pr = deepcopy(_bb_pr())
            if approved:
                pr["participants"] = pr["participants"][:1]
            if closed:
                pr["state"] = "MERGED"
            if wrong_repo:
                pr["destination"]["repository"] = {
                    "uuid": "{99999999-9999-9999-9999-999999999999}",
                    "full_name": "ws/other",
                }
            if changed_head and reads > 1:
                pr["source"]["commit"]["hash"] = "b" * 40
            if abbreviated:
                pr["source"]["commit"]["hash"] = pr["source"]["commit"]["hash"][:12]
            return SimpleNamespace(json=lambda pr=pr: pr)
        if "/commit/" in path and "/statuses" not in path:
            short = path.rsplit("/", 1)[-1]
            return SimpleNamespace(json=lambda: {"hash": short[0] * 40})
        if "/statuses" in path:
            data = {
                "values": [
                    {
                        "uuid": "{s-1}",
                        "key": "ci/tests",
                        "state": "SUCCESSFUL" if checks_passed else "FAILED",
                        "updated_on": "2026-09-26",
                        "url": "https://ci.example/build/1",
                    }
                ]
            }
            if statuses_next:
                data["next"] = "https://api.bitbucket.org/next"
            return SimpleNamespace(json=lambda data=data: data)
        if path.endswith("/comments"):
            data = {
                "values": [
                    {
                        "id": 1,
                        "content": {"raw": "please fix the parser"},
                        "inline": {"path": "a.py", "to": 3},
                        "user": {
                            "uuid": "{" + BB_REVIEWER_UUID + "}",
                            "nickname": "rev",
                        },
                        "links": {"html": {"href": "https://bitbucket.org/c/1"}},
                    },
                    {"id": 2, "content": {"raw": "gone"}, "deleted": True},
                    {
                        "id": 3,
                        "content": {"raw": "old feedback"},
                        "inline": {"path": "a.py", "to": 4},
                        "resolution": {"type": "resolved"},
                        "user": {"uuid": "{" + BB_REVIEWER_UUID + "}"},
                    },
                    {
                        "id": 4,
                        "content": {"raw": "implementation self-comment"},
                        "user": {"uuid": "{" + BB_IMPLEMENTER_UUID + "}"},
                    },
                ]
            }
            if comments is not None:
                data["values"] = comments
            return SimpleNamespace(json=lambda data=data: data)
        raise AssertionError(path)

    return (
        FeedbackProvider(
            SimpleNamespace(_request=AsyncMock(side_effect=request)),
            bitbucket_binding(),
        ),
        paths,
    )


@pytest.mark.asyncio
async def test_bitbucket_preloop_execution_status_blocks_without_triggering_repair() -> (
    None
):
    provider, _ = bitbucket_fixture(approved=True, comments=[])
    provider.thread.policy["required_checks"] = ["preloop"]
    original = provider.client._request.side_effect
    status = {
        "key": "preloop",
        "state": "FAILED",
        "url": "https://example.com/console/flows/executions/abc",
    }

    async def request(method: str, path: str, params: Any = None) -> Any:
        if "/statuses" in path:
            return SimpleNamespace(json=lambda: {"values": [status]})
        return await original(method, path, params)

    provider.client._request.side_effect = request
    state = await provider.read()
    assert not state.checks_pending and not state.checks_passed
    assert state.feedback == []

    status["url"] = "https://ci.example.com/build/42"
    state = await provider.read()
    assert [item["kind"] for item in state.feedback] == ["ci"]


@pytest.mark.asyncio
async def test_bitbucket_reconciles_comments_participants_and_statuses() -> None:
    provider, paths = bitbucket_fixture()
    state = await provider.read()
    assert state.head_sha == "a" * 40
    assert not state.closed
    # The failed required build status blocks readiness and produces a receipt.
    assert not state.checks_passed
    assert not state.checks_pending
    # A changes-requested participant fails the review gate despite an approval.
    assert not state.reviews_passed
    # Deleted (id 2), resolved (id 3) and implementer (id 4) comments are
    # dropped; what remains is the reviewer's inline comment, the
    # changes-requested review and the failed-check receipt.
    kinds = sorted(item["kind"] for item in state.feedback)
    assert kinds == ["ci", "inline_comment", "review"]
    inline = next(i for i in state.feedback if i["kind"] == "inline_comment")
    assert inline["payload"]["body"] == "please fix the parser"
    review = next(i for i in state.feedback if i["kind"] == "review")
    assert review["payload"]["url"] == ("https://bitbucket.org/ws/repo/pull-requests/7")
    # The API path wraps the repository UUID in braces.
    assert paths[0].startswith("repositories/ws/%7B22222222")


@pytest.mark.asyncio
async def test_bitbucket_closed_pr_stops_after_one_read() -> None:
    provider, paths = bitbucket_fixture(closed=True)
    state = await provider.read()
    assert state.closed
    assert len(paths) == 1


@pytest.mark.asyncio
async def test_bitbucket_head_change_during_reconciliation_blocks() -> None:
    provider, _ = bitbucket_fixture(changed_head=True)
    state = await provider.read()
    assert state.head_sha == "b" * 40
    assert state.checks_pending
    assert state.blocked_reason == "head_changed_during_reconciliation"
    assert state.feedback == []


@pytest.mark.asyncio
async def test_bitbucket_repository_identity_mismatch_raises() -> None:
    provider, _ = bitbucket_fixture(wrong_repo=True)
    with pytest.raises(ValueError, match="repository identity mismatch"):
        await provider.read()


@pytest.mark.asyncio
async def test_bitbucket_status_page_limit_blocks_readiness() -> None:
    provider, _ = bitbucket_fixture(statuses_next=True)
    state = await provider.read()
    assert state.blocked_reason == "provider_page_limit"


def test_bitbucket_trusted_reviewer_identities() -> None:
    policy = {
        "trusted_reviewer_ids": [
            "{" + BB_REVIEWER_UUID.upper() + "}",
            "712020:abcd1234",
        ]
    }
    braced_actor = {"id": BB_REVIEWER_UUID, "login": "rev", "bot": True}
    assert reviewer_is_trusted(policy, braced_actor)
    account_actor = {"id": "other", "account_id": "712020:ABCD1234", "bot": True}
    assert reviewer_is_trusted(policy, account_actor)
    stranger = {"id": "44444444-4444-4444-4444-444444444444", "bot": True}
    assert not reviewer_is_trusted(policy, stranger)


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_bitbucket_approval_comments_never_request_repairs(
    approved: bool,
) -> None:
    """A shared connected account's approvals and summaries are not feedback."""
    bodies = [
        "✅ Preloop approves this PR",
        "<!-- preloop-review:flow-id:pr-reviewer -->\nPreloop Code Review",
        "<!-- preloop-review:reviewed-sha:head -->\nSummary",
        "<!-- preloop-implementation:summary -->\nEdge Case Fixed",
    ]
    provider, _ = bitbucket_fixture(
        approved=approved,
        comments=[
            {
                "id": n,
                "content": {"raw": body},
                "user": {"uuid": "{" + BB_REVIEWER_UUID + "}"},
            }
            for n, body in enumerate(bodies)
        ],
    )
    state = await provider.read()
    assert not [i for i in state.feedback if i["kind"] in {"comment", "inline_comment"}]
    # Approval does not suppress a genuine CI failure.
    assert any(i["kind"] == "ci" for i in state.feedback)


@pytest.mark.asyncio
async def test_bitbucket_approved_review_suppresses_old_change_comments() -> None:
    """Current approval supersedes earlier unresolved review prose."""
    provider, _ = bitbucket_fixture(approved=True)
    state = await provider.read()
    assert state.reviews_passed
    assert [i["kind"] for i in state.feedback] == ["ci"]


@pytest.mark.asyncio
async def test_bitbucket_only_approval_is_ready_without_a_repair() -> None:
    """Approval-only Bitbucket PRs complete the loop without spending a turn."""
    from preloop.services.flow_feedback import decide

    provider, _ = bitbucket_fixture(
        approved=True,
        checks_passed=True,
        comments=[
            {
                "id": 1,
                "content": {"raw": "✅ Preloop approves this PR"},
                "user": {"uuid": "{" + BB_REVIEWER_UUID + "}"},
            }
        ],
    )
    state = await provider.read()
    assert state.feedback == []
    now = datetime(2026, 10, 16)
    thread = SimpleNamespace(
        expires_at=now + timedelta(days=1),
        policy={},
        turns=0,
        cost=0,
        no_progress=0,
        cursor={},
    )
    assert decide(thread, state, [], now=now) == ("ready", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("severity", ["CRITICAL", "HIGH", "MEDIUM", "LOW"])
async def test_bitbucket_marked_change_finding_remains_actionable(
    severity: str,
) -> None:
    """Filtering summary markers must preserve real marked review findings."""
    provider, _ = bitbucket_fixture(
        comments=[
            {
                "id": 1,
                "content": {
                    "raw": f"<!-- preloop-review:flow-id:reviewer:severity:{severity} -->\nFix the parser"
                },
                "inline": {"path": "a.py", "to": 3},
                "user": {"uuid": "{" + BB_REVIEWER_UUID + "}"},
            }
        ]
    )
    state = await provider.read()
    assert any(i["kind"] == "inline_comment" for i in state.feedback)


@pytest.mark.asyncio
@pytest.mark.parametrize("returned", ["a" * 40, "a" * 64])
async def test_bitbucket_resolves_abbreviated_head_via_bound_provider(
    returned: str,
) -> None:
    from preloop.services.flow_feedback_provider import canonical_bitbucket_head

    client = SimpleNamespace(
        _request=AsyncMock(
            return_value=SimpleNamespace(json=lambda: {"hash": returned})
        )
    )
    assert (
        await canonical_bitbucket_head(client, "repositories/ws/repo", "a" * 12)
        == returned
    )
    client._request.assert_awaited_once_with(
        "GET", "repositories/ws/repo/commit/" + "a" * 12
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("returned", ["b" * 40, "a" * 12, None, "not-a-hash"])
async def test_bitbucket_rejects_unverified_canonical_head(
    returned: str | None,
) -> None:
    from preloop.services.flow_feedback_provider import canonical_bitbucket_head

    client = SimpleNamespace(
        _request=AsyncMock(
            return_value=SimpleNamespace(json=lambda: {"hash": returned})
        )
    )
    with pytest.raises(ValueError, match="canonical head"):
        await canonical_bitbucket_head(client, "repositories/ws/repo", "a" * 12)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_bitbucket_reconciliation_compares_canonical_heads(changed: bool) -> None:
    provider, paths = bitbucket_fixture(abbreviated=True, changed_head=changed)
    state = await provider.read()
    assert state.head_sha == ("b" if changed else "a") * 40
    assert (state.blocked_reason == "head_changed_during_reconciliation") == changed
    assert any(
        "/commit/" + "a" * 12 == path[path.index("/commit/") :]
        for path in paths
        if "/commit/" in path and "/statuses" not in path
    )

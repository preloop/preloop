"""Model-free filtering of authenticated native CI events."""

import asyncio
import hashlib
import hmac
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest

from preloop.models.schemas.flow import CIWebhookConfig
from preloop.services.ci_flow_webhook import (
    CIWebhookAuthenticationError,
    CIWebhookFilterError,
    Delivery,
    _github_failure,
    _gitlab_failure,
    admit_delivery,
    parse_delivery,
)

SECRET = "example-test-only"


@pytest.mark.parametrize("event", ["workflow_run", "workflow_job"])
def test_accepts_signed_completed_github_failures(event: str) -> None:
    """Both GitHub deliveries use the same parent run attempt identity."""
    body = b'{"example":"the exact request bytes"}'
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    data = {
        "action": "completed",
        "repository": {"id": 11},
        event: {
            "id": 22 if event == "workflow_run" else 33,
            "run_id": 22,
            "run_attempt": 2,
            "status": "completed",
            "conclusion": "failure",
        },
    }
    headers = {"x-github-event": event, "x-hub-signature-256": f"sha256={signature}"}
    assert parse_delivery(data, headers, body, SECRET) == Delivery(
        "github", 11, 22, 2, 33 if event == "workflow_job" else None
    )
    data[event]["conclusion"] = "success"
    assert parse_delivery(data, headers, body, SECRET) is None
    with pytest.raises(CIWebhookAuthenticationError):
        parse_delivery(data, headers, body + b" ", SECRET)


def test_gitlab_pipeline_authenticates_and_filters_status() -> None:
    """Pipeline status is filtered before any API reads."""
    headers = {"x-gitlab-event": "Pipeline Hook", "x-gitlab-token": SECRET}
    data = {
        "object_kind": "pipeline",
        "project": {"id": 11},
        "object_attributes": {"id": 22, "status": "failed"},
    }
    assert parse_delivery(data, headers, b"", SECRET) == Delivery("gitlab", 11, 22, 1)
    data["object_attributes"]["status"] = "running"
    assert parse_delivery(data, headers, b"", SECRET) is None
    with pytest.raises(CIWebhookAuthenticationError):
        parse_delivery(data, headers, b"", "wrong-secret")


@pytest.mark.asyncio
async def test_attempt_floor_skips_without_tracker_lookup() -> None:
    """An early failure does not consume forge quota or start a model."""
    with pytest.raises(CIWebhookFilterError, match="^github_min_attempt$"):
        await admit_delivery(
            MagicMock(),
            MagicMock(),
            Delivery("github", 11, 22, 1),
            CIWebhookConfig(github_min_attempt=2),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", ["attempt", "green", "in_progress", None])
async def test_github_verifies_current_completed_attempt_and_branch(
    stale: str | None,
) -> None:
    """Current forge state overrides older signed notifications."""
    run = {
        "id": 22,
        "repository": {"id": 11},
        "head_repository": {"id": 44},
        "run_attempt": 3 if stale == "attempt" else 2,
        "status": "in_progress" if stale == "in_progress" else "completed",
        "conclusion": "success" if stale == "attempt" else "failure",
        "event": "push",
        "path": ".github/workflows/ci.yml",
        "workflow_id": 5,
        "head_branch": "main",
        "run_number": 10,
        "head_sha": "abc",
    }
    # Newer runs from a fork sharing the branch name cannot supersede the failure.
    green = {
        **run,
        "id": 23,
        "run_attempt": 1,
        "conclusion": "success",
        "head_branch": "main",
        "run_number": 11,
        "head_repository": {"id": 44 if stale == "green" else 55},
    }
    job = {
        "id": 33,
        "run_id": 22,
        "run_attempt": 2,
        "conclusion": "failure",
        "name": "build",
    }
    client = SimpleNamespace(
        _request=AsyncMock(
            side_effect=[
                run,
                {"total_count": 1, "jobs": [job]},
                {"workflow_runs": [green]},
                {
                    "total_count": 1,
                    "jobs": [
                        {
                            **job,
                            "id": 34,
                            "run_id": 23,
                            "run_attempt": 1,
                            "conclusion": "success",
                        }
                    ],
                },
            ]
        )
    )
    result = await _github_failure(
        client, Delivery("github", 11, 22, 2, 33), CIWebhookConfig()
    )
    if stale:
        assert result is None
    else:
        assert result is not None
        assert result["jobs"][0]["id"] == 33


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "job_status", "stale"),
    [
        ("schedule", "success", False),
        ("push", "skipped", False),
        ("push", "success", True),
    ],
)
async def test_gitlab_checks_pipeline_and_newer_success(
    source: str, job_status: str, stale: bool
) -> None:
    """Only current actionable, non-allowed failures are forwarded."""
    bodies = [
        {
            "id": 22,
            "project_id": 11,
            "ref": "main",
            "sha": "abc",
            "status": "failed",
            "source": "push",
        },
        [
            {"id": 45, "status": "failed", "allow_failure": True},
            {"id": 46, "status": "failed", "allow_failure": False, "name": "build"},
        ],
        [{"id": 23, "ref": "main", "source": source, "status": "success"}],
        [{"id": 47, "status": job_status, "name": "build"}],
        {"id": 23, "status": "success", "tag": False},
    ]
    client = SimpleNamespace(
        conditional_get=AsyncMock(
            side_effect=[SimpleNamespace(body=body) for body in bodies]
        )
    )
    result = await _gitlab_failure(
        client, Delivery("gitlab", 11, 22, 1), CIWebhookConfig()
    )
    if stale:
        assert result is None
    else:
        assert result is not None
        assert [job["id"] for job in result["jobs"]] == [46]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("github_workflow_paths", "github_workflow_path"),
        ("github_branches", "github_branch"),
        ("github_head_repositories", "github_head_repository"),
        ("github_events", "github_event"),
    ],
)
async def test_github_filters_verified_run_metadata(field: str, reason: str) -> None:
    """Workflow run filters reject on the current API record before job reads."""
    run = {
        "id": 22,
        "workflow_id": 5,
        "repository": {"id": 11, "full_name": "example/project"},
        "head_repository": {"id": 44, "full_name": "example-fork/project"},
        "event": "pull_request",
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "failure",
        "path": ".github/workflows/ci.yml",
        "head_branch": "main",
        "run_number": 10,
        "head_sha": "abc",
    }
    client = SimpleNamespace(_request=AsyncMock(return_value=run))
    with pytest.raises(CIWebhookFilterError, match=f"^{reason}$"):
        await _github_failure(
            client, Delivery("github", 11, 22, 2), CIWebhookConfig(**{field: ["other"]})
        )
    client._request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier_is_tag", [False, True])
async def test_gitlab_checks_more_than_latest_success_on_a_ref(
    earlier_is_tag: bool,
) -> None:
    """GitLab ref scopes keep one pipeline while admission needs the history."""
    run = {
        "id": 22,
        "project_id": 11,
        "ref": "main",
        "tag": False,
        "sha": "abc",
        "status": "failed",
        "source": "push",
    }
    earlier = {**run, "id": 23, "status": "success", "tag": earlier_is_tag}
    latest = {**earlier, "id": 24}
    job = {"id": 40, "name": "build", "stage": "test", "status": "failed"}

    async def get(path: str, _etag: None) -> SimpleNamespace:
        resource, _, query = path.partition("?")
        if resource.endswith("/pipelines"):
            body = [latest] if "scope=" in query else [latest, earlier]
        elif resource.endswith("/22/jobs"):
            body = [job]
        elif resource.endswith("/24/jobs"):
            body = [{**job, "status": "skipped"}]
        elif resource.endswith("/23/jobs"):
            body = [{**job, "status": "success"}]
        elif resource.endswith("/pipelines/23"):
            body = earlier
        else:
            assert resource.endswith("/pipelines/22"), path
            body = run
        return SimpleNamespace(body=body)

    client = SimpleNamespace(conditional_get=AsyncMock(side_effect=get))
    failure = await _gitlab_failure(
        client, Delivery("gitlab", 11, 22, 1), CIWebhookConfig()
    )
    assert (failure is not None) is earlier_is_tag


@pytest.mark.asyncio
async def test_gitlab_reuses_pipeline_schedule_membership_but_reads_description() -> (
    None
):
    """Redeliveries avoid schedule histories and still see schedule renames."""
    from preloop.services.ci_flow_webhook import _gitlab_schedule

    run = {"id": 22, "created_at": "2026-12-11T00:01:00Z"}
    schedules = [{"id": 5, "description": "Original nightly name"}]

    async def get(path: str, _etag: None) -> SimpleNamespace:
        resource = path.partition("?")[0]
        return SimpleNamespace(
            body=schedules if resource.endswith("/pipeline_schedules") else [run]
        )

    client = SimpleNamespace(
        tracker_id="schedule-cache-test",
        url="https://gitlab.example.com",
        conditional_get=AsyncMock(side_effect=get),
    )
    assert await _gitlab_schedule(client, "/projects/11", run) == schedules[0]
    client.conditional_get.reset_mock()
    schedules[0]["description"] = "Renamed nightly"
    assert await _gitlab_schedule(client, "/projects/11", run) == schedules[0]
    client.conditional_get.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "job_status", "stale"),
    [
        ("schedule", "success", False),
        ("push", "skipped", False),
        ("push", "success", True),
    ],
)
async def test_github_newer_run_must_pass_same_jobs(
    event: str, job_status: str, stale: bool
) -> None:
    """A newer run must have the same event and green results for failed jobs."""
    run = {
        "id": 22,
        "workflow_id": 5,
        "repository": {"id": 11},
        "head_repository": {"id": 11, "full_name": "example/project"},
        "event": "push",
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "failure",
        "path": ".github/workflows/ci.yml",
        "head_branch": "main",
        "run_number": 10,
        "head_sha": "abc",
    }
    newer = {
        **run,
        "id": 23,
        "event": event,
        "run_number": 11,
        "run_attempt": 1,
        "conclusion": "success",
    }
    failed_job = {
        "id": 33,
        "run_id": 22,
        "run_attempt": 2,
        "name": "Analyze (python)",
        "conclusion": "failure",
    }
    client = SimpleNamespace(
        _request=AsyncMock(
            side_effect=[
                run,
                {"total_count": 1, "jobs": [failed_job]},
                {"workflow_runs": [newer]},
                {
                    "total_count": 1,
                    "jobs": [
                        {
                            **failed_job,
                            "id": 34,
                            "run_id": 23,
                            "run_attempt": 1,
                            "conclusion": job_status,
                        }
                    ],
                },
            ]
        )
    )
    result = await _github_failure(
        client, Delivery("github", 11, 22, 2), CIWebhookConfig()
    )
    assert (result is None) is stale
    if result:
        assert result["event"] == "push"
        assert result["head_repository"] == "example/project"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "schedule", "passes", "expected"),
    [
        ("push", 10, False, "gitlab_source"),
        ("schedule", 9, False, "gitlab_schedule_excluded"),
        ("schedule", 10, False, None),
        ("schedule", 10, True, None),
    ],
)
async def test_gitlab_pipeline_schedule_uses_verified_membership(
    source: str, schedule: int, passes: bool, expected: str | None
) -> None:
    """Pipeline Hook metadata cannot override the forge source or schedule."""
    hook = {
        "object_kind": "pipeline",
        "project": {"id": 11, "path_with_namespace": "example/project"},
        "object_attributes": {
            "id": 22,
            "status": "failed",
            "source": "schedule",
            "ref": "main",
        },
    }
    delivery = parse_delivery(
        hook, {"x-gitlab-event": "Pipeline Hook", "x-gitlab-token": SECRET}, b"", SECRET
    )
    assert delivery
    run = {
        "id": 22,
        "project_id": 11,
        "ref": "main",
        "source": source,
        "sha": "abc",
        "status": "failed",
        "created_at": "2026-12-11T00:01:00Z",
    }
    schedules = [
        {"id": 9, "description": "Smoke"},
        {"id": 10, "description": "Nightly"},
    ]

    async def get(path: str, _etag: None) -> SimpleNamespace:
        resource = path.split("?")[0]
        if resource.endswith("/pipeline_schedules"):
            body = schedules
        elif "/pipeline_schedules/" in resource:
            schedule_id = int(resource.split("/")[-2])
            newer = {**run, "id": 23, "status": "success"}
            body = [run] if schedule_id == schedule else [newer]
            if "status=success" in path:
                body = [newer] if passes or schedule_id != schedule else []
        elif resource.endswith("/jobs"):
            body = [
                {
                    "id": 33,
                    "name": "test",
                    "stage": "test",
                    "status": "success" if "/23/" in resource else "failed",
                }
            ]
        else:
            if resource.endswith("/pipelines/23"):
                body = {**run, "id": 23, "status": "success"}
            else:
                assert resource.endswith("/pipelines/22")
                body = run
        return SimpleNamespace(body=body, headers={})

    options = CIWebhookConfig(
        gitlab_refs=["main"],
        gitlab_sources=["schedule"],
        gitlab_schedule_names=["Nightly"],
        gitlab_excluded_schedule_names=["Smoke"],
    )
    client = SimpleNamespace(conditional_get=AsyncMock(side_effect=get))
    if expected:
        with pytest.raises(CIWebhookFilterError, match=f"^{expected}$"):
            await _gitlab_failure(client, delivery, options)
    elif passes:
        assert await _gitlab_failure(client, delivery, options) is None
    else:
        result = await _gitlab_failure(client, delivery, options)
        assert result is not None
        assert result["schedule_id"] == 10
        assert result["schedule_name"] == "Nightly"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["current", "rerun", "missing", "duplicate", "absent_count", "changed_count"],
)
async def test_large_github_attempt_pages(case: str) -> None:
    """Check all pages within bounded concurrency and recheck current attempt."""
    run = {
        "id": 22,
        "workflow_id": 5,
        "repository": {"id": 11},
        "head_repository": {"id": 11, "full_name": "example/project"},
        "event": "push",
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "failure",
        "path": ".github/workflows/ci.yml",
        "head_branch": "main",
        "run_number": 10,
        "head_sha": "abc",
    }
    active = peak = reads = 0
    pages: list[int] = []

    async def request(method: str, url: str) -> dict[str, object]:
        nonlocal active, peak, reads
        assert method == "GET"
        if url.endswith("/runs/22"):
            reads += 1
            if case == "rerun" and reads > 1:
                return {**run, "run_attempt": 3, "status": "in_progress"}
            return run
        if "/workflows/" in url:
            return {"workflow_runs": []}
        assert "/runs/22/attempts/2/jobs?" in url
        query = parse_qs(urlsplit(url).query)
        size, page = int(query["per_page"][0]), int(query["page"][0])
        assert size == 20
        pages.append(page)
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        jobs = [
            {
                "run_id": 22,
                "run_attempt": 2,
                "id": i,
                "conclusion": "failure" if i in (3, 169) else "success",
            }
            for i in range((page - 1) * size + 1, min(page * size, 169) + 1)
        ]
        if page == 5:
            if case == "missing":
                jobs.pop()
            if case == "duplicate":
                jobs[0]["id"] = 1
        if case == "absent_count":
            return {"jobs": jobs}
        total = 170 if case == "changed_count" and page == 5 else 169
        return {"total_count": total, "jobs": jobs}

    pending = _github_failure(
        SimpleNamespace(_request=request),
        Delivery("github", 11, 22, 2, 169),
        CIWebhookConfig(),
    )
    if case in {"missing", "duplicate", "absent_count", "changed_count"}:
        with pytest.raises(RuntimeError):
            await pending
        return
    result = await pending
    assert 1 < peak <= 8
    assert sorted(pages) == list(range(1, 10))
    if case == "rerun":
        assert result is None
    else:
        assert result and [j["id"] for j in result["jobs"]] == [3, 169]

"""Reported weeks exclude newer runs and keep useful partial job results."""

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from preloop.services.ci_health.providers import GitHubActions, GitLabCi
from preloop.services.ci_health.transport import Budget, HttpTransport
from preloop.sync.exceptions import TrackerAuthenticationError

START = datetime(2026, 1, 5, tzinfo=timezone.utc)
END = datetime(2026, 1, 19, tzinfo=timezone.utc)


@pytest.mark.asyncio
@pytest.mark.parametrize("github", [True, False])
@pytest.mark.parametrize("case", ["ok", "budget", "timeout", "quota", "floor", "auth"])
async def test_windowed_jobs(github: bool, case: str) -> None:
    """Check time filters, bounded overlap, quota and preservation of coverage."""
    active = peak = 0
    budget = Budget(max_requests=4 if case == "budget" else 100)
    job_requests: list[str] = []

    async def headers() -> dict[str, str]:
        """No provider credential is needed for the synthetic transport."""
        if case == "auth" and budget.used > 1:
            raise TrackerAuthenticationError("unavailable")
        return {}

    async def respond(request: httpx.Request) -> httpx.Response:
        """Serve runs inside and outside the report and pause one job."""
        nonlocal active, peak
        path = request.url.path
        if path.endswith(("/runs", "/pipelines")):
            params = request.url.params
            if github:
                assert params["created"] == "2026-01-05T00:00:00Z..2026-01-18T23:59:59Z"
            else:
                assert params["created_after"] == "2026-01-05T00:00:00Z"
                assert params["created_before"] == "2026-01-19T00:00:00Z"
            times = [END, *([START] * 16)]
            rows = [
                {"id": n, "created_at": t.isoformat(), "status": "success"}
                for n, t in enumerate(times)
            ]
            return httpx.Response(
                200,
                json={"workflow_runs": rows} if github else rows,
                headers={"x-ratelimit-remaining": "300"} if case == "floor" else {},
            )
        if not path.endswith("/jobs"):
            return httpx.Response(200, json={})
        job_requests.append(path)
        assert not path.endswith("/0/jobs")
        active += 1
        peak = max(active, peak)
        try:
            if case == "timeout" and path.endswith("/1/jobs"):
                await asyncio.Event().wait()
            if case == "quota":
                return httpx.Response(429)
            await asyncio.sleep(0)
            return httpx.Response(200, json={"jobs": []} if github else [])
        finally:
            active -= 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        transport = HttpTransport("https://example.com", headers, budget, client=http)
        provider = GitHubActions(transport) if github else GitLabCi(transport)
        scan = await provider.scan(
            "example/api",
            START,
            max_runs=16,
            branches=(),
            until=END,
            deadline=asyncio.get_running_loop().time()
            + (0.25 if case == "timeout" else 5),
        )
    assert len(scan.runs) == 16
    assert active == 0
    assert budget.used <= budget.max_requests
    complete = sum(r.jobs_complete for r in scan.runs)
    if case == "quota":
        assert scan.partial and scan.partial_reason == "rate_limited"
        assert len(job_requests) == 1
    elif case == "floor":
        assert scan.partial and scan.partial_reason == "rate_limit_floor"
        assert len(job_requests) == 1
    elif case == "auth":
        assert scan.partial and complete == 0
    elif case == "budget":
        assert scan.partial and 0 < complete < 16
    elif case == "timeout":
        assert scan.partial and complete == 15
    else:
        assert not scan.partial
        assert complete == 16
        assert 1 < peak <= 8

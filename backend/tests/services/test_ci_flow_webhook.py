"""Model-free filtering of authenticated native CI events."""

import hashlib
import hmac
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from preloop.models.schemas.flow import CIWebhookConfig
from preloop.services.ci_flow_webhook import (
    CIWebhookAuthenticationError,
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
    assert (
        await admit_delivery(
            MagicMock(),
            MagicMock(),
            Delivery("github", 11, 22, 1),
            CIWebhookConfig(github_min_attempt=2),
        )
        is None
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
        "conclusion": "failure",
        "path": ".github/workflows/ci.yml",
        "workflow_id": 5,
        "head_branch": "main",
        "run_number": 10,
        "head_sha": "abc",
    }
    # Newer runs from a fork sharing the branch name cannot supersede the failure.
    green = {
        "head_branch": "main",
        "run_number": 11,
        "head_repository": {"id": 44 if stale == "green" else 55},
    }
    jobs = {
        "jobs": [{"id": 33, "run_id": 22, "run_attempt": 2, "conclusion": "failure"}]
    }
    client = SimpleNamespace(
        _request=AsyncMock(side_effect=[run, {"workflow_runs": [green]}, jobs])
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
@pytest.mark.parametrize("newer", [True, False])
async def test_gitlab_checks_pipeline_and_newer_success(newer: bool) -> None:
    """Only current actionable, non-allowed failures are forwarded."""
    bodies = [
        {"id": 22, "project_id": 11, "ref": "main", "sha": "abc", "status": "failed"},
        [{"id": 23}] if newer else [],
        [
            {"id": 45, "status": "failed", "allow_failure": True},
            {"id": 46, "status": "failed", "allow_failure": False},
        ],
    ]
    client = SimpleNamespace(
        conditional_get=AsyncMock(
            side_effect=[SimpleNamespace(body=body) for body in bodies]
        )
    )
    result = await _gitlab_failure(client, Delivery("gitlab", 11, 22, 1))
    if newer:
        assert result is None
    else:
        assert result is not None
        assert [job["id"] for job in result["jobs"]] == [46]

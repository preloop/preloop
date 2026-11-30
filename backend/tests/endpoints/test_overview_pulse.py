"""``GET /overview/pulse``: window validation and response shape."""

from collections import Counter
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.overview_pulse import router
from preloop.models import models
from preloop.models.crud import overview_pulse as pulse
from preloop.models.db.session import get_db_session

BASE = "/api/v1/overview/pulse"


def _client() -> tuple[TestClient, models.User]:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    user = models.User(id=uuid4(), account_id=uuid4(), is_superuser=True)
    app.dependency_overrides[get_current_active_user] = lambda: user
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    return TestClient(app), user


def test_rejects_an_empty_or_oversized_window() -> None:
    client, _ = _client()
    with client:
        same = "2026-11-01T00:00:00Z"
        assert (
            client.get(f"{BASE}?start_date={same}&end_date={same}").status_code == 422
        )
        assert (
            client.get(
                f"{BASE}?start_date=2025-01-01T00:00:00Z"
                "&end_date=2026-11-01T00:00:00Z&granularity=hour"
            ).status_code
            == 422
        )
        assert (
            client.get(
                f"{BASE}?start_date={same}&end_date=2026-11-02T00:00:00Z"
                "&granularity=week"
            ).status_code
            == 422
        )


def test_returns_buckets_totals_and_capped_items() -> None:
    client, user = _client()
    outputs = [
        pulse.Output(
            kind="pull_request",
            key=f"pull_request:acme/api#{n}",
            subject=f"acme/api#{n}",
            action="opened",
            at=datetime(2026, 11, 2, tzinfo=UTC),
            agent="Code reviewer",
            sources=["tool_call"],
        )
        for n in range(40)
    ]
    delivered = pulse.Delivery(
        outputs=outputs,
        buckets=[0, 40],
        call_buckets=[0, 40],
        counts=Counter({"pull_request": 40}),
        truncated=False,
    )
    with (
        patch.object(
            pulse,
            "activity_buckets",
            return_value=pulse.ActivityCounts(
                activity=[3, 4], errors=[0, 2], work=[1, 0]
            ),
        ) as activity,
        patch.object(pulse, "delivery", return_value=delivered) as delivery,
        patch.object(
            pulse,
            "governance_counts",
            return_value=pulse.GovernanceCounts(policy_blocks=2, redactions=1),
        ),
        client,
    ):
        response = client.get(
            f"{BASE}?start_date=2026-11-01T00:00:00Z&end_date=2026-11-03T00:00:00Z"
        )
    assert response.status_code == 200
    body = response.json()
    assert activity.call_args.kwargs["account_id"] == user.account_id
    assert body["granularity"] == "day"
    assert len(body["buckets"]) == 2
    assert body["delivery"]["call_buckets"] == [0, 40]
    assert body["activity"]["activity_total"] == 7
    assert body["activity"]["errors_total"] == 2
    assert body["activity"]["work"] == [1, 0]
    assert body["activity"]["work_total"] == 1
    definition = body["activity"]["definition"]
    assert definition["event_type"] == "tool_call"
    assert "declined" in definition["error_statuses"]
    assert "create_pull_request" in definition["work_tools"]
    # No comparison window asked for: one delivery read, no prior.
    assert delivery.call_count == 1
    assert body["delivery"]["prior"] is None
    assert body["delivery"]["total"] == 40
    assert body["delivery"]["pull_requests"] == 40
    assert body["delivery"]["merge_requests"] == 0
    assert len(body["delivery"]["items"]) == pulse.ITEM_LIMIT
    assert body["governance"] == {"policy_blocks": 2, "redactions": 1}


def test_reads_the_prior_window_for_the_delivery_delta() -> None:
    client, _ = _client()
    current = pulse.Delivery(
        outputs=[],
        buckets=[0, 0],
        call_buckets=[0, 0],
        counts=Counter(),
        truncated=False,
    )
    prior = pulse.Delivery(
        outputs=[
            pulse.Output(
                kind="issue",
                key=f"issue:acme/api#{n}",
                subject=f"acme/api#{n}",
                action="issue_opened",
                at=datetime(2026, 10, 2, tzinfo=UTC),
            )
            for n in range(3)
        ],
        buckets=[3, 0],
        call_buckets=[3, 0],
        counts=Counter({"issue": 3}),
        truncated=True,
    )
    with (
        patch.object(
            pulse,
            "activity_buckets",
            return_value=pulse.ActivityCounts(
                activity=[0, 0], errors=[0, 0], work=[0, 0]
            ),
        ),
        patch.object(pulse, "delivery", side_effect=[current, prior]) as delivery,
        patch.object(
            pulse,
            "governance_counts",
            return_value=pulse.GovernanceCounts(policy_blocks=0, redactions=0),
        ),
        client,
    ):
        response = client.get(
            f"{BASE}?start_date=2026-11-01T00:00:00Z&end_date=2026-11-03T00:00:00Z"
            "&prior_start_date=2026-10-01T00:00:00Z"
            "&prior_end_date=2026-10-03T00:00:00Z"
        )
        one_bound = client.get(
            f"{BASE}?start_date=2026-11-01T00:00:00Z&end_date=2026-11-03T00:00:00Z"
            "&prior_start_date=2026-10-01T00:00:00Z"
        )
    assert response.status_code == 200
    prior_window = delivery.call_args_list[1].kwargs["window"]
    assert prior_window.since == datetime(2026, 10, 1)
    assert prior_window.until == datetime(2026, 10, 3)
    assert response.json()["delivery"]["prior"] == {
        "total": 3,
        "pull_requests": 0,
        "merge_requests": 0,
        "issues": 3,
        "artifacts": 0,
        "truncated": True,
    }
    assert one_bound.status_code == 422

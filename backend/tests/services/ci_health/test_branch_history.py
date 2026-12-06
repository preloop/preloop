"""Observed red time, with missing history and bounded retention."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import default_branch_ci
from preloop.services.ci_health.branch_history import red_time

START = datetime(2026, 1, 1, tzinfo=UTC)
REPO = "example-team/app"


def test_red_time_deduplicates_heads_and_refuses_uncovered_windows(
    db_session: Session, test_tracker: models.Tracker
) -> None:
    """Clip red intervals to the window and expose incomplete coverage."""

    def record(hours: int, state: str, sha: str) -> None:
        default_branch_ci.record(
            db_session,
            default_branch_ci.Observation(
                test_tracker.id,
                REPO,
                "main",
                sha,
                state,
                START + timedelta(hours=hours),
            ),
            keep=100,
        )

    def measure(start: int, end: int) -> dict[str, int | str | None]:
        return red_time(
            db_session,
            tracker_id=test_tracker.id,
            repository=REPO,
            start=START + timedelta(hours=start),
            end=START + timedelta(hours=end),
        )

    record(1, "failing", "a")
    record(2, "failing", "a")
    record(3, "failing", "b")
    record(4, "passing", "b")
    record(6, "passing", "b")
    record(5, "failing", "c")  # A delayed read cannot overwrite the newer one.
    rows = default_branch_ci.window(
        db_session,
        tracker_id=test_tracker.id,
        repository=REPO,
        start=START,
        end=START + timedelta(hours=6),
    )
    assert [(row.state, row.head_sha) for row in rows] == [
        ("failing", "a"),
        ("failing", "b"),
        ("passing", "b"),
    ]
    assert measure(0, 6) == {
        "seconds": None,
        "covered_from": "2026-01-01T01:00:00+00:00",
    }
    assert measure(2, 6) == {
        "seconds": 7200,
        "covered_from": "2026-01-01T02:00:00+00:00",
    }

    record(7, "pending", "c")
    record(8, "passing", "c")
    assert measure(2, 8) == {
        "seconds": None,
        "covered_from": "2026-01-01T08:00:00+00:00",
    }
    assert measure(2, 9) == {"seconds": None, "covered_from": None}


def test_retention_drops_the_oldest_transition(
    db_session: Session, test_tracker: models.Tracker
) -> None:
    """A pruned baseline leaves the beginning of the window uncovered."""
    for hours in range(4):
        default_branch_ci.record(
            db_session,
            default_branch_ci.Observation(
                test_tracker.id,
                REPO,
                "main",
                str(hours),
                "passing",
                START + timedelta(hours=hours),
            ),
            keep=2,
        )
    assert red_time(
        db_session,
        tracker_id=test_tracker.id,
        repository=REPO,
        start=START,
        end=START + timedelta(hours=3),
    ) == {"seconds": None, "covered_from": "2026-01-01T02:00:00+00:00"}

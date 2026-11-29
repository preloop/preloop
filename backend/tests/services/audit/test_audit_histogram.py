"""The Overview histogram endpoint: audit events and failures per bucket."""

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_audit_log
from preloop.models.crud.audit_histogram import (
    MAX_BUCKETS,
    bucket_floor,
    bucket_starts,
)


def _row(
    db: Session,
    account_id: Any,
    *,
    action: str = "tool_call",
    status: str = "success",
    when: Optional[datetime] = None,
) -> models.AuditLog:
    row = crud_audit_log.log_action(
        db, account_id=account_id, action=action, status=status
    )
    if when is not None:
        row.timestamp = when
        db.flush()
    return row


class TestBuckets:
    """Bucket arithmetic needs no database."""

    @pytest.mark.parametrize(
        ("granularity", "expected"),
        [
            ("hour", datetime(2026, 11, 29, 10)),
            ("day", datetime(2026, 11, 29)),
            ("month", datetime(2026, 11, 1)),
        ],
    )
    def test_floor(self, granularity: Any, expected: datetime) -> None:
        """A moment falls in the bucket that starts at its truncation."""
        assert bucket_floor(datetime(2026, 11, 29, 10, 7, 41), granularity) == (
            expected
        )

    def test_floor_converts_aware_values_to_utc(self) -> None:
        """An aware moment is bucketed by its UTC time."""
        moment = datetime(2026, 11, 29, 1, 30, tzinfo=timezone(timedelta(hours=3)))
        assert bucket_floor(moment, "day") == datetime(2026, 11, 28)

    def test_months_cross_the_year(self) -> None:
        """Month buckets step over December."""
        starts = bucket_starts(datetime(2026, 11, 15), datetime(2027, 2, 2), "month")
        assert starts == [
            datetime(2026, 11, 1),
            datetime(2026, 12, 1),
            datetime(2027, 1, 1),
            datetime(2027, 2, 1),
        ]

    def test_stops_one_past_the_cap(self) -> None:
        """Centuries of hours build cap + 1 starts, not millions."""
        starts = bucket_starts(datetime(1, 1, 1), datetime(9999, 12, 31), "hour")
        assert len(starts) == MAX_BUCKETS + 1

    def test_last_representable_month_does_not_overflow(self) -> None:
        """December 9999 has no next month; the list just ends."""
        starts = bucket_starts(
            datetime(9999, 12, 5), datetime(9999, 12, 31, 23), "month"
        )
        assert starts == [datetime(9999, 12, 1)]


class TestAuditHistogramEndpoint:
    """``GET /audit-logs/histogram``."""

    def test_counts_events_and_failures_per_bucket(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """Each row lands in its hour; empty hours are listed as zeros."""
        end = datetime(2026, 11, 29, 12)
        start = end - timedelta(hours=6)
        busy = datetime(2026, 11, 29, 8, 15)
        burst = datetime(2026, 11, 29, 11, 40)
        for _ in range(3):
            _row(db_session, test_user.account_id, when=busy)
        _row(db_session, test_user.account_id, status="failed", when=burst)
        _row(db_session, test_user.account_id, action="policy_deny", when=burst)
        _row(
            db_session,
            test_user.account_id,
            action="model_gateway_request",
            status="budget_denied",
            when=burst,
        )
        # A child row of a tool call is shown inside its group, not counted.
        _row(db_session, test_user.account_id, action="policy_allow", when=burst)
        # The console's own allowed permission checks are not activity.
        _row(db_session, test_user.account_id, action="permission_check", when=busy)
        # Outside the window.
        _row(db_session, test_user.account_id, when=start - timedelta(hours=1))

        response = audit_client.get(
            "/api/v1/audit-logs/histogram",
            params={
                "start_date": start.isoformat() + "Z",
                "end_date": end.isoformat() + "Z",
                "granularity": "hour",
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["granularity"] == "hour"
        buckets = body["buckets"]
        assert len(buckets) == 6
        by_hour = {
            datetime.fromisoformat(b["start"]).hour: (b["events"], b["failures"])
            for b in buckets
        }
        assert by_hour[8] == (3, 0)
        assert by_hour[11] == (3, 3)
        assert by_hour[6] == (0, 0)
        assert sum(b["events"] for b in buckets) == 6

    def test_other_accounts_are_not_counted(
        self,
        audit_client: TestClient,
        db_session: Session,
        test_user: models.User,
    ) -> None:
        """Only the caller's account fills the bars."""
        other = crud_account.create(
            db_session, obj_in={"organization_name": "Other", "is_active": True}
        )
        when = datetime(2026, 11, 29, 9)
        _row(db_session, other.id, when=when)
        body = audit_client.get(
            "/api/v1/audit-logs/histogram",
            params={
                "start_date": "2026-11-29T00:00:00Z",
                "end_date": "2026-11-30T00:00:00Z",
                "granularity": "day",
            },
        ).json()
        assert body["buckets"] == [
            {"start": "2026-11-29T00:00:00Z", "events": 0, "failures": 0}
        ]

    def test_rejects_too_many_buckets(self, audit_client: TestClient) -> None:
        """A year of hours is refused rather than drawn."""
        response = audit_client.get(
            "/api/v1/audit-logs/histogram",
            params={
                "start_date": "2025-11-29T00:00:00Z",
                "end_date": "2026-11-29T00:00:00Z",
                "granularity": "hour",
            },
        )
        assert response.status_code == 422

    def test_rejects_a_window_of_centuries(self, audit_client: TestClient) -> None:
        """The widest possible hour window is a 422, not a 500 or an OOM."""
        for granularity in ("hour", "day", "month"):
            response = audit_client.get(
                "/api/v1/audit-logs/histogram",
                params={
                    "start_date": "0001-01-01T00:00:00Z",
                    "end_date": "9999-12-31T00:00:00Z",
                    "granularity": granularity,
                },
            )
            assert response.status_code == 422, granularity

    def test_failures_use_the_exception_card_outcomes(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """Rows the Failures and denials card leaves out are not failures."""
        when = datetime(2026, 11, 29, 9)
        _row(db_session, test_user.account_id, status="deny", when=when)
        _row(db_session, test_user.account_id, status="upstream_error", when=when)
        # A refused permission check and a failed sign-in are other families.
        _row(
            db_session,
            test_user.account_id,
            action="permission_check",
            status="denied",
            when=when,
        )
        _row(
            db_session,
            test_user.account_id,
            action="auth.login.failed",
            status="failure",
            when=when,
        )
        body = audit_client.get(
            "/api/v1/audit-logs/histogram",
            params={
                "start_date": "2026-11-29T00:00:00Z",
                "end_date": "2026-11-30T00:00:00Z",
                "granularity": "day",
            },
        ).json()
        assert body["buckets"][0]["failures"] == 2

    def test_rejects_an_inverted_window(self, audit_client: TestClient) -> None:
        """The end has to come after the start."""
        response = audit_client.get(
            "/api/v1/audit-logs/histogram",
            params={
                "start_date": "2026-11-29T00:00:00Z",
                "end_date": "2026-11-28T00:00:00Z",
            },
        )
        assert response.status_code == 422

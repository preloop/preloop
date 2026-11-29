"""The Overview pulse band endpoint: bucketed counts and first-seen markers."""

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.api.endpoints.audit import PULSE_WINDOWS, pulse_window_bounds
from preloop.models import models
from preloop.models.crud import crud_account, crud_audit_log, crud_managed_agent
from preloop.models.crud.audit_pulse import crud_audit_pulse


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _row(
    db: Session,
    account_id: Any,
    *,
    action: str = "tool_call",
    status: str = "success",
    when: Optional[datetime] = None,
    details: Optional[dict[str, Any]] = None,
) -> models.AuditLog:
    row = crud_audit_log.log_action(
        db,
        account_id=account_id,
        action=action,
        status=status,
        details=details,
    )
    if when is not None:
        row.timestamp = when
        db.flush()
    return row


def _bucket_of(body: dict[str, Any], when: datetime) -> int:
    start = datetime.fromisoformat(body["start"]).replace(tzinfo=None)
    return int((when - start).total_seconds() // body["bucket_seconds"])


class TestPulseWindowBounds:
    """Window alignment is arithmetic and needs no database."""

    @pytest.mark.parametrize("window", sorted(PULSE_WINDOWS))
    def test_last_bucket_holds_now(self, window: str) -> None:
        """The window ends on the bucket boundary after now."""
        now = datetime(2026, 11, 29, 10, 7, 41)
        start, width, count = pulse_window_bounds(window, now)
        end = start + timedelta(seconds=width * count)
        assert start <= now < end
        assert end - timedelta(seconds=width) <= now
        assert int(start.replace(tzinfo=timezone.utc).timestamp()) % width == 0
        assert 20 <= count <= 48


class TestAuditPulseEndpoint:
    """``GET /audit-logs/pulse``."""

    def test_counts_events_and_failures_on_one_axis(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """Both series share the bucket list, and each row lands in its bucket."""
        now = _now()
        earlier = now - timedelta(minutes=20)
        for _ in range(3):
            _row(db_session, test_user.account_id, when=earlier)
        _row(db_session, test_user.account_id, status="failed", when=now)
        _row(db_session, test_user.account_id, action="policy_deny", when=now)
        _row(
            db_session,
            test_user.account_id,
            action="model_gateway_request",
            status="budget_denied",
            when=now,
        )
        # A child row of a tool call is shown inside its group, not counted.
        _row(db_session, test_user.account_id, action="policy_allow", when=now)
        # Outside the window.
        _row(db_session, test_user.account_id, when=now - timedelta(hours=3))

        response = audit_client.get("/api/v1/audit-logs/pulse?window=1h")

        assert response.status_code == 200
        body = response.json()
        assert body["window"] == "1h"
        assert body["bucket_seconds"] == 120
        assert len(body["buckets"]) == 30
        buckets = body["buckets"]
        assert buckets[_bucket_of(body, earlier)]["events"] == 3
        assert buckets[_bucket_of(body, earlier)]["failures"] == 0
        assert buckets[_bucket_of(body, now)]["failures"] == 3
        assert body["failures_total"] == 3
        assert body["events_total"] == 6

    def test_allowed_permission_checks_are_not_activity(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """The console's own reads do not fill the activity bars."""
        _row(db_session, test_user.account_id, action="permission_check")
        _row(
            db_session,
            test_user.account_id,
            action="permission_check",
            status="denied",
        )

        body = audit_client.get("/api/v1/audit-logs/pulse?window=10m").json()

        assert body["events_total"] == 1
        assert body["failures_total"] == 1

    def test_a_counted_failure_is_on_the_page_its_bar_opens(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """The failures bar link returns every row the bar counted.

        The outcomes are the console's ``PULSE_FAILURE_OUTCOMES``, which
        spell the server's failure statuses, and the end is one microsecond
        short of the next bucket, as the Audit page sends it.
        """
        now = _now()
        _row(
            db_session,
            test_user.account_id,
            action="permission_check",
            status="denied",
            when=now,
        )
        _row(db_session, test_user.account_id, status="failure", when=now)
        body = audit_client.get("/api/v1/audit-logs/pulse?window=10m").json()
        index = _bucket_of(body, now)
        bucket = body["buckets"][index]
        since = datetime.fromisoformat(bucket["start"])
        until = since + timedelta(seconds=body["bucket_seconds"])
        outcomes = [
            "failed",
            "failure",
            "error",
            "upstream_error",
            "deny",
            "denied",
            "budget_denied",
        ]
        params: list[tuple[str, str]] = [("outcome", o) for o in outcomes]
        params += [
            ("outcome_match", "any"),
            ("start_date", since.isoformat()),
            ("end_date", (until - timedelta(microseconds=1)).isoformat()),
            ("limit", "50"),
        ]

        page = audit_client.get("/api/v1/audit-logs/grouped", params=params).json()

        assert bucket["failures"] == 2
        assert page["total"] == bucket["failures"]

    def test_rejects_an_unknown_window(self, audit_client: TestClient) -> None:
        """Only the four windows the band offers are accepted."""
        assert audit_client.get("/api/v1/audit-logs/pulse?window=5y").status_code == 422

    def test_other_accounts_are_not_counted(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """Counts and markers are scoped to the caller's account."""
        other = crud_account.create(
            db_session, obj_in={"organization_name": "Other Org", "is_active": True}
        )
        for _ in range(4):
            _row(db_session, other.id, status="failed")
        crud_managed_agent.create_custom_agent(
            db_session, account_id=other.id, display_name="Other agent"
        )

        body = audit_client.get("/api/v1/audit-logs/pulse?window=10m").json()

        assert body["failures_total"] == 0
        assert [m for m in body["markers"] if m["label"] == "Other agent"] == []

    def test_requires_audit_permission(self, audit_client: TestClient) -> None:
        """The band is an audit read and follows the audit permission."""
        from preloop.plugins import account_hooks

        previous = account_hooks.get_authorizer()
        account_hooks.register_authorizer(
            lambda ctx, action, resource: account_hooks.Decision("deny")
        )
        try:
            response = audit_client.get("/api/v1/audit-logs/pulse")
            assert response.status_code == 403
        finally:
            account_hooks.register_authorizer(previous)

    def test_marks_a_new_agent_flow_and_error_type(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """Sources first seen in the window are marked at their bucket."""
        account_id = test_user.account_id
        now = _now()
        # Seen before the window, so not new.
        _row(
            db_session,
            account_id,
            action="model_gateway_request",
            status="failed",
            when=now - timedelta(days=2),
            details={"error_type": "rate_limited"},
        )
        _row(
            db_session,
            account_id,
            action="model_gateway_request",
            status="failed",
            when=now,
            details={"error_type": "rate_limited"},
        )
        _row(
            db_session,
            account_id,
            action="model_gateway_request",
            status="failed",
            when=now,
            details={"error_type": "context_length_exceeded"},
        )
        agent = crud_managed_agent.create_custom_agent(
            db_session, account_id=account_id, display_name="Release bot"
        )
        agent.enrollment_hostname = "build-host-1.example.com"
        flow = models.Flow(
            account_id=account_id,
            name="Nightly triage",
            prompt_template="Example",
            agent_config={},
        )
        db_session.add(flow)
        db_session.flush()

        body = audit_client.get("/api/v1/audit-logs/pulse?window=1h").json()

        by_kind = {(m["kind"], m["label"]) for m in body["markers"]}
        assert ("error_type", "context_length_exceeded") in by_kind
        assert ("error_type", "rate_limited") not in by_kind
        assert ("agent", "Release bot") in by_kind
        assert ("device", "build-host-1.example.com") in by_kind
        assert ("flow", "Nightly triage") in by_kind

    def test_a_policy_denial_reads_as_one_error_type(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """A standalone denial is named, not printed as action:status."""
        _row(db_session, test_user.account_id, action="policy_deny")

        body = audit_client.get("/api/v1/audit-logs/pulse?window=10m").json()

        labels = [m["label"] for m in body["markers"] if m["kind"] == "error_type"]
        assert labels == ["denied by policy"]
        assert all(0 <= m["bucket"] < len(body["buckets"]) for m in body["markers"])

    def test_an_old_agent_is_not_new(
        self, audit_client: TestClient, db_session: Session, test_user: models.User
    ) -> None:
        """An agent created before the window is not marked."""
        agent = crud_managed_agent.create_custom_agent(
            db_session, account_id=test_user.account_id, display_name="Old bot"
        )
        agent.created_at = _now() - timedelta(days=3)
        db_session.flush()

        body = audit_client.get("/api/v1/audit-logs/pulse?window=1d").json()

        assert "Old bot" not in [m["label"] for m in body["markers"]]


def test_bucket_counts_have_a_covering_index(
    db_session: Session, test_user: models.User
) -> None:
    """``(account_id, timestamp) INCLUDE (action, status)`` backs the counts.

    The plan itself is measured on a seeded database (see the PR); on an
    empty test table the planner may pick any account index.
    """
    definition = db_session.execute(
        text(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'ix_audit_log_account_timestamp'"
        )
    ).scalar()
    assert definition is not None
    assert '(account_id, "timestamp") INCLUDE (action, status)' in definition
    start, width, count = pulse_window_bounds("7d")
    assert (
        crud_audit_pulse.bucket_counts(
            db_session,
            account_id=test_user.account_id,
            start=start,
            bucket_seconds=width,
            bucket_count=count,
        )
        == [(0, 0)] * count
    )

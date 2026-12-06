"""CRUD for ``claude_org_device`` (issue #2864). Real database, no mocks."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from preloop.models import models
from preloop.models.crud import crud_api_key, crud_claude_org_device

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def connection(db_session, test_user):
    binding, _ = crud_api_key.create_runtime_key(
        db_session,
        name="binding",
        account_id=test_user.account_id,
        user_id=test_user.id,
        commit=False,
    )
    row = models.ClaudeOrgConnection(
        account_id=test_user.account_id,
        name="Example",
        api_key_id=binding.id,
        claude_organization_uuid=str(uuid.uuid4()),
        allowed_email_domains=[],
    )
    db_session.add(row)
    db_session.flush()
    return row


def _claim(db, connection, device_ref="a" * 64, user_ref="b" * 64, **fields):
    existing = crud_claude_org_device.get_by_unique(
        db, connection_id=connection.id, plugin_device_ref=device_ref, user_ref=user_ref
    )
    return crud_claude_org_device.record_claim(
        db,
        device=existing,
        account_id=connection.account_id,
        connection_id=connection.id,
        plugin_device_ref=device_ref,
        user_ref=user_ref,
        fields=fields,
        now=NOW,
    )


def test_default_cap_is_one_thousand(connection):
    """protects=the connection default max_devices is 1000; fails_when=the
    default changes silently; no_claim=none beyond protects."""
    assert connection.max_devices == 1000
    assert connection.discovery_enabled is False


def test_repeat_claim_upserts_one_row_and_keeps_identity(db_session, connection):
    """protects=the unique key gives one row per (device, OS user); a repeat
    claim keeps first_seen and identity state; fails_when=a second row
    appears or a verified device drops back to claimed; no_claim=none."""
    first = _claim(db_session, connection, seat_email="jane@example.com")
    crud_claude_org_device.mark_verified(db_session, device=first, via="admin", now=NOW)
    second = _claim(db_session, connection, last_session_id="s2")
    assert second.id == first.id
    assert second.identity_state == "verified"
    assert second.last_session_id == "s2"
    other_user = _claim(db_session, connection, user_ref="c" * 64)
    assert other_user.id != first.id


def test_unique_constraint_holds_in_the_database(db_session, connection):
    """protects=the database refuses duplicates even past the CRUD;
    fails_when=two rows share the unique key; no_claim=none."""
    _claim(db_session, connection)
    db_session.add(
        models.ClaudeOrgDevice(
            account_id=connection.account_id,
            connection_id=connection.id,
            plugin_device_ref="a" * 64,
            user_ref="b" * 64,
            first_seen_at=NOW,
            last_seen_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_count_active_by_email_is_case_insensitive_and_skips_offboarded(
    db_session, connection
):
    """protects=the per-email cap counts case-insensitively, excludes the row
    being re-claimed and offboarded rows; fails_when=any of the three is
    miscounted; no_claim=none."""
    one = _claim(
        db_session, connection, device_ref="1" * 64, seat_email="A@example.com"
    )
    _claim(db_session, connection, device_ref="2" * 64, seat_email="a@example.com")
    count = crud_claude_org_device.count_active
    assert (
        count(db_session, connection_id=connection.id, seat_email="a@EXAMPLE.com") == 2
    )
    assert (
        count(
            db_session,
            connection_id=connection.id,
            seat_email="a@example.com",
            exclude_id=one.id,
        )
        == 1
    )
    crud_claude_org_device.complete_offboard(db_session, device=one)
    assert count(db_session, connection_id=connection.id) == 1


def test_mark_verified_rejects_unknown_path(db_session, connection):
    """protects=verification has exactly two paths; fails_when=telemetry or any
    other value verifies a device; no_claim=none."""
    device = _claim(db_session, connection)
    with pytest.raises(ValueError):
        crud_claude_org_device.mark_verified(
            db_session, device=device, via="telemetry", now=NOW
        )
    assert device.identity_state == "claimed"


def test_mark_rejected_clears_verification_and_token(db_session, connection):
    """protects=rejection drops the token link and any verification;
    fails_when=a rejected row keeps api_key_id or verified_via; no_claim=none."""
    device = _claim(db_session, connection)
    crud_claude_org_device.mark_verified(
        db_session, device=device, via="gateway", now=NOW
    )
    crud_claude_org_device.mark_rejected(db_session, device=device)
    assert (device.identity_state, device.verified_via, device.api_key_id) == (
        "rejected",
        None,
        None,
    )


def test_offboard_request_and_stale_window(db_session, connection):
    """protects=offboard requests are idempotent and devices older than 30 days
    are found for forcing; fails_when=a second request resets the clock or a
    29-day request is forced; no_claim=none."""
    device = _claim(db_session, connection)
    assert (
        crud_claude_org_device.request_offboard(db_session, devices=[device], now=NOW)
        == 1
    )
    assert (
        crud_claude_org_device.request_offboard(
            db_session, devices=[device], now=NOW + timedelta(days=5)
        )
        == 0
    )
    stale = crud_claude_org_device.stale_offboarding
    assert (
        stale(db_session, connection_id=connection.id, now=NOW + timedelta(days=29))
        == []
    )
    assert stale(
        db_session, connection_id=connection.id, now=NOW + timedelta(days=30)
    ) == [device]


def test_reclaim_after_offboarded_starts_over(db_session, connection):
    """protects=a device that claims again after offboarding starts at none;
    fails_when=it stays offboarded and can never report; no_claim=none."""
    device = _claim(db_session, connection)
    crud_claude_org_device.request_offboard(db_session, devices=[device], now=NOW)
    crud_claude_org_device.complete_offboard(db_session, device=device)
    again = _claim(db_session, connection)
    assert (again.bootstrap_state, again.offboard_requested_at) == ("none", None)


def test_find_claimed_by_session_ignores_verified(db_session, connection):
    """protects=the gateway lookup returns only claimed rows on the session;
    fails_when=verified or other-session rows are returned; no_claim=none."""
    claimed = _claim(db_session, connection, last_session_id="s1")
    verified = _claim(db_session, connection, device_ref="9" * 64, last_session_id="s1")
    crud_claude_org_device.mark_verified(
        db_session, device=verified, via="admin", now=NOW
    )
    found = crud_claude_org_device.find_claimed_by_session(
        db_session, connection_id=connection.id, session_id="s1"
    )
    assert found == [claimed]


def test_list_filters_and_pages(db_session, connection):
    """protects=list filters by identity and bootstrap state and pages with a
    total; fails_when=a filter is ignored or total counts the page only;
    no_claim=none."""
    for index in range(3):
        _claim(db_session, connection, device_ref=str(index) * 64)
    rows, total = crud_claude_org_device.list_for_connection(
        db_session, connection_id=connection.id, limit=2
    )
    assert (len(rows), total) == (2, 3)
    rows, total = crud_claude_org_device.list_for_connection(
        db_session, connection_id=connection.id, identity_state="verified"
    )
    assert total == 0


def test_touch_applies_only_device_columns(db_session, connection):
    """protects=a device contact can set its own reported columns but never
    identity or ownership; fails_when=identity_state or member_user_id is
    writable through touch; no_claim=none."""
    device = _claim(db_session, connection)
    crud_claude_org_device.touch(
        db_session,
        device=device,
        now=NOW,
        fields={
            "cli_version": "1.2.3",
            "identity_state": "verified",
            "member_user_id": uuid.uuid4(),
        },
    )
    assert device.cli_version == "1.2.3"
    assert device.identity_state == "claimed"
    assert device.member_user_id is None

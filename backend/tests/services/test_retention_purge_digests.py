"""The retention purge and per-session digest segments (#2779).

A session's digest segments leave with the session through the foreign-key
cascade, and the purge record names them. A session that stays active past
the retention period keeps only the segments that are still inside it (and
its newest one), unless it is held.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_account
from preloop.services import retention_purge as purge
from preloop.services.legal_hold import place_hold
from preloop.services.retention_policy import CLASS_RUNTIME_SESSIONS


@pytest.fixture(autouse=True)
def enabled_purge(monkeypatch):
    """Tests exercise the job itself; the deployment default is off."""
    monkeypatch.setattr(settings, "retention_purge_enabled", True, raising=False)
    monkeypatch.setattr(settings, "retention_purge_dry_run", False, raising=False)
    monkeypatch.setattr(settings, "retention_purge_window_utc", "", raising=False)


@pytest.fixture
def account(db_session, test_user):
    return db_session.get(models.Account, test_user.account_id)


def _session(db_session, account_id, *, started_days: int, active_days: int):
    """A session that started ``started_days`` ago, last active ``active_days``."""
    now = datetime.now(UTC)
    session = models.RuntimeSession(
        account_id=account_id,
        session_source_type="managed_agent",
        session_source_id=f"agent-{uuid.uuid4().hex[:8]}",
        started_at=now - timedelta(days=started_days),
        last_activity_at=now - timedelta(days=active_days),
        ended_at=None if active_days == 0 else now - timedelta(days=active_days),
    )
    db_session.add(session)
    db_session.flush()
    return session


def _segment(db_session, session, *, index: int, age_days: int):
    end = datetime.now(UTC) - timedelta(days=age_days)
    row = models.GovernanceSessionDigest(
        account_id=session.account_id,
        runtime_session_id=session.id,
        segment_index=index,
        window_start=end - timedelta(hours=1),
        window_end=end,
        digest={"intent": "fixture"},
        summary={"intent": "fixture"},
        rolling_summary="fixture summary",
    )
    db_session.add(row)
    db_session.flush()
    return row


def _segment_indexes(db_session, session_id) -> list[int]:
    return sorted(
        db_session.execute(
            select(models.GovernanceSessionDigest.segment_index).where(
                models.GovernanceSessionDigest.runtime_session_id == session_id
            )
        )
        .scalars()
        .all()
    )


def _digest_count(db_session, session_id) -> int:
    return int(
        db_session.execute(
            select(func.count())
            .select_from(models.GovernanceSessionDigest)
            .where(models.GovernanceSessionDigest.runtime_session_id == session_id)
        ).scalar_one()
    )


def _purge_sessions(db_session, account, *, dry_run=False, max_batches=5, size=100):
    return purge.purge_class(
        db_session,
        account=account,
        record_class=CLASS_RUNTIME_SESSIONS,
        now=datetime.now(UTC),
        batch_size=size,
        max_batches=max_batches,
        dry_run=dry_run,
    )


def test_a_purged_session_takes_its_digests_and_the_record_names_them(
    db_session, account
):
    session = _session(db_session, account.id, started_days=900, active_days=900)
    session_id = session.id
    for index in range(3):
        _segment(db_session, session, index=index, age_days=900)
    db_session.commit()

    result = _purge_sessions(db_session, account)

    assert result.deleted == 1
    assert result.as_details()[purge.DIGEST_CASCADE_KEY] == 3
    assert _digest_count(db_session, session_id) == 0


def test_a_long_running_session_loses_only_segments_past_retention(db_session, account):
    session = _session(db_session, account.id, started_days=900, active_days=0)
    _segment(db_session, session, index=0, age_days=900)
    _segment(db_session, session, index=1, age_days=800)
    _segment(db_session, session, index=2, age_days=1)
    db_session.commit()

    result = _purge_sessions(db_session, account)

    assert result.deleted == 0
    assert _exists(db_session, session.id)
    assert _segment_indexes(db_session, session.id) == [2]
    assert result.as_details()[purge.DIGEST_EXPIRED_KEY] == 2


def test_the_newest_segment_stays_even_when_it_is_past_retention(db_session, account):
    """The digest sweep reads it to continue the session."""
    session = _session(db_session, account.id, started_days=900, active_days=0)
    _segment(db_session, session, index=0, age_days=900)
    _segment(db_session, session, index=1, age_days=800)
    db_session.commit()

    _purge_sessions(db_session, account)

    assert _segment_indexes(db_session, session.id) == [1]


def test_a_held_session_keeps_every_segment(db_session, account, test_user):
    session = _session(db_session, account.id, started_days=900, active_days=0)
    _segment(db_session, session, index=0, age_days=900)
    _segment(db_session, session, index=1, age_days=1)
    db_session.commit()
    place_hold(
        db_session,
        account_id=account.id,
        resource_type="runtime_session",
        resource_id=str(session.id),
        reason="litigation hold",
        user_id=test_user.id,
    )

    result = _purge_sessions(db_session, account)

    assert _segment_indexes(db_session, session.id) == [0, 1]
    assert purge.DIGEST_EXPIRED_KEY not in result.as_details()


def test_a_dry_run_counts_expired_segments_without_deleting(db_session, account):
    session = _session(db_session, account.id, started_days=900, active_days=0)
    _segment(db_session, session, index=0, age_days=900)
    _segment(db_session, session, index=1, age_days=1)
    db_session.commit()

    result = _purge_sessions(db_session, account, dry_run=True)

    assert result.as_details()[purge.DIGEST_EXPIRED_KEY] == 1
    assert _segment_indexes(db_session, session.id) == [0, 1]


def test_expired_segments_go_in_bounded_batches(db_session, account):
    session = _session(db_session, account.id, started_days=900, active_days=0)
    for index in range(5):
        _segment(db_session, session, index=index, age_days=900 - index)
    _segment(db_session, session, index=5, age_days=1)
    db_session.commit()

    result = _purge_sessions(db_session, account, max_batches=2, size=2)

    assert result.as_details()[purge.DIGEST_EXPIRED_KEY] == 4
    assert result.more_remaining is True
    assert _segment_indexes(db_session, session.id) == [4, 5]


def test_another_accounts_segments_are_never_touched(db_session, account):
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other Org", "is_active": True}
    )
    theirs = _session(db_session, other.id, started_days=900, active_days=0)
    _segment(db_session, theirs, index=0, age_days=900)
    _segment(db_session, theirs, index=1, age_days=1)
    db_session.commit()

    _purge_sessions(db_session, account)

    assert _segment_indexes(db_session, theirs.id) == [0, 1]


def test_expired_segments_alone_still_write_the_purge_audit_row(db_session, account):
    session = _session(db_session, account.id, started_days=900, active_days=0)
    _segment(db_session, session, index=0, age_days=900)
    _segment(db_session, session, index=1, age_days=1)
    db_session.commit()

    purge.run_retention_purge(db_session, account_ids=[account.id], ignore_window=True)

    rows = (
        db_session.execute(
            select(models.AuditLog).where(
                models.AuditLog.account_id == account.id,
                models.AuditLog.action == purge.AUDIT_ACTION_PURGE,
                models.AuditLog.resource_id == CLASS_RUNTIME_SESSIONS,
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].details[purge.DIGEST_EXPIRED_KEY] == 1


def _exists(db_session, session_id) -> bool:
    return (
        db_session.execute(
            select(models.RuntimeSession.id).where(
                models.RuntimeSession.id == session_id
            )
        ).scalar_one_or_none()
        is not None
    )


def test_session_and_digest_batches_share_one_budget(db_session, account):
    """RETENTION_PURGE_MAX_BATCHES bounds the class, digest batches included."""
    for _ in range(2):
        _session(db_session, account.id, started_days=900, active_days=900)
    live = _session(db_session, account.id, started_days=900, active_days=0)
    for index in range(3):
        _segment(db_session, live, index=index, age_days=900 - index)
    _segment(db_session, live, index=3, age_days=1)
    db_session.commit()

    result = _purge_sessions(db_session, account, max_batches=2, size=1)

    assert result.deleted == 2
    assert result.batches == 2
    assert purge.DIGEST_EXPIRED_KEY not in result.as_details()
    assert result.more_remaining is True
    assert _segment_indexes(db_session, live.id) == [0, 1, 2, 3]

    result = _purge_sessions(db_session, account, max_batches=3, size=1)

    assert result.batches == 3
    assert result.as_details()[purge.DIGEST_EXPIRED_KEY] == 3
    assert len(result.applied_cutoffs) == 3


def test_a_dry_run_leaves_out_segments_of_sessions_it_would_purge(
    db_session, account
):
    """The preview key means what the real run means: kept sessions only."""
    gone = _session(db_session, account.id, started_days=900, active_days=900)
    _segment(db_session, gone, index=0, age_days=900)
    _segment(db_session, gone, index=1, age_days=899)
    live = _session(db_session, account.id, started_days=900, active_days=0)
    _segment(db_session, live, index=0, age_days=900)
    _segment(db_session, live, index=1, age_days=1)
    db_session.commit()

    preview = _purge_sessions(db_session, account, dry_run=True)
    real = _purge_sessions(db_session, account)

    assert preview.as_details()[purge.DIGEST_EXPIRED_KEY] == 1
    assert real.as_details()[purge.DIGEST_EXPIRED_KEY] == 1

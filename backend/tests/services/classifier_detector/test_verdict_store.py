"""Phase B: verdict cache and segment state through the CRUD layer (database)."""

from __future__ import annotations

import concurrent.futures
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from preloop.models.crud import (
    crud_classifier_segment_state,
    crud_classifier_verdict,
)
from preloop.models.models.account import Account

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def account(db_session: Session) -> Account:
    """A synthetic account."""
    row = Account(organization_name="Example Org")
    db_session.add(row)
    db_session.flush()
    return row


def _upsert(db: Session, account: Account, key: str = "k1", **kw: Any) -> None:
    values: dict = dict(
        account_id=account.id,
        classifier_name="program_secrets",
        config_hash="c" * 64,
        segment_key=key,
        verdict="sensitive",
        category="program_name",
        confidence=0.9,
        model_alias="local-classifier",
        latency_ms=120,
        now=NOW,
        commit=False,
    )
    values.update(kw)
    crud_classifier_verdict.upsert(db, **values)


def _get(db: Session, account: Account, keys: list, **kw: Any) -> dict:
    return crud_classifier_verdict.get_many(
        db,
        account_id=account.id,
        classifier_name="program_secrets",
        config_hash=kw.pop("config_hash", "c" * 64),
        segment_keys=keys,
        commit=False,
        **kw,
    )


def test_upsert_and_lookup(db_session: Session, account: Account) -> None:
    """protects=section 3 cache rows (no text, keyed by config hash);
    fails_when=a verdict is lost or served under another config hash;
    no_claim=none."""
    _upsert(db_session, account)
    found = _get(db_session, account, ["k1", "k2"], now=NOW)
    assert set(found) == {"k1"}
    assert found["k1"].category == "program_name"
    assert _get(db_session, account, ["k1"], now=NOW, config_hash="d" * 64) == {}


def test_upsert_replaces_on_conflict(db_session: Session, account: Account) -> None:
    """protects=uniqueness on (account, classifier, config, segment);
    fails_when=a second write for the same key raises or duplicates;
    no_claim=none."""
    _upsert(db_session, account)
    _upsert(db_session, account, verdict="clean", category=None, confidence=0.8)
    found = _get(db_session, account, ["k1"], now=NOW)
    assert found["k1"].verdict == "clean"


def test_ttl_is_refreshed_on_use_and_expired_rows_are_misses(
    db_session: Session, account: Account
) -> None:
    """protects=7-day TTL refreshed on use; fails_when=an expired verdict is
    served or a used one expires on schedule; no_claim=none."""
    _upsert(db_session, account)
    later = NOW + timedelta(days=6)
    assert _get(db_session, account, ["k1"], now=later)
    # Refreshed at day 6, so still valid at day 12, gone after day 13.
    assert _get(db_session, account, ["k1"], now=NOW + timedelta(days=12))
    assert _get(db_session, account, ["k1"], now=NOW + timedelta(days=20)) == {}


def test_sweep_deletes_expired_rows(db_session: Session, account: Account) -> None:
    """protects=daily sweep; fails_when=expired rows survive or live rows are
    deleted; no_claim=scheduling (covered by the task registry test)."""
    _upsert(db_session, account, key="old", now=NOW - timedelta(days=30))
    _upsert(db_session, account, key="new")
    removed = crud_classifier_verdict.delete_expired(db_session, now=NOW, commit=False)
    assert removed >= 1
    assert set(_get(db_session, account, ["old", "new"], now=NOW)) == {"new"}


def test_segment_state_first_hit_and_approval(
    db_session: Session, account: Account
) -> None:
    """protects=section 7 and 10 per-session state; fails_when=a repeat is
    reported as a first hit, or an approval leaks to another session or rule;
    no_claim=none."""
    session_id = uuid.uuid4()
    common = dict(
        account_id=account.id, runtime_session_id=session_id, commit=False, now=NOW
    )
    assert crud_classifier_segment_state.mark_hit(
        db_session, rule_id="r", segment_keys=["a", "b"], **common
    ) == {"a", "b"}
    assert crud_classifier_segment_state.mark_hit(
        db_session,
        rule_id="r",
        segment_keys=["a", "c"],
        **{**common, "now": NOW + timedelta(minutes=1)},
    ) == {"c"}
    crud_classifier_segment_state.mark_approved(
        db_session, rule_id="r", segment_keys=["a"], **common
    )
    lookup = dict(account_id=account.id, segment_keys=["a", "b"], now=NOW)
    assert crud_classifier_segment_state.approved_keys(
        db_session, runtime_session_id=session_id, rule_id="r", **lookup
    ) == {"a"}
    assert (
        crud_classifier_segment_state.approved_keys(
            db_session, runtime_session_id=uuid.uuid4(), rule_id="r", **lookup
        )
        == set()
    )
    assert (
        crud_classifier_segment_state.approved_keys(
            db_session, runtime_session_id=session_id, rule_id="other", **lookup
        )
        == set()
    )


def test_concurrent_upserts_do_not_conflict(db_engine: Any) -> None:
    """protects=uniqueness under concurrent insert; fails_when=two workers
    writing the same key raise an IntegrityError; no_claim=none."""
    factory = sessionmaker(bind=db_engine)
    with factory() as db:
        account = Account(organization_name="Example Org")
        db.add(account)
        db.commit()
        account_id = account.id
    try:

        def write(_: int) -> None:
            with factory() as db:
                crud_classifier_verdict.upsert(
                    db,
                    account_id=account_id,
                    classifier_name="program_secrets",
                    config_hash="c" * 64,
                    segment_key="race",
                    verdict="clean",
                    category=None,
                    confidence=0.5,
                )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write, range(8)))
        with factory() as db:
            found = crud_classifier_verdict.get_many(
                db,
                account_id=account_id,
                classifier_name="program_secrets",
                config_hash="c" * 64,
                segment_keys=["race"],
            )
        assert set(found) == {"race"}
    finally:
        with factory() as db:
            db.query(Account).filter(Account.id == account_id).delete()
            db.commit()


def test_sweep_task_is_dispatchable() -> None:
    """protects=the daily sweep reaches a worker; fails_when=the task name is
    not registered; no_claim=the scheduler trigger."""
    from preloop.sync import tasks

    assert "sweep_classifier_verdicts" in tasks.DISPATCHABLE_TASKS


def test_db_store_writes_a_batch_in_one_session(db_engine: Any) -> None:
    """protects=DbVerdictStore.put_many (one session, one commit per batch);
    fails_when=a batch is not stored or needs a session per segment;
    no_claim=none."""
    from preloop.services.classifier_detector.cache import DbVerdictStore
    from preloop.services.classifier_detector.parsing import SegmentVerdict

    factory = sessionmaker(bind=db_engine)
    opened: list = []

    def counting_factory() -> Session:
        opened.append(1)
        return factory()

    with factory() as db:
        account = Account(organization_name="Example Org")
        db.add(account)
        db.commit()
        account_id = account.id
    try:
        store = DbVerdictStore(counting_factory)
        verdict = SegmentVerdict(verdict="clean", category=None, confidence=0.8)
        store.put_many(
            account_id,
            "program_secrets",
            "c" * 64,
            {"a": verdict, "b": verdict, "c": verdict},
            model_alias="local-classifier",
            latency_ms=5,
        )
        assert len(opened) == 1
        found = store.get_many(account_id, "program_secrets", "c" * 64, ["a", "b", "c"])
        assert set(found) == {"a", "b", "c"}
    finally:
        with factory() as db:
            db.query(Account).filter(Account.id == account_id).delete()
            db.commit()

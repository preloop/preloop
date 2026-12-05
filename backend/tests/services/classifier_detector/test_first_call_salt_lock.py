"""First classifier call on a fresh account (real PostgreSQL).

A request that opens a new runtime session inserts a ``runtime_session`` row;
the access-generation trigger then updates the account row, so the request
transaction holds the account row lock until the gateway releases it. Deriving
the classifier key on a fresh account creates the first salt, another update
of the account row, from a session of its own. Done while resolving bindings
(inside the policy-read window) that write waited on the request's own lock
until the statement timeout, and the first call failed closed as
``upstream_error``. The key is now derived on first use, after the release.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from preloop.models.crud import crud_account, crud_runtime_session
from preloop.services.classifier_detector.runtime import resolve_binding
from preloop.services.sensitive_data import reference
from tests.services.classifier_detector.fakes import classifier_definition

#: Short enough that the old behaviour fails fast; well above first-import
#: cost of the modules resolve_binding loads.
STATEMENT_TIMEOUT_MS = 4000


@pytest.fixture
def short_timeout_factory(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> Iterator[sessionmaker]:
    """Sessions on the test database with a short statement timeout."""
    engine = create_engine(
        db_engine.url,
        connect_args={"options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"},
    )
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory", lambda: factory
    )
    yield factory
    engine.dispose()


@pytest.fixture
def fresh_account(short_timeout_factory: sessionmaker) -> Iterator[uuid.UUID]:
    """A committed account with no sensitive-data salt; removed afterwards."""
    with short_timeout_factory() as db:
        account = crud_account.create(
            db, obj_in={"organization_name": "Salt Lock Org", "is_active": True}
        )
        db.commit()
        account_id = account.id
    reference.invalidate_salt_cache(account_id)
    yield account_id
    reference.invalidate_salt_cache(account_id)
    with short_timeout_factory() as db:
        db.execute(
            text("DELETE FROM runtime_session WHERE account_id = :id"),
            {"id": account_id},
        )
        db.execute(text("DELETE FROM account WHERE id = :id"), {"id": account_id})
        db.commit()


def test_first_call_does_not_wait_on_the_request_transaction(
    short_timeout_factory: sessionmaker,
    fresh_account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=the first classifier call on a fresh account;
    fails_when=resolving bindings writes the first salt while the request
    transaction holds the account row lock (it times out and the call fails
    closed as upstream_error); no_claim=classifier verdicts."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "")
    request: Session = short_timeout_factory()
    try:
        # What the gateway does before the policy read on a session's first
        # request: insert the runtime session, flushed, not committed.
        crud_runtime_session.upsert_by_source(
            request,
            account_id=fresh_account,
            session_source_type="api_key",
            session_source_id=f"key:{uuid.uuid4()}",
            started_at=datetime.now(timezone.utc),
        )
        started = time.monotonic()
        binding = resolve_binding(request, fresh_account, classifier_definition())
        elapsed = time.monotonic() - started
        # The old code waited out the whole statement timeout here.
        assert elapsed < STATEMENT_TIMEOUT_MS / 1000.0 * 0.75
        assert binding.unavailable != "upstream_error"
        # No salt is written while the request transaction is open.
        with short_timeout_factory() as db:
            assert reference.load_salts(db, fresh_account, create=False) == []
        # The gateway's release_db_for_wait commits before evaluation.
        request.commit()
    finally:
        request.close()
    key = binding.resolved_account_key()
    assert len(key) == 32
    with short_timeout_factory() as db:
        salts = reference.load_salts(db, fresh_account, create=False)
    assert len(salts) == 1

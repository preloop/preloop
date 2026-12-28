"""Tests for shared thread-pool DB session helpers."""

import asyncio
from unittest.mock import Mock
from uuid import uuid4

import pytest
from preloop.models import models
from preloop.services import db_executor
from preloop.services.db_executor import (
    detach_user,
    run_db_async,
    run_db_sync,
    submit_off_loop,
)
from preloop.services.execution_event_cost import ExecutionRecipient
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.orm import Session, make_transient_to_detached


class TestDetachUser:
    """Tests for detach_user."""

    def test_none_returns_none(self, db_session):
        assert detach_user(db_session, None) is None

    def test_detaches_user_from_session(self, db_session, test_user):
        # Sanity: user is currently tracked by the session
        assert test_user in db_session

        result = detach_user(db_session, test_user)

        assert result is test_user
        assert test_user not in db_session
        assert sa_inspect(test_user).detached is True

    def test_scalar_attributes_loaded_before_detach(self, db_session, test_user):
        # After detach the user is expunged; scalar attributes must still be
        # accessible without a session-bound lazy load raising.
        detached = detach_user(db_session, test_user)
        # These were eagerly accessed inside detach_user; reading them now must
        # not trigger a DB round-trip on a detached instance.
        assert detached.email == "test@example.com"
        assert detached.username == "testuser"
        assert detached.display_name == "Test User"
        assert detached.is_active is True

    def test_recipient_metadata_survives_cleanup(self) -> None:
        """Rollback must preserve the attached metadata used for projection."""
        after_rollback = Mock()

        def lookup(db: Session) -> tuple[models.User, ExecutionRecipient]:
            """Attach clean, disabled objects without writing any rows."""
            user = models.User(
                id=uuid4(),
                account_id=uuid4(),
                person_id=uuid4(),
                username="disabled",
                email="disabled@example.com",
                is_active=False,
            )
            metadata = models.ApiKey(
                id=uuid4(),
                account_id=user.account_id,
                user_id=user.id,
                is_active=False,
                key_hash=None,
                context_data={"credential_kind": "disabled"},
            )
            for row in (user, metadata):
                make_transient_to_detached(row)
            user = db.merge(user, load=False)
            metadata = db.merge(metadata, load=False)
            user._auth_api_key = metadata  # type: ignore[attr-defined]
            assert db.in_transaction()
            expected = ExecutionRecipient.from_user(user)
            assert detach_user(db, user) is user
            event.listen(db, "after_rollback", after_rollback)
            return user, expected

        user, expected = run_db_sync(lookup)
        after_rollback.assert_called_once()
        assert sa_inspect(user).detached
        assert ExecutionRecipient.from_user(user) == expected


class TestSubmitOffLoop:
    """Tests for submit_off_loop."""

    def test_does_not_run_inline(self, monkeypatch):
        """The caller returns before the submitted work runs."""
        queued = []
        monkeypatch.setattr(
            db_executor._db_executor, "submit", lambda fn: queued.append(fn)
        )
        ran = []
        submit_off_loop(lambda: ran.append("ran"))
        assert ran == []
        assert len(queued) == 1
        queued[0]()
        assert ran == ["ran"]

    def test_logs_exceptions_from_the_worker(self, monkeypatch):
        """Uncaught worker errors must not become unretrieved Futures."""
        monkeypatch.setattr(db_executor._db_executor, "submit", lambda fn: fn())
        logged = []
        monkeypatch.setattr(
            db_executor.logger,
            "error",
            lambda msg, *a, **k: logged.append(msg),
        )
        submit_off_loop(lambda: (_ for _ in ()).throw(ValueError("boom")))
        assert logged == ["Off-loop database work failed"]


class TestRunDbSync:
    """Tests for run_db_sync."""

    def test_runs_operation_and_returns_value(self):
        result = run_db_sync(lambda db: db.execute(text("SELECT 1")).scalar())
        assert result == 1

    def test_operation_receives_session(self):
        captured = {}

        def op(db):
            captured["has_execute"] = hasattr(db, "execute")
            return "ok"

        assert run_db_sync(op) == "ok"
        assert captured["has_execute"] is True

    def test_exception_propagates(self):
        def op(db):
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            run_db_sync(op)

    def test_session_closed_even_on_error(self, monkeypatch):
        closed = {"called": False}

        real_close = db_executor._safe_close_db_session

        def spy_close(db):
            closed["called"] = True
            return real_close(db)

        monkeypatch.setattr(db_executor, "_safe_close_db_session", spy_close)

        with pytest.raises(ValueError):
            run_db_sync(lambda db: (_ for _ in ()).throw(ValueError("x")))

        assert closed["called"] is True


class TestRunDbAsync:
    """Tests for run_db_async."""

    @pytest.mark.asyncio
    async def test_runs_operation_off_loop(self):
        result = await run_db_async(lambda db: db.execute(text("SELECT 2")).scalar())
        assert result == 2

    @pytest.mark.asyncio
    async def test_exception_propagates(self):
        with pytest.raises(ValueError, match="async-boom"):
            await run_db_async(
                lambda db: (_ for _ in ()).throw(ValueError("async-boom"))
            )

    @pytest.mark.asyncio
    async def test_runs_in_executor_thread(self):
        main_thread = (
            asyncio.get_event_loop()._thread_id
            if hasattr(asyncio.get_event_loop(), "_thread_id")
            else None
        )
        import threading

        main_ident = threading.get_ident()

        def op(db):
            return threading.get_ident()

        worker_ident = await run_db_async(op)
        # Work should run in a separate pool thread, not the event loop thread.
        assert worker_ident != main_ident
        _ = main_thread

"""Tests for the database session module."""

import os
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import preloop.models.db.session as session_module
from preloop.models.db.request_pool import RequestQueuePool


EXPECTED_POOL_KWARGS = {
    "poolclass": RequestQueuePool,  # Never waits on the serving loop.
    "pool_size": 8,  # Two of the ten steady connections serve permission checks.
    "max_overflow": 20,
    "pool_pre_ping": True,
    "pool_recycle": 1800,
    # Short by design: a saturated pool fails fast with 503 rather than
    # holding a request for half a minute (2026-09-03 incident).
    "pool_timeout": 5,
    "pool_use_lifo": True,
}


@pytest.fixture(autouse=True)  # Apply mock engine automatically to relevant tests
def mock_engine_dependencies(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Mock dependencies used by session_module.get_engine."""
    # Reset global engine cache before each test
    monkeypatch.setattr(session_module, "_engine", None)
    monkeypatch.setattr(session_module, "_session_factory", None)
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "api")
    monkeypatch.setenv("DATABASE_PERMISSION_SYNC_POOL_SIZE", "2")
    for name in (
        "DATABASE_POOL_SIZE",
        "DATABASE_MAX_OVERFLOW",
        "DATABASE_POOL_RECYCLE",
        "DATABASE_POOL_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)

    mock_create = MagicMock()
    mock_engine_instance = MagicMock()
    mock_conn = MagicMock()
    # Simulate the context manager for connect()
    mock_engine_instance.connect.return_value.__enter__.return_value = mock_conn
    mock_create.return_value = mock_engine_instance

    mock_check_pgvector = MagicMock(return_value=True)

    monkeypatch.setattr("preloop.models.db.session.create_engine", mock_create)
    monkeypatch.setattr(
        "preloop.models.db.session.check_pgvector_extension", mock_check_pgvector
    )
    # Prevent actual installation attempt if check returns False
    monkeypatch.setattr(
        "preloop.models.db.session.install_pgvector_extension", MagicMock()
    )

    # Return the mocks for potential use in tests
    return {
        "create_engine": mock_create,
        "engine_instance": mock_engine_instance,
        "connection": mock_conn,
        "check_pgvector": mock_check_pgvector,
    }


def test_jit_disabled_on_reserved_sync_connections(
    mock_engine_dependencies: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the deadline of each pool when disabling query compilation."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setattr(session_module, "_permission_sync_factory", None)
    monkeypatch.setattr(session_module, "_auth_session_factory", None)
    monkeypatch.setattr(session_module, "_health_engine", None)
    session_module._get_permission_sync_factory()
    session_module.get_auth_session_factory()
    session_module.get_health_engine()
    calls = mock_engine_dependencies["create_engine"].call_args_list
    assert [call.kwargs["connect_args"] for call in calls] == [
        {"connect_timeout": 3, "options": f"-c statement_timeout={ms} -c jit=off"}
        for ms in (5000, 5000, 3000)
    ]


def test_jit_disabled_on_async_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use asyncpg startup settings for both request and permission connections."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setattr(session_module, "_permission_async_factory", None)
    create = MagicMock()
    monkeypatch.setattr(session_module, "create_async_engine", create)
    session_module._create_async_engine(None, pooled=True)
    session_module._get_permission_async_factory()
    assert [call.kwargs["connect_args"] for call in create.call_args_list] == [
        {"timeout": 10, "command_timeout": 30, "server_settings": {"jit": "off"}},
        {"timeout": 3, "command_timeout": 5, "server_settings": {"jit": "off"}},
    ]


# Test cases now implicitly use the mocked dependencies via autouse fixture
def test_get_engine_custom_url(mock_engine_dependencies):
    """Test get_engine with a custom URL."""
    custom_url = "postgresql://user:pass@custom-host/db"
    engine = session_module.get_engine(custom_url)

    # Verify create_engine was called with the custom URL and connection pool parameters
    mock_engine_dependencies["create_engine"].assert_called_once_with(
        custom_url,
        **EXPECTED_POOL_KWARGS,
        connect_args={
            "connect_timeout": 10,
            "options": "-c statement_timeout=30000 -c jit=off",
        },
        echo=False,
    )

    # Verify connection test happened (execute called on connection mock)
    mock_conn = mock_engine_dependencies["connection"]
    assert mock_conn.execute.call_count >= 1  # Ensure execute was called
    # Check the arguments of the first call specifically
    first_call_args = mock_conn.execute.call_args_list[0].args
    assert "SELECT 1" in str(first_call_args[0])

    # Verify check_pgvector_extension was called (implies a second execute call)
    mock_engine_dependencies["check_pgvector"].assert_called_once_with(
        mock_engine_dependencies["engine_instance"]
    )

    # Verify the engine instance was returned
    assert engine == mock_engine_dependencies["engine_instance"]


def test_get_engine_from_env(mock_engine_dependencies):
    """Test get_engine uses DATABASE_URL environment variable."""
    env_url = "postgresql://user:pass@env-host/db"

    with patch.dict(os.environ, {"DATABASE_URL": env_url}):
        engine = session_module.get_engine()

        # Verify create_engine was called with the URL from environment and pool parameters
        mock_engine_dependencies["create_engine"].assert_called_once_with(
            env_url,
            **EXPECTED_POOL_KWARGS,
            connect_args={
                "connect_timeout": 10,
                "options": "-c statement_timeout=30000 -c jit=off",
            },
            echo=False,
        )

        # Verify connection test happened
        mock_conn = mock_engine_dependencies["connection"]
        assert mock_conn.execute.call_count >= 1  # Ensure execute was called
        first_call_args = mock_conn.execute.call_args_list[0].args
        assert "SELECT 1" in str(first_call_args[0])

        # Verify check_pgvector_extension was called (implies a second execute call)
        mock_engine_dependencies["check_pgvector"].assert_called_once_with(
            mock_engine_dependencies["engine_instance"]
        )

        # Verify the engine instance was returned
        assert engine == mock_engine_dependencies["engine_instance"]


# Add test for default URL case (was missing)
def test_get_engine_default(mock_engine_dependencies):
    """Test get_engine with default URL from env."""
    # Assume DATABASE_URL is set in the environment for default case
    default_url = "postgresql://default:pass@default-host/db"
    with patch.dict(os.environ, {"DATABASE_URL": default_url}):
        engine = session_module.get_engine()  # Call without args

        # Verify create_engine was called with the default URL and pool parameters
        mock_engine_dependencies["create_engine"].assert_called_once_with(
            default_url,
            **EXPECTED_POOL_KWARGS,
            connect_args={
                "connect_timeout": 10,
                "options": "-c statement_timeout=30000 -c jit=off",
            },
            echo=False,
        )

        # Verify connection test happened
        mock_conn = mock_engine_dependencies["connection"]
        assert mock_conn.execute.call_count >= 1  # Ensure execute was called
        first_call_args = mock_conn.execute.call_args_list[0].args
        assert "SELECT 1" in str(first_call_args[0])

        # Verify check_pgvector_extension was called (implies a second execute call)
        mock_engine_dependencies["check_pgvector"].assert_called_once_with(
            mock_engine_dependencies["engine_instance"]
        )
        assert engine == mock_engine_dependencies["engine_instance"]


# Add test for error case (missing URL)
def test_get_engine_error_fallback():
    """Test get_engine raises exception if DATABASE_URL is not set."""
    # Reset global engine cache to ensure test starts fresh
    session_module._engine = None
    session_module._session_factory = None

    # Ensure DATABASE_URL is not set
    with patch.dict(os.environ, {}, clear=True):
        with pytest.raises(Exception, match="DATABASE_URL not in env"):
            session_module.get_engine()


def test_get_session_factory(mock_engine_dependencies):
    """Test get_session_factory function."""
    # get_engine is mocked by mock_engine_dependencies fixture via autouse
    factory = session_module.get_session_factory()

    # Verify the factory has the correct bind (the mocked engine instance)
    assert factory.kw["bind"] == mock_engine_dependencies["engine_instance"]


def test_get_engine_uses_database_pool_env(mock_engine_dependencies):
    """Database pool settings can be tuned from environment variables."""
    env_url = "postgresql://user:pass@env-host/db"
    with patch.dict(
        os.environ,
        {
            "DATABASE_URL": env_url,
            "DATABASE_POOL_SIZE": "3",
            "DATABASE_MAX_OVERFLOW": "4",
            "DATABASE_POOL_RECYCLE": "300",
            "DATABASE_POOL_TIMEOUT": "7",
        },
    ):
        session_module.get_engine()

    mock_engine_dependencies["create_engine"].assert_called_once_with(
        env_url,
        poolclass=RequestQueuePool,
        pool_size=1,
        max_overflow=4,
        pool_pre_ping=True,
        pool_recycle=300,
        pool_timeout=7,
        pool_use_lifo=True,
        connect_args={
            "connect_timeout": 10,
            "options": "-c statement_timeout=30000 -c jit=off",
        },
        echo=False,
    )


def test_get_engine_keeps_pool_reset_on_return_default(mock_engine_dependencies):
    """Pooled connections should be rolled back on return before reuse."""
    env_url = "postgresql://user:pass@env-host/db"
    with patch.dict(os.environ, {"DATABASE_URL": env_url}):
        session_module.get_engine()

    _, kwargs = mock_engine_dependencies["create_engine"].call_args
    assert "pool_reset_on_return" not in kwargs


def test_get_db_session():
    """Test get_db_session generator function."""
    mock_session = MagicMock(spec=Session)
    mock_factory = MagicMock(return_value=mock_session)

    with patch(
        "preloop.models.db.session.get_session_factory", return_value=mock_factory
    ):
        # Get the generator
        session_gen = session_module.get_db_session()

        # Get the session from the generator
        session = next(session_gen)

        # Verify the session is the one from our mock
        assert session == mock_session

        # Verify calling close on the generator causes session.close()
        try:
            next(session_gen)
        except StopIteration:
            pass

        mock_session.in_transaction.assert_called_once()
        mock_session.close.assert_called_once()


def test_get_db_session_invalidates_when_rollback_fails():
    """Dead pooled connections are invalidated instead of surfacing close errors."""
    mock_session = MagicMock(spec=Session)
    mock_session.in_transaction.return_value = True
    mock_session.rollback.side_effect = SQLAlchemyError(
        "SSL connection has been closed unexpectedly"
    )
    mock_factory = MagicMock(return_value=mock_session)

    with patch(
        "preloop.models.db.session.get_session_factory", return_value=mock_factory
    ):
        session_gen = session_module.get_db_session()
        assert next(session_gen) == mock_session

        with pytest.raises(StopIteration):
            next(session_gen)

        mock_session.rollback.assert_called_once()
        mock_session.invalidate.assert_called_once()


def test_get_health_engine_is_created_once_under_concurrency(mock_engine_dependencies):
    """Concurrent first calls must not build more than one health engine.

    The health engine used a plain check-then-create global, so two threads
    racing on the first probe could each build an engine (and each open its own
    connection), leaking a pool the code would then forget about.
    """
    import threading

    session_module._health_engine = None
    started = threading.Barrier(8)
    engines: list = []

    def slow_create_engine(*args, **kwargs):
        # Widen the race window between the check and the assignment.
        time.sleep(0.05)
        return MagicMock(name="health_engine")

    mock_engine_dependencies["create_engine"].side_effect = slow_create_engine

    def call_it() -> None:
        started.wait()
        engines.append(
            session_module.get_health_engine("postgresql://user:pass@host/db")
        )

    threads = [threading.Thread(target=call_it) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    try:
        assert mock_engine_dependencies["create_engine"].call_count == 1
        assert len({id(engine) for engine in engines}) == 1
    finally:
        session_module._health_engine = None


class TestReleaseTransaction:
    """`release_transaction` is what keeps a waiting session out of a lock.

    A session left "idle in transaction" holds AccessShareLock on every table
    it read, which blocks DDL and, through the blocked DDL, every query that
    arrives after it.
    """

    def test_a_pending_transaction_is_committed(self) -> None:
        session = MagicMock(spec=Session)
        session.in_transaction.return_value = True

        session_module.release_transaction(session)

        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()

    def test_an_idle_session_is_left_alone(self) -> None:
        session = MagicMock(spec=Session)
        session.in_transaction.return_value = False

        session_module.release_transaction(session)

        session.commit.assert_not_called()
        session.rollback.assert_not_called()

    def test_a_failed_commit_still_releases_the_locks(self) -> None:
        """Rolling back is worse than committing, and far better than holding."""
        session = MagicMock(spec=Session)
        session.in_transaction.return_value = True
        session.commit.side_effect = SQLAlchemyError("serialization failure")

        session_module.release_transaction(session)

        session.rollback.assert_called_once_with()
        session.invalidate.assert_not_called()

    def test_a_connection_that_cannot_roll_back_is_invalidated(self) -> None:
        session = MagicMock(spec=Session)
        session.in_transaction.return_value = True
        session.commit.side_effect = SQLAlchemyError("commit failed")
        session.rollback.side_effect = SQLAlchemyError("connection is gone")

        session_module.release_transaction(session)

        session.invalidate.assert_called_once_with()

    def test_an_unusable_session_does_not_raise_into_the_waiting_caller(self) -> None:
        """The callers are a websocket loop and a poller. Neither expects a throw.

        `Session.invalidate()` on an already closed session raises, and this is
        the last line of the cleanup path, so an unguarded call would take down
        the handler this helper exists to protect.
        """
        session = MagicMock(spec=Session)
        session.in_transaction.return_value = True
        session.commit.side_effect = SQLAlchemyError("commit failed")
        session.rollback.side_effect = SQLAlchemyError("connection is gone")
        session.invalidate.side_effect = SQLAlchemyError("session is closed")

        session_module.release_transaction(session)

        session.invalidate.assert_called_once_with()

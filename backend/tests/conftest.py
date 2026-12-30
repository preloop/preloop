"""Pytest configuration file for Preloop tests."""

import inspect
import os
from collections.abc import AsyncIterator
from typing import Any, Generator
from unittest.mock import MagicMock, patch

from tests.xdist_database import check_job_database, use_worker_database

# Before any preloop import: settings and engines read DATABASE_URL once.
use_worker_database(os.environ)

# isort: split
import fastapi
import pytest
import pytest_asyncio
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.api.auth.observation import AuthObservation
from preloop.models.crud import console_preference, crud_account, crud_user
from preloop.models.db.session import get_db_session as get_db
from preloop.models.models.user import User

# The MCP router, the MCP server and the endpoints they import bind
# get_db_session at import time. Import them once here so a test that patches
# get_db_session and then triggers the first import cannot leave the patch
# bound for later tests.
import preloop.api.endpoints.mcp  # noqa: E402,F401
import preloop.services.dynamic_fastmcp  # noqa: E402,F401
import preloop.services.management_auth  # noqa: E402,F401


@pytest.fixture(autouse=True)
def no_renamed_model_yet() -> None:
    """Start each test knowing that no model was renamed.

    The process asks the database at most once a minute, so the question would
    otherwise land in an arbitrary test that counts statements. Writing a model
    with previous aliases makes the process ask again.
    """
    from preloop.models.crud import model_alias

    model_alias._rename_check = (float("inf"), False)


@pytest.fixture(scope="session", autouse=True)
def session_getters_bound_before_tests() -> None:
    """Import the app's lazily loaded modules before a test patches a getter.

    A session fixture, so collection and the xdist controller do not pay for
    the imports.
    """
    from tests.session_bindings import load_session_getter_bindings

    load_session_getter_bindings()


async def maybe_await(result):
    """Await the result if it's a coroutine, otherwise return it directly.

    This helper allows tests to work with both sync and async endpoint functions.
    In EE builds, the RBAC decorator wraps sync functions in async wrappers.
    In OSS builds, sync functions remain sync.
    """
    if inspect.iscoroutine(result):
        return await result
    return result


@pytest.fixture(autouse=True)
def isolate_github_runner_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests from writing to the CI job's environment and output files.

    Lines appended to ``GITHUB_ENV`` become environment variables of every
    later step in the job, so a test that exercises a CI script must never
    reach the real file. Tests that need one set it to a ``tmp_path`` file.
    """
    for name in ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def clear_ambient_smtp_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with email unconfigured, whatever the runner exports.

    ``preloop.utils.email`` reads ``SMTP_*`` once at import, so a host in the
    runner's environment (or ``.env``) would make tests open real connections.
    Tests that need a mail server set these attributes themselves.
    """
    from preloop.utils import email

    for name in ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD"):
        monkeypatch.setattr(email, name, "")
    monkeypatch.setattr(email, "SMTP_PORT", 587)
    monkeypatch.setattr(email, "SMTP_SECURITY", "starttls")


@pytest.fixture(autouse=True)
def no_agent_request_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the Preloop agent from asking a model to read each test message.

    Sending a message to the agent makes one metered model request first.
    Tests of that request turn it back on and supply a fake provider.
    """
    monkeypatch.setenv("PRELOOP_AGENT_REQUEST_READING", "off")


@pytest.fixture(autouse=True)
def mock_openai_client():
    """Mock the OpenAI client to avoid real API calls."""
    with patch("openai.Client") as mock_client:
        mock_embedding = MagicMock()
        mock_embedding.embedding = [0.1] * 1536
        mock_response = MagicMock()
        mock_response.data = [mock_embedding]
        mock_client.return_value.embeddings.create.return_value = mock_response
        yield mock_client


def restore_rbac_switch(snapshot: tuple[bool, str | None]) -> None:
    """Put the RBAC switch back to a snapshot taken before a test.

    Args:
        snapshot: The ``settings.disable_rbac`` value and the
            ``DISABLE_RBAC`` environment value (``None`` when unset).
    """
    from preloop.config import settings

    flag, env = snapshot
    settings.disable_rbac = flag
    if env is None:
        os.environ.pop("DISABLE_RBAC", None)
    else:
        os.environ["DISABLE_RBAC"] = env


@pytest.fixture(autouse=True)
def isolate_rbac_switch() -> Generator[None, None, None]:
    """Stop one test's RBAC toggle from leaking into the next test.

    ``settings`` is a process-wide singleton. A test that assigns
    ``settings.disable_rbac`` directly (rather than through monkeypatch)
    otherwise changes enforcement for every later test on the worker.
    """
    from preloop.config import settings

    snapshot = (settings.disable_rbac, os.environ.get("DISABLE_RBAC"))
    yield
    restore_rbac_switch(snapshot)


@pytest.fixture(autouse=True)
def reset_ci_auth_pass_through_cache():
    """Isolate the process-wide credential pass-through cache across tests."""
    from preloop.api.middleware.ci_auth import PASS_THROUGH_CACHE

    PASS_THROUGH_CACHE.clear()
    yield
    PASS_THROUGH_CACHE.clear()


@pytest.fixture(autouse=True)
def reset_rate_limit_counters():
    """Isolate the in-process request rate limit counters across tests."""
    from preloop.services.rate_limit import reset_memory_store

    reset_memory_store()
    yield
    reset_memory_store()


@pytest.fixture(autouse=True)
def reset_gateway_usage_index_queue_between_tests():
    """Isolate the process-wide indexing queue across tests."""
    from preloop.services.gateway_usage_index_queue import (
        reset_gateway_usage_index_queue,
    )

    reset_gateway_usage_index_queue()
    yield
    reset_gateway_usage_index_queue()


@pytest.fixture(autouse=True)
def reset_session_summary_queue_between_tests() -> Generator[None, None, None]:
    """Drop summary attempts a test queued but did not run."""
    from preloop.services.session_summary_queue import reset_session_summary_queue

    reset_session_summary_queue()
    yield
    reset_session_summary_queue()


@pytest.fixture(autouse=True)
def stub_session_embedding_dns(monkeypatch):
    """Keep embedding opt-in tests off live DNS.

    Production still calls ``socket.getaddrinfo``. Tests map well-known
    suffixes so hostname policy can be asserted without network.
    """
    import ipaddress

    from preloop.models.crud import session_embedding_setting as setting_mod

    def fake_resolve(
        host: str,
    ) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
        name = host.strip(".").lower()
        if name.endswith(".nip.io"):
            labels = name[: -len(".nip.io")].split(".")
            if len(labels) >= 4:
                try:
                    return [ipaddress.ip_address(".".join(labels[-4:]))]
                except ValueError:
                    pass
            return [ipaddress.ip_address("169.254.169.254")]
        if name.endswith(".internal") or name.endswith(".corp"):
            return [ipaddress.ip_address("10.1.2.3")]
        if name == "localhost" or name.endswith(".localhost"):
            return [ipaddress.ip_address("127.0.0.1")]
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(setting_mod, "_resolved_ip_addresses", fake_resolve)


def pytest_configure(config):
    """
    Load environment variables from .env file before tests run.
    """
    # Set TESTING mode to skip external service connections (NATS, MCP, etc.)
    os.environ["TESTING"] = "true"
    os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"
    # Request rate limits (EE #66) count in-process during tests; the
    # autouse fixture below resets them, so one test's logins never spend
    # another test's budget. Tests of the Postgres store opt in explicitly.
    os.environ.setdefault("RATE_LIMIT_BACKEND", "memory")

    # Disable RBAC permission checks during unit tests
    # This ensures tests work consistently regardless of whether the EE RBAC
    # plugin is available (which wraps endpoints in async wrappers)
    os.environ["DISABLE_RBAC"] = "true"
    # Settings is a singleton loaded at import time (often before this hook),
    # so also update the in-memory flag used by auth/plugin code paths.
    from preloop.config import settings

    settings.disable_rbac = True

    # Construct the path to the .env file relative to the conftest.py file
    # Assuming .env is in the project root, and conftest.py is in tests/
    dotenv_path = os.path.join(os.path.dirname(__file__), "..", ".env")
    load_dotenv(dotenv_path)


@pytest.fixture(scope="session")
def db_engine():
    """Create a new database engine for the test session.

    NOTE: This does NOT create tables. The database schema must already exist
    via Alembic migrations (run `alembic upgrade head` before tests).
    Tests use transaction rollbacks for isolation.
    """
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise ValueError("DATABASE_URL environment variable not set")
    check_job_database(os.environ)

    engine = create_engine(database_url)
    # NOTE: Tables are created via Alembic, not here!
    # This prevents accidental schema recreation during tests.
    yield engine


@pytest_asyncio.fixture
async def approval_db_engine(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Engine]:
    """Keep pooled approval connections on the event loop that opened them."""
    engine = create_async_engine(db_engine.url.set(drivername="postgresql+asyncpg"))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("preloop.models.db.session._async_session_factory", factory)
    try:
        yield db_engine
    finally:
        await engine.dispose()


@pytest.fixture(scope="function")
def db_session(db_engine) -> Generator[Session, None, None]:
    """Create a database session for each test function, and clean up afterwards."""
    from sqlalchemy import event

    connection = db_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)

    # Start a nested transaction (savepoint) so that app-level commits are nested
    nested = connection.begin_nested()

    @event.listens_for(session, "after_transaction_end")
    def end_savepoint(session, transaction):
        nonlocal nested
        if not nested.is_active:
            nested = connection.begin_nested()

    # Explicitly flush to ensure roles are visible in this transaction
    session.flush()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def realtime_reads(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run realtime lookups in separate sessions that can see the test rows."""
    bind = db_session.get_bind()

    def sessions() -> Generator[Session, None, None]:
        yield Session(bind=bind, join_transaction_mode="create_savepoint")

    monkeypatch.setattr("preloop.services.db_executor.get_db_session", sessions)


@pytest.fixture
def shared_runner_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a runner socket share ``db_session`` with the test and its requests.

    A real socket owns its session and queries in worker threads. One session
    cannot serve two threads, so these tests keep its queries on the loop.
    ``test_loop_checkouts.py`` covers the workers.
    """
    from preloop.api.endpoints import runners

    async def inline(operation: Any, **_: Any) -> Any:
        return operation()

    monkeypatch.setattr(runners, "run_db_off_loop", inline)


@pytest.fixture(scope="function")
def test_user(db_session: Session) -> User:
    """Create and persist a test user for authentication with owner role."""
    from preloop.models.crud import crud_role, crud_user_role

    # Create account (organization) first
    account_data = {
        "organization_name": "Test Organization",
        "is_active": True,
    }
    account = crud_account.create(db_session, obj_in=account_data)

    # Create user linked to the account
    user_data = {
        "account_id": account.id,
        "email": "test@example.com",
        "username": "testuser",
        "full_name": "Test User",
        "is_active": True,
        "email_verified": True,
        "hashed_password": "testpassword",
        "user_source": "local",
    }
    user = crud_user.create(db_session, obj_in=user_data)
    db_session.flush()

    # This shared owner represents an existing installation with no frame
    # choice. Registration and invitation tests create fresh people separately.
    frame = console_preference.get(db_session, user).frame
    assert frame is not None
    db_session.delete(frame)
    db_session.flush()

    # Assign owner role to test user (has all permissions)
    owner_role = crud_role.get_by_name(db_session, name="owner")
    if owner_role:
        crud_user_role.create(
            db_session,
            obj_in={"user_id": user.id, "role_id": owner_role.id},
        )
        db_session.flush()

    db_session.refresh(user)
    return user


@pytest.fixture(scope="function")
def test_tracker(db_session: Session, test_user: User):
    """Create a test tracker for testing."""
    from preloop.models.crud import crud_tracker
    from preloop.models.schemas.tracker import TrackerCreate

    tracker_data = TrackerCreate(
        name="Test Tracker",
        tracker_type="github",
        url="https://github.com/test",
        api_key="test_key",
        account_id=test_user.account_id,
        is_active=True,
    )
    tracker = crud_tracker.create(db_session, obj_in=tracker_data.model_dump())
    db_session.flush()
    return tracker


@pytest.fixture(scope="function")
def test_viewer_user(db_session: Session) -> User:
    """Create a test user with viewer role (read-only permissions)."""
    from preloop.models.crud import crud_role, crud_user_role

    account_data = {
        "organization_name": "Test Organization",
        "is_active": True,
    }
    account = crud_account.create(db_session, obj_in=account_data)

    user_data = {
        "account_id": account.id,
        "email": "viewer@example.com",
        "username": "vieweruser",
        "full_name": "Viewer User",
        "is_active": True,
        "email_verified": True,
        "hashed_password": "testpassword",
        "user_source": "local",
    }
    user = crud_user.create(db_session, obj_in=user_data)
    db_session.flush()

    # Assign viewer role
    viewer_role = crud_role.get_by_name(db_session, name="viewer")
    if viewer_role:
        crud_user_role.create(
            db_session,
            obj_in={"user_id": user.id, "role_id": viewer_role.id},
        )
        db_session.flush()

    db_session.refresh(user)
    return user


@pytest.fixture(scope="function")
def test_editor_user(db_session: Session) -> User:
    """Create a test user with editor role (can create and edit)."""
    from preloop.models.crud import crud_role, crud_user_role

    account_data = {
        "organization_name": "Test Organization",
        "is_active": True,
    }
    account = crud_account.create(db_session, obj_in=account_data)

    user_data = {
        "account_id": account.id,
        "email": "editor@example.com",
        "username": "editoruser",
        "full_name": "Editor User",
        "is_active": True,
        "email_verified": True,
        "hashed_password": "testpassword",
        "user_source": "local",
    }
    user = crud_user.create(db_session, obj_in=user_data)
    db_session.flush()

    # Assign editor role
    editor_role = crud_role.get_by_name(db_session, name="editor")
    if editor_role:
        crud_user_role.create(
            db_session,
            obj_in={"user_id": user.id, "role_id": editor_role.id},
        )
        db_session.flush()

    db_session.refresh(user)
    return user


def assign_role_to_user(db_session: Session, user: User, role_name: str) -> None:
    """Helper function to assign a role to a user.

    Args:
        db_session: Database session
        user: User to assign role to
        role_name: Name of the role (e.g., 'owner', 'admin', 'editor', 'viewer')
    """
    from preloop.models.crud import crud_role, crud_user_role

    role = crud_role.get_by_name(db_session, name=role_name)
    if role:
        # Check if user already has this role
        existing = crud_user_role.get_by_user_and_role(
            db_session, user_id=user.id, role_id=role.id
        )
        if not existing:
            crud_user_role.create(
                db_session,
                obj_in={"user_id": user.id, "role_id": role.id},
            )
            db_session.flush()


@pytest.fixture(scope="function")
def app(db_session: Session, test_user: User) -> Generator[fastapi.FastAPI, None, None]:
    """Create a FastAPI app for testing with dependency overrides."""

    user_id = test_user.id

    def override_get_current_active_user():
        # Gateway requests close their owned session between phases. This
        # fixture shares one session across requests, so a prior request can
        # detach the original user. Resolve it anew as real authentication does.
        return crud_user.get(db_session, id=user_id)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_active_user] = override_get_current_active_user

    def override_current_actor(request: fastapi.Request) -> Any:
        # Exercise real machine authorization; preserve the existing human seam.
        if getattr(request.state, "ci_context", None) is not None:
            return get_current_actor(request, db=db_session, token="unused")
        return app.dependency_overrides[get_current_active_user]()

    app.dependency_overrides[get_current_actor] = override_current_actor
    yield app


@pytest.fixture(scope="function")
def client(app: fastapi.FastAPI) -> Generator[TestClient, None, None]:
    """Create a test client for the FastAPI app."""
    with TestClient(app) as client:
        yield client


@pytest.fixture(scope="function")
def isolate_system_ai_models(db_session: Session) -> None:
    """Retire deployment-seeded global AI models for the current test.

    ``scripts/init_db.py`` seeds a gateway-enabled global default model when an
    API key is configured (as in CI). Every enabled global model is a
    deployment built-in, so tests that pin exact gateway model listings must
    not see it. The change is rolled back with the test transaction.
    """
    from preloop.models.models.ai_model import AIModel

    for model in db_session.query(AIModel).filter(AIModel.account_id.is_(None)):
        model.meta_data = {**(model.meta_data or {}), "retired": True}
        db_session.add(model)
    db_session.flush()


@pytest.fixture
def auth_observations(monkeypatch: pytest.MonkeyPatch) -> list[AuthObservation]:
    """Collect actual server markers without exposing them in HTTP responses."""
    from starlette.types import Receive, Scope, Send

    observations: list[AuthObservation] = []
    original = fastapi.FastAPI.__call__

    async def observe(
        app: fastapi.FastAPI, scope: Scope, receive: Receive, send: Send
    ) -> None:
        await original(app, scope, receive, send)
        event = scope.get("state", {}).get("auth_observation")
        if event is not None:
            observations.append(event)

    monkeypatch.setattr(fastapi.FastAPI, "__call__", observe)
    return observations

"""Comprehensive tests for auth router endpoints.

These tests cover:
1. Login notification background thread (string capture fix)
2. Password validation
3. Token refresh flows
4. Registration flows and edge cases
5. Onboarding flows
6. Error handling paths
"""

import jwt
import pytest
import uuid
from datetime import datetime, timedelta, timezone
from collections.abc import Iterator
from unittest.mock import patch, MagicMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from sqlalchemy.orm import Session

from preloop.api.auth.router import router as auth_router, authenticate_user
from preloop.api.auth.jwt import (
    MAX_SESSION_DAYS,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_current_user,
    verify_password,
    get_password_hash,
)
from preloop.config import settings
from preloop.models.models.user import User
from preloop.utils.tokens import (
    TokenError,
    create_onboarding_claim_token,
    UserTokenClaims,
    hash_onboarding_claim_token,
)


# Set up test app
app = FastAPI()
app.include_router(auth_router, prefix="/auth")
client = TestClient(app)


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture(autouse=True)
def rotation_without_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests mock the session; rotation has its own database tests."""
    monkeypatch.setattr(
        "preloop.api.auth.router.crud_console_session.rotate",
        lambda db, **kwargs: kwargs["new_jti"],
    )


@pytest.fixture(autouse=True)
def no_enrolled_mfa(monkeypatch: pytest.MonkeyPatch) -> None:
    """Existing mocked users have no factor; MFA scenarios use PostgreSQL."""
    monkeypatch.setattr("preloop.models.crud.mfa.factor", lambda db, user_id: None)


@pytest.fixture(autouse=True)
def identity_crud(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    from tests.auth_identity_support import mock_identity_crud
    from preloop.api.auth.email_verification import reset_resend_rate_limit

    reset_resend_rate_limit()
    yield mock_identity_crud(monkeypatch)
    reset_resend_rate_limit()


@pytest.fixture
def db_session_mock():
    from preloop.models.db.session import get_db_session

    """Create a mock database session."""
    db_session = MagicMock(spec=Session)
    mock_execute = MagicMock()
    mock_scalars = MagicMock()
    mock_scalars.first.return_value = None
    mock_execute.scalars.return_value = mock_scalars
    db_session.execute.return_value = mock_execute

    # Mock the query chain for CRUD methods
    mock_query = MagicMock()
    mock_query.filter.return_value = mock_query
    mock_query.first.return_value = None
    mock_query.all.return_value = []
    db_session.query.return_value = mock_query

    app.dependency_overrides[get_db_session] = lambda: db_session
    try:
        yield db_session
    finally:
        app.dependency_overrides.pop(get_db_session, None)


@pytest.fixture
def mock_user(identity_crud):
    """Create a mock user with all required attributes."""
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()
    user.username = "testuser"
    user.email = "test@example.com"
    user.hashed_password = get_password_hash("password123")
    user.is_active = True
    user.last_login = None
    user.account_id = uuid.uuid4()
    user.full_name = "Test User"
    user.email_verified = True
    user.auth_generation = 0
    identity_crud.register_membership(user)
    return user


@pytest.fixture
def mock_inactive_user():
    """Create a mock inactive user."""
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()
    user.username = "inactiveuser"
    user.email = "inactive@example.com"
    user.hashed_password = get_password_hash("password123")
    user.is_active = False
    user.last_login = None
    return user


# ============================================================================
# Login Notification Background Thread Tests
# ============================================================================


class TestLoginNotificationBackgroundThread:
    """Tests for login notification background thread.

    These tests verify that the fix for capturing string values instead of
    ORM objects works correctly. The issue was that the background thread
    would access user.username and user.email after the session was closed,
    causing DetachedInstanceError.
    """

    @pytest.mark.asyncio
    async def test_login_notification_captures_string_values(self, mock_user):
        """Test that login notification captures string values before thread starts."""
        mock_user.last_login = datetime.now(timezone.utc) - timedelta(days=10)

        with (
            patch("preloop.api.auth.router.get_db_session") as mock_get_db,
            patch("preloop.api.auth.router.crud_user") as mock_crud_user,
            patch("preloop.api.auth.router.verify_password") as mock_verify,
            patch(
                "preloop.api.auth.router.should_notify_on_login"
            ) as mock_should_notify,
            patch(
                "preloop.api.auth.router.notify_admins_user_login_after_inactivity"
            ) as mock_notify,
            patch("threading.Thread") as mock_thread_class,
        ):
            db_session = MagicMock()
            mock_get_db.return_value = iter([db_session])
            mock_crud_user.get_by_username.return_value = mock_user
            mock_verify.return_value = True
            mock_should_notify.return_value = True

            # Capture the thread target function
            def capture_thread_call(*args, **kwargs):
                target = kwargs.get("target")
                if target:
                    target()
                return MagicMock()

            mock_thread_class.side_effect = capture_thread_call

            # Authenticate user
            await authenticate_user(
                "testuser", "password123", source_ip="192.168.1.1", db=db_session
            )

            # Verify the notification was called with string values
            assert mock_notify.called
            call_kwargs = mock_notify.call_args.kwargs
            assert call_kwargs["username"] == "testuser"
            assert call_kwargs["email"] == "test@example.com"

    @pytest.mark.asyncio
    async def test_login_notification_skipped_for_testclient(self, mock_user):
        """Test that login notification is skipped for testclient IP."""
        mock_user.last_login = datetime.now(timezone.utc) - timedelta(days=10)

        with (
            patch("preloop.api.auth.router.get_db_session") as mock_get_db,
            patch("preloop.api.auth.router.crud_user") as mock_crud_user,
            patch("preloop.api.auth.router.verify_password") as mock_verify,
            patch(
                "preloop.api.auth.router.should_notify_on_login"
            ) as mock_should_notify,
            patch("threading.Thread") as mock_thread_class,
        ):
            db_session = MagicMock()
            mock_get_db.return_value = iter([db_session])
            mock_crud_user.get_by_username.return_value = mock_user
            mock_verify.return_value = True
            mock_should_notify.return_value = True

            # Authenticate with testclient IP
            await authenticate_user(
                "testuser", "password123", source_ip="testclient", db=db_session
            )

            # Thread should not be created for testclient
            mock_thread_class.assert_not_called()

    @pytest.mark.asyncio
    async def test_login_notification_not_sent_for_recent_login(self, mock_user):
        """Test that notification is not sent for recently active users."""
        mock_user.last_login = datetime.now(timezone.utc) - timedelta(days=2)

        with (
            patch("preloop.api.auth.router.get_db_session") as mock_get_db,
            patch("preloop.api.auth.router.crud_user") as mock_crud_user,
            patch("preloop.api.auth.router.verify_password") as mock_verify,
            patch(
                "preloop.api.auth.router.should_notify_on_login"
            ) as mock_should_notify,
            patch("threading.Thread") as mock_thread_class,
        ):
            db_session = MagicMock()
            mock_get_db.return_value = iter([db_session])
            mock_crud_user.get_by_username.return_value = mock_user
            mock_verify.return_value = True
            mock_should_notify.return_value = False  # Recent login

            # Authenticate user
            await authenticate_user(
                "testuser", "password123", source_ip="192.168.1.1", db=db_session
            )

            # Thread should not be created for recent logins
            mock_thread_class.assert_not_called()

    @pytest.mark.asyncio
    async def test_login_notification_handles_thread_exception(self, mock_user):
        """Test that notification thread exceptions are handled gracefully."""
        mock_user.last_login = datetime.now(timezone.utc) - timedelta(days=10)

        with (
            patch("preloop.api.auth.router.get_db_session") as mock_get_db,
            patch("preloop.api.auth.router.crud_user") as mock_crud_user,
            patch("preloop.api.auth.router.verify_password") as mock_verify,
            patch(
                "preloop.api.auth.router.should_notify_on_login"
            ) as mock_should_notify,
            patch(
                "preloop.api.auth.router.notify_admins_user_login_after_inactivity"
            ) as mock_notify,
            patch("threading.Thread") as mock_thread_class,
        ):
            db_session = MagicMock()
            mock_get_db.return_value = iter([db_session])
            mock_crud_user.get_by_username.return_value = mock_user
            mock_verify.return_value = True
            mock_should_notify.return_value = True
            mock_notify.side_effect = Exception("Notification service unavailable")

            # Execute the thread target function
            def execute_thread_target(*args, **kwargs):
                target = kwargs.get("target")
                if target:
                    target()  # This should not raise
                return MagicMock()

            mock_thread_class.side_effect = execute_thread_target

            # Should not raise despite notification error
            result = await authenticate_user(
                "testuser", "password123", source_ip="192.168.1.1", db=db_session
            )

            assert result == mock_user


# ============================================================================
# Password Validation Tests
# ============================================================================


class TestPasswordValidation:
    """Tests for password validation and hashing."""

    def test_password_hashing(self):
        """Test that password hashing works correctly."""
        password = "securepassword123"
        hashed = get_password_hash(password)

        assert hashed != password
        assert hashed.startswith("$2b$")  # bcrypt prefix

    def test_password_verification_success(self):
        """Test successful password verification."""
        password = "securepassword123"
        hashed = get_password_hash(password)

        assert verify_password(password, hashed) is True

    def test_password_verification_failure(self):
        """Test failed password verification."""
        password = "securepassword123"
        hashed = get_password_hash(password)

        assert verify_password("wrongpassword", hashed) is False

    def test_password_change_wrong_current(self, db_session_mock, identity_crud):
        """Test password change with wrong current password."""
        from preloop.api.auth.jwt import get_current_active_user
        from preloop.models.db.session import get_db_session

        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.hashed_password = get_password_hash("currentpassword")
        identity_crud.register_membership(mock_user)
        mock_user.is_active = True

        app.dependency_overrides[get_current_active_user] = lambda: mock_user
        app.dependency_overrides[get_db_session] = lambda: db_session_mock
        try:
            response = client.put(
                "/auth/users/me/password",
                json={
                    "current_password": "wrongpassword",
                    "new_password": "newsecurepassword123",
                },
            )

            assert response.status_code == 400
            assert "Incorrect current password" in response.json()["detail"]
        finally:
            app.dependency_overrides.clear()

    def test_password_minimum_length_registration(self, db_session_mock):
        """Test that password must meet minimum length during registration."""
        # Password too short (less than 8 characters)
        response = client.post(
            "/auth/register",
            json={
                "username": "testuser",
                "email": "test@example.com",
                "password": "short",
                "full_name": "Test User",
            },
        )

        assert response.status_code == 422  # Validation error

    def test_password_minimum_length_reset(self, db_session_mock):
        """Test that password must meet minimum length during reset."""
        response = client.post(
            "/auth/reset-password",
            json={
                "token": "sometoken",
                "new_password": "short",
            },
        )

        assert response.status_code == 422  # Validation error


# ============================================================================
# Token Refresh Tests
# ============================================================================


class TestTokenRefresh:
    """Tests for token refresh functionality."""

    def test_refresh_token_success(self, db_session_mock, mock_user):
        """Test successful token refresh."""
        # Create a valid refresh token
        refresh_token = create_access_token(
            data={"sub": str(mock_user.id), "scopes": [], "refresh": True},
            expires_delta=timedelta(days=7),
        )

        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_user
        db_session_mock.query.return_value = mock_query

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["token_type"] == "bearer"

    def test_refresh_rotation_carries_session_start(self, db_session_mock, mock_user):
        """The sat (session start) claim survives refresh-token rotation."""
        started = datetime.now(timezone.utc) - timedelta(days=3)
        refresh_token = create_refresh_token(
            sub=str(mock_user.id), scopes=[], session_started_at=started
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 200
        rotated = decode_token(response.json()["refresh_token"])
        assert rotated.session_started_at is not None
        # Carried forward, not reset: still ~3 days old.
        age = datetime.now(timezone.utc) - rotated.session_started_at
        assert timedelta(days=2, hours=23) < age < timedelta(days=3, hours=1)

    @pytest.mark.parametrize("error", [OperationalError, InterfaceError])
    def test_refresh_survives_a_database_fault(
        self, db_session_mock: MagicMock, mock_user: MagicMock, error: type[Exception]
    ) -> None:
        """A database that does not answer never ends a valid session."""
        token = create_refresh_token(sub=str(mock_user.id), scopes=[])
        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.side_effect = error("select 1", {}, Exception("gone"))
            response = client.post("/auth/refresh", json={"refresh_token": token})
            assert response.status_code == 503
            assert response.headers["retry-after"] == "1"
            # An invalid token is still refused without asking the database.
            invalid = client.post("/auth/refresh", json={"refresh_token": "not.a.jwt"})
            assert invalid.status_code == 401
            # The same token works once the database is back.
            mock_crud.get.side_effect = None
            mock_crud.get.return_value = mock_user
            response = client.post("/auth/refresh", json={"refresh_token": token})
            assert response.status_code == 200, response.text

    def test_access_check_survives_a_database_fault(
        self, db_session_mock: MagicMock, mock_user: MagicMock
    ) -> None:
        """An ordinary request answers 503 too, so nobody renews for nothing."""
        fault = OperationalError("select 1", {}, Exception("gone"))
        token = create_access_token(data={"sub": str(mock_user.id), "scopes": []})
        with patch("preloop.api.auth.jwt.crud_user") as users:
            users.get.side_effect = fault
            with pytest.raises(HTTPException) as refused:
                get_current_user(token=token, db=db_session_mock)
        assert refused.value.status_code == 503
        with patch("preloop.api.auth.jwt.crud_api_key") as keys:
            keys.get_by_key.side_effect = fault
            with pytest.raises(HTTPException) as refused:
                get_current_user(token="synthetic-key", db=db_session_mock)
        assert refused.value.status_code == 503

    def test_refresh_rejected_after_session_cap(self, db_session_mock, mock_user):
        """A refresh chain older than MAX_SESSION_DAYS is rejected with 401."""
        started = datetime.now(timezone.utc) - timedelta(days=MAX_SESSION_DAYS + 1)
        refresh_token = create_refresh_token(
            sub=str(mock_user.id), scopes=[], session_started_at=started
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 401
        assert "Session expired" in response.json()["detail"]

    def test_refresh_rejects_stale_generation(self, db_session_mock, mock_user):
        """A refresh token whose gen is behind the user is rejected."""
        mock_user.auth_generation = 2
        refresh_token = create_refresh_token(
            sub=str(mock_user.id), scopes=[], auth_generation=1
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 401
        assert "Session revoked" in response.json()["detail"]

    def test_refresh_rejects_missing_gen_after_bump(self, db_session_mock, mock_user):
        """A pre-change refresh token is treated as gen 0 and dies after a bump."""
        mock_user.auth_generation = 1
        legacy_refresh = jwt.encode(
            {
                "sub": str(mock_user.id),
                "scopes": [],
                "refresh": True,
                "exp": datetime.now(timezone.utc) + timedelta(days=7),
            },
            settings.security.secret_key,
            algorithm="HS256",
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": legacy_refresh},
            )

        assert response.status_code == 401
        assert "Session revoked" in response.json()["detail"]

    def test_revoke_all_bumps_and_old_refresh_fails(self, db_session_mock, mock_user):
        """revoke-all increments generation; the previous refresh token dies."""
        from preloop.api.auth.jwt import get_current_active_user

        mock_user.auth_generation = 0
        old_refresh = create_refresh_token(
            sub=str(mock_user.id), scopes=[], auth_generation=0
        )
        app.dependency_overrides[get_current_active_user] = lambda: mock_user
        try:
            with patch("preloop.api.auth.router.crud_user") as mock_crud:

                def _bump(db, user_id):
                    mock_user.auth_generation = 1
                    return 1

                mock_crud.bump_auth_generation.side_effect = _bump
                mock_crud.get.return_value = mock_user

                revoke = client.post("/auth/sessions/revoke-all")
                assert revoke.status_code == 200
                assert revoke.json() == {"auth_generation": 1}

                stale = client.post(
                    "/auth/refresh",
                    json={"refresh_token": old_refresh},
                )
                assert stale.status_code == 401
                assert "Session revoked" in stale.json()["detail"]

                fresh = create_refresh_token(
                    sub=str(mock_user.id), scopes=[], auth_generation=1
                )
                rotated = client.post(
                    "/auth/refresh",
                    json={"refresh_token": fresh},
                )
                assert rotated.status_code == 200
                assert "access_token" in rotated.json()
        finally:
            app.dependency_overrides.pop(get_current_active_user, None)

    def test_refresh_legacy_token_without_sat_still_works(
        self, db_session_mock, mock_user
    ):
        """Refresh tokens minted before the sat claim existed still refresh.

        Their rotated replacement gains a sat claim so the cap applies from
        this rotation onward.
        """
        legacy_refresh = create_access_token(
            data={"sub": str(mock_user.id), "scopes": [], "refresh": True},
            expires_delta=timedelta(days=7),
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": legacy_refresh},
            )

        assert response.status_code == 200
        rotated = decode_token(response.json()["refresh_token"])
        assert rotated.session_started_at is not None
        # Session window started now for legacy chains.
        age = datetime.now(timezone.utc) - rotated.session_started_at
        assert age < timedelta(minutes=1)

    def test_login_json_returns_refresh_token_with_sat(
        self, db_session_mock, mock_user
    ):
        """Password login mints a refresh token that starts the session window."""
        with patch(
            "preloop.api.auth.router.authenticate_user",
            return_value=mock_user,
        ):
            response = client.post(
                "/auth/token/json",
                json={"username": "testuser", "password": "password123"},
            )

        assert response.status_code == 200
        data = response.json()
        assert "refresh_token" in data
        token_data = decode_token(data["refresh_token"])
        assert token_data.refresh is True
        assert token_data.session_started_at is not None

    def test_refresh_token_not_refresh_type(self, db_session_mock):
        """Test refresh fails when using access token instead of refresh token."""
        # Create an access token (not a refresh token)
        access_token = create_access_token(
            data={"sub": str(uuid.uuid4()), "scopes": []},  # No refresh: True
            expires_delta=timedelta(minutes=30),
        )

        response = client.post(
            "/auth/refresh",
            json={"refresh_token": access_token},
        )

        assert response.status_code == 401
        assert "Invalid refresh token" in response.json()["detail"]

    def test_refresh_token_invalid_user_id(self, db_session_mock):
        """Test refresh fails with invalid user ID in token."""
        # Create a refresh token with invalid user ID
        refresh_token = create_access_token(
            data={"sub": "not-a-uuid", "scopes": [], "refresh": True},
            expires_delta=timedelta(days=7),
        )

        response = client.post(
            "/auth/refresh",
            json={"refresh_token": refresh_token},
        )

        assert response.status_code == 401

    def test_refresh_token_user_not_found(self, db_session_mock):
        """Test refresh fails when user not found."""
        user_id = uuid.uuid4()
        refresh_token = create_access_token(
            data={"sub": str(user_id), "scopes": [], "refresh": True},
            expires_delta=timedelta(days=7),
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = None

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 401
        assert "User not found or inactive" in response.json()["detail"]

    def test_refresh_token_inactive_user(self, db_session_mock, mock_inactive_user):
        """Test refresh fails for inactive users."""
        refresh_token = create_access_token(
            data={"sub": str(mock_inactive_user.id), "scopes": [], "refresh": True},
            expires_delta=timedelta(days=7),
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_inactive_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 401
        assert "User not found or inactive" in response.json()["detail"]

    def test_refresh_token_expired(self, db_session_mock):
        """Test refresh fails for expired tokens."""
        # Create an expired refresh token
        refresh_token = create_access_token(
            data={"sub": str(uuid.uuid4()), "scopes": [], "refresh": True},
            expires_delta=timedelta(seconds=-1),  # Already expired
        )

        response = client.post(
            "/auth/refresh",
            json={"refresh_token": refresh_token},
        )

        assert response.status_code == 401

    def test_refresh_token_preserves_scopes(self, db_session_mock, mock_user):
        """Test that refresh preserves scopes from original token."""
        original_scopes = ["read:data", "write:data"]
        refresh_token = create_access_token(
            data={"sub": str(mock_user.id), "scopes": original_scopes, "refresh": True},
            expires_delta=timedelta(days=7),
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )

        assert response.status_code == 200
        # Decode the new access token to verify scopes
        new_access_token = response.json()["access_token"]
        token_data = decode_token(new_access_token)
        assert token_data.scopes == original_scopes


# ============================================================================
# Registration Flow Tests
# ============================================================================


class TestRegistrationFlows:
    """Tests for registration flows and edge cases."""

    def test_registration_creates_account_and_user(self, db_session_mock):
        """Test that registration creates both account and user."""
        with (
            patch("preloop.api.auth.router.crud_account") as mock_account,
            patch("preloop.api.auth.router.crud_user") as mock_user_crud,
            patch("preloop.api.auth.router.crud_role") as mock_role,
            patch("preloop.api.auth.router.crud_user_role") as mock_user_role,
            patch("preloop.api.auth.router.complete_new_account_setup_background"),
        ):
            mock_account_obj = MagicMock()
            mock_account_obj.id = uuid.uuid4()
            mock_account_obj.organization_name = "testuser's Organization"
            mock_account.create.return_value = mock_account_obj

            mock_user_obj = MagicMock()
            mock_user_obj.id = uuid.uuid4()
            mock_user_obj.username = "testuser"
            mock_user_obj.email = "test@example.com"
            mock_user_obj.full_name = "Test User"
            mock_user_obj.email_verified = False
            mock_user_obj.is_active = True
            mock_user_obj.created_at = datetime.now(timezone.utc)
            mock_user_crud.create.return_value = mock_user_obj
            mock_user_crud.get_by_username.return_value = None
            mock_user_crud.email_exists.return_value = False

            mock_role_obj = MagicMock()
            mock_role_obj.id = uuid.uuid4()
            mock_role_obj.name = "owner"
            mock_role.get_by_name.return_value = mock_role_obj

            response = client.post(
                "/auth/register",
                json={
                    "username": "testuser",
                    "email": "test@example.com",
                    "password": "securepassword123",
                    "full_name": "Test User",
                },
            )

            assert response.status_code == 201
            mock_account.create.assert_called_once()
            mock_user_crud.create.assert_called_once()
            mock_user_role.create.assert_called_once()

    def test_registration_disabled_returns_403(self, db_session_mock):
        """Test that registration returns 403 when disabled."""
        # The computed rule lives in preloop.api.auth.bootstrap (shared with
        # /features), so the effective settings seam is the bootstrap module.
        with patch("preloop.api.auth.bootstrap.settings") as mock_settings:
            mock_settings.registration_enabled = False
            mock_settings.bootstrap_token = ""

            response = client.post(
                "/auth/register",
                json={
                    "username": "testuser",
                    "email": "test@example.com",
                    "password": "securepassword123",
                    "full_name": "Test User",
                },
            )

            assert response.status_code == 403
            assert "Registration is disabled" in response.json()["detail"]

    def test_registration_username_validation(self, db_session_mock):
        """Test username validation during registration."""
        # Username with special characters
        response = client.post(
            "/auth/register",
            json={
                "username": "test-user",  # Contains hyphen
                "email": "test@example.com",
                "password": "securepassword123",
                "full_name": "Test User",
            },
        )

        assert response.status_code == 422  # Validation error

    def test_registration_username_too_short(self, db_session_mock):
        """Test username minimum length during registration."""
        response = client.post(
            "/auth/register",
            json={
                "username": "ab",  # Less than 3 characters
                "email": "test@example.com",
                "password": "securepassword123",
                "full_name": "Test User",
            },
        )

        assert response.status_code == 422  # Validation error

    def test_registration_invalid_email(self, db_session_mock):
        """Test email validation during registration."""
        response = client.post(
            "/auth/register",
            json={
                "username": "testuser",
                "email": "not-an-email",
                "password": "securepassword123",
                "full_name": "Test User",
            },
        )

        assert response.status_code == 422  # Validation error

    def test_registration_integrity_error_rollback(self, db_session_mock):
        """Test that registration rolls back on integrity error."""
        with (
            patch("preloop.api.auth.router.crud_account") as mock_account,
            patch("preloop.api.auth.router.crud_user") as mock_user_crud,
            patch("preloop.api.auth.router.crud_role") as mock_role,
            patch("preloop.api.auth.router.crud_user_role") as mock_user_role,
        ):
            mock_account_obj = MagicMock()
            mock_account_obj.id = uuid.uuid4()
            mock_account.create.return_value = mock_account_obj

            mock_user_obj = MagicMock()
            mock_user_obj.id = uuid.uuid4()
            mock_user_obj.username = "testuser"
            mock_user_obj.email = "test@example.com"
            mock_user_obj.full_name = "Test User"
            mock_user_obj.email_verified = False
            mock_user_obj.is_active = True
            mock_user_obj.created_at = datetime.now(timezone.utc)

            mock_user_crud.get_by_username.return_value = None
            mock_user_crud.email_exists.return_value = False
            mock_user_crud.create.return_value = mock_user_obj

            mock_role.get_by_name.return_value = MagicMock(id=uuid.uuid4())

            # Simulate integrity error on final commit (after user role creation)
            def commit_side_effect():
                # Raise on the commit in the try block
                raise IntegrityError("mock", "mock", "mock")

            db_session_mock.commit.side_effect = commit_side_effect

            response = client.post(
                "/auth/register",
                json={
                    "username": "testuser",
                    "email": "test@example.com",
                    "password": "securepassword123",
                    "full_name": "Test User",
                },
            )

            assert response.status_code == 400
            db_session_mock.rollback.assert_called()

    def test_registration_without_owner_role(self, db_session_mock):
        """Test registration continues when owner role not found."""
        with (
            patch("preloop.api.auth.router.crud_account") as mock_account,
            patch("preloop.api.auth.router.crud_user") as mock_user_crud,
            patch("preloop.api.auth.router.crud_role") as mock_role,
            patch("preloop.api.auth.router.crud_user_role") as mock_user_role,
            patch("preloop.api.auth.router.complete_new_account_setup_background"),
        ):
            mock_account_obj = MagicMock()
            mock_account_obj.id = uuid.uuid4()
            mock_account.create.return_value = mock_account_obj

            mock_user_obj = MagicMock()
            mock_user_obj.id = uuid.uuid4()
            mock_user_obj.username = "testuser"
            mock_user_obj.email = "test@example.com"
            mock_user_obj.full_name = "Test User"
            mock_user_obj.email_verified = False
            mock_user_obj.is_active = True
            mock_user_obj.created_at = datetime.now(timezone.utc)
            mock_user_crud.create.return_value = mock_user_obj
            mock_user_crud.get_by_username.return_value = None
            mock_user_crud.email_exists.return_value = False

            # Owner role not found
            mock_role.get_by_name.return_value = None

            response = client.post(
                "/auth/register",
                json={
                    "username": "testuser",
                    "email": "test@example.com",
                    "password": "securepassword123",
                    "full_name": "Test User",
                },
            )

            # Should still succeed, just without role assignment
            assert response.status_code == 201
            mock_user_role.create.assert_not_called()


# ============================================================================
# Onboarding Flow Tests
# ============================================================================


class TestOnboardingFlows:
    """Tests for onboarding flows (Stripe checkout completion).

    The credential this endpoint checks is the single-use claim token minted
    by checkout success, not the NEEDS_RESET placeholder password: knowing an
    address must never be enough to take over a pending account.
    """

    ACCOUNT_ID = uuid.uuid4()
    SESSION_ID = "cs_test_onboarding"

    def _pending_user(self, *, email="test@example.com", username="tempuser123"):
        """A checkout-created user with an outstanding claim, plus its token."""
        token = create_onboarding_claim_token(
            email=email,
            account_id=str(self.ACCOUNT_ID),
            checkout_session_id=self.SESSION_ID,
        )
        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.account_id = self.ACCOUNT_ID
        mock_user.username = username
        mock_user.email = email
        mock_user.hashed_password = "NEEDS_RESET"
        mock_user.email_verified = False
        mock_user.onboarding_claim_hash = hash_onboarding_claim_token(token)
        return mock_user, token

    def test_complete_onboarding_success(self, db_session_mock):
        """A valid claim token sets the password and returns a session."""
        mock_user, token = self._pending_user()

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user
            mock_crud.get_by_username.return_value = None

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["token_type"] == "bearer"
        # The address can sit on rows in several accounts, so the lookup is
        # scoped to the account the claim names.
        assert mock_crud.get_by_email.call_args.kwargs == {
            "email": "test@example.com",
            "account_id": str(self.ACCOUNT_ID),
        }

    def test_complete_onboarding_refuses_when_the_account_holds_the_address_twice(
        self, db_session_mock
    ):
        """An ambiguous lookup inside the claimed account claims nothing."""
        from preloop.models.crud.user import AmbiguousEmailError

        _mock_user, token = self._pending_user()

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.side_effect = AmbiguousEmailError("test@example.com")

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 400
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_refuses_without_a_claim_token(self, db_session_mock):
        """The whole point: an address alone claims nothing.

        This is the pre-fix attack. An anonymous caller who knows a pending
        account's address posts a password of their choosing and walks away
        with a session. It must fail, and it must fail without writing.
        """
        mock_user, _token = self._pending_user()

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "attacker",
                    "password": "attackerpassword123",
                },
            )

        assert response.status_code == 400
        assert "no longer valid" in response.json()["detail"]
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_refuses_a_token_for_another_account(
        self, db_session_mock
    ):
        """A real, unexpired token does not travel between accounts."""
        mock_user, _token = self._pending_user()
        other_account_token = create_onboarding_claim_token(
            email="test@example.com",
            account_id=str(uuid.uuid4()),
            checkout_session_id="cs_test_other",
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": other_account_token,
                },
            )

        assert response.status_code == 400
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_refuses_a_token_for_another_address(
        self, db_session_mock
    ):
        """Nor does it travel between addresses on the same account."""
        mock_user, _token = self._pending_user()
        wrong_subject = create_onboarding_claim_token(
            email="someone-else@example.com",
            account_id=str(self.ACCOUNT_ID),
            checkout_session_id=self.SESSION_ID,
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": wrong_subject,
                },
            )

        assert response.status_code == 400
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_refuses_an_expired_token(self, db_session_mock):
        """An abandoned checkout stops being claimable when the link expires."""
        mock_user, _token = self._pending_user()
        expired = jwt.encode(
            {
                "sub": "test@example.com",
                "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
                "type": "onboarding_claim",
                "account_id": str(self.ACCOUNT_ID),
                "checkout_session_id": self.SESSION_ID,
                "jti": "expired",
            },
            settings.security.secret_key,
            algorithm="HS256",
        )
        mock_user.onboarding_claim_hash = hash_onboarding_claim_token(expired)

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": expired,
                },
            )

        assert response.status_code == 400
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_refuses_a_forged_token(self, db_session_mock):
        """A token signed with someone else's key is not a token."""
        mock_user, _token = self._pending_user()
        forged = jwt.encode(
            {
                "sub": "test@example.com",
                "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
                "type": "onboarding_claim",
                "account_id": str(self.ACCOUNT_ID),
                "checkout_session_id": self.SESSION_ID,
                "jti": "forged",
            },
            "not-the-instance-secret-but-long-enough-for-hs256",
            algorithm="HS256",
        )

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": forged,
                },
            )

        assert response.status_code == 400
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_token_is_single_use(self, db_session_mock):
        """The claim is spent on use, so replaying the link buys nothing."""
        mock_user, token = self._pending_user()
        body = {
            "email": "test@example.com",
            "username": "tempuser123",
            "password": "newsecurepassword123",
            "claim_token": token,
        }

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user
            mock_crud.get_by_username.return_value = None

            first = client.post("/auth/complete-onboarding", json=body)
            assert first.status_code == 200
            # The successful claim clears the stored fingerprint in the same
            # update that sets the password.
            mock_crud.consume_onboarding_claim.assert_called_once_with(
                db_session_mock,
                user_id=mock_user.id,
                expected_hash=hash_onboarding_claim_token(token),
            )

            # Replay the identical link against the now-claimed account.
            mock_user.onboarding_claim_hash = None
            mock_user.hashed_password = get_password_hash("newsecurepassword123")
            mock_crud.update.reset_mock()

            replay = client.post("/auth/complete-onboarding", json=body)

            assert replay.status_code == 400
            mock_crud.update.assert_not_called()

    def test_complete_onboarding_refuses_a_preexisting_needs_reset_account(
        self, db_session_mock
    ):
        """NEEDS_RESET on its own is never a credential.

        Accounts created before claim tokens existed have the placeholder
        password and no stored claim. They recover through the ordinary
        password reset email, not through this endpoint.
        """
        mock_user, token = self._pending_user()
        mock_user.onboarding_claim_hash = None

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 400
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_takes_the_name_and_trusts_the_address(
        self, db_session_mock
    ):
        """The welcome page collects a name; the address needs no verifying.

        The claim token proves this caller is the one who completed the
        checkout, and that checkout attached a payment method to the address,
        so holding the new customer at a verification email would be a step
        with no purpose.
        """
        mock_user, token = self._pending_user()

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user
            mock_crud.get_by_username.return_value = None

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "full_name": "  Bobbie Tables  ",
                    "claim_token": token,
                },
            )

            assert response.status_code == 200
            from preloop.api.auth.router import crud_person

            updates = crud_person.update_profile.call_args.kwargs["changes"]

        assert updates["full_name"] == "Bobbie Tables"
        assert mock_user.email_verified is True
        assert updates["username"] == "newusername"
        assert mock_user.hashed_password != "NEEDS_RESET"

    def test_complete_onboarding_keeps_the_name_when_none_is_sent(
        self, db_session_mock
    ):
        """An older client sends no name, and nothing should be overwritten."""
        mock_user, token = self._pending_user()
        mock_user.email_verified = True

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user
            mock_crud.get_by_username.return_value = None

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "tempuser123",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

            assert response.status_code == 200
            from preloop.api.auth.router import crud_person

            updates = crud_person.update_profile.call_args.kwargs["changes"]

        assert "full_name" not in updates
        assert "email_verified" not in updates

    def test_complete_onboarding_user_not_found(self, db_session_mock):
        """An unknown address gets the same answer as every other refusal.

        Identical wording and status on purpose: this endpoint must not tell
        an anonymous caller which addresses have a checkout account pending.
        """
        _mock_user, token = self._pending_user()

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = None

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "nonexistent@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 400
        assert "no longer valid" in response.json()["detail"]

    def test_complete_onboarding_already_completed(self, db_session_mock):
        """An account that already has a password is not claimable."""
        mock_user, token = self._pending_user()
        mock_user.hashed_password = get_password_hash("existingpassword")

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "newusername",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 400
        assert "no longer valid" in response.json()["detail"]
        mock_crud.update.assert_not_called()

    def test_complete_onboarding_username_taken(self, db_session_mock):
        """Test onboarding fails when new username is taken."""
        mock_user, token = self._pending_user()

        existing_user = MagicMock(spec=User)
        existing_user.id = uuid.uuid4()
        existing_user.username = "takenusername"

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user
            mock_crud.get_by_username.return_value = existing_user

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "takenusername",
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 400
        assert "no longer valid" in response.json()["detail"]

    def test_complete_onboarding_keep_same_username(self, db_session_mock):
        """Test onboarding succeeds when keeping the same username."""
        mock_user, token = self._pending_user(username="sameusername")

        with patch("preloop.api.auth.router.crud_user") as mock_crud:
            mock_crud.get_by_email.return_value = mock_user
            # Don't need to check for existing username if it's the same

            response = client.post(
                "/auth/complete-onboarding",
                json={
                    "email": "test@example.com",
                    "username": "sameusername",  # Same as current
                    "password": "newsecurepassword123",
                    "claim_token": token,
                },
            )

        assert response.status_code == 200
        # get_by_username should not be called since username didn't change
        mock_crud.get_by_username.assert_not_called()


# ============================================================================
# Email Verification Tests
# ============================================================================


class TestEmailVerification:
    """Tests for email verification flow."""

    def test_verify_email_success(self, db_session_mock):
        """Test successful email verification."""
        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.email = "test@example.com"
        mock_user.email_verified = False

        with (
            patch("preloop.api.auth.router.verify_user_token") as mock_verify_token,
            patch("preloop.api.auth.router.crud_user") as mock_crud,
        ):
            mock_verify_token.return_value = UserTokenClaims(
                user_id=mock_user.id, email="test@example.com"
            )
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/verify-email",
                json={"token": "valid_token"},
            )

        assert response.status_code == 200
        assert "Email verified successfully" in response.json()["message"]
        # Written through the CRUD layer, which is the only path allowed to
        # touch a row (and the only one the capacity hooks see).
        from preloop.api.auth.router import crud_person

        crud_person.verify_email.assert_called_once_with(
            db_session_mock,
            person_id=mock_user.person_id,
            expected_email=mock_user.email,
            expected_generation=0,
        )

    def test_verify_email_invalid_token(self, db_session_mock):
        """Test email verification with invalid token."""
        with patch("preloop.api.auth.router.verify_user_token") as mock_verify_token:
            mock_verify_token.side_effect = TokenError("Invalid token")

            response = client.post(
                "/auth/verify-email",
                json={"token": "invalid_token"},
            )

        assert response.status_code == 400
        assert "Invalid token" in response.json()["detail"]

    def test_verify_email_user_not_found(self, db_session_mock):
        """A token for a row that no longer exists answers 404, not 500."""
        with (
            patch("preloop.api.auth.router.verify_user_token") as mock_verify_token,
            patch("preloop.api.auth.router.crud_user") as mock_crud,
        ):
            mock_verify_token.return_value = UserTokenClaims(
                user_id=uuid.uuid4(), email="nonexistent@example.com"
            )
            mock_crud.get.return_value = None

            response = client.post(
                "/auth/verify-email",
                json={"token": "valid_token"},
            )

        assert response.status_code == 400
        assert "no longer valid" in response.json()["detail"]


# ============================================================================
# Password Reset Tests
# ============================================================================


class TestPasswordReset:
    """Tests for password reset flow."""

    def test_forgot_password_existing_user(self, db_session_mock):
        """Test forgot password with existing user."""
        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.email = "test@example.com"

        with (
            patch("preloop.api.auth.router.crud_person") as mock_crud,
            patch(
                "preloop.api.auth.router.create_password_reset_token"
            ) as mock_create_token,
            patch(
                "preloop.api.auth.router.send_password_reset_email"
            ) as mock_send_email,
        ):
            mock_user.username = "testuser"
            mock_user.identity_status = "active"
            mock_user.auth_generation = 0
            mock_crud.list_by_email.return_value = [mock_user]
            mock_create_token.return_value = "reset_token"

            response = client.post(
                "/auth/forgot-password",
                json={"email": "test@example.com"},
            )

        assert response.status_code == 200
        # The link is bound to the row, and the message names it.
        mock_create_token.assert_called_once_with(
            "test@example.com", person_id=mock_user.id, auth_generation=0
        )
        mock_send_email.assert_called_once_with(
            user_email="test@example.com", token="reset_token", username="testuser"
        )
        # Always returns success message for security
        assert "password reset link" in response.json()["message"].lower()

    def test_forgot_password_nonexistent_user(self, db_session_mock):
        """Test forgot password with nonexistent user returns same message."""
        with (
            patch("preloop.api.auth.router.crud_user") as mock_crud,
            patch(
                "preloop.api.auth.router.send_password_reset_email"
            ) as mock_send_email,
        ):
            mock_crud.list_by_email.return_value = []

            response = client.post(
                "/auth/forgot-password",
                json={"email": "nonexistent@example.com"},
            )

        # Should return success to prevent email enumeration
        assert response.status_code == 200
        mock_send_email.assert_not_called()
        assert "password reset link" in response.json()["message"].lower()

    def test_reset_password_success(self, db_session_mock):
        """Test successful password reset."""
        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.email = "test@example.com"

        with (
            patch("preloop.api.auth.router.verify_user_token") as mock_verify_token,
            patch("preloop.api.auth.router.crud_user") as mock_crud,
        ):
            mock_verify_token.return_value = UserTokenClaims(
                user_id=mock_user.id, email="test@example.com"
            )
            mock_crud.get.return_value = mock_user

            response = client.post(
                "/auth/reset-password",
                json={
                    "token": "valid_reset_token",
                    "new_password": "newsecurepassword123",
                },
            )

        assert response.status_code == 200
        assert "Password reset successfully" in response.json()["message"]

    def test_reset_password_invalid_token(self, db_session_mock):
        """Test password reset with invalid token."""
        with patch("preloop.api.auth.router.verify_user_token") as mock_verify_token:
            mock_verify_token.side_effect = TokenError("Invalid or expired token")

            response = client.post(
                "/auth/reset-password",
                json={
                    "token": "invalid_token",
                    "new_password": "newsecurepassword123",
                },
            )

        assert response.status_code == 400

    def test_reset_password_user_not_found(self, db_session_mock):
        """A token for a row that no longer exists answers 404, not 500."""
        with (
            patch("preloop.api.auth.router.verify_user_token") as mock_verify_token,
            patch("preloop.api.auth.router.crud_user") as mock_crud,
        ):
            mock_verify_token.return_value = UserTokenClaims(
                user_id=uuid.uuid4(), email="nonexistent@example.com"
            )
            mock_crud.get.return_value = None

            response = client.post(
                "/auth/reset-password",
                json={
                    "token": "valid_token",
                    "new_password": "newsecurepassword123",
                },
            )

        assert response.status_code == 400
        assert "no longer valid" in response.json()["detail"]


# ============================================================================
# Login Flow Tests
# ============================================================================


class TestLoginFlows:
    """Tests for login flows."""

    @pytest.fixture(autouse=True)
    def mocked_activity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Password verification is mocked here, including its extracted activity write."""
        monkeypatch.setattr(
            "preloop.api.auth.router._record_successful_login", lambda *a: None
        )

    def test_login_form_success(self):
        """Test successful login with form data."""
        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.username = "testuser"

        with patch("preloop.api.auth.router.authenticate_user") as mock_auth:
            mock_auth.return_value = mock_user

            response = client.post(
                "/auth/token",
                data={"username": "testuser", "password": "password123"},
            )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["token_type"] == "bearer"

    def test_login_form_failure(self):
        """Test failed login with form data."""
        with patch("preloop.api.auth.router.authenticate_user") as mock_auth:
            mock_auth.return_value = None

            response = client.post(
                "/auth/token",
                data={"username": "wronguser", "password": "wrongpassword"},
            )

        assert response.status_code == 401
        assert "Incorrect username or password" in response.json()["detail"]

    def test_login_json_success(self):
        """Test successful login with JSON data."""
        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.username = "testuser"

        with patch("preloop.api.auth.router.authenticate_user") as mock_auth:
            mock_auth.return_value = mock_user

            response = client.post(
                "/auth/token/json",
                json={"username": "testuser", "password": "password123"},
            )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data

    def test_login_json_failure(self):
        """Test failed login with JSON data."""
        with patch("preloop.api.auth.router.authenticate_user") as mock_auth:
            mock_auth.return_value = None

            response = client.post(
                "/auth/token/json",
                json={"username": "wronguser", "password": "wrongpassword"},
            )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_authenticate_user_not_found(self):
        """Test authentication fails when user not found."""
        with (
            patch("preloop.api.auth.router.get_db_session") as mock_get_db,
            patch("preloop.api.auth.router.crud_user") as mock_crud,
        ):
            db_session = MagicMock()
            mock_get_db.return_value = iter([db_session])
            mock_crud.get_by_username.return_value = None

            result = await authenticate_user(
                "nonexistent", "password123", db=db_session
            )

        assert result is None

    @pytest.mark.asyncio
    async def test_authenticate_user_inactive(self, mock_inactive_user):
        """Test authentication fails for inactive user."""
        with (
            patch("preloop.api.auth.router.get_db_session") as mock_get_db,
            patch("preloop.api.auth.router.crud_user") as mock_crud,
            patch("preloop.api.auth.router.verify_password") as mock_verify,
        ):
            db_session = MagicMock()
            mock_get_db.return_value = iter([db_session])
            mock_crud.get_by_username.return_value = mock_inactive_user
            mock_verify.return_value = True

            result = await authenticate_user(
                "inactiveuser", "password123", db=db_session
            )

        assert result is None


# ============================================================================
# API Key Tests
# ============================================================================


class TestApiKeyEndpoints:
    """Tests for API key management endpoints."""

    def test_create_api_key_success(self, db_session_mock):
        """Test successful API key creation."""
        from preloop.api.auth.jwt import get_current_active_user

        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.is_active = True

        app.dependency_overrides[get_current_active_user] = lambda: mock_user

        try:
            # Setup the session to properly create the API key
            created_at = datetime.now(timezone.utc)

            def refresh_side_effect(obj):
                obj.id = uuid.uuid4()
                obj.created_at = created_at
                obj.last_used_at = None

            db_session_mock.add = MagicMock()
            db_session_mock.commit = MagicMock()
            db_session_mock.refresh = MagicMock(side_effect=refresh_side_effect)

            response = client.post(
                "/auth/api-keys",
                json={"name": "Test Key", "scopes": []},
            )

            assert response.status_code == 201
            data = response.json()
            assert data["name"] == "Test Key"
            assert "key" in data
        finally:
            app.dependency_overrides.clear()

    def test_create_api_key_duplicate_name(self, db_session_mock):
        """Test API key creation fails with duplicate name."""
        from preloop.api.auth.jwt import get_current_active_user

        mock_user = MagicMock(spec=User)
        mock_user.id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.account_id = uuid.uuid4()
        mock_user.is_active = True

        app.dependency_overrides[get_current_active_user] = lambda: mock_user

        try:
            # Simulate integrity error for duplicate name
            mock_error = IntegrityError("mock", "mock", "mock")
            mock_error.orig = MagicMock()
            mock_error.orig.diag = MagicMock()
            mock_error.orig.diag.constraint_name = "uix_api_key_account_id_name"
            db_session_mock.commit.side_effect = mock_error

            response = client.post(
                "/auth/api-keys",
                json={"name": "Duplicate Key", "scopes": []},
            )

            assert response.status_code == 400
            assert "already exists" in response.json()["detail"]
        finally:
            app.dependency_overrides.clear()

    def test_delete_api_key_not_found(self, db_session_mock):
        """Test deleting non-existent API key."""
        from preloop.api.auth.jwt import get_current_active_user

        mock_user = MagicMock(spec=User)
        mock_user.username = "testuser"
        mock_user.is_active = True

        app.dependency_overrides[get_current_active_user] = lambda: mock_user

        try:
            with patch("preloop.api.auth.router.crud_api_key") as mock_crud:
                mock_crud.delete_for_owner.return_value = False

                response = client.delete(f"/auth/api-keys/{uuid.uuid4()}")

            assert response.status_code == 404
        finally:
            app.dependency_overrides.clear()

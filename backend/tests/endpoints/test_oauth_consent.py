"""Tests for OAuth consent page endpoints (GET + POST /mcp/authorize/consent)."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from preloop.api.endpoints.oauth_consent import (
    _CLI_MANUAL_REDIRECT_URI,
    OAuthConsentRequest,
    _render_template,
    _reviewed_destination,
    _validate_client_and_redirect,
    router,
)

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------


@contextmanager
def _mock_user_lookups() -> Iterator[MagicMock]:
    """Keep the shared CRUD instance intact for services imported during login."""
    from preloop.models.crud import crud_user

    lookups = MagicMock(spec=crud_user)
    with patch.multiple(
        crud_user,
        get_by_username=lookups.get_by_username,
        list_by_email=lookups.list_by_email,
        get_by_email=lookups.get_by_email,
    ):
        yield lookups


@pytest.fixture(autouse=True)
def canonical_identity_boundary(monkeypatch):
    """Protocol fixtures represent a verified, active canonical identity."""
    monkeypatch.setattr("preloop.models.crud.mfa.factor", lambda db, user_id: None)
    from preloop.models.crud import crud_account, crud_person

    person = SimpleNamespace(
        id=uuid4(),
        username="protocol-person",
        email="protocol@example.test",
        identity_status="active",
        email_verified_at=datetime.now(UTC),
    )
    monkeypatch.setattr(crud_person, "resolve_for_membership", lambda *a, **kw: person)
    monkeypatch.setattr(
        crud_account, "get", lambda *a, **kw: SimpleNamespace(is_active=True)
    )


@pytest.fixture(autouse=True)
def reset_provider_singleton(monkeypatch):
    """Reset the module-level singleton before each test."""
    monkeypatch.setattr(
        "preloop.api.endpoints.oauth_consent._oauth_provider_instance", None
    )


@pytest.fixture
def app():
    """Create a test FastAPI app with the consent router."""
    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


# ---------------------------------------------------------------------------
# _render_template
# ---------------------------------------------------------------------------


class TestRenderTemplate:
    """Tests for the Jinja2 template renderer with autoescaping."""

    def test_replaces_variables(self, tmp_path):
        template = tmp_path / "test.html"
        template.write_text("<p>{{ name }} - {{ value }}</p>")

        with patch("preloop.api.endpoints.oauth_consent._TEMPLATE_DIR", tmp_path):
            result = _render_template("test.html", {"name": "hello", "value": "world"})

        assert result == "<p>hello - world</p>"

    def test_tojson_encodes_script_values(self, tmp_path):
        """``|tojson`` emits a JSON literal safe for use inside <script>."""
        template = tmp_path / "test.html"
        template.write_text("<script>const v = {{ val|tojson }};</script>")

        with patch("preloop.api.endpoints.oauth_consent._TEMPLATE_DIR", tmp_path):
            result = _render_template("test.html", {"val": 'he said "hi"'})

        assert '"he said \\"hi\\""' in result

    def test_tojson_escapes_script_tags(self, tmp_path):
        """``|tojson`` must escape < and > to prevent </script> breakout."""
        template = tmp_path / "test.html"
        template.write_text("<script>const v = {{ xss|tojson }};</script>")

        with patch("preloop.api.endpoints.oauth_consent._TEMPLATE_DIR", tmp_path):
            result = _render_template(
                "test.html", {"xss": "</script><img src=x onerror=alert(1)>"}
            )

        assert "</script>" not in result.split("<script>")[1].split("</script>")[0]
        assert "\\u003c" in result
        assert "\\u003e" in result

    def test_html_escapes_regular_values(self, tmp_path):
        """Autoescape must HTML-escape interpolated values."""
        template = tmp_path / "test.html"
        template.write_text("<p>{{ name }}</p>")

        with patch("preloop.api.endpoints.oauth_consent._TEMPLATE_DIR", tmp_path):
            result = _render_template(
                "test.html", {"name": "<script>alert(1)</script>"}
            )

        assert "<script>" not in result
        assert "&lt;script&gt;" in result

    def test_handles_none_values(self, tmp_path):
        template = tmp_path / "test.html"
        template.write_text("<p>{{ maybe }}</p>")

        with patch("preloop.api.endpoints.oauth_consent._TEMPLATE_DIR", tmp_path):
            result = _render_template("test.html", {"maybe": None})

        assert result == "<p></p>"


# ---------------------------------------------------------------------------
# GET /mcp/authorize/consent
# ---------------------------------------------------------------------------


class TestConsentPageGet:
    """Tests for the GET consent page endpoint."""

    def test_redirects_to_spa(self, client):
        with patch(
            "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
            return_value={"error": None, "client_name": "Test Client"},
        ):
            response = client.get(
                "/mcp/authorize/consent",
                params={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch123",
                },
                follow_redirects=False,
            )

        assert response.status_code == 307
        assert response.headers["location"].startswith("/console/authorize")
        assert "client_id=c1" in response.headers["location"]

    def test_passes_params_in_redirect_url(self, client):
        with patch(
            "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
            return_value={"error": None, "client_name": "Test Client"},
        ):
            response = client.get(
                "/mcp/authorize/consent",
                params={
                    "client_id": "test_client",
                    "redirect_uri": "http://example.com/cb",
                    "code_challenge": "ch",
                    "state": "state_abc",
                    "scopes": "read write",
                },
                follow_redirects=False,
            )

        assert response.status_code == 307
        location = response.headers["location"]
        assert "client_id=test_client" in location
        assert "redirect_uri=http%3A%2F%2Fexample.com%2Fcb" in location
        assert "state=state_abc" in location
        assert "scopes=read+write" in location

    def test_invalid_client_renders_error_html(self, client):
        with patch(
            "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
            return_value={"error": "Invalid client", "client_name": ""},
        ):
            response = client.get(
                "/mcp/authorize/consent",
                params={
                    "client_id": "invalid",
                    "redirect_uri": "http://example.com/cb",
                },
                follow_redirects=False,
            )

        assert response.status_code == 400
        assert "OAuth Error" in response.text
        assert "Invalid client" in response.text

    def test_missing_required_params(self, client):
        response = client.get("/mcp/authorize/consent", follow_redirects=False)
        assert response.status_code == 422  # Validation error


# ---------------------------------------------------------------------------
# POST /mcp/authorize/consent
# ---------------------------------------------------------------------------


class TestConsentPagePost:
    """Tests for the POST consent submission endpoint."""

    def test_successful_login_redirects(self, client, auth_observations):
        user = MagicMock()
        user.id = uuid4()
        user.account_id = uuid4()
        user.username = "testuser"
        user.hashed_password = "hashed"
        user.is_active = True

        mock_provider = MagicMock()
        mock_provider.create_authorization_code_for_user.return_value = "auth_code_xyz"

        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch("preloop.api.auth.jwt.verify_password", return_value=True),
            patch(
                "preloop.api.endpoints.oauth_consent._get_oauth_provider",
                return_value=mock_provider,
            ),
            patch(
                "preloop.api.endpoints.oauth_consent.construct_redirect_uri",
                return_value="http://localhost/cb?code=auth_code_xyz",
            ),
        ):
            mock_db = MagicMock()
            mock_gen.return_value = iter([mock_db])
            mock_crud_user.get_by_username.return_value = user

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "testuser",
                    "password": "pass123",
                },
                follow_redirects=False,
            )

        assert response.status_code == 302
        assert "code=auth_code_xyz" in response.headers["location"]

        # A first login may import MFA while the lookup mocks are active.
        from preloop.models.crud import crud_user
        from preloop.services import mfa

        assert mfa.crud_user is crud_user
        (observation,) = auth_observations
        assert observation.user_id == user.id and not observation.registration
        issued = mock_provider.create_authorization_code_for_user.call_args.kwargs
        assert (
            str(observation.login_session_id)
            == issued["auth_context"]["login_session_id"]
        )

    def test_passkey_only_user_gets_no_code_from_the_password_form(self, client):
        """protects=the MCP consent password form is not a way around
        passkey-only sign-in; fails_when=a correct password for a passkey-only
        user yields an authorization code or a redirect;
        no_claim=the database (CRUD and the audit write are mocked)."""
        user = MagicMock()
        user.id = uuid4()
        user.account_id = uuid4()
        user.username = "testuser"
        user.hashed_password = "hashed"
        user.is_active = True
        user.passkey_only = True
        mock_provider = MagicMock()

        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch("preloop.api.auth.jwt.verify_password", return_value=True),
            patch(
                "preloop.api.endpoints.oauth_consent._get_oauth_provider",
                return_value=mock_provider,
            ),
            patch("preloop.services.auth_audit.record_auth_event"),
        ):
            mock_gen.return_value = iter([MagicMock()])
            mock_crud_user.get_by_username.return_value = user

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "testuser",
                    "password": "pass123",
                },
                follow_redirects=False,
            )

        assert response.status_code != 302
        assert "signs in with a passkey" in response.text
        mock_provider.create_authorization_code_for_user.assert_not_called()

    def test_successful_manual_cli_login_renders_copy_paste_code(self, client):
        user = MagicMock()
        user.id = uuid4()
        user.account_id = uuid4()
        user.username = "testuser"
        user.hashed_password = "hashed"
        user.is_active = True

        mock_provider = MagicMock()
        mock_provider.create_authorization_code_for_user.return_value = "auth_code_xyz"

        with (
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch("preloop.api.auth.jwt.verify_password", return_value=True),
            patch(
                "preloop.api.endpoints.oauth_consent._get_oauth_provider",
                return_value=mock_provider,
            ),
            patch(
                "preloop.api.endpoints.oauth_consent.construct_redirect_uri"
            ) as mock_construct_redirect_uri,
        ):
            mock_db = MagicMock()
            mock_gen.return_value = iter([mock_db])
            mock_crud_user.get_by_username.return_value = user

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "cli",
                    "redirect_uri": _CLI_MANUAL_REDIRECT_URI,
                    "code_challenge": "",
                    "username": "testuser",
                    "password": "pass123",
                },
                follow_redirects=False,
            )

        assert response.status_code == 200
        assert "Authorization Code" in response.text
        assert "auth_code_xyz" in response.text
        mock_construct_redirect_uri.assert_not_called()

    def test_invalid_credentials_renders_error(self, client):
        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch(
                "preloop.api.endpoints.oauth_consent._render_template",
                return_value="<html>error</html>",
            ),
        ):
            mock_db = MagicMock()
            mock_gen.return_value = iter([mock_db])
            mock_crud_user.get_by_username.return_value = None
            mock_crud_user.list_by_email.return_value = []

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "nobody",
                    "password": "wrong",
                },
            )

        assert response.status_code == 200
        assert "error" in response.text

    def test_wrong_password_renders_error(self, client):
        user = MagicMock()
        user.hashed_password = "hashed"

        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch("preloop.api.auth.jwt.verify_password", return_value=False),
            patch(
                "preloop.api.endpoints.oauth_consent._render_template",
                return_value="<html>bad pass</html>",
            ),
        ):
            mock_db = MagicMock()
            mock_gen.return_value = iter([mock_db])
            mock_crud_user.get_by_username.return_value = user

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "user",
                    "password": "wrong",
                },
            )

        assert response.status_code == 200


class TestValidateClientAndRedirect:
    def test_cli_client_allows_manual_redirect(self):
        result = _validate_client_and_redirect("cli", _CLI_MANUAL_REDIRECT_URI)

        assert result == {"error": None, "client_name": "Preloop CLI"}

    def test_inactive_user_renders_error(self, client):
        user = MagicMock()
        user.hashed_password = "hashed"
        user.is_active = False

        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch("preloop.api.auth.jwt.verify_password", return_value=True),
            patch(
                "preloop.api.endpoints.oauth_consent._render_template",
                return_value="<html>deactivated</html>",
            ),
        ):
            mock_db = MagicMock()
            mock_gen.return_value = iter([mock_db])
            mock_crud_user.get_by_username.return_value = user

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "user",
                    "password": "pass",
                },
            )

        assert response.status_code == 200

    def test_oauth_not_configured_renders_error(self, client):
        user = MagicMock()
        user.hashed_password = "hashed"
        user.is_active = True

        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch("preloop.api.auth.jwt.verify_password", return_value=True),
            patch(
                "preloop.api.endpoints.oauth_consent._get_oauth_provider",
                return_value=None,
            ),
            patch(
                "preloop.api.endpoints.oauth_consent._render_template",
                return_value="<html>not configured</html>",
            ),
        ):
            mock_db = MagicMock()
            mock_gen.return_value = iter([mock_db])
            mock_crud_user.get_by_username.return_value = user

            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "user",
                    "password": "pass",
                },
            )

        assert response.status_code == 200


class TestSignInByASharedEmail:
    """An address on rows in two accounts never signs in a guessed row."""

    def _row(self, hashed_password: str):
        user = MagicMock()
        user.id = uuid4()
        user.account_id = uuid4()
        user.username = f"user-{hashed_password}"
        user.hashed_password = hashed_password
        user.is_active = True
        return user

    def _post(self, client, rows, password_ok):
        mock_provider = MagicMock()
        mock_provider.create_authorization_code_for_user.return_value = "code_xyz"
        with (
            patch(
                "preloop.api.endpoints.oauth_consent._validate_client_and_redirect",
                return_value={"error": None, "client_name": "Test Client"},
            ),
            patch("preloop.api.endpoints.oauth_consent.get_db_session") as mock_gen,
            _mock_user_lookups() as mock_crud_user,
            patch(
                "preloop.api.auth.jwt.verify_password",
                side_effect=lambda _plain, hashed: hashed in password_ok,
            ),
            patch(
                "preloop.api.endpoints.oauth_consent._get_oauth_provider",
                return_value=mock_provider,
            ),
            patch(
                "preloop.api.endpoints.oauth_consent.construct_redirect_uri",
                return_value="http://localhost/cb?code=code_xyz",
            ),
            patch(
                "preloop.api.endpoints.oauth_consent._render_template",
                return_value="<html>error</html>",
            ),
        ):
            mock_gen.return_value = iter([MagicMock()])
            mock_crud_user.get_by_username.return_value = None
            mock_crud_user.list_by_email.return_value = rows
            response = client.post(
                "/mcp/authorize/consent",
                data={
                    "client_id": "c1",
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": "ch",
                    "username": "shared@example.com",
                    "password": "pw",
                },
                follow_redirects=False,
            )
        mock_crud_user.get_by_email.assert_not_called()
        return response, mock_provider

    def test_the_password_picks_the_row(self, client):
        first, second = self._row("hash-a"), self._row("hash-b")

        response, provider = self._post(client, [first, second], {"hash-b"})

        assert response.status_code == 302
        kwargs = provider.create_authorization_code_for_user.call_args.kwargs
        assert kwargs["user_id"] == second.id
        assert kwargs["account_id"] == second.account_id

    def test_a_password_that_opens_both_rows_signs_in_neither(self, client):
        first, second = self._row("hash-a"), self._row("hash-b")

        response, provider = self._post(client, [first, second], {"hash-a", "hash-b"})

        assert response.status_code == 200
        provider.create_authorization_code_for_user.assert_not_called()


@pytest.mark.parametrize(
    "kind", ["missing", "basic", "refresh", "different_user", "scoped"]
)
def test_spa_consent_rejects_non_session_bearers(client, app, monkeypatch, kind):
    from preloop.api.auth.jwt import (
        create_access_token,
        create_refresh_token,
        get_current_active_user,
    )
    from preloop.api.endpoints import oauth_consent

    user = SimpleNamespace(id=uuid4(), account_id=uuid4(), username="consenter")
    app.dependency_overrides[get_current_active_user] = lambda: user
    provider = MagicMock()
    monkeypatch.setattr(oauth_consent, "_get_oauth_provider", lambda: provider)
    monkeypatch.setattr(
        oauth_consent, "_validate_client_and_redirect", lambda *args: {"error": None}
    )
    headers = {}
    if kind == "basic":
        headers["Authorization"] = "Basic synthetic"
    elif kind == "refresh":
        headers["Authorization"] = "Bearer " + create_refresh_token(str(user.id))
    elif kind == "different_user":
        headers["Authorization"] = "Bearer " + create_access_token(
            {"sub": str(uuid4())}
        )
    elif kind == "scoped":
        headers["Authorization"] = "Bearer " + create_access_token(
            {"sub": str(user.id), "purpose": "mcp_oauth_authorize"}
        )
    response = client.post(
        "/api/v1/auth/oauth-consent",
        json={"client_id": "cli", "redirect_uri": _CLI_MANUAL_REDIRECT_URI},
        headers=headers,
    )
    assert response.status_code == 401
    provider.create_authorization_code_for_user.assert_not_called()


def test_spa_consent_preserves_only_verified_assurance(client, app, monkeypatch):
    from preloop.api.auth.jwt import create_access_token, get_current_active_user
    from preloop.api.endpoints import oauth_consent

    user = SimpleNamespace(id=uuid4(), account_id=uuid4(), username="consenter")
    app.dependency_overrides[get_current_active_user] = lambda: user
    provider = MagicMock()
    provider.create_authorization_code_for_user.return_value = "synthetic-code"
    monkeypatch.setattr(oauth_consent, "_get_oauth_provider", lambda: provider)
    monkeypatch.setattr(
        oauth_consent, "_validate_client_and_redirect", lambda *args: {"error": None}
    )
    context = {
        "amr": ["sso", "oidc"],
        "sso_connection_id": str(uuid4()),
        "auth_account_id": str(user.account_id),
        "nsg": 3,
        "auth_nsg": 3,
    }
    token = create_access_token(
        {"sub": str(user.id), "untrusted_extra": "discard"}, auth_context=context
    )
    response = client.post(
        "/api/v1/auth/oauth-consent",
        json={"client_id": "cli", "redirect_uri": _CLI_MANUAL_REDIRECT_URI},
        headers={"Authorization": "Bearer " + token},
    )
    assert response.status_code == 200
    assert (
        provider.create_authorization_code_for_user.call_args.kwargs["auth_context"]
        == context
    )


@pytest.mark.parametrize(
    ("uri", "allowed"),
    [
        ("com.example.app2:/oauth/Return_1-test", True),
        ("a.b:/x", True),
        ("abc:/x", False),
        ("com..app:/x", False),
        ("com.2app:/x", False),
        ("com.App:/x", False),
        ("com.example://host/callback", False),
        ("com.example:///callback", False),
        ("com.example:/", False),
        ("com.example:/callback?query", False),
        ("com.example:/callback#fragment", False),
        ("com.example:/callback%2Fmore", False),
        ("com.example:/café", False),
        ("a.b:/" + "x" * 2043, True),
        ("a.b:/" + "x" * 2044, False),
        ("a." * 1022 + "a:/x", True),
        ("a." * 1022 + "a:/!", False),
    ],
)
def test_native_callback_grammar(uri: str, allowed: bool) -> None:
    """Check private-use paths and the authorization code storage limit."""
    payload = OAuthConsentRequest(
        client_id="app", redirect_uri=uri, code_challenge="a" * 43, state="state"
    )
    assert _reviewed_destination(payload) is allowed


def test_reject_oversized_callback_before_parsing() -> None:
    """Do not parse or look up a destination too long for the stored code."""
    uri = "a" * 2049 + ".app:/callback"
    payload = OAuthConsentRequest(client_id="app", redirect_uri=uri)
    with patch("preloop.api.endpoints.oauth_consent.urlparse") as parse:
        assert _validate_client_and_redirect("app", uri)["error"]
        assert not _reviewed_destination(payload)
        parse.assert_not_called()


@pytest.mark.parametrize(
    ("client", "challenge", "state"),
    [
        ("cli", "a" * 43, "state"),
        ("app", "a" * 43, ""),
        ("app", "a" * 42, "state"),
        ("app", "a" * 44, "state"),
        ("app", "a" * 42 + "!", "state"),
    ],
)
def test_native_callback_requires_pkce_and_state(
    client: str, challenge: str, state: str
) -> None:
    """An allowed private path still requires the exact native flow inputs."""
    payload = OAuthConsentRequest(
        client_id=client,
        redirect_uri="com.example:/callback",
        code_challenge=challenge,
        state=state,
    )
    assert not _reviewed_destination(payload)

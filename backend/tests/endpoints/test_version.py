"""Tests for version API endpoint."""

from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlparse

import httpx
import pytest

from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def published_cli(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Keep release discovery offline and independent of instance update state."""
    from preloop.api.endpoints import version

    lookup = AsyncMock(return_value="1.0.2")
    monkeypatch.setattr(version, "cli_release_version", lookup)
    return lookup


class TestVersionEndpoint:
    """Test GET /api/v1/version endpoint."""

    def test_get_version_success(self, client: TestClient):
        """Test GET /version returns 200 and version info."""
        response = client.get("/api/v1/version")
        assert response.status_code == 200
        data = response.json()
        assert "server_version" in data
        assert "min_client_version" in data
        assert "max_client_version" in data
        assert isinstance(data["server_version"], str)
        assert len(data["server_version"]) > 0

    def test_get_version_without_auth(self, client: TestClient):
        """Test GET /version works without authentication (public endpoint)."""
        response = client.get("/api/v1/version")
        assert response.status_code == 200

    def test_get_version_with_headers(self, client: TestClient):
        """Test GET /version with optional X-Client-* headers."""
        response = client.get(
            "/api/v1/version",
            headers={
                "X-Client-Version": "1.0.0",
                "X-Client-Organization": "test-org",
                "X-Client-Project": "test-project",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert "server_version" in data

    def test_get_version_with_valid_token_logs_account(
        self, client: TestClient, test_user
    ):
        """Test GET /version with valid token returns version (auth is optional)."""
        from preloop.api.auth.jwt import create_access_token

        token = create_access_token(
            data={"sub": str(test_user.id), "account_id": str(test_user.account_id)}
        )
        response = client.get(
            "/api/v1/version",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Client-Version": "2.0.0",
                "X-Client-Organization": "my-org",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert "server_version" in data

    def test_get_version_with_invalid_token_still_returns_version(
        self, client: TestClient
    ):
        """Test GET /version with invalid token still returns version (auth is optional)."""
        response = client.get(
            "/api/v1/version",
            headers={
                "Authorization": "Bearer invalid-token",
                "X-Client-Version": "1.0.0",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert "server_version" in data

    def test_get_version_with_additional_info_header(self, client: TestClient):
        """Test GET /version with X-Additional-Info header is accepted."""
        response = client.get(
            "/api/v1/version",
            headers={
                "X-Client-Version": "1.0.0",
                "X-Additional-Info": "mobile-app",
            },
        )
        assert response.status_code == 200

    def test_get_version_includes_cli_update_contract(
        self, client: TestClient, monkeypatch
    ):
        """The response must carry the keys the CLI update check parses."""
        from preloop.api.endpoints import version as version_module

        # Isolate from the instance's own recorded update check (local/dev
        # databases carry real check rows that flip latest_version).
        monkeypatch.setattr(version_module, "get_local_update_status", lambda: {})

        monkeypatch.setenv("PRELOOP_URL", "https://preloop.example.com")
        response = client.get("/api/v1/version")
        assert response.status_code == 200
        data = response.json()
        assert data["latest_version"] == "1.0.2"
        assert data["min_version"] == data["min_client_version"]
        assert data["download_url"] == "https://preloop.example.com/install/cli"

    def test_download_url_without_public_origin(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A missing deployment URL keeps the install link relative to the instance."""
        monkeypatch.delenv("PRELOOP_URL", raising=False)
        response = client.get("/api/v1/version", headers={"Host": "example.com"})
        assert response.json()["download_url"] == "/install/cli"

    def test_cli_user_agent_logs_cli_activity(
        self, client: TestClient, test_user, monkeypatch
    ):
        """A preloop-cli User-Agent records a cli_activity audit event."""
        from preloop.api.endpoints import version as version_module
        from preloop.config import settings
        from preloop.models.crud import crud_audit_log

        recorded = {}
        audit_session = MagicMock(name="audit_session")

        def fake_log_action(db, **kwargs):
            recorded["db"] = db
            recorded.update(kwargs)

        monkeypatch.setattr(
            settings, "installer_audit_account_id", str(test_user.account_id)
        )
        monkeypatch.setattr(crud_audit_log, "log_action", fake_log_action)
        monkeypatch.setattr(
            version_module, "get_session_factory", lambda: lambda: audit_session
        )

        response = client.get(
            "/api/v1/version",
            headers={"User-Agent": "preloop-cli/0.10.0 (darwin; arm64)"},
        )
        assert response.status_code == 200
        assert recorded["action"] == "cli_activity"
        assert recorded["details"]["cli_version"] == "0.10.0"
        assert recorded["db"] is audit_session
        audit_session.close.assert_called_once()

    def test_non_cli_user_agent_does_not_log_cli_activity(
        self, client: TestClient, test_user, monkeypatch
    ):
        """Browser or other user agents must not create cli_activity events."""
        from preloop.config import settings
        from preloop.models.crud import crud_audit_log

        recorded = {}

        def fake_log_action(db, **kwargs):
            recorded.update(kwargs)

        monkeypatch.setattr(
            settings, "installer_audit_account_id", str(test_user.account_id)
        )
        monkeypatch.setattr(crud_audit_log, "log_action", fake_log_action)

        response = client.get(
            "/api/v1/version",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        assert response.status_code == 200
        assert recorded == {}


class TestVersionUpdateFields:
    """New update-prompt fields on GET /api/v1/version."""

    def test_defaults_without_check_or_env(self, client: TestClient, monkeypatch):
        from preloop.api.endpoints import version as version_module

        # "Without check" must hold even when the local/dev database carries a
        # real update-check row — isolate from instance state.
        monkeypatch.setattr(version_module, "get_local_update_status", lambda: {})

        response = client.get("/api/v1/version")
        assert response.status_code == 200
        data = response.json()
        assert data["update_available"] is False
        assert data["clients"] == {}

    def test_clients_block_from_env(self, client: TestClient, monkeypatch):
        monkeypatch.setenv("IOS_LATEST_VERSION", "1.4.0")
        monkeypatch.setenv("IOS_MIN_VERSION", "1.2.0")
        monkeypatch.setenv("ANDROID_LATEST_VERSION", "1.3.0")
        response = client.get("/api/v1/version")
        data = response.json()
        assert data["clients"]["ios"]["latest_version"] == "1.4.0"
        assert data["clients"]["ios"]["min_version"] == "1.2.0"
        assert (
            data["clients"]["ios"]["store_url"]
            == "https://apps.apple.com/app/preloop/id6757803021"
        )
        assert data["clients"]["android"]["latest_version"] == "1.3.0"
        assert (
            data["clients"]["android"]["store_url"]
            == "https://play.google.com/store/apps/details?id=ai.spacecode.preloop"
        )

    def test_clients_store_urls_reject_untrusted_hosts(
        self, client: TestClient, monkeypatch
    ):
        monkeypatch.setenv("IOS_LATEST_VERSION", "1.4.0")
        monkeypatch.setenv("ANDROID_LATEST_VERSION", "1.3.0")
        monkeypatch.setenv("IOS_APP_STORE_URL", "https://evil.example/phish")
        monkeypatch.setenv("ANDROID_PLAY_STORE_URL", "javascript:alert(1)")

        data = client.get("/api/v1/version").json()
        ios_host = urlparse(data["clients"]["ios"]["store_url"]).hostname
        android_host = urlparse(data["clients"]["android"]["store_url"]).hostname
        assert ios_host == "apps.apple.com"
        assert android_host == "play.google.com"

    def test_cli_version_is_independent_of_instance_check(
        self, client: TestClient, monkeypatch
    ):
        from preloop.api.endpoints import version as version_module

        monkeypatch.setattr(
            version_module,
            "get_local_update_status",
            lambda: {
                "update_available": True,
                "latest_version": "9.9.9",
                "update_url": "https://docs.preloop.ai/upgrade",
                "changelog_url": None,
                "checked_at": "2026-07-13T00:00:00+00:00",
            },
        )
        data = client.get("/api/v1/version").json()
        assert data["update_available"] is True
        assert data["latest_version"] == "1.0.2"


class TestVersionStatusEndpoint:
    """GET /api/v1/version/status (superuser-only update banner feed)."""

    def _status_result(self):
        return {
            "update_available": True,
            "latest_version": "9.9.9",
            "update_url": "https://docs.preloop.ai/upgrade",
            "changelog_url": "https://docs.preloop.ai/changelog/9.9.9",
            "checked_at": "2026-07-13T00:00:00+00:00",
        }

    def test_requires_superuser(self, db_session, monkeypatch):
        import asyncio

        from fastapi import HTTPException

        from preloop.api.endpoints import version as version_module
        from preloop.models.crud import crud_account, crud_user

        account = crud_account.create(
            db_session, obj_in={"organization_name": "VS Org", "is_active": True}
        )
        user = crud_user.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "email": "vs-user@example.com",
                "username": "vs-user",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "x",
                "user_source": "local",
                "is_superuser": False,
            },
        )
        db_session.flush()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(version_module.get_version_status(current_user=user))
        assert exc.value.status_code == 403

    def test_superuser_gets_status(self, db_session, monkeypatch):
        import asyncio

        from preloop.api.endpoints import version as version_module
        from preloop.models.crud import crud_account, crud_user

        # Assert the telemetry-enabled branch explicitly rather than inheriting
        # ambient state: CLAUDE.md mandates PRELOOP_DISABLE_TELEMETRY=true for
        # all test runs, under which this test's precondition never holds.
        # The disabled branch is covered by test_telemetry_disabled_reports_no_update.
        monkeypatch.delenv("PRELOOP_DISABLE_TELEMETRY", raising=False)
        monkeypatch.setattr(
            version_module, "get_local_update_status", self._status_result
        )
        account = crud_account.create(
            db_session, obj_in={"organization_name": "VS Org 2", "is_active": True}
        )
        superuser = crud_user.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "email": "vs-admin@example.com",
                "username": "vs-admin",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "x",
                "user_source": "local",
                "is_superuser": True,
            },
        )
        db_session.flush()
        result = asyncio.run(version_module.get_version_status(current_user=superuser))
        assert result.update_available is True
        assert result.latest_version == "9.9.9"
        assert result.telemetry_enabled is True

    def test_telemetry_disabled_reports_no_update(self, db_session, monkeypatch):
        import asyncio

        from preloop.api.endpoints import version as version_module
        from preloop.models.crud import crud_account, crud_user

        monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
        account = crud_account.create(
            db_session, obj_in={"organization_name": "VS Org 3", "is_active": True}
        )
        superuser = crud_user.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "email": "vs-admin3@example.com",
                "username": "vs-admin3",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "x",
                "user_source": "local",
                "is_superuser": True,
            },
        )
        db_session.flush()
        result = asyncio.run(version_module.get_version_status(current_user=superuser))
        assert result.update_available is False
        assert result.telemetry_enabled is False


@pytest.fixture
def legacy_catalog(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Exercise both old-client routes against the same offline GitHub catalog."""
    from preloop.api.endpoints import version
    from preloop.services import cli_releases
    from tests.services.test_cli_releases import ASSETS, release

    response = httpx.Response(
        200,
        json=[
            release("v2.0.0-rc.1", assets=ASSETS[1:]),
            release("v1.2.0b2"),
            release("v1.1.0-rc.5"),
            release("v1.0.2"),
        ],
        request=httpx.Request("GET", "https://api.github.com"),
    )
    get = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(cli_releases, "_expires_at", 0)
    monkeypatch.setattr(cli_releases, "_catalog", ())
    # The instance can be ahead of the newest published compatible CLI.
    monkeypatch.setattr(version, "SERVER_VERSION", "2.0.0-rc.1")
    monkeypatch.setattr(cli_releases, "MIN_CLIENT_VERSION", "1.1.0-rc.1")
    monkeypatch.setattr(cli_releases, "MAX_CLIENT_VERSION", "1.1.0-rc.5")
    monkeypatch.setattr(
        version, "cli_release_version", cli_releases.cli_release_version
    )

    return get


@pytest.mark.parametrize(("offline", "expected"), [(False, "1.1.0-rc.5"), (True, "")])
def test_legacy_tracker_selects_cli_offer(
    legacy_catalog: AsyncMock, offline: bool, expected: str
) -> None:
    """The v0.16 check-in offers only verified releases, even on lookup failure."""
    from fastapi import Request
    from preloop.api.app import create_app

    if offline:
        legacy_catalog.side_effect = httpx.ConnectError("unavailable")
    app = create_app()

    @app.post("/api/v1/cli/version-check")
    async def tracker(request: Request) -> dict[str, str]:
        data = await request.json()
        return {"latest_version": "1.2.0b2", "client": data["version"]}

    response = TestClient(app).post(
        "/api/v1/cli/version-check",
        json={"version": "0.16.0", "os": "darwin", "arch": "arm64"},
    )
    assert response.status_code == 200
    assert response.json() == {"latest_version": expected, "client": "0.16.0"}
    assert int(response.headers["content-length"]) == len(response.content)


@pytest.mark.usefixtures("legacy_catalog")
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", "1.1.0-rc.5"),
        ("?pre=true", "1.1.0-rc.5"),
        ("?version=v1.2.0b2", ""),
        ("?version=2.0.0-rc.1", ""),
    ],
)
def test_legacy_get_selects_only_published_updates(
    client: TestClient, query: str, expected: str
) -> None:
    """The GET fallback reports the running server and CLI offer independently."""
    result = client.get(
        "/api/v1/version" + query, headers={"X-Client-Version": "0.16.0"}
    )
    assert result.status_code == 200
    assert result.json()["server_version"] == "2.0.0-rc.1"
    assert result.json()["latest_version"] == expected


def test_legacy_get_on_lookup_failure(
    client: TestClient, legacy_catalog: AsyncMock
) -> None:
    """An unavailable release catalog leaves the CLI offer empty on the GET path."""
    legacy_catalog.side_effect = httpx.ConnectError("unavailable")
    response = client.get("/api/v1/version", headers={"X-Client-Version": "0.16.0"})
    assert response.status_code == 200
    assert response.json()["server_version"] == "2.0.0-rc.1"
    assert response.json()["latest_version"] == ""


@pytest.mark.parametrize("body", [b"", b"invalid", b"[]", b"null", b"\xff"])
def test_malformed_tracker_success_returns_empty_offer(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    """A bad tracker success body cannot break the check-in or advertise an update."""
    from fastapi import FastAPI, Response
    from preloop.api.middleware.cli_checkin import CliCheckinReleaseMiddleware

    app = FastAPI()
    app.add_middleware(CliCheckinReleaseMiddleware)
    lookup = AsyncMock()
    monkeypatch.setattr(
        "preloop.api.middleware.cli_checkin.cli_release_version", lookup
    )

    @app.post("/api/v1/cli/version-check")
    def tracker() -> Response:
        return Response(body, media_type="text/plain")

    response = TestClient(app).post("/api/v1/cli/version-check")
    assert response.status_code == 200
    assert response.json() == {"latest_version": ""}
    assert response.headers["content-type"] == "application/json"
    assert int(response.headers["content-length"]) == len(response.content)
    lookup.assert_not_awaited()

"""Unit tests for the instance registration / telemetry service."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from preloop.services import instance_service
from preloop.services.instance_service import (
    VERSION_CHECK_URL,
    is_telemetry_disabled,
    send_version_check,
    stop_version_checker,
)


@pytest.fixture(autouse=True)
def _reset_module_state(monkeypatch):
    """Reset env vars and module globals that leak across telemetry tests."""
    monkeypatch.delenv("PRELOOP_DISABLE_TELEMETRY", raising=False)
    monkeypatch.delenv("DISABLE_VERSION_CHECK", raising=False)
    monkeypatch.delenv("PRELOOP_HOSTED", raising=False)
    monkeypatch.delenv("PRELOOP_INSTALL_STARTED_AT", raising=False)
    monkeypatch.delenv("PRELOOP_INSTALL_COMPLETED_AT", raising=False)
    # These tests run in CI; the ci marker is covered explicitly below.
    for name in (instance_service.CI_ENV_FLAG, *instance_service.CI_VENDOR_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    # Also runs where the Enterprise plugins are installed; tests of that
    # edition ask for it.
    monkeypatch.setattr(instance_service, "_is_enterprise", lambda: False)
    instance_service._current_instance = None
    instance_service._version_check_task = None
    yield
    instance_service._current_instance = None
    instance_service._version_check_task = None


def _make_instance(**overrides):
    data = dict(
        instance_uuid=uuid.uuid4(),
        version="1.2.3",
        edition="oss",
        metadata_={"key": "value"},
    )
    data.update(overrides)
    return SimpleNamespace(**data)


# --- is_telemetry_disabled -------------------------------------------------


def test_telemetry_enabled_by_default():
    assert is_telemetry_disabled() is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "TRUE", "Yes"])
def test_telemetry_disabled_via_preloop_env(monkeypatch, value):
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", value)
    assert is_telemetry_disabled() is True


def test_telemetry_disabled_via_legacy_env(monkeypatch):
    monkeypatch.setenv("DISABLE_VERSION_CHECK", "1")
    assert is_telemetry_disabled() is True


def test_telemetry_not_disabled_for_other_values(monkeypatch):
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "no")
    assert is_telemetry_disabled() is False


# --- send_version_check ----------------------------------------------------


@pytest.mark.asyncio
async def test_send_version_check_skips_when_disabled(monkeypatch):
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
    instance = _make_instance()
    # If telemetry is disabled, no HTTP client should be constructed.
    with patch.object(instance_service.httpx, "AsyncClient") as client_cls:
        result = await send_version_check(instance)
    assert result is False
    client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_send_version_check_success_posts_expected_payload():
    # Marker already emitted: this test checks the steady-state payload.
    instance = _make_instance(
        version="9.9.9",
        edition="enterprise",
        metadata_={
            "key": "value",
            instance_service.INSTALL_COMPLETED_EMITTED_KEY: "2026-01-01T00:00:00+00:00",
        },
    )

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"update_available": False}

    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch.object(instance_service.httpx, "AsyncClient", return_value=mock_client):
        result = await send_version_check(instance)

    assert result is True
    mock_client.post.assert_awaited_once()
    args, kwargs = mock_client.post.call_args
    assert args[0] == VERSION_CHECK_URL
    payload = kwargs["json"]
    assert payload["instance_uuid"] == str(instance.instance_uuid)
    assert payload["version"] == "9.9.9"
    assert payload["edition"] == "enterprise"
    assert payload["metadata"] == {
        instance_service.INSTALL_COMPLETED_EMITTED_KEY: "2026-01-01T00:00:00+00:00",
    }


@pytest.mark.asyncio
async def test_send_version_check_handles_update_available():
    instance = _make_instance()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "update_available": True,
        "current_version": "2.0.0",
    }
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch.object(instance_service.httpx, "AsyncClient", return_value=mock_client):
        result = await send_version_check(instance)
    assert result is True


@pytest.mark.asyncio
async def test_send_version_check_non_200_returns_false():
    instance = _make_instance()
    mock_response = MagicMock()
    mock_response.status_code = 503
    mock_response.text = "unavailable"
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch.object(instance_service.httpx, "AsyncClient", return_value=mock_client):
        result = await send_version_check(instance)
    assert result is False


@pytest.mark.asyncio
async def test_send_version_check_handles_timeout():
    instance = _make_instance()
    mock_client = AsyncMock()
    mock_client.post.side_effect = httpx.TimeoutException("slow")
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch.object(instance_service.httpx, "AsyncClient", return_value=mock_client):
        result = await send_version_check(instance)
    assert result is False


@pytest.mark.asyncio
async def test_send_version_check_handles_generic_error():
    instance = _make_instance()
    mock_client = AsyncMock()
    mock_client.post.side_effect = ValueError("boom")
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch.object(instance_service.httpx, "AsyncClient", return_value=mock_client):
        result = await send_version_check(instance)
    assert result is False


@pytest.mark.asyncio
async def test_send_version_check_defaults_metadata_to_empty(monkeypatch):
    """None metadata becomes a dict; a fresh instance carries only the marker."""
    instance = _make_instance(metadata_=None)
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {}
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with (
        patch.object(instance_service.httpx, "AsyncClient", return_value=mock_client),
        patch(
            "preloop.models.db.session.get_db_session",
            side_effect=lambda: iter([MagicMock()]),
        ),
    ):
        await send_version_check(instance)
    payload = mock_client.post.call_args.kwargs["json"]
    assert payload["metadata"] == {"install_completed": True}


# --- install_completed funnel marker ----------------------------------------


def _mock_success_client(response_json=None):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = response_json or {}
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    return mock_client


class TestInstallCompletedMarker:
    """The one-time install_completed marker on the version-check channel."""

    @pytest.mark.asyncio
    async def test_sent_on_first_successful_checkin_and_flag_persists(self):
        instance = _make_instance(metadata_={})
        row = SimpleNamespace(metadata_={})
        db = _mock_db_with_row(row)
        mock_client = _mock_success_client()

        with (
            patch.object(
                instance_service.httpx, "AsyncClient", return_value=mock_client
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                side_effect=lambda: iter([db]),
            ),
        ):
            assert await send_version_check(instance) is True

        payload = mock_client.post.call_args.kwargs["json"]
        assert payload["metadata"]["install_completed"] is True
        # Exactly-once guard persisted in the Instance row AND in-memory.
        key = instance_service.INSTALL_COMPLETED_EMITTED_KEY
        assert key in row.metadata_
        assert key in instance.metadata_

    @pytest.mark.asyncio
    async def test_sent_exactly_once_across_consecutive_checks(self):
        instance = _make_instance(metadata_={})
        row = SimpleNamespace(metadata_={})
        db = _mock_db_with_row(row)
        mock_client = _mock_success_client()

        with (
            patch.object(
                instance_service.httpx, "AsyncClient", return_value=mock_client
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                side_effect=lambda: iter([db]),
            ),
        ):
            await send_version_check(instance)
            await send_version_check(instance)

        first_payload = mock_client.post.call_args_list[0].kwargs["json"]
        second_payload = mock_client.post.call_args_list[1].kwargs["json"]
        assert first_payload["metadata"]["install_completed"] is True
        assert "install_completed" not in second_payload["metadata"]

    @pytest.mark.asyncio
    async def test_not_marked_emitted_when_post_fails(self):
        """A failed delivery must retry the marker on the next check-in."""
        instance = _make_instance(metadata_={})
        mock_response = MagicMock()
        mock_response.status_code = 503
        mock_response.text = "unavailable"
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = None

        with patch.object(
            instance_service.httpx, "AsyncClient", return_value=mock_client
        ):
            assert await send_version_check(instance) is False

        payload = mock_client.post.call_args.kwargs["json"]
        assert payload["metadata"]["install_completed"] is True
        # Not emitted: the flag must not persist on failure.
        assert instance_service.INSTALL_COMPLETED_EMITTED_KEY not in instance.metadata_

    def test_suppressed_when_telemetry_disabled(self, monkeypatch):
        monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
        instance = _make_instance(metadata_={})
        assert instance_service.should_emit_install_completed(instance) is False

    @pytest.mark.asyncio
    async def test_suppressed_when_hosted(self, monkeypatch):
        """Hosted preloop.ai must never report its own install as a funnel hit."""
        monkeypatch.setenv("PRELOOP_HOSTED", "1")
        instance = _make_instance(metadata_={})
        mock_client = _mock_success_client()

        with patch.object(
            instance_service.httpx, "AsyncClient", return_value=mock_client
        ):
            await send_version_check(instance)

        payload = mock_client.post.call_args.kwargs["json"]
        assert "install_completed" not in payload["metadata"]
        assert instance_service.INSTALL_COMPLETED_EMITTED_KEY not in instance.metadata_

    @pytest.mark.asyncio
    async def test_installer_timestamps_included_when_stamped(self, monkeypatch):
        monkeypatch.setenv("PRELOOP_INSTALL_STARTED_AT", "2026-07-18T10:00:00Z")
        monkeypatch.setenv("PRELOOP_INSTALL_COMPLETED_AT", "2026-07-18T10:04:30Z")
        instance = _make_instance(metadata_={})
        row = SimpleNamespace(metadata_={})
        db = _mock_db_with_row(row)
        mock_client = _mock_success_client()

        with (
            patch.object(
                instance_service.httpx, "AsyncClient", return_value=mock_client
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                side_effect=lambda: iter([db]),
            ),
        ):
            await send_version_check(instance)

        metadata = mock_client.post.call_args.kwargs["json"]["metadata"]
        assert metadata["install_started_at"] == "2026-07-18T10:00:00Z"
        assert metadata["install_completed_at"] == "2026-07-18T10:04:30Z"

    @pytest.mark.asyncio
    async def test_installer_timestamps_never_synthesized(self):
        """No .env stamps -> no timestamp fields, not even empty ones."""
        instance = _make_instance(metadata_={})
        row = SimpleNamespace(metadata_={})
        db = _mock_db_with_row(row)
        mock_client = _mock_success_client()

        with (
            patch.object(
                instance_service.httpx, "AsyncClient", return_value=mock_client
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                side_effect=lambda: iter([db]),
            ),
        ):
            await send_version_check(instance)

        metadata = mock_client.post.call_args.kwargs["json"]["metadata"]
        assert "install_started_at" not in metadata
        assert "install_completed_at" not in metadata


# --- version comparison ----------------------------------------------------


class TestIsNewerVersion:
    @pytest.mark.parametrize(
        ("candidate", "current", "expected"),
        [
            ("1.0.2", "1.1.0-rc.1", False),
            ("1.1.0-rc.1", "1.0.2", True),
            ("1.1.0", "1.1.0-rc.1", True),
            ("1.1.0-rc.1", "1.1.0", False),
            ("1.1.0-rc.10", "1.1.0-rc.2", True),
            ("1.1.0rc1", "1.1.0-rc.1", False),
            ("1.1.0+build.2", "1.1.0", False),
        ],
    )
    def test_release_candidate_ordering(
        self, candidate: str, current: str, expected: bool
    ) -> None:
        """RCs upgrade to stable without suggesting a downgrade or false update."""
        assert instance_service.is_newer_version(candidate, current) is expected

    def test_strictly_newer(self):
        assert instance_service.is_newer_version("1.0.0", "0.11.1") is True
        assert instance_service.is_newer_version("0.11.2", "0.11.1") is True

    def test_equal_is_not_newer(self):
        assert instance_service.is_newer_version("0.11.1", "0.11.1") is False

    def test_older_is_not_newer(self):
        assert instance_service.is_newer_version("0.10.0", "0.11.1") is False

    def test_v_prefix_and_padding(self):
        assert instance_service.is_newer_version("v1.0", "0.11.1") is True
        assert instance_service.is_newer_version("1.0", "1.0.0") is False

    def test_unparseable_candidate_is_not_newer(self):
        assert instance_service.is_newer_version("banana", "0.11.1") is False
        assert instance_service.is_newer_version("", "0.11.1") is False
        assert instance_service.is_newer_version(None, "0.11.1") is False

    def test_prerelease_suffix_ignored(self):
        assert instance_service.is_newer_version("1.0.0-rc1", "0.11.1") is True


# --- hosted kill switch -----------------------------------------------------


class TestHostedInstance:
    @pytest.mark.parametrize("value", ["true", "1", "yes", "TRUE"])
    def test_hosted_env_truthy(self, monkeypatch, value):
        monkeypatch.setenv("PRELOOP_HOSTED", value)
        assert instance_service.is_hosted_instance() is True

    def test_not_hosted_by_default(self):
        assert instance_service.is_hosted_instance() is False

    def test_status_empty_when_hosted(self, monkeypatch):
        """Hosted preloop.ai must never report an update to its own console."""
        monkeypatch.setenv("PRELOOP_HOSTED", "1")
        status = instance_service.get_local_update_status()
        assert status["update_available"] is False
        assert status["latest_version"] is None

    def test_persist_skipped_when_hosted(self, monkeypatch):
        monkeypatch.setenv("PRELOOP_HOSTED", "1")
        with patch(
            "preloop.models.db.session.get_db_session",
            side_effect=AssertionError("must not touch the DB when hosted"),
        ):
            instance_service._persist_version_check_result(
                {"update_available": True, "current_version": "99.0.0"}
            )


# --- update status recompute ------------------------------------------------


def _mock_db_with_row(row):
    db = MagicMock()
    db.query.return_value.first.return_value = row
    return db


class TestGetLocalUpdateStatus:
    def _status_with_persisted(self, monkeypatch, version_check):
        row = SimpleNamespace(metadata_={"version_check": version_check})
        db = _mock_db_with_row(row)
        with patch(
            "preloop.models.db.session.get_db_session",
            return_value=iter([db]),
        ):
            return instance_service.get_local_update_status()

    def test_recomputes_stale_persisted_boolean(self, monkeypatch):
        """A persisted update_available=True with a non-newer latest is healed."""
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "1.0.0")
        status = self._status_with_persisted(
            monkeypatch,
            {"update_available": True, "latest_version": "1.0.0"},
        )
        assert status["update_available"] is False

    def test_reports_update_for_strictly_newer(self, monkeypatch):
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "0.11.1")
        status = self._status_with_persisted(
            monkeypatch,
            {"update_available": True, "latest_version": "0.12.0"},
        )
        assert status["update_available"] is True
        assert status["latest_version"] == "0.12.0"

    def test_unparseable_latest_is_not_an_update(self, monkeypatch):
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "0.11.1")
        status = self._status_with_persisted(
            monkeypatch,
            {"update_available": True, "latest_version": "not-a-version"},
        )
        assert status["update_available"] is False


class TestPersistVersionCheckResult:
    def test_does_not_persist_update_for_non_newer_version(self, monkeypatch):
        """Self-heal: current_version <= SERVER_VERSION is never an update."""
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "1.0.0")
        row = SimpleNamespace(metadata_={})
        db = _mock_db_with_row(row)
        with patch(
            "preloop.models.db.session.get_db_session",
            return_value=iter([db]),
        ):
            instance_service._persist_version_check_result(
                {"update_available": True, "current_version": "1.0.0"}
            )
        assert row.metadata_["version_check"]["update_available"] is False
        assert row.metadata_["version_check"]["latest_version"] == "1.0.0"

    def test_persists_update_for_newer_version(self, monkeypatch):
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "0.11.1")
        row = SimpleNamespace(metadata_={})
        db = _mock_db_with_row(row)
        with patch(
            "preloop.models.db.session.get_db_session",
            return_value=iter([db]),
        ):
            instance_service._persist_version_check_result(
                {"update_available": True, "current_version": "0.12.0"}
            )
        assert row.metadata_["version_check"]["update_available"] is True


# --- stop_version_checker --------------------------------------------------


def test_stop_version_checker_noop_when_not_running():
    instance_service._version_check_task = None
    # Should not raise when there is no running task.
    stop_version_checker()
    assert instance_service._version_check_task is None


def test_stop_version_checker_cancels_running_task():
    fake_task = MagicMock()
    instance_service._version_check_task = fake_task
    stop_version_checker()
    fake_task.cancel.assert_called_once()
    assert instance_service._version_check_task is None


# --- get_or_create_instance ------------------------------------------------


def test_get_or_create_instance_returns_none_on_db_failure():
    # When the DB session factory raises, the service must swallow and return None.
    with patch(
        "preloop.models.db.session.get_db_session",
        side_effect=RuntimeError("no db"),
    ):
        result = instance_service.get_or_create_instance()
    assert result is None


@pytest.mark.parametrize("enterprise,expected", [(True, "enterprise"), (False, "oss")])
def test_hosted_registration_preserves_tracker_edition(
    monkeypatch: pytest.MonkeyPatch, enterprise: bool, expected: str
) -> None:
    """Hosted UI edition does not expand the registration payload contract."""
    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    db = MagicMock()
    db.query.return_value.first.return_value = None
    with (
        patch("preloop.models.db.session.get_db_session", return_value=iter([db])),
        patch.object(instance_service, "_is_enterprise", return_value=enterprise),
    ):
        instance = instance_service.get_or_create_instance()
    assert instance is not None
    assert instance.edition == expected
    assert instance_service.instance_edition() == "cloud"
    db.add.assert_called_once_with(instance)


# --- CI marker ----------------------------------------------------------------


class TestCiMarker:
    def test_not_ci_by_default(self):
        assert instance_service.is_ci_environment() is False

    @pytest.mark.parametrize("value", ["true", "1", "TRUE", " yes "])
    def test_ci_flag_truthy(self, monkeypatch, value):
        monkeypatch.setenv("CI", value)
        assert instance_service.is_ci_environment() is True

    @pytest.mark.parametrize("value", ["false", "0", ""])
    def test_ci_flag_falsy(self, monkeypatch, value):
        monkeypatch.setenv("CI", value)
        assert instance_service.is_ci_environment() is False

    @pytest.mark.parametrize(
        "name", ["GITHUB_ACTIONS", "GITLAB_CI", "JENKINS_URL", "TF_BUILD"]
    )
    def test_vendor_variable(self, monkeypatch, name):
        monkeypatch.setenv(name, "x")
        assert instance_service.is_ci_environment() is True

    @pytest.mark.asyncio
    async def test_payload_carries_ci_marker_in_ci(self, monkeypatch):
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        instance = _make_instance(
            metadata_={instance_service.INSTALL_COMPLETED_EMITTED_KEY: "x"}
        )
        mock_client = _mock_success_client()
        with patch.object(
            instance_service.httpx, "AsyncClient", return_value=mock_client
        ):
            assert await send_version_check(instance) is True
        payload = mock_client.post.call_args.kwargs["json"]
        assert payload["metadata"]["ci"] is True
        # Sent per check-in, never persisted on the local instance.
        assert "ci" not in instance.metadata_

    @pytest.mark.asyncio
    async def test_payload_has_no_ci_marker_outside_ci(self):
        instance = _make_instance(
            metadata_={instance_service.INSTALL_COMPLETED_EMITTED_KEY: "x"}
        )
        mock_client = _mock_success_client()
        with patch.object(
            instance_service.httpx, "AsyncClient", return_value=mock_client
        ):
            await send_version_check(instance)
        assert "ci" not in mock_client.post.call_args.kwargs["json"]["metadata"]


# --- exact request bodies -----------------------------------------------------

CHECK = {
    "latest_version": "1.1.0",
    "update_available": False,
    "update_url": None,
    "changelog_url": None,
    "checked_at": "2026-01-02T00:00:00+00:00",
}


class TestExactBody:
    """The whole body, so that a new field cannot leave unnoticed."""

    async def _body(self, instance: SimpleNamespace) -> dict:
        client = _mock_success_client()
        db = _mock_db_with_row(SimpleNamespace(metadata_={}))
        with (
            patch.object(instance_service.httpx, "AsyncClient", return_value=client),
            patch(
                "preloop.models.db.session.get_db_session",
                side_effect=lambda: iter([db]),
            ),
        ):
            assert await send_version_check(instance) is True
        return client.post.call_args.kwargs["json"]

    @pytest.mark.asyncio
    async def test_oss(self) -> None:
        instance = _make_instance(
            metadata_={
                "version_check": CHECK,
                instance_service.INSTALL_COMPLETED_EMITTED_KEY: "2026-01-01",
            }
        )
        assert await self._body(instance) == {
            "instance_uuid": str(instance.instance_uuid),
            "version": "1.2.3",
            "edition": "oss",
            "metadata": {
                "version_check": CHECK,
                "install_completed_emitted_at": "2026-01-01",
            },
        }

    @pytest.mark.asyncio
    async def test_enterprise_adds_only_the_product_version(self, monkeypatch) -> None:
        monkeypatch.setattr(instance_service, "PRODUCT_VERSION", "1.1.0-rc.6")
        monkeypatch.setenv("PRELOOP_INSTALL_STARTED_AT", "2026-01-01T10:00:00Z")
        monkeypatch.setenv("PRELOOP_INSTALL_COMPLETED_AT", "2026-01-01T10:05:00Z")
        monkeypatch.setenv("CI", "true")
        instance = _make_instance(edition="enterprise", metadata_=None)
        assert await self._body(instance) == {
            "instance_uuid": str(instance.instance_uuid),
            "version": "1.2.3",
            "product_version": "1.1.0-rc.6",
            "edition": "enterprise",
            "metadata": {
                "install_completed": True,
                "install_started_at": "2026-01-01T10:00:00Z",
                "install_completed_at": "2026-01-01T10:05:00Z",
                "ci": True,
            },
        }

    @pytest.mark.asyncio
    async def test_other_stored_metadata_stays_here(self) -> None:
        """The column is shared, so only named keys may leave."""
        instance = _make_instance(
            metadata_={
                "owner": "ada@example.com",
                "ci": "stored",
                "install_completed": "stored",
                "version_check": {**CHECK, "repository": "acme/secret"},
                instance_service.INSTALL_COMPLETED_EMITTED_KEY: "2026-01-01",
            }
        )
        body = await self._body(instance)
        assert body["metadata"] == {
            "version_check": CHECK,
            "install_completed_emitted_at": "2026-01-01",
        }


class TestEnterpriseUpdate:
    """Enterprise compares with its own release line, never with the core."""

    @pytest.mark.parametrize(
        ("latest", "running", "offered"),
        [
            ("1.1.0-rc.7", "1.1.0-rc.6", True),
            ("1.1.0-rc.10", "1.1.0-rc.9", True),
            ("1.1.0-rc.6", "1.1.0-rc.6", False),
            ("1.1.0", "1.1.0-rc.6", True),
            ("1.2.0-rc.1", "1.1.0", False),
            ("1.1.1", "1.1.0", True),
            (None, "1.1.0-rc.6", False),
        ],
    )
    def test_offer(self, monkeypatch, latest, running, offered) -> None:
        monkeypatch.setattr(instance_service, "_is_enterprise", lambda: True)
        monkeypatch.setattr(instance_service, "PRODUCT_VERSION", running)
        # The core is ahead of every release named here.
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "9.0.0")
        row = SimpleNamespace(metadata_={})
        with patch(
            "preloop.models.db.session.get_db_session",
            side_effect=lambda: iter([_mock_db_with_row(row)]),
        ):
            instance_service._persist_version_check_result(
                {"update_available": True, "current_version": latest}
            )
            status = instance_service.get_local_update_status()
        assert row.metadata_["version_check"]["update_available"] is offered
        assert status["update_available"] is offered
        assert instance_service.installed_version() == running

    def test_oss_final_is_still_offered_a_prerelease(self, monkeypatch) -> None:
        monkeypatch.setattr(instance_service, "_is_enterprise", lambda: False)
        monkeypatch.setattr(instance_service, "SERVER_VERSION", "1.1.0")
        assert instance_service.is_offered_update("1.2.0-rc.1") is True
        assert instance_service.installed_version() == "1.1.0"


def test_a_database_moved_to_enterprise_reports_enterprise(monkeypatch) -> None:
    monkeypatch.setattr(instance_service, "_is_enterprise", lambda: True)
    row = _make_instance(version=instance_service.SERVER_VERSION, edition="oss")
    with patch(
        "preloop.models.db.session.get_db_session",
        return_value=iter([_mock_db_with_row(row)]),
    ):
        assert instance_service.get_or_create_instance() is row
    assert row.edition == "enterprise"

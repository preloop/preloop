"""Instance installer defaults and explicit overrides at the public download routes."""

import os
import re
import shutil
import subprocess
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from preloop.config import SERVER_VERSION, settings
from preloop.models.crud import crud_audit_log


@pytest.mark.parametrize("path", ["cli", "cli.ps1", "oss"])
def test_instance_installer_default(
    client: TestClient, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resolve the served script's actual default and its environment override."""
    monkeypatch.setattr(
        "preloop.api.endpoints.version.cli_release_version", AsyncMock(return_value="")
    )
    contract = client.get("/api/v1/version").json()
    response = client.get(f"/install/{path}", follow_redirects=False)
    assert response.status_code == 200
    # 1.0.0 and newer are accepted, with no maximum. Installers default
    # to this instance's version.
    assert contract["min_client_version"] == "1.0.0"
    assert contract["max_client_version"] == ""
    target = contract["server_version"]
    content = response.text
    if path.endswith(".ps1"):
        line = next(
            line for line in content.splitlines() if line.startswith("$version = ")
        )
        assert f"{{ '{target}' }} else {{ $env:PRELOOP_VERSION" in line
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            return
        command = [powershell, "-NoProfile", "-Command", line + "\n$version"]
    else:
        defaults = [
            line for line in content.splitlines() if line.startswith("PRELOOP_")
        ]
        resolver = re.search(r"^resolve_version\(\) \{.*?^\}", content, re.M | re.S)
        assert resolver
        command = ["sh", "-ec", "\n".join([*defaults, resolver[0], "resolve_version"])]
    for override, expected in (("", target), ("v1.0.2", "1.0.2")):
        result = subprocess.run(
            command,
            env={
                **os.environ,
                "PRELOOP_DEFAULT_VERSION": "",
                "PRELOOP_VERSION": override,
                "PRELOOP_DISABLE_TELEMETRY": "true",
            },
            check=True,
            text=True,
            capture_output=True,
        )
        assert result.stdout.strip() == expected


def test_cli_installer_carries_instance_to_a_fresh_shell(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The downloaded script carries the public origin even without an export."""
    monkeypatch.delenv("PRELOOP_URL", raising=False)
    response = client.get("/install/cli", headers={"host": "example.com:8443"})
    assert response.status_code == 200
    assert "installer_instance_url=http://example.com:8443\n" in response.text
    monkeypatch.setenv("PRELOOP_URL", "https://example.com/service/")
    assert (
        "installer_instance_url=https://example.com/service\n"
        in client.get("/install/cli").text
    )
    monkeypatch.setenv("PRELOOP_URL", "https://user:secret@example.com")
    assert client.get("/install/cli").status_code == 400


def test_instance_cli_route_stays_pinned_to_its_instance(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Older consoles, CLIs and docs links still get the instance's own CLI.

    The console now prints the preloop.ai installer with PRELOOP_URL, but the
    instance routes stay. The stamped origin sits above the version lookup,
    so a script served by an instance never asks that instance again and
    keeps the instance's pinned default.
    """
    monkeypatch.delenv("PRELOOP_URL", raising=False)
    script = client.get("/install/cli", headers={"host": "example.com"}).text
    stamp = script.index("installer_instance_url=http://example.com\n")
    pin = script.index(
        f'PRELOOP_DEFAULT_VERSION="${{PRELOOP_DEFAULT_VERSION:-{SERVER_VERSION}}}"'
    )
    lookup = script.index('accepted_version="$(instance_client_version')
    assert pin < lookup and stamp < lookup
    assert '"$target_url_for_version" != "${installer_instance_url%/}"' in script
    windows = client.get("/install/cli.ps1")
    assert windows.status_code == 200
    assert f"{{ '{SERVER_VERSION}' }} else" in windows.text


def test_explicit_installer_release_redirect(client: TestClient) -> None:
    """Keep versioned links targeting their original published installer."""
    response = client.get("/install/cli?version=1.0.2", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"].endswith("/download/v1.0.2/install-cli.sh")
    response = client.get(
        "/install/cli", params={"version": "1.0.2+build"}, follow_redirects=False
    )
    assert response.headers["location"] == (
        "https://github.com/preloop/preloop/releases/download/v1.0.2%2Bbuild/install-cli.sh"
    )
    for invalid in ("invalid", "1.2.3-" + "a" * 250):
        assert (
            client.get("/install/cli", params={"version": invalid}).status_code == 400
        )


@pytest.mark.parametrize("version", ["", "1.0.2"])
def test_installer_audit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    """Preserve default and pinned download attribution for the optional audit."""
    account = "00000000-0000-4000-8000-000000000001"
    monkeypatch.setattr(settings, "installer_audit_account_id", account)
    record = Mock()
    monkeypatch.setattr(crud_audit_log, "log_action", record)
    response = client.get(
        "/install/cli",
        params={"source": "docs", "version": version},
        follow_redirects=False,
    )
    assert response.status_code == (302 if version else 200)
    record.assert_called_once()
    event = record.call_args.kwargs
    assert event["account_id"] == account
    assert event["action"] == "installer_download"
    assert event["resource_type"] == "installer_script"
    assert event["resource_id"] == "cli"
    assert event["details"]["path"] == "/install/cli"
    assert event["details"]["source"] == "docs"
    assert event["details"]["requested_version"] == (version or None)


def test_installer_survives_audit_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed audit write still delivers the installer."""
    monkeypatch.setattr(settings, "installer_audit_account_id", "synthetic-account")
    record = Mock(side_effect=SQLAlchemyError("audit unavailable"))
    monkeypatch.setattr(crud_audit_log, "log_action", record)
    response = client.get("/install/cli")
    record.assert_called_once()
    assert response.status_code == 200
    assert response.text.startswith("#!")

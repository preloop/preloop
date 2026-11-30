"""Instance installer defaults and explicit overrides at the public download routes."""

import os
import re
import shutil
import subprocess
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient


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
    target = contract["max_client_version"]
    assert target == contract["server_version"]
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

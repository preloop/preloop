"""The CLI manifest an instance pins (#2867): public and device routes.

Cards: protects / fails_when / no_claim.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from preloop.services import cli_manifest
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    _claim,
    _claim_body,
    account_admin,
    org,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/claude_org_plugin"
PUBLIC = "/install/cli-manifest.json"
DEVICE = "/api/v1/claude-org/devices/cli-manifest"


def _example() -> dict[str, Any]:
    doc = json.loads((FIXTURE / "cli_manifest.json").read_text())
    doc.pop("_comment")
    return doc


@pytest.fixture
def bundled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the bundled manifest path at a temporary file (absent at first)."""
    path = tmp_path / "cli-manifest.json"
    monkeypatch.delenv(cli_manifest.OVERRIDE_ENV, raising=False)
    monkeypatch.setattr(cli_manifest, "_bundled_path", lambda: path)
    return path


@pytest.fixture
def device_auth(client: TestClient, org: dict) -> dict[str, str]:  # noqa: F811
    """Authorization header of a claimed device."""
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_routes_serve_the_bundled_manifest(
    client: TestClient, bundled: Path, device_auth: dict[str, str]
) -> None:
    """protects=a build with the rendered file serves it unchanged at the
    public route and to a device token (criterion 9); fails_when=either route
    differs from the file or misses; no_claim=the file is the synthetic
    fixture, not one rendered from a real release."""
    bundled.write_text(json.dumps(_example()))
    public = client.get(PUBLIC)
    assert public.status_code == 200
    assert public.json() == _example()
    assert public.headers["cache-control"] == "no-cache"
    device = client.get(DEVICE, headers=device_auth)
    assert device.status_code == 200
    assert device.json() == _example()


def test_routes_404_without_the_file(
    client: TestClient, bundled: Path, device_auth: dict[str, str]
) -> None:
    """protects=a development build without the file answers 404 on both
    routes, which the starter turns into failed: no_manifest (criterion 9);
    fails_when=either route invents a manifest or errors with 5xx;
    no_claim=none beyond protects."""
    assert client.get(PUBLIC).status_code == 404
    response = client.get(DEVICE, headers=device_auth)
    assert response.status_code == 404
    assert response.json()["detail"] == {"code": "no_manifest"}


def test_device_route_needs_a_device_token(
    client: TestClient,
    bundled: Path,
    org: dict,  # noqa: F811
) -> None:
    """protects=the device route is reached only with a device token; the
    org enrollment key and no credential are refused; fails_when=either gets
    the manifest; no_claim=the public route serves the same bytes by design."""
    bundled.write_text(json.dumps(_example()))
    assert client.get(DEVICE).status_code == 401
    enrollment = {"Authorization": f"Bearer {org['key']}"}
    assert client.get(DEVICE, headers=enrollment).status_code in (401, 403)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["assets"].pop("windows-arm64"),
        lambda d: d["assets"]["linux-amd64"].update(sha256="A" * 64),
        lambda d: d["assets"]["linux-amd64"].update(sha256="0" * 63),
        lambda d: d["assets"]["darwin-arm64"].update(url="http://example.com/x"),
        lambda d: d["assets"]["darwin-arm64"].update(size=0),
        lambda d: d.update(schema="preloop.cli-manifest.v2"),
        lambda d: d.update(extra=1),
        lambda d: d["assets"]["darwin-arm64"].update(signature={"kind": "gpg"}),
    ],
    ids=[
        "missing_asset",
        "upper_hex",
        "short_hash",
        "plain_http",
        "zero_size",
        "schema",
        "unknown_field",
        "bad_signature",
    ],
)
def test_invalid_manifest_is_never_served(
    client: TestClient,
    bundled: Path,
    mutate: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects=a manifest that does not validate is not served and the
    reason is logged; fails_when=a short hash, a missing platform, a plain
    http URL or an unknown signature kind reaches a device; no_claim=none
    beyond protects."""
    doc = _example()
    mutate(doc)
    bundled.write_text(json.dumps(doc))
    with caplog.at_level(logging.ERROR, logger="preloop.services.cli_manifest"):
        assert client.get(PUBLIC).status_code == 404
    assert "CLI manifest rejected" in caplog.text


def test_operator_override_file(
    client: TestClient,
    bundled: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=PRELOOP_CLI_MANIFEST_FILE pins another CLI (a hotfix) without
    an instance release and wins over the bundled file; fails_when=the bundled
    file is served; no_claim=none beyond protects."""
    bundled.write_text(json.dumps(_example()))
    hotfix = _example()
    hotfix["version"] = hotfix["min_version"] = "1.1.1"
    override = tmp_path / "override.json"
    override.write_text(json.dumps(hotfix))
    monkeypatch.setenv(cli_manifest.OVERRIDE_ENV, str(override))
    assert client.get(PUBLIC).json()["version"] == "1.1.1"


def test_signature_field_is_accepted() -> None:
    """protects=the optional per-asset signature object validates for both
    platform kinds; fails_when=a manifest with signatures is rejected;
    no_claim=no release carries signatures yet (#1343)."""
    doc = _example()
    doc["assets"]["darwin-arm64"]["signature"] = {
        "kind": "apple-notarized",
        "identity": "ABCDE12345",
    }
    doc["assets"]["windows-amd64"]["signature"] = {
        "kind": "authenticode",
        "identity": "CN=Example Signer",
    }
    assert cli_manifest.validate(doc) is doc

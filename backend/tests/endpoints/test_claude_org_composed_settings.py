"""The composed managed settings endpoint (issue #2868), through the real app.

Every test names its card: ``protects`` (the observable), ``fails_when`` (the
wrong result it rejects) and ``no_claim`` (what green does not prove).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.schemas.extension_policy import EnforcementOptions, PolicyUpdate
from tests.endpoints import claude_org_device_support as device_fixtures
from tests.endpoints.claude_org_device_support import (
    API,
    _claim,
    _claim_body,
)
from tests.endpoints.test_claude_org_plugin_reports import (
    REPORT,
    _decide,
    _ext,
    _report,
)


account_admin = device_fixtures.account_admin
org = device_fixtures.org


def _settings(client: TestClient, org_id: str, **flags: bool) -> dict[str, Any]:
    query = "&".join(f"{k}={str(v).lower()}" for k, v in flags.items())
    response = client.get(f"{API}/{org_id}/managed-settings?{query}")
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _patch(client: TestClient, org_id: str, **fields: Any) -> dict[str, Any]:
    response = client.patch(f"{API}/{org_id}", json=fields)
    assert response.status_code == 200, response.text
    return response.json()


def _block_plugins(db: Session, user: models.User) -> None:
    row = policies.get(db, account_id=user.account_id, agent_kind="claude_code")
    policies.upsert(
        db,
        account_id=user.account_id,
        agent_kind="claude_code",
        payload=PolicyUpdate(
            marketplaces=[], options=EnforcementOptions(block_unapproved_plugins=True)
        ),
        expected_revision=row.revision if row else 0,
        user_id=user.id,
    )
    db.commit()


@pytest.mark.parametrize(
    ("flags", "keys"),
    [
        ({}, {"managedMcpServers"}),
        ({"routing": True}, {"managedMcpServers", "env"}),
        (
            {"discovery": True},
            {
                "managedMcpServers",
                "extraKnownMarketplaces",
                "enabledPlugins",
                "pluginConfigs",
                "hooks",
                "env",
            },
        ),
        ({"tools": False, "routing": True}, {"env"}),
    ],
    ids=["default", "routing", "discovery", "routing-only"],
)
def test_flags_select_sections(
    client: TestClient, org: dict, flags: dict[str, bool], keys: set[str]
) -> None:
    """protects=each query flag adds or removes its section's keys, tools on
    by default, and the response keeps the old fields;
    fails_when=a flag is ignored, the default drops tools, or an old console
    loses tool_governance_settings, managed_settings or hooks_block;
    no_claim=the frontend's use of the flags (component tests)."""
    body = _settings(client, org["id"], **flags)
    assert set(body["composed_settings"]) == keys
    assert {"tool_governance_settings", "managed_settings", "hooks_block"} <= set(body)
    assert body["revision"].startswith("sha256:")


def test_block_carries_the_key_and_the_saved_sections(
    client: TestClient, org: dict
) -> None:
    """protects=the block holds the real enrollment key the PATCH minted, and
    omitted flags follow the sections the admin saved;
    fails_when=the key is masked or missing server-side, or saved sections are
    ignored;
    no_claim=the console's masking (component tests)."""
    _patch(client, org["id"], block_sections=["tools", "discovery"])
    body = _settings(client, org["id"])
    options = body["composed_settings"]["pluginConfigs"]["preloop@preloop"]["options"]
    assert body["composed_settings"]["env"]["PRELOOP_ORG_ENROLL"] == org["key"]
    # The key's only copy: no hook command or plugin option repeats it.
    assert json.dumps(body["composed_settings"]).count(org["key"]) == 1
    assert options["rev"] == body["revision"]
    assert body["enrollment_key_created_at"] is not None
    assert body["warnings"] == []


def test_rotation_and_revocation_change_the_block(
    client: TestClient, org: dict
) -> None:
    """protects=criterion 9: after rotate the block carries the new key and a
    new revision; after revoke it carries no key and warns;
    fails_when=the block keeps a replaced or revoked key;
    no_claim=the 7-day grace of the replaced key (C2 tests)."""
    before = _settings(client, org["id"], discovery=True)
    rotated = client.post(f"{API}/{org['id']}/enrollment-key/rotate").json()
    after = _settings(client, org["id"], discovery=True)
    env = after["composed_settings"]["env"]
    assert env["PRELOOP_ORG_ENROLL"] == rotated["enrollment_key"] != org["key"]
    assert after["revision"] != before["revision"]
    assert client.post(f"{API}/{org['id']}/enrollment-key/revoke").status_code == 200
    revoked = _settings(client, org["id"], discovery=True)
    assert revoked["composed_settings"]["env"]["PRELOOP_ORG_ENROLL"] == ""
    assert revoked["enrollment_key_created_at"] is None
    assert any("Rotate the key" in w for w in revoked["warnings"])


def test_seats_on_revision_and_report_block(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=criterion 7 server side: a device reporting an older rev
    counts as older; after it reports the copied revision it counts as
    current, and the plugin report's block.current_rev is the copied one;
    an approval change with the overlay on makes the device older again;
    fails_when=counts ignore policy_revision or the report compares against
    a different revision than the block carries;
    no_claim=the banner's rendering (component tests)."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    auth = {"Authorization": f"Bearer {claimed['token']}"}
    _block_plugins(db_session, test_user)
    _patch(client, org["id"], block_sections=["discovery", "overlay", "tools"])
    first = _settings(client, org["id"])
    assert first["seats_on_revision"] == {"current": 0, "older": 0, "unknown": 1}
    _patch(client, org["id"], block_copied_revision=first["revision"])
    old = _report([], rev="sha256:" + "0" * 64)
    response = client.post(REPORT, json=old, headers=auth).json()
    assert response["block"] == {"current_rev": first["revision"], "stale": True}
    assert _settings(client, org["id"])["seats_on_revision"]["older"] == 1
    client.post(REPORT, json=_report([], rev=first["revision"]), headers=auth)
    assert _settings(client, org["id"])["seats_on_revision"] == {
        "current": 1,
        "older": 0,
        "unknown": 0,
    }
    _decide(db_session, test_user, "plugin", "formatter@example-market", "unapproved")
    changed = _settings(client, org["id"])
    assert changed["revision"] != first["revision"]
    assert (
        changed["composed_settings"]["enabledPlugins"]["formatter@example-market"]
        is False
    )
    assert changed["seats_on_revision"]["older"] == 1
    assert changed["block_copied_revision"] == first["revision"]
    result = client.post(REPORT, json=_report([], rev=first["revision"]), headers=auth)
    assert result.json()["block"] == {"current_rev": changed["revision"], "stale": True}


def test_patch_rejects_unknown_sections(client: TestClient, org: dict) -> None:
    """protects=only known sections and sha256 revisions are stored;
    fails_when=arbitrary strings reach the connection row;
    no_claim=none beyond protects."""
    bad = client.patch(f"{API}/{org['id']}", json={"block_sections": ["traces"]})
    assert bad.status_code == 422
    bad = client.patch(f"{API}/{org['id']}", json={"block_copied_revision": "x"})
    assert bad.status_code == 422


def _ingest_keys(db: Session, user: models.User, connection_id: str) -> list[Any]:
    from preloop.models.crud import crud_api_key

    return crud_api_key.list_active_by_context_value(
        db,
        account_id=user.account_id,
        context_key="claude_org_connection_id",
        value=connection_id,
        scopes=["telemetry:ingest"],
    )


def test_telemetry_section_mints_a_bound_ingest_key(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=saving the telemetry section mints one telemetry:ingest key
    bound to the connection and the block carries it with the receiver URL;
    the tool details switch drops OTEL_LOG_TOOL_DETAILS; saving again mints
    nothing new; fails_when=no key, a second key, an unbound key, or the
    switch is ignored; no_claim=the console wording (frontend tests)."""
    saved = _patch(client, org["id"], block_sections=["tools", "telemetry"])
    assert saved["block_sections"] == ["telemetry", "tools"]
    assert saved["telemetry_tool_details"] is True
    keys = _ingest_keys(db_session, test_user, org["id"])
    assert len(keys) == 1
    env = _settings(client, org["id"])["composed_settings"]["env"]
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"].endswith("/api/v1/telemetry/otlp")
    token = env["OTEL_EXPORTER_OTLP_HEADERS"].removeprefix("Authorization=Bearer ")
    from preloop.models.crud import crud_api_key

    assert crud_api_key.get_by_key(db_session, key=token).id == keys[0].id
    assert env["OTEL_LOG_TOOL_DETAILS"] == "1"
    _patch(client, org["id"], telemetry_tool_details=False)
    assert len(_ingest_keys(db_session, test_user, org["id"])) == 1
    env = _settings(client, org["id"])["composed_settings"]["env"]
    assert "OTEL_LOG_TOOL_DETAILS" not in env


def test_rotation_and_revocation_cover_the_ingest_key(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=rotating the enrollment key rotates the ingest key too (old
    one gets the grace period, block carries the new one) and revoking kills
    both; fails_when=the ingest key survives a revoke or the block keeps the
    old key after a rotation; no_claim=seats picking up the new block."""
    _patch(client, org["id"], block_sections=["telemetry"])
    first = _settings(client, org["id"])["composed_settings"]["env"]
    rotated = client.post(f"{API}/{org['id']}/enrollment-key/rotate")
    assert rotated.status_code == 200, rotated.text
    keys = _ingest_keys(db_session, test_user, org["id"])
    assert len(keys) == 2
    assert sorted(key.expires_at is None for key in keys) == [False, True]
    second = _settings(client, org["id"])["composed_settings"]["env"]
    assert second["OTEL_EXPORTER_OTLP_HEADERS"] != first["OTEL_EXPORTER_OTLP_HEADERS"]
    revoked = client.post(f"{API}/{org['id']}/enrollment-key/revoke")
    assert revoked.status_code == 200
    db_session.expire_all()
    assert _ingest_keys(db_session, test_user, org["id"]) == []
    result = _settings(client, org["id"])
    assert "env" not in result["composed_settings"]
    assert any("telemetry ingest key" in w for w in result["warnings"])


def test_rotation_after_revoke_restores_the_ingest_key(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=after a revoke, rotating the enrollment key mints a new
    ingest key when the telemetry section is selected, as the no-key
    warning tells the admin; a connection without the section gets none;
    fails_when=the block stays without telemetry after the rotation, or a
    key is minted for a connection that never chose the section;
    no_claim=none beyond protects."""
    _patch(client, org["id"], block_sections=["telemetry"])
    assert client.post(f"{API}/{org['id']}/enrollment-key/revoke").status_code == 200
    rotated = client.post(f"{API}/{org['id']}/enrollment-key/rotate")
    assert rotated.status_code == 200, rotated.text
    db_session.expire_all()
    assert len(_ingest_keys(db_session, test_user, org["id"])) == 1
    result = _settings(client, org["id"])
    assert "OTEL_EXPORTER_OTLP_HEADERS" in result["composed_settings"]["env"]
    assert not any("telemetry ingest key" in w for w in result["warnings"])

    _patch(client, org["id"], block_sections=["tools"])
    assert client.post(f"{API}/{org['id']}/enrollment-key/revoke").status_code == 200
    assert client.post(f"{API}/{org['id']}/enrollment-key/rotate").status_code == 200
    db_session.expire_all()
    assert _ingest_keys(db_session, test_user, org["id"]) == []


def test_block_requires_account_admin(
    client: TestClient, org: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=only account admins can retrieve the key in the composed JSON;
    fails_when=an ordinary seat gets the enrollment key; no_claim=vendor roles."""
    monkeypatch.setattr(
        "preloop.api.auth.router._is_account_admin", lambda db, user: False
    )
    response = client.get(f"{API}/{org['id']}/managed-settings?discovery=true")
    assert response.status_code == 403
    assert org["key"] not in response.text


@pytest.mark.parametrize("verified", [False, True], ids=["claimed", "verified"])
def test_org_report_limits_file_delivery_evidence(
    client: TestClient, org: dict, verified: bool
) -> None:
    """protects=file-only deliveries lose current status for verified linked seats;
    fails_when=a plugin claim is treated as a CLI link or a linked report is ignored;
    no_claim=vendor precedence on the device."""
    from tests.test_extension_enforcement_delivery import URL, _unapprove

    fingerprint = "b" * 64
    # A plugin reference alone cannot establish that the CLI delivered to this seat.
    body = _claim_body(org["id"], plugin_device_ref=fingerprint)
    claim = _claim(client, org["key"], body).json()
    auth = {"Authorization": "Bearer " + claim["token"]}
    _unapprove(client, "plugin", "formatter@example-market")
    saved = client.put(
        URL,
        json={
            "options": {"deliver_to_devices": True, "block_unapproved_plugins": True}
        },
        headers={"If-Match": "0"},
    )
    assert saved.status_code == 200
    overlay = client.get(URL + "/device-overlay?platform=darwin").json()
    response = client.post(
        URL + "/deliveries",
        json={
            "workstation_fingerprint": fingerprint,
            "platform": "darwin",
            "state": "delivered",
            "policy_revision_hash": overlay["policy_revision_hash"],
        },
    )
    assert response.status_code == 200
    report = client.post(
        REPORT,
        json=_report([], rev="sha256:" + "1" * 64),
        headers=auth,
    )
    assert report.status_code == 200
    assert client.get(URL + "/deliveries").json()["delivered_current"] == 1
    if verified:
        result = client.post(f"{API}/{org['id']}/devices/{claim['device_id']}/verify")
        assert result.status_code == 200
    unlinked = client.get(URL + "/deliveries").json()
    assert unlinked["delivered_current"] == 1
    assert unlinked["organization_source_unverified"] == 0
    assert not unlinked["devices"][0]["organization_block_reported"]

    exchange = client.post(
        "/api/v1/claude-org/devices/bootstrap",
        json={
            "workstation_fingerprint": fingerprint,
            "user_ref": body["user_ref"],
            "cli_version": "1.1.0",
            "os": "darwin",
            "arch": "arm64",
        },
        headers=auth,
    )
    assert exchange.status_code == 200
    assert exchange.json()["runner_id"]
    label = client.put(
        f"/api/v1/agents/discovery-devices/{fingerprint}/label",
        json={"label": "Linked Mac"},
    )
    assert label.status_code == 200
    linked = client.get(f"{API}/{org['id']}/devices").json()["items"][0]
    assert linked["device_label"] == "Linked Mac"
    assert linked["workstation_fingerprint"] == fingerprint
    summary = client.get(URL + "/deliveries").json()
    assert summary["organization_source_unverified"] == int(verified)
    assert summary["delivered_current"] == int(not verified)
    assert summary["stale"] == 0
    assert summary["devices"][0]["organization_block_reported"] is verified


def test_migrated_hash_only_key_requires_explicit_rotation(
    client: TestClient, org: dict, db_session: Session
) -> None:
    """protects=opening an older deployment cannot silently rotate its existing key;
    fails_when=the preview mints a replacement or implies enrollment will work;
    no_claim=downstream plugin behavior."""
    from preloop.models.crud import crud_claude_org_connection

    connection = crud_claude_org_connection.get(db_session, id=org["id"])
    crud_claude_org_connection.store_enrollment_key(db_session, connection, None)
    db_session.commit()
    body = _settings(client, org["id"], discovery=True)
    assert body["enrollment_key_created_at"]
    assert body["composed_settings"]["env"]["PRELOOP_ORG_ENROLL"] == ""
    assert any("Rotate the key" in warning for warning in body["warnings"])
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 200


def test_device_page_uses_plugin_inventory_label(client: TestClient, org: dict) -> None:
    """protects=an admin can label a reporting plugin device before CLI enrollment;
    fails_when=its inventory label is missing or treated as a CLI workstation link;
    no_claim=vendor delivery on a physical device."""
    body = _claim_body(org["id"])
    claim = _claim(client, org["key"], body).json()
    report = client.post(
        REPORT,
        json=_report([_ext("skill", "formatter")]),
        headers={"Authorization": "Bearer " + claim["token"]},
    )
    assert report.status_code == 200
    label = client.put(
        f"/api/v1/agents/discovery-devices/{body['plugin_device_ref']}/label",
        json={"label": "Build Mac"},
    )
    assert label.status_code == 200
    page = client.get(f"{API}/{org['id']}/devices").json()
    assert page["bootstrap_counts"] == {"none": 1}
    assert page["items"][0]["device_label"] == "Build Mac"
    assert page["items"][0]["workstation_fingerprint"] is None


def test_local_setup_marker_requires_auto_discovery(
    client: TestClient, org: dict
) -> None:
    """protects=explicit opt-in; fails_when=offer enables setup; no_claim=CLI writes."""
    _patch(
        client,
        org["id"],
        block_sections=["discovery", "local_setup"],
        bootstrap_mode="auto",
    )
    settings = _settings(client, org["id"])["composed_settings"]
    assert settings["env"]["PRELOOP_ORG_LOCAL_SETUP"] == org["id"]
    _patch(client, org["id"], bootstrap_mode="offer")
    settings = _settings(client, org["id"])["composed_settings"]
    assert "PRELOOP_ORG_LOCAL_SETUP" not in settings["env"]

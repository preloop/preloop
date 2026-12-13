"""Reporting devices named from what the server holds, and who is behind them."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_discovered_extension,
    crud_discovery_device,
    crud_discovery_observation,
)
from preloop.schemas.agent_discovery import DiscoveryReportRequest
from tests.test_extension_inventory import NOW, REPORTS, extension, report

DEVICES = "/api/v1/agents/discovery-devices"
EXTENSIONS = "/api/v1/agents/discovery-extensions"
DECISIONS = "/api/v1/agents/extension-decisions"


def _report(
    db: Session,
    account_id: Any,
    source_ref: Any,
    fingerprint: str,
    extensions: list[dict[str, Any]],
) -> None:
    """Store one synthetic report from ``source_ref`` for one device."""
    payload = report(extensions)
    payload["workstation_fingerprint"] = fingerprint
    request = DiscoveryReportRequest.model_validate(payload)
    assert request.evidence is not None
    observation = crud_discovery_observation.record(
        db,
        account_id=account_id,
        workstation_fingerprint=fingerprint,
        source_ref=source_ref,
        evidence=request.evidence.model_dump(mode="json"),
        now=NOW,
    )
    crud_discovered_extension.upsert_from_report(
        db,
        account_id=account_id,
        workstation_fingerprint=fingerprint,
        evidence=request.evidence,
        observation_id=observation.id,
        now=NOW,
    )


def _candidate(
    db: Session, account_id: Any, fingerprint: str, **extra: Any
) -> models.DiscoveredAgentCandidate:
    row = models.DiscoveredAgentCandidate(
        id=uuid4(),
        account_id=account_id,
        workstation_fingerprint=fingerprint,
        agent_kind=extra.pop("agent_kind", "codex_cli"),
        config_path_hash=uuid4().hex * 2,
        os_family=extra.pop("os_family", "linux"),
        status=extra.pop("status", "new"),
        first_seen_at=(NOW - timedelta(days=2)).replace(tzinfo=None),
        last_seen_at=NOW.replace(tzinfo=None),
        **extra,
    )
    db.add(row)
    db.flush()
    return row


def test_device_named_by_label_then_runner_then_onboarding_host(
    db_session: Session, test_user: models.User
) -> None:
    """protects=a device reads as a name a person recognises, best source
    first; fails_when=a runner hostname or onboarding hostname that the server
    already holds is ignored, or a label does not win; no_claim=hostname
    collection on devices (none is added).
    """
    db, account = db_session, test_user.account_id
    a, b, c = "a" * 64, "b" * 64, "c" * 64
    agent = models.ManagedAgent(
        account_id=account,
        agent_kind="codex_cli",
        session_source_type="codex_cli",
        session_source_id="codex-1",
        display_name="Codex on build host",
        enrolled_via="runtime_session_token",
        owner_user_id=test_user.id,
        enrollment_hostname="build-host.example.com",
        lifecycle_state="active",
        lifecycle_updated_at=NOW.replace(tzinfo=None),
        last_seen_at=NOW.replace(tzinfo=None),
    )
    db.add(agent)
    db.flush()
    _candidate(db, account, a, status="onboarded", managed_agent_id=agent.id)
    _candidate(db, account, b, os_family="darwin")
    db.add(
        models.FlowRunner(
            account_id=account,
            registered_by_user_id=test_user.id,
            name="runner-b",
            hostname="laptop-b.example.com",
            token_hash=uuid4().hex,
            status="online",
            workstation_fingerprint=b,
        )
    )
    _report(db, account, test_user.id, c, [extension()])
    db.flush()

    by_fp = {
        d["fingerprint"]: d
        for d in crud_discovery_device.directory(db, account_id=account)
    }
    assert by_fp[a]["name"] == "build-host.example.com"
    assert by_fp[a]["name_source"] == "enrollment_hostname"
    assert by_fp[b]["name"] == "laptop-b.example.com"
    assert by_fp[b]["os"] == "darwin"
    assert by_fp[c]["name"] is None
    assert by_fp[c]["extension_count"] == 1
    for fp in (a, b, c):
        assert [p["id"] for p in by_fp[fp]["people"]] == [test_user.id]

    crud_discovery_device.set_label(
        db, account_id=account, fingerprint=b, label=" Design laptop ", user_id=None
    )
    named = crud_discovery_device.directory(db, account_id=account, fingerprints=[b])
    assert (named[0]["name"], named[0]["name_source"]) == ("Design laptop", "label")
    crud_discovery_device.set_label(
        db, account_id=account, fingerprint=b, label="", user_id=None
    )
    cleared = crud_discovery_device.directory(db, account_id=account, fingerprints=[b])
    assert cleared[0]["name_source"] == "runner_hostname"


def test_directory_scopes_to_account_and_person(
    db_session: Session, test_user: models.User
) -> None:
    """protects=tenant isolation and the person view; fails_when=another
    account's device or user leaks in, or person_id keeps unrelated devices;
    no_claim=RBAC roles.
    """
    db, account = db_session, test_user.account_id
    other = models.Account(organization_name="Example other account")
    db.add(other)
    db.flush()
    _report(db, account, test_user.id, "a" * 64, [extension()])
    _candidate(db, account, "d" * 64)
    _report(db, other.id, other.id, "e" * 64, [extension()])
    db.flush()
    mine = crud_discovery_device.directory(db, account_id=account)
    assert {d["fingerprint"] for d in mine} == {"a" * 64, "d" * 64}
    theirs = crud_discovery_device.directory(
        db, account_id=account, person_id=test_user.id
    )
    assert [d["fingerprint"] for d in theirs] == ["a" * 64]


def test_device_routes_name_people_and_label(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the device API the compliance pages link to; fails_when=a
    person lacks name and e-mail, an unknown device can be labelled, or a
    label change is not audited; no_claim=enterprise device-fleet routes.
    """
    db, account = db_session, test_user.account_id
    _report(db, account, test_user.id, "a" * 64, [extension()])
    db.commit()
    body = client.get(DEVICES).json()
    device = body["items"][0]
    assert device["people"][0]["id"] == str(test_user.id)
    assert device["people"][0]["email"] == test_user.email
    assert device["people"][0]["name"]

    assert client.get(f"{DEVICES}/{'f' * 64}").status_code == 404
    missing = client.put(f"{DEVICES}/{'f' * 64}/label", json={"label": "x"})
    assert missing.status_code == 404
    assert client.get(f"{DEVICES}/not-a-fingerprint").status_code == 422

    saved = client.put(f"{DEVICES}/{'a' * 64}/label", json={"label": "Lab mac"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["name"] == "Lab mac"
    assert client.get(f"{DEVICES}/{'a' * 64}").json()["label"] == "Lab mac"
    audits = db.scalars(
        select(models.AuditLog).where(
            models.AuditLog.account_id == account,
            models.AuditLog.resource_id == "discovery_device_label",
        )
    ).all()
    assert len(audits) == 1


def test_extension_aggregate_names_devices_and_filters_by_person(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=inline devices and people on an extension row and the person
    page's extension list; fails_when=the aggregate carries counts only, or a
    person filter keeps reports from another credential; no_claim=paging.
    """
    db, account = db_session, test_user.account_id
    _report(db, account, test_user.id, "a" * 64, [extension()])
    _report(db, account, account, "b" * 64, [extension(), extension(id="lint")])
    db.commit()
    rows = client.get(EXTENSIONS, params={"group": "extension"}).json()["items"]
    reviewer = next(r for r in rows if r["extension_id"] == "reviewer@community")
    assert reviewer["device_refs"] == ["a" * 64, "b" * 64]
    assert reviewer["person_ids"] == [str(test_user.id)]
    assert reviewer["last_seen_at"]

    mine = client.get(
        EXTENSIONS, params={"group": "extension", "person_id": str(test_user.id)}
    ).json()["items"]
    assert [r["extension_id"] for r in mine] == ["reviewer@community"]
    assert mine[0]["device_count"] == 1


def test_decision_history_for_one_extension(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the extension page's decision history; fails_when=another
    extension's decisions show, or a partial identity is accepted silently;
    no_claim=ordering beyond newest first.
    """
    path = "/api/v1/agents/extension-approvals/claude_code/plugin"
    for name, state in (("reviewer@community", "approved"), ("lint", "unapproved")):
        response = client.put(
            f"{path}/{name}", json={"approval_state": state, "note": f"why {name}"}
        )
        assert response.status_code == 200, response.text
    one = client.get(
        DECISIONS,
        params={
            "agent_kind": "claude_code",
            "extension_kind": "plugin",
            "extension_id": "lint",
        },
    ).json()["items"]
    assert [(e["extension_id"], e["note"]) for e in one] == [("lint", "why lint")]
    assert client.get(DECISIONS, params={"agent_kind": "x"}).status_code == 422
    assert len(client.get(DECISIONS).json()["items"]) == 2


def _wire_report(device: dict[str, Any] | None) -> dict[str, Any]:
    payload = report([extension()])
    payload["cli_version"] = "1.2.0"
    payload["os"] = "darwin"
    if device is not None:
        payload["device"] = device
    return payload


DEVICE = {
    "hostname": "laptop-17.example.com",
    "os_user": "jdoe",
    "os_version": "15.1",
    "hardware_model": "MacBookPro18,3",
    "serial_number": "C02EXAMPLE01",
}


def test_report_device_block_names_the_machine(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the owner decision that reports identify the machine;
    fails_when=the device block is dropped, a later report without it erases
    known details, a label does not override the hostname, or junk is stored;
    no_claim=what the CLI collects (covered by the Go tests).
    """
    reports = "/api/v1/agents/discovery-reports"
    assert client.post(reports, json=_wire_report(DEVICE)).status_code == 202
    device = client.get(f"{DEVICES}/{'a' * 64}").json()
    assert (device["name"], device["name_source"]) == (
        "laptop-17.example.com",
        "reported_hostname",
    )
    for field, value in DEVICE.items():
        assert device[field] == value
    assert device["cli_version"] == "1.2.0"
    assert device["os"] == "darwin"
    assert [p["id"] for p in device["people"]] == [str(test_user.id)]

    older = _wire_report(None)
    older["evidence"]["observation_id"] = str(uuid4())
    assert client.post(reports, json=older).status_code == 202
    assert client.get(f"{DEVICES}/{'a' * 64}").json()["serial_number"] == (
        "C02EXAMPLE01"
    )

    client.put(f"{DEVICES}/{'a' * 64}/label", json={"label": "Design laptop"})
    labelled = client.get(f"{DEVICES}/{'a' * 64}").json()
    assert (labelled["name"], labelled["hostname"]) == (
        "Design laptop",
        "laptop-17.example.com",
    )

    for bad in ({"hostname": "a\nb"}, {"mac_address": "00:00"}, {"os_user": "x" * 129}):
        rejected = _wire_report(bad)
        rejected["evidence"]["observation_id"] = str(uuid4())
        assert client.post(reports, json=rejected).status_code == 422


def test_inventory_switch_off_stores_no_device_details(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the account switch still turns all collection off;
    fails_when=a refused report still writes machine details;
    no_claim=CLI behaviour on refusal.
    """
    response = client.put(
        "/api/v1/account/extension-inventory/settings",
        json={"collect_enabled": False},
    )
    assert response.status_code == 200
    denied = client.post("/api/v1/agents/discovery-reports", json=_wire_report(DEVICE))
    assert denied.status_code == 403
    assert db_session.scalar(select(models.DiscoveryDevice)) is None


def test_device_details_expire_and_go_when_switch_is_off(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=retention of hostname, OS user and serial number;
    fails_when=the sweeper keeps device details past the discovery window, a
    label is lost, or turning inventory off keeps them; no_claim=candidate
    and observation purging (tested elsewhere).
    """
    reports = "/api/v1/agents/discovery-reports"
    assert client.post(reports, json=_wire_report(DEVICE)).status_code == 202
    second = _wire_report(DEVICE)
    second["workstation_fingerprint"] = "b" * 64
    second["evidence"]["observation_id"] = str(uuid4())
    assert client.post(reports, json=second).status_code == 202
    client.put(f"{DEVICES}/{'a' * 64}/label", json={"label": "Design laptop"})
    db_session.expire_all()

    assert crud_discovery_device.purge_all_expired(db_session, now=NOW) == 0
    later = NOW + timedelta(days=400)
    assert crud_discovery_device.purge_all_expired(db_session, now=later) == 2
    db_session.commit()
    rows = db_session.scalars(select(models.DiscoveryDevice)).all()
    assert [(r.workstation_fingerprint, r.label) for r in rows] == [
        ("a" * 64, "Design laptop")
    ]
    assert rows[0].hostname is None and rows[0].serial_number is None

    assert client.post(reports, json=second).status_code == 202
    response = client.put(
        "/api/v1/account/extension-inventory/settings",
        json={"collect_enabled": False},
    )
    assert response.status_code == 200
    db_session.expire_all()
    remaining = db_session.scalars(select(models.DiscoveryDevice)).all()
    assert [r.workstation_fingerprint for r in remaining] == ["a" * 64]


def test_device_list_filters_by_fingerprint(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=pages read only the devices they show; fails_when=the
    fingerprint filter is ignored or accepts non-fingerprints;
    no_claim=the list cap (a constant).
    """
    db, account = db_session, test_user.account_id
    _report(db, account, test_user.id, "a" * 64, [extension()])
    _report(db, account, test_user.id, "b" * 64, [extension()])
    db.commit()
    body = client.get(DEVICES, params={"fingerprint": ["b" * 64]}).json()
    assert [d["fingerprint"] for d in body["items"]] == ["b" * 64]
    assert body["truncated"] is False
    assert len(client.get(DEVICES).json()["items"]) == 2
    bad = client.get(DEVICES, params={"fingerprint": ["runner-1"]})
    assert bad.status_code == 422


def test_delete_discovery_device(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Deleting a device removes its discovery inventory and records who deleted it."""
    from preloop.models.crud import crud_fleet_finding

    account, target, sibling = test_user.account_id, "a" * 64, "b" * 64
    for fingerprint in (target, sibling):
        _report(db_session, account, test_user.id, fingerprint, [extension()])
        _candidate(db_session, account, fingerprint)
        crud_discovery_device.set_label(
            db_session,
            account_id=account,
            fingerprint=fingerprint,
            label="Test workstation",
            user_id=test_user.id,
        )
        crud_fleet_finding.upsert(
            db_session,
            account_id=account,
            rule="unapproved_extension",
            subject_key=fingerprint,
            state="open",
            now=NOW,
            evidence={},
            limitation="",
            device_key=f"fp:{fingerprint}",
        )
    other = models.Account(organization_name="Another example account")
    db_session.add(other)
    db_session.flush()
    _candidate(db_session, other.id, target)
    runner = models.FlowRunner(
        account_id=account,
        name="Test runner",
        token_hash=uuid4().hex,
        status="offline",
        workstation_fingerprint=target,
    )
    db_session.add(runner)
    db_session.commit()
    assert client.delete(f"{DEVICES}/{target}").status_code == 204
    assert client.get(f"{DEVICES}/{target}").status_code == 404
    assert client.delete(f"{DEVICES}/{target}").status_code == 404
    for model in (
        models.DiscoveryDevice,
        models.DiscoveredExtension,
        models.DiscoveredAgentCandidate,
        models.DiscoveryObservation,
    ):
        fingerprints = db_session.scalars(
            select(model.workstation_fingerprint).where(model.account_id == account)
        ).all()
        assert sibling in fingerprints and target not in fingerprints
    assert [
        row.device_key
        for row in crud_fleet_finding.list_for_account(db_session, account_id=account)
    ] == [f"fp:{sibling}"]
    audit = db_session.scalars(
        select(models.AuditLog).where(
            models.AuditLog.resource_id == target,
            models.AuditLog.resource_type == "discovery_device",
        )
    ).one()
    assert audit.user_id == test_user.id and audit.account_id == account
    assert audit.details["counts"]["fleet_finding"] == 1
    db_session.refresh(runner)
    assert runner.workstation_fingerprint is None
    assert crud_discovery_device.known(
        db_session, account_id=other.id, fingerprint=target
    )


def _codex_report(fingerprint: str, *, policy: dict[str, Any] | None) -> dict[str, Any]:
    """Build matching candidate and evidence contexts for one Codex device."""
    extensions = [extension()]
    if policy is not None:
        extensions[0]["load_state"] = "installed_but_not_loaded"
        extensions.append(
            extension(
                kind="mcp_server",
                id="preloop",
                scope="managed",
                source_kind="local",
            )
        )
    payload = report(extensions)
    payload["workstation_fingerprint"] = fingerprint
    payload["candidates"][0]["agent_kind"] = "codex"
    app = payload["evidence"]["applications"][0]
    app["agent_kind"] = "codex"
    if policy is not None:
        payload["evidence"]["schema_version"] = 8
        app["codex_managed_policy"] = policy
    return payload


def test_codex_managed_policy_ingest_and_device_detail(client: TestClient) -> None:
    """protects=stored policy and plugin load state are visible on the device;
    fails_when=valid ingest is rejected, the detail loses its policy, or managed
    scope and plugin load state fail to round-trip through the extension API;
    no_claim=fixture POSTs to the local app backed by test PostgreSQL.
    """
    fingerprint = "2" * 64
    policy = {
        "sources": ["system_requirements", "mdm_config"],
        "keys": ["features.plugins"],
        "blocks": ["features.plugins_off"],
        "provider": "preloop",
        "cloud": "not_inspected",
        "incomplete": False,
    }
    received = client.post(REPORTS, json=_codex_report(fingerprint, policy=policy))
    assert received.status_code == 202, received.text
    device = client.get(f"{DEVICES}/{fingerprint}")
    assert device.status_code == 200, device.text
    assert device.json()["codex_managed_policies"] == [policy]
    extensions = client.get(EXTENSIONS, params={"fingerprint": fingerprint})
    assert extensions.status_code == 200, extensions.text
    by_kind = {item["extension_kind"]: item for item in extensions.json()["items"]}
    assert by_kind["plugin"]["load_state"] == "installed_but_not_loaded"
    assert by_kind["mcp_server"]["scope"] == "managed"


def test_codex_legacy_report_keeps_device_response_shape(client: TestClient) -> None:
    """protects=a pre-policy report still registers the Codex device;
    fails_when=the new field becomes required or an empty policy is emitted;
    no_claim=the schema 3 fixture represents an older collector.
    """
    fingerprint = "3" * 64
    received = client.post(REPORTS, json=_codex_report(fingerprint, policy=None))
    assert received.status_code == 202, received.text
    device = client.get(f"{DEVICES}/{fingerprint}")
    assert device.status_code == 200
    assert "codex_managed_policies" not in device.json()
    assert device.json()["agents"][0]["agent_kind"] == "codex"


def test_codex_unknown_policy_block_is_rejected(client: TestClient) -> None:
    """protects=ingest rejects block ids outside the shared vocabulary;
    fails_when=an unknown block is stored or the rejected device is registered;
    no_claim=one representative invalid policy sent to the local endpoint.
    """
    fingerprint = "4" * 64
    payload = _codex_report(
        fingerprint,
        policy={
            "sources": [],
            "keys": [],
            "blocks": ["unknown"],
            "provider": "none",
            "cloud": "not_inspected",
        },
    )
    response = client.post(REPORTS, json=payload)
    assert response.status_code == 422
    assert any(
        error["loc"][-2:] == ["blocks", 0] for error in response.json()["detail"]
    )
    assert client.get(f"{DEVICES}/{fingerprint}").status_code == 404


def test_codex_legacy_report_clears_previous_load_states(client: TestClient) -> None:
    """protects=a newer legacy report clears stale Codex blocked badges;
    fails_when=the old load state remains on a plugin or managed hook, or an
    unobserved managed extension is removed;
    no_claim=local HTTP fixture, with no live Codex device.
    """
    fingerprint = "5" * 64
    payload = _codex_report(
        fingerprint,
        policy={
            "sources": ["system_requirements"],
            "keys": ["features.plugins", "features.hooks"],
            "blocks": ["features.plugins_off", "features.hooks_off"],
            "provider": "none",
            "cloud": "not_inspected",
        },
    )
    hook = extension(
        kind="hook",
        id="Stop",
        event="Stop",
        count=1,
        scope="managed",
        source_kind="local",
        load_state="installed_but_not_loaded",
    )
    payload["candidates"][0]["extensions"].append(hook)
    assert client.post(REPORTS, json=payload).status_code == 202
    extensions = client.get(EXTENSIONS, params={"fingerprint": fingerprint}).json()
    assert sum("load_state" in item for item in extensions["items"]) == 2

    legacy = _codex_report(fingerprint, policy=None)
    newer = (NOW + timedelta(seconds=1)).isoformat()
    legacy["evidence"].update(schema_version=7, started_at=newer, ended_at=newer)
    assert client.post(REPORTS, json=legacy).status_code == 202
    device = client.get(f"{DEVICES}/{fingerprint}").json()
    assert "codex_managed_policies" not in device
    extensions = client.get(EXTENSIONS, params={"fingerprint": fingerprint}).json()
    assert {item["extension_kind"] for item in extensions["items"]} == {
        "plugin",
        "mcp_server",
        "hook",
    }
    assert all("load_state" not in item for item in extensions["items"])

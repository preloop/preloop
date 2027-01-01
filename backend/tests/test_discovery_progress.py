"""Scoped machine coverage, authenticated setup and observational type policy."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_discovery_observation,
    crud_expected_device,
    discovery_rule,
    extension_receipt,
)
from sqlalchemy.orm import Session

ROOT = "/api/v1/agents"
PROGRESS = ROOT + "/discovery-progress"
TYPE = ROOT + "/discovery-types/claude_code"
WRITE = ROOT + "/agent-approvals/claude_code"


def enable(db: Session, user: models.User) -> None:
    """Enable only this person's frame."""
    db.add(models.ConsolePreference(person_id=user.person_id, new_console=True))
    db.flush()


def observe(
    db: Session,
    user: models.User,
    fp: str,
    *,
    age: int = 0,
    completeness: str = "complete",
    source: UUID | None = None,
    apps: list[dict[str, Any]] | None = None,
    errors: list[str] | None = None,
) -> models.DiscoveryObservation:
    """Store an immutable sample, including the actual collection time."""
    at = datetime.now(UTC) - timedelta(hours=age)
    return crud_discovery_observation.record(
        db,
        account_id=user.account_id,
        workstation_fingerprint=fp,
        source_ref=source or user.id,
        evidence=dict(
            schema_version=3,
            started_at=at,
            ended_at=at,
            observation_id=uuid4(),
            scan_scope=["installed_apps", "user_config"],
            completeness=completeness,
            applications=apps or [],
            errors=errors or [],
        ),
    )


def candidate(
    db: Session, user: models.User, fp: str, version: str | None
) -> models.DiscoveredAgentCandidate:
    """Create one visible installation."""
    now = datetime.now(UTC).replace(tzinfo=None)
    row = models.DiscoveredAgentCandidate(
        account_id=user.account_id,
        workstation_fingerprint=fp,
        agent_kind="claude_code",
        config_path_hash="c" * 64,
        first_seen_at=now,
        last_seen_at=now,
        agent_version=version,
    )
    db.add(row)
    db.flush()
    return row


def test_rollout(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Separate 30 expected, 29 reporting, 28 current, one locked and two extras."""
    from preloop.api.endpoints import extension_policy

    db, user = db_session, test_user
    assert client.get(PROGRESS).status_code == 403
    assert client.get(ROOT + "/agent-inventory?impact=true").status_code == 403
    assert client.get(ROOT + "/agent-inventory").status_code == 200
    assert "not_governed" not in client.get(ROOT + "/discovery-summary").json()
    enable(db, user)
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: True)
    monkeypatch.setattr(
        extension_policy, "_current_hashes", lambda *_: {"linux": "a" * 64}
    )
    assert (
        client.put(
            ROOT + "/extension-policy/claude_code",
            json={"options": {"deliver_to_devices": True}},
            headers={"If-Match": "0"},
        ).status_code
        == 200
    )
    fps = [f"{i:064x}" for i in range(32)]
    crud_expected_device.replace(
        db,
        account_id=user.account_id,
        devices=[
            dict(
                device_ref_hash=fp,
                platform="linux",
                attributes={"email": "hidden@example.com"},
            )
            for fp in fps[:30]
        ],
    )
    for i, fp in enumerate(fps):
        if i == 29:
            continue
        runner = models.FlowRunner(
            account_id=user.account_id,
            registered_by_user_id=user.id,
            name=f"reporter-{i}",
            hostname="example.com",
            token_hash=uuid4().hex,
            status="online",
            workstation_fingerprint=fp,
        )
        db.add(runner)
        db.flush()
        observe(db, user, fp, source=runner.id)
        if i >= 30:
            continue
        extension_receipt.append(
            db,
            account_id=user.account_id,
            agent_kind="claude_code",
            workstation_fingerprint=fp,
            source="runner",
            runner_id=runner.id,
            platform="linux",
            result="delivered" if i < 28 else "not_delivered",
            policy_revision_hash="a" * 64,
            reason=None if i < 28 else "permission denied /private/location",
            target_path="/private/location",
            observed_at=datetime.now(UTC),
        )
    candidate(db, user, fps[0], "1.0")
    candidate(db, user, fps[1], None)
    observe(db, user, fps[1], age=1)
    db.commit()
    summary = client.get(PROGRESS + "?count=true").json()
    assert summary["expected"] == 30 and summary["matched"] == 29
    assert summary["missing"] == 1 and summary["unmatched"] == 2
    assert summary["current"] == 28 and summary["locked"] == 1
    assert summary["not_governed"] == 3 and summary["total"] == 32
    assert summary["roster_source"] == "roster_import"
    header = client.get(ROOT + "/discovery-summary").json()
    assert header["not_governed"] == 3 and header["machines"] == 30
    assert header["failed_device"] == fps[28] and header["missing_device"] == fps[29]
    page = client.get(PROGRESS + "?scope=expected&limit=29").json()
    assert len(page["items"]) == 29
    assert "private/location" not in str(page) and "hidden@" not in str(page)
    locked = page["items"][-1]
    assert (
        locked["settings"] == "locked" and locked["next_action"] == "managed_settings"
    )
    assert locked["runtime"] is None
    current = client.get(ROOT + "/discovery-devices/" + fps[0] + "/evidence").json()
    assert current["verified"] and current["runtime"] is None
    assert page["items"][0]["runners"] == 1
    assert (
        client.get(PROGRESS + "?count=true&governance=discovered").json()["total"] == 2
    )
    last = client.get(
        PROGRESS, params={"cursor": page["next_cursor"], "scope": "expected"}
    ).json()
    assert [r["state"] for r in last["items"]] == ["missing"]
    assert last["next_cursor"] is None
    assert (
        client.get(
            PROGRESS, params={"cursor": page["next_cursor"], "scope": "unmatched"}
        ).status_code
        == 400
    )
    assert client.get(PROGRESS + "?scope=expected&count=true").json()["total"] == 30
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: False)
    assert client.get(PROGRESS + "?scope=expected").status_code == 403
    assert client.get(PROGRESS + "?count=true").json()["expected"] is None
    assert (
        client.get(ROOT + "/discovery-devices/" + fps[29] + "/summary").status_code
        == 404
    )


def test_windows(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Unauthorized sources, old scans and local copies cannot prove coverage."""
    db, user = db_session, test_user
    enable(db, user)
    fp = "f" * 64
    candidate(db, user, fp, "1.0")
    assert client.get(PROGRESS + "?count=true").json()["reporting"] == 0
    complete = observe(db, user, fp, age=3)
    observe(db, user, fp, age=1, completeness="partial")
    observe(db, user, "b" * 64, age=240)
    observe(db, user, "c" * 64, source=uuid4())
    other = crud_account.create(
        db, obj_in={"organization_name": "Other", "is_active": True}
    )
    db.add(
        models.DiscoveryDevice(
            account_id=other.id,
            workstation_fingerprint="e" * 64,
            hostname="hidden.example.com",
        )
    )
    db.commit()
    page = client.get(PROGRESS).json()
    assert {row["state"] for row in page["items"]} == {"partial", "stale", "unverified"}
    detail = client.get(ROOT + "/discovery-devices/" + fp + "/summary").json()
    # The JSON writes UTC as Z; compare the instant, not the spelling.
    assert datetime.fromisoformat(detail["first_report_at"]) == complete.received_at
    assert detail["first_reporter"] == "member"
    later = client.get(
        PROGRESS, params={"since": datetime.now(UTC).isoformat(), "fingerprint": fp}
    ).json()
    assert later["items"][0]["first_report_at"] is None
    assert datetime.fromisoformat(detail["complete_at"]) == complete.ended_at
    assert detail["fleet_key"] is None
    assert (
        client.get(ROOT + "/discovery-devices/" + "e" * 64 + "/summary").status_code
        == 404
    )
    assert client.get(PROGRESS + "?count=true").json()["missing"] is None


def test_type_impact_and_history(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Pin each suffix, deny, exclude and inspect historical snapshots independently."""
    db, user = db_session, test_user
    enable(db, user)
    for i, v in enumerate(["1.0-rc1", "1.0", None]):
        candidate(db, user, f"{i:064x}", v)
    db.commit()
    changes: list[dict[str, Any]] = [
        dict(approval_state="approved", exact_version="1.0-rc1"),
        dict(approval_state="approved", exact_version="1.0"),
        dict(approval_state="unapproved"),
        dict(approval_state="approved", blocked_versions=["1.*"]),
    ]
    for rev, change in enumerate(changes):
        scope = client.get(TYPE + "?count=true").json()
        assert scope["device_count"] == 3
        assert {item["version"] for item in scope["impact"]} == {"1.0-rc1", "1.0", None}
        payload = dict(
            change, expected_revision=rev, evidence_revision=scope["evidence_revision"]
        )
        assert client.put(WRITE, json=payload).status_code == 200
        assert client.put(WRITE, json=payload).status_code == 409
        rows = client.get(TYPE).json()["devices"]
        outcomes = {r["version"]: r["reason"] for r in rows}
        if rev < 2:
            assert outcomes[change["exact_version"]] == "approved"
            assert set(outcomes.values()) == {
                "approved",
                "outside_pin",
                "version_unknown",
            }
        elif rev == 2:
            assert set(outcomes.values()) == {"not_allowed"}
        else:
            assert set(outcomes.values()) == {"blocked_version", "version_unknown"}
        assert all(r["lifecycle_state"] is None and r["follow_up"] for r in rows)
    events = client.get(ROOT + "/agent-decisions").json()["items"]
    assert [e["revision"] for e in events] == [4, 3, 2, 1]
    assert [e["exact_version"] for e in events] == [None, None, "1.0", "1.0-rc1"]
    assert all(e["decided_by_user_id"] == str(user.id) for e in events)
    from preloop.models.crud import crud_agent_approval, crud_user

    second = crud_user.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            username=str(uuid4()),
            email="second@example.com",
            hashed_password="synthetic",
        ),
    )
    crud_agent_approval.set_state(
        db,
        account_id=user.account_id,
        agent_kind="claude_code",
        approval_state="approved",
        min_version=None,
        blocked_versions=[],
        note=None,
        decided_by_user_id=second.id,
    )
    db.commit()
    history = client.get(ROOT + "/agent-decisions").json()["items"]
    assert history[0]["decided_by_user_id"] == str(second.id)
    assert history[1:] == events
    assert {row["verdict"] for row in client.get(TYPE).json()["devices"]} == {
        "approved"
    }


def test_sources_and_coverage(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copied block leaves progress waiting. Count authenticated sources only once."""
    from types import SimpleNamespace

    from preloop.models.crud import crud_api_key
    from preloop.services import discovery_coverage

    from tests.test_extension_inventory import REPORTS, report

    db, user = db_session, test_user
    enable(db, user)
    fp = "a" * 64
    key, _ = crud_api_key.create_runtime_key(
        db, name="Synthetic binding", account_id=user.account_id, user_id=user.id
    )
    org = models.ClaudeOrgConnection(
        account_id=user.account_id,
        name="Example",
        api_key_id=key.id,
        claude_organization_uuid=str(uuid4()),
        discovery_enabled=True,
        block_sections=["discovery"],
        block_copied_revision="a" * 64,
        allow_device_opt_out=True,
    )
    db.add(org)
    db.flush()
    device = models.ClaudeOrgDevice(
        account_id=user.account_id,
        connection_id=org.id,
        workstation_fingerprint=fp,
        plugin_device_ref="b" * 64,
        user_ref="c" * 64,
        seat_email="hidden@example.com",
        identity_state="verified",
        bootstrap_state="enrolled",
        first_seen_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )
    db.add(device)
    db.commit()
    url = ROOT + "/discovery-setup"
    for source in ["organization", "mdm", "cli"]:
        args = {"source": source, "destination": "read_only"}
        if source == "organization":
            args["connection_id"] = str(org.id)
        response = client.get(url, params=args)
        assert response.status_code == 200
        setup = response.json()
        assert "no-store" in response.headers["cache-control"]
        assert setup["manual_fallback"] and not setup["issues_key"]
        assert not setup["changes_routing"] and not setup["collect_content"]
        if source == "organization":
            assert setup["organization"]["block_sections"] == ["discovery"]
            assert "api_key" not in response.text and "hidden@" not in response.text
        if source == "cli":
            assert "--no-extension-content" in setup["command"]
    assert client.get(PROGRESS + "?count=true").json()["reporting"] == 0
    payload = report(at=datetime.now(UTC))
    assert client.post(REPORTS, json=payload).status_code == 202
    cli = client.get(PROGRESS).json()["items"][0]
    assert cli["reporter"] == "member" and cli["first_report_at"]
    observe(db, user, fp, source=device.id)
    observe(db, user, "e" * 64)
    db.commit()
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: True)
    items = [
        dict(device_key="fp:" + fp),
        dict(device_key="fp:" + "e" * 64, channel="mdm"),
        dict(device_key="fp:" + "d" * 64, fingerprint=fp),
        dict(device_key="unknown:1"),
        dict(device_key="unknown:2"),
    ]
    service = SimpleNamespace(
        read=lambda db, account_id: dict(items=items, truncated=False)
    )
    monkeypatch.setattr(
        discovery_coverage,
        "get_plugin_manager",
        lambda: SimpleNamespace(get_service=lambda _: service),
    )
    summary = client.get(PROGRESS + "?count=true").json()
    assert summary["unlinked"] == 2
    assert summary["channels"] == {"mdm": 1, "organization": 1}
    assert summary["expected"] is None and summary["missing"] is None
    scoped = client.get(PROGRESS, params={"fingerprint": fp}).json()
    [row] = scoped["items"]
    assert (
        row["first_report_at"] == cli["first_report_at"]
        and row["reporter"] == "organization"
    )
    assert row["fleet_key"] == "fp:" + fp and row["bootstrap_state"] == "enrolled"
    assert "hidden@" not in str(scoped)
    assert row["expected"] is None
    device.bootstrap_state = "opted_out"
    db.commit()
    assert client.get(PROGRESS + "?state=opted_out&count=true").json()["total"] == 1
    service.discovery_coverage = lambda db, user: dict(account_id=uuid4(), items=items)
    assert client.get(PROGRESS + "?count=true").json()["roster_unavailable"]
    del service.discovery_coverage
    service.read = lambda db, account_id: dict(items=items, truncated=True)
    partial = client.get(PROGRESS + "?count=true").json()
    assert partial["roster_unavailable"] and partial["reporting"] == 1
    assert partial["total"] == 2 and partial["expected"] is None
    assert client.get(PROGRESS + "?scope=expected").status_code == 503
    monkeypatch.setattr(discovery_rule, "eligible", lambda *_: False)
    assert client.get(PROGRESS).status_code == 403
    assert client.get(url + "?source=cli").status_code == 403
    assert client.get(TYPE + "?count=true").status_code == 403
    assert client.get(ROOT + "/discovery-summary").status_code == 403


def test_receipt_identity(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Verify a decision, revision and hash independently of settings."""
    from sqlalchemy import select

    from tests.test_extension_inventory import REPORTS, extension, report
    from tests.test_extension_review import APPROVAL, H1, H2, draft

    db, user = db_session, test_user
    enable(db, user)
    payload = report([extension(content_hash=H1)], at=datetime.now(UTC))
    assert client.post(REPORTS, json=payload).status_code == 202
    item = db.scalar(
        select(models.DiscoveredExtension).where(
            models.DiscoveredExtension.account_id == user.account_id
        )
    )
    assert item
    url = PROGRESS + f"?count=true&installation_id={item.id}"
    assert client.get(url).json()["decision_receipt"] is None
    assert client.get(url + "&fingerprint=" + "b" * 64).status_code == 404
    assert (
        client.get(PROGRESS + f"?count=true&installation_id={uuid4()}").status_code
        == 404
    )
    reviewed = draft(client)
    result = client.put(APPROVAL, json=reviewed)
    assert result.status_code == 200
    saved = result.json()
    summary = client.get(url).json()
    receipt = summary["decision_receipt"]
    assert receipt["revision"] == saved["revision"] and receipt["content_hash"] == H1
    assert receipt["decision"] == "approved" and receipt["href"].endswith(
        "?tab=history"
    )
    assert summary["current"] == 0
    assert (
        client.get(url + "&decision_key=" + reviewed["idempotency_key"]).json()[
            "decision_receipt"
        ]
        == receipt
    )
    assert (
        client.get(url + f"&decision_key={uuid4()}").json()["decision_receipt"] is None
    )
    assert client.get(PROGRESS).json()["items"][0]["extensions"]["total"] == 1
    payload = report(
        [extension(content_hash=H1, version="1.4.0-rc")], at=datetime.now(UTC)
    )
    assert client.post(REPORTS, json=payload).status_code == 202
    assert client.get(url).json()["decision_receipt"] is None
    payload = report([extension(content_hash=H2)], at=datetime.now(UTC))
    assert client.post(REPORTS, json=payload).status_code == 202
    assert client.get(url).json()["decision_receipt"] is None


def test_later_scan_and_actor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A partial scan cannot verify removal or change a paused agent's lifecycle."""
    from preloop.models.crud import crud_managed_agent_credential, crud_user

    from tests.endpoints.test_pending_enrollment import _credential, _make_agent

    db, user = db_session, test_user
    enable(db, user)
    agent = _make_agent(db, user.account_id, user.id)
    credential = _credential(client, agent.id)
    agent.lifecycle_state = "paused"
    fp = "a" * 64
    installation = candidate(db, user, fp, "2.0+build")
    installation.managed_agent_id = agent.id
    db.commit()
    scope = client.get(TYPE + "?count=true").json()
    body = dict(
        approval_state="approved",
        exact_version="2.0+build",
        expected_revision=0,
        evidence_revision=scope["evidence_revision"],
    )
    assert (
        client.put(WRITE, json=dict(body, blocked_versions=["2.*"])).status_code == 422
    )
    assert client.put(WRITE, json=body).status_code == 200
    observe(db, user, fp, completeness="partial")
    assert client.get(TYPE).json()["devices"][0]["verification"] == "waiting"
    app = dict(
        agent_kind="claude_code",
        config_path_hash="c" * 64,
        app_version="2.0+build",
        extensions=[],
        completeness="complete",
    )
    observe(db, user, fp, apps=[app])
    observe(db, user, fp, completeness="partial")
    db.commit()
    row = client.get(TYPE).json()["devices"][0]
    assert row["complete_version"] == "2.0+build" and row["verification"] == "approved"
    assert row["lifecycle_state"] == "paused"
    assert row["agent_id"] == str(agent.id) and row["owner_id"] == str(user.id)
    inventory = client.get(ROOT + "/agent-inventory?impact=true").json()
    device = inventory["items"][0]["devices"][0]
    assert (
        device["lifecycle_state"] == "paused"
        and device["complete_version"] == "2.0+build"
    )
    assert device["verification"] == "approved"
    observe(db, user, fp)
    assert client.get(TYPE).json()["devices"][0]["verification"] == "absent"
    retained = crud_managed_agent_credential.get_for_agent(
        db,
        account_id=str(user.account_id),
        agent_id=str(agent.id),
        credential_id=credential,
    )
    assert retained is not None and retained.status == "active"
    second = candidate(db, user, "b" * 64, "2.0+build")
    second.managed_agent_id = agent.id
    db.commit()
    assert client.get(PROGRESS + "?count=true").json()["governed"] == 1
    assert client.get(ROOT + "/discovery-summary").json()["agents"] == 1
    other = crud_account.create(
        db, obj_in={"organization_name": "Other", "is_active": True}
    )
    outsider = crud_user.create(
        db,
        obj_in=dict(
            account_id=other.id,
            username=str(uuid4()),
            email="hidden@example.com",
            hashed_password="synthetic",
        ),
    )
    db.add(
        models.AgentDecisionEvent(
            account_id=user.account_id,
            agent_kind="custom",
            new_state="unknown",
            decided_by_user_id=outsider.id,
            revision=1,
            created_at=datetime.now(UTC),
        )
    )
    db.flush()
    historical = client.get(ROOT + "/agent-decisions").json()["items"]
    assert (
        historical[0]["decided_by"] is None
        and historical[0]["decided_by_user_id"] is None
    )
    assert historical[1]["decided_by_user_id"] == str(user.id)


def test_manual_and_late_receipts(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manual or delayed report never verifies a repair or proves a runtime call."""
    from preloop.api.endpoints import extension_policy
    from tests.test_extension_receipt import URL, DEVICE, _report

    db, user = db_session, test_user
    enable(db, user)
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: True)
    monkeypatch.setattr(
        extension_policy, "_current_hashes", lambda *_: {"linux": "a" * 64}
    )
    assert (
        client.put(
            URL,
            json={"options": {"deliver_to_devices": True}},
            headers={"If-Match": "0"},
        ).status_code
        == 200
    )
    crud_expected_device.replace(
        db,
        account_id=user.account_id,
        devices=[dict(device_ref_hash=DEVICE, platform="linux", attributes={})],
    )
    observe(db, user, DEVICE, age=200)
    db.add(
        models.DiscoveryDevice(
            account_id=user.account_id,
            workstation_fingerprint=DEVICE,
            hostname="hidden@example.com",
            label="/private/location",
        )
    )
    db.commit()
    assert (
        client.post(
            URL + "/deliveries",
            json=_report("not_delivered", reason="permission denied /private/location"),
        ).status_code
        == 200
    )
    path = ROOT + "/discovery-devices/" + DEVICE
    proof = client.get(path + "/evidence").json()
    assert set(proof["gaps"]) == {"failed", "missing"}
    assert "private/location" not in str(proof)
    task = dict(reason="failed", recipient_id=str(user.id), token=proof["token"])
    assert client.put(path + "/follow-up", json=task).status_code == 200
    assert client.post(URL + "/deliveries", json=_report()).status_code == 200
    proof = client.get(path + "/evidence").json()
    assert proof["assignments"] and not proof["verified"]
    assert proof["status"] == "unverified" and proof["runtime"] is None
    summary = client.get(path + "/summary").json()
    assert summary["settings"] == "manual" and summary["state"] == "stale"
    assert summary["load_evidence"] == "unavailable" and summary["label"] is None
    assert client.get(PROGRESS + "?count=true").json()["current"] == 0
    history = client.get(URL + "/receipts")
    assert "private/location" not in history.text
    assert history.json()["items"][1]["reason"] == "locked"
    assert (
        client.post(
            URL + "/deliveries",
            json=_report(
                "not_delivered",
                observed_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
            ),
        ).status_code
        == 200
    )
    assert client.get(path + "/summary").json()["settings"] == "manual"


def test_large_roster(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A small keyset page never caps the expected count or discloses another actor."""
    from preloop.models.crud import crud_user, discovery_progress
    from preloop.schemas.discovery_progress import ProgressQuery

    db, user = db_session, test_user
    enable(db, user)
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: True)
    crud_expected_device.replace(
        db,
        account_id=user.account_id,
        devices=[
            dict(device_ref_hash=f"{i:064x}", platform="linux", attributes={})
            for i in range(1200)
        ],
    )
    db.commit()
    assert client.get(PROGRESS + "?count=true").json()["missing"] == 1200
    page = client.get(PROGRESS + "?limit=10&sort=-report").json()
    assert len(page["items"]) == 10
    second = client.get(
        PROGRESS, params={"limit": 10, "sort": "-report", "cursor": page["next_cursor"]}
    ).json()
    assert second["items"][0]["fingerprint"] == f"{1189:064x}"
    assert client.get(PROGRESS + "?count=true&state=current").json()["expected"] == 0
    other = crud_user.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            username=str(uuid4()),
            email="member@example.com",
            hashed_password="synthetic",
        ),
    )
    with pytest.raises(ValueError):
        discovery_progress.progress(
            db,
            other,
            roster=True,
            hashes={},
            blocked=set(),
            channels={},
            since=datetime.now(UTC),
            q=ProgressQuery(sort="-report", cursor=page["next_cursor"]),
        )


def test_foreign_principal_and_incomplete_sources(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A foreign runner cannot verify inventory or delivery on the same device."""
    from preloop.api.endpoints import extension_policy
    from preloop.models.crud import crud_flow_runner, crud_user

    db, user = db_session, test_user
    enable(db, user)
    other = crud_account.create(
        db, obj_in={"organization_name": "Other", "is_active": True}
    )
    outsider = crud_user.create(
        db,
        obj_in=dict(
            account_id=other.id,
            username=str(uuid4()),
            email="other@example.com",
            hashed_password="synthetic",
        ),
    )
    fp = "d" * 64
    foreign = crud_flow_runner.create(
        db,
        obj_in=dict(
            account_id=other.id,
            registered_by_user_id=outsider.id,
            name="reporter",
            token_hash=uuid4().hex,
            workstation_fingerprint=fp,
        ),
    )
    monkeypatch.setattr(
        extension_policy, "_current_hashes", lambda *_: {"linux": "a" * 64}
    )
    assert (
        client.put(
            ROOT + "/extension-policy/claude_code",
            json={"options": {"deliver_to_devices": True}},
            headers={"If-Match": "0"},
        ).status_code
        == 200
    )
    observe(db, user, fp, source=foreign.id)
    observe(db, user, "e" * 64, completeness="failed", errors=["unsupported"])
    observe(db, user, "f" * 64, completeness="failed", errors=["timeout"])
    extension_receipt.append(
        db,
        account_id=user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint=fp,
        source="runner",
        runner_id=foreign.id,
        platform="linux",
        result="delivered",
        policy_revision_hash="a" * 64,
        reason=None,
        target_path=None,
        observed_at=datetime.now(UTC),
    )
    db.commit()
    page = client.get(PROGRESS).json()
    assert [r["state"] for r in page["items"]] == [
        "unverified",
        "unsupported",
        "failed",
    ]
    row = page["items"][0]
    assert row["first_report_at"] is None and row["receipt_source"] is None
    assert row["settings"] == "unverified"
    assert client.get(PROGRESS + "?count=true").json()["current"] == 0
    assert (
        client.get(ROOT + "/discovery-devices/" + fp + "/evidence").json()["status"]
        == "unverified"
    )


def test_unreadable_exact_in_both_counts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Empty exact pins cannot verify missing bytes in the opted-in console."""
    from tests.test_extension_inventory import REPORTS, report
    from tests.test_extension_review import KEY, read

    db, user = db_session, test_user
    assert client.post(REPORTS, json=report(at=datetime.now(UTC))).status_code == 202
    db.add(
        models.ExtensionApproval(
            account_id=user.account_id,
            **KEY,
            approval_state="approved",
            content_scope="exact",
        )
    )
    db.commit()
    assert client.get(ROOT + "/discovery-summary").json()["definitions"] == 0
    enable(db, user)
    db.commit()
    assert read(client)["items"][0]["effective_state"] == "content_unverified"
    assert (
        read(client, view="review", **KEY)["verification_reason"]
        == "No accepted hashes"
    )
    assert client.get(ROOT + "/discovery-summary").json()["definitions"] == 1
    assert client.get(PROGRESS).json()["items"][0]["extensions"]["needs_decision"] == 1


def test_runner_and_findings_filters(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runner presence and open findings filter, count and page in one scope."""
    from preloop.models.crud import crud_user

    db, user = db_session, test_user
    enable(db, user)
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: True)
    now = datetime.now(UTC)
    fps = [f"{i + 1:064x}" for i in range(4)]
    other = crud_account.create(
        db, obj_in={"organization_name": "Other", "is_active": True}
    )
    outsider = crud_user.create(
        db,
        obj_in=dict(
            account_id=other.id,
            username=str(uuid4()),
            email="other@example.com",
            hashed_password="synthetic",
        ),
    )

    def runner(
        fp: str, *, fresh: bool, owner: models.User = user, retired: bool = False
    ) -> None:
        db.add(
            models.FlowRunner(
                account_id=owner.account_id,
                registered_by_user_id=owner.id,
                name=f"runner-{uuid4().hex[:6]}",
                token_hash=uuid4().hex,
                status="online" if fresh else "offline",
                last_heartbeat=now if fresh else now - timedelta(days=1),
                workstation_fingerprint=fp,
                retired_at=now if retired else None,
            )
        )

    # 0: online. 1: offline. 2: no runner of this account. 3: online and offline.
    runner(fps[0], fresh=True)
    runner(fps[1], fresh=False)
    runner(fps[2], fresh=True, owner=outsider)
    runner(fps[2], fresh=True, retired=True)
    runner(fps[3], fresh=True)
    runner(fps[3], fresh=False)
    for fp in fps:
        observe(db, user, fp)

    def finding(account: UUID, fp: str, state: str, rule: str) -> None:
        db.add(
            models.FleetFinding(
                account_id=account,
                rule=rule,
                subject_key=f"{rule}:{fp}",
                device_key="fp:" + fp,
                state=state,
                opened_at=now,
                last_evaluated_at=now,
                evidence={},
                limitation="Synthetic.",
            )
        )

    finding(user.account_id, fps[0], "open", "agent_quiet")
    finding(user.account_id, fps[0], "open", "stale_inventory")
    finding(user.account_id, fps[1], "resolved", "agent_quiet")
    finding(other.id, fps[2], "open", "agent_quiet")
    db.commit()

    counts = client.get(PROGRESS + "?count=true").json()
    assert counts["runner_states"] == dict(
        online=2, busy=0, idle=0, asleep=0, offline=1, never=1, with_offline=2
    )
    assert counts["open_findings"] == 1 and counts["open_finding_total"] == 2
    rows = {r["fingerprint"]: r for r in client.get(PROGRESS).json()["items"]}
    assert [rows[fp]["runner_state"] for fp in fps] == [
        "online",
        "offline",
        "never",
        "online",
    ]
    assert [rows[fp]["open_findings"] for fp in fps] == [2, 0, 0, 0]

    # The filters intersect each other and the existing ones, count and page alike.
    both = client.get(PROGRESS + "?runner=online&findings=open&count=true").json()
    assert both["total"] == 1 and both["open_findings"] == 1
    assert client.get(PROGRESS + "?runner=online&count=true").json()["total"] == 2
    assert (
        client.get(PROGRESS + "?runner=with_offline&state=missing&count=true").json()[
            "total"
        ]
        == 0
    )
    first = client.get(PROGRESS + "?runner=with_offline&limit=1").json()
    rest = client.get(
        PROGRESS,
        params={"runner": "with_offline", "limit": 1, "cursor": first["next_cursor"]},
    ).json()
    assert [r["fingerprint"] for r in first["items"] + rest["items"]] == [
        fps[1],
        fps[3],
    ]
    assert rest["next_cursor"] is None
    # A cursor is bound to its filters.
    assert (
        client.get(
            PROGRESS, params={"runner": "never", "cursor": first["next_cursor"]}
        ).status_code
        == 400
    )
    summary = client.get(ROOT + "/discovery-devices/" + fps[0] + "/summary").json()
    assert summary["runner_state"] == "online" and summary["open_findings"] == 2

    # Without fleet visibility findings are unknown, and their filter is refused.
    monkeypatch.setattr(discovery_rule, "can_view_roster", lambda *_: False)
    assert client.get(PROGRESS + "?findings=open").status_code == 403
    assert client.get(PROGRESS + "?findings=open&count=true").status_code == 403
    hidden = client.get(PROGRESS + "?count=true").json()
    assert hidden["open_findings"] is None and hidden["open_finding_total"] is None
    assert client.get(PROGRESS).json()["items"][0]["open_findings"] is None

    # Without runner visibility presence is unknown, not "never".
    eligible = discovery_rule.eligible
    monkeypatch.setattr(
        discovery_rule,
        "eligible",
        lambda db, user, permission="manage_agents": (
            permission != "view_flows" and eligible(db, user, permission)
        ),
    )
    assert client.get(PROGRESS + "?runner=never").status_code == 403
    assert client.get(PROGRESS + "?count=true").json()["runner_states"] is None
    assert client.get(PROGRESS).json()["items"][0]["runner_state"] is None


def test_inventory_filter(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Classic ``inventory=`` filters page, count and cursor in the server scope."""
    from preloop.models.crud import crud_extension_approval
    from preloop.schemas.discovered_extension import ExtensionApprovalUpdate

    from tests.test_extension_inventory import NOW, extension, report, store

    db, user = db_session, test_user
    enable(db, user)
    fps = [f"{i + 1:064x}" for i in range(4)]
    other = crud_account.create(
        db, obj_in={"organization_name": "Other", "is_active": True}
    )

    def installed(account: UUID, fp: str, ids: list[str]) -> None:
        initial = NOW - timedelta(minutes=1)
        start = report([], at=initial)
        start["workstation_fingerprint"] = fp
        store(db, account, start, now=initial)
        payload = report([extension(id=name) for name in ids])
        payload["workstation_fingerprint"] = fp
        store(db, account, payload)

    # 0: undecided and not allowed. 1: undecided. 2: none here, one elsewhere.
    # 3: approved only.
    installed(user.account_id, fps[0], ["undecided-one", "blocked-one"])
    installed(user.account_id, fps[1], ["undecided-one"])
    installed(other.id, fps[2], ["blocked-one"])
    installed(user.account_id, fps[3], ["approved-one"])
    for name, payload in (
        ("blocked-one", ExtensionApprovalUpdate(approval_state="unapproved")),
        (
            "approved-one",
            ExtensionApprovalUpdate(approval_state="approved", content_scope="any"),
        ),
    ):
        crud_extension_approval.set_state(
            db,
            account_id=user.account_id,
            agent_kind="claude_code",
            extension_kind="plugin",
            extension_id=name,
            decided_by_user_id=user.id,
            payload=payload,
        )
    for fp in fps:
        observe(db, user, fp)
    db.commit()

    def page(**params: Any) -> list[str]:
        body = client.get(PROGRESS, params=params).json()
        return [row["fingerprint"] for row in body["items"]]

    def total(**params: Any) -> int:
        return client.get(PROGRESS, params={**params, "count": True}).json()["total"]

    counts = client.get(PROGRESS + "?count=true").json()
    assert counts["inventory"] == dict(
        needs_decision=2, not_allowed=1, content_changed=0, none=1
    )
    assert page(inventory="needs_decision") == fps[:2]
    assert page(inventory="not_allowed") == fps[:1]
    assert page(inventory="content_changed") == []
    # Another account's report never makes a machine "reported" here.
    assert page(inventory="none") == [fps[2]]
    rows = {
        r["fingerprint"]: r
        for r in client.get(PROGRESS, params={"inventory": "needs_decision"}).json()[
            "items"
        ]
    }
    assert all(r["extensions"]["needs_decision"] > 0 for r in rows.values())

    # Independent counts follow the same intersected scope as the page.
    assert total(inventory="needs_decision") == 2
    assert total(inventory="needs_decision", query=fps[1][-6:]) == 1
    scoped = client.get(
        PROGRESS, params={"inventory": "needs_decision", "count": True}
    ).json()
    assert scoped["inventory"]["not_allowed"] == 1 and scoped["inventory"]["none"] == 0

    # Two pages, stable ids, and a cursor bound to its filter.
    first = client.get(PROGRESS, params={"inventory": "needs_decision", "limit": 1})
    cursor = first.json()["next_cursor"]
    rest = client.get(
        PROGRESS, params={"inventory": "needs_decision", "limit": 1, "cursor": cursor}
    ).json()
    assert [r["fingerprint"] for r in first.json()["items"] + rest["items"]] == fps[:2]
    assert rest["next_cursor"] is None
    other_filter = {"inventory": "none", "cursor": cursor}
    assert client.get(PROGRESS, params=other_filter).status_code == 400
    assert client.get(PROGRESS, params={"inventory": "everything"}).status_code == 422

    # Revoked visibility refuses the filtered read and its count alike.
    monkeypatch.setattr(discovery_rule, "eligible", lambda *_a, **_k: False)
    assert client.get(PROGRESS, params={"inventory": "none"}).status_code == 403
    assert (
        client.get(PROGRESS, params={"inventory": "none", "count": True}).status_code
        == 403
    )

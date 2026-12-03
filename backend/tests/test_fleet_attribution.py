"""Findings and their audit rows name the enrolled agent, device and person."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_discovery_device, crud_fleet_finding

FP = "d" * 64


def _enrolled_agent(db: Session, user: models.User) -> models.ManagedAgent:
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = models.ManagedAgent(
        account_id=user.account_id,
        owner_user_id=user.id,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id="example-source",
        display_name="Example reviewer",
        tags={"role": "reviewer"},
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
    )
    db.add(agent)
    db.flush()
    db.add(
        models.DiscoveredAgentCandidate(
            account_id=user.account_id,
            workstation_fingerprint=FP,
            agent_kind="claude_code",
            config_path_hash="e" * 64,
            status="onboarded",
            managed_agent_id=agent.id,
            first_seen_at=now,
            last_seen_at=now,
        )
    )
    db.add(
        models.DiscoveryDevice(
            account_id=user.account_id,
            workstation_fingerprint=FP,
            hostname="build-host.example.com",
            reported_by_user_id=user.id,
            reported_at=datetime.now(UTC),
        )
    )
    db.flush()
    return agent


def test_directory_names_enrolled_agents(
    db_session: Session, test_user: models.User
) -> None:
    agent = _enrolled_agent(db_session, test_user)
    [device] = crud_discovery_device.directory(
        db_session, account_id=test_user.account_id, fingerprints=[FP]
    )
    [entry] = device["agents"]
    assert entry["enrolled"] == [
        {"id": agent.id, "name": "Example reviewer", "role": "reviewer"}
    ]


def test_finding_and_audit_carry_attribution(
    db_session: Session, test_user: models.User
) -> None:
    agent = _enrolled_agent(db_session, test_user)
    now = datetime.now(UTC)
    row, changed = crud_fleet_finding.upsert(
        db_session,
        account_id=test_user.account_id,
        rule="unapproved_extension",
        subject_key=f"{FP}:profile:claude_code:skill:abc",
        state="open",
        now=now,
        evidence={"agent_kind": "claude_code", "extension_id": "example-skill"},
        limitation="Inventory only",
        device_key="fp:" + FP,
    )
    assert changed
    attribution = row.evidence["attribution"]
    assert attribution["device"] == {
        "key": "fp:" + FP,
        "name": "build-host.example.com",
    }
    assert attribution["agents"] == [
        {"id": str(agent.id), "name": "Example reviewer", "role": "reviewer"}
    ]
    assert attribution["people"] == [
        {"id": str(test_user.id), "name": test_user.full_name or test_user.username}
    ]
    audit = db_session.scalars(
        select(models.AuditLog).where(
            models.AuditLog.resource_type == "fleet_finding",
            models.AuditLog.resource_id == str(row.id),
        )
    ).one()
    assert audit.details["attribution"] == attribution
    assert audit.details["opened_at"] == now.isoformat()
    assert audit.details["actor"] == {"type": "system", "name": "fleet evaluation"}

    # Identical evidence on the next pass is not a change, so no new audit row.
    _, changed = crud_fleet_finding.upsert(
        db_session,
        account_id=test_user.account_id,
        rule="unapproved_extension",
        subject_key=f"{FP}:profile:claude_code:skill:abc",
        state="open",
        now=now + timedelta(minutes=1),
        evidence={"agent_kind": "claude_code", "extension_id": "example-skill"},
        limitation="Inventory only",
        device_key="fp:" + FP,
    )
    assert not changed
    assert (
        len(
            db_session.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.resource_id == str(row.id)
                )
            ).all()
        )
        == 1
    )


def test_finding_without_device_has_no_attribution_block(
    db_session: Session, test_user: models.User
) -> None:
    row, _ = crud_fleet_finding.upsert(
        db_session,
        account_id=test_user.account_id,
        rule="traffic_without_runner",
        subject_key="user:example",
        state="open",
        now=datetime.now(UTC),
        evidence={"source": "gateway"},
        limitation="Not attestation",
    )
    assert "attribution" not in row.evidence


def test_period_export_carries_finding_attribution(
    db_session: Session, test_user: models.User
) -> None:
    from preloop.services.retention_export import _audit_rows

    _enrolled_agent(db_session, test_user)
    now = datetime.now(UTC)
    crud_fleet_finding.upsert(
        db_session,
        account_id=test_user.account_id,
        rule="unapproved_extension",
        subject_key=f"{FP}:profile:claude_code:skill:export",
        state="open",
        now=now,
        evidence={"agent_kind": "claude_code", "extension_id": "example-skill"},
        limitation="Inventory only",
        device_key="fp:" + FP,
    )
    rows = [
        r
        for r in _audit_rows(
            db_session,
            account_id=test_user.account_id,
            start=now - timedelta(days=1),
            end=now + timedelta(days=1),
        )
        if r["resource_type"] == "fleet_finding"
    ]
    assert rows
    details = rows[0]["details"]
    assert details["attribution"]["agents"][0]["name"] == "Example reviewer"
    assert details["attribution"]["people"]
    assert details["actor"]["type"] == "system"
    assert details["opened_at"]


def test_user_only_finding_names_the_person(
    db_session: Session, test_user: models.User
) -> None:
    row, _ = crud_fleet_finding.upsert(
        db_session,
        account_id=test_user.account_id,
        rule="traffic_without_runner",
        subject_key="user:named",
        state="open",
        now=datetime.now(UTC),
        evidence={"source": "gateway"},
        limitation="Not attestation",
        user_id=test_user.id,
    )
    assert row.evidence["attribution"] == {
        "device": None,
        "agents": [],
        "people": [
            {
                "id": str(test_user.id),
                "name": test_user.full_name or test_user.username or test_user.email,
            }
        ],
    }


def test_attribution_never_names_another_account(
    db_session: Session, test_user: models.User
) -> None:
    from preloop.models.crud import crud_account

    _enrolled_agent(db_session, test_user)
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Example tenant"}
    )
    row, _ = crud_fleet_finding.upsert(
        db_session,
        account_id=other.id,
        rule="unapproved_extension",
        subject_key=f"{FP}:other",
        state="open",
        now=datetime.now(UTC),
        evidence={"agent_kind": "claude_code"},
        limitation="Inventory only",
        device_key="fp:" + FP,
        user_id=test_user.id,
    )
    assert row.evidence["attribution"] == {
        "device": {"key": "fp:" + FP, "name": None},
        "agents": [],
        "people": [],
    }


def test_attribution_reads_each_device_once_per_pass(
    db_session: Session, test_user: models.User, monkeypatch
) -> None:
    from preloop.models.crud import discovery_device

    _enrolled_agent(db_session, test_user)
    calls = []
    real = discovery_device.crud_discovery_device.directory

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(discovery_device.crud_discovery_device, "directory", counted)
    now = datetime.now(UTC)
    for n in range(3):
        crud_fleet_finding.upsert(
            db_session,
            account_id=test_user.account_id,
            rule="unapproved_extension",
            subject_key=f"{FP}:pass:{n}",
            state="open",
            now=now,
            evidence={"agent_kind": "claude_code", "extension_id": f"s{n}"},
            limitation="Inventory only",
            device_key="fp:" + FP,
        )
    assert len(calls) == 1

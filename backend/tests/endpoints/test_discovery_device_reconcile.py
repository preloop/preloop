"""One machine, one device: a report that names the identity it replaces.

A container without a platform machine id first reported under the CLI's
fallback id, then under an explicit device reference. The report under the
reference names the fallback fingerprint, and the server folds that device
into the current one so the machine is counted once and its onboarded agent
stays onboarded.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from preloop.models import models
from preloop.models.crud import (
    crud_agent_approval,
    crud_discovered_agent_candidate,
    crud_discovery_device,
)
from preloop.models.crud.discovered_agent_candidate import utc_now_naive
from preloop.services.agent_policy import build_inventory
from sqlalchemy import select
from sqlalchemy.orm import Session

REPORTS = "/api/v1/agents/discovery-reports"
OLD, NEW = "a" * 64, "b" * 64
PATH_HASH = "4" * 64


def _onboard(client: Any, db: Session, account_id: Any) -> tuple[str, str]:
    """Onboard one agent under the old fingerprint; return its id."""
    client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "workspace-reconcile",
            "runtime_principal_name": "Claude Code Workspace",
        },
    )
    agent = client.get("/api/v1/agents").json()["items"][0]
    crud_discovered_agent_candidate.link_onboarded(
        db,
        account_id=account_id,
        workstation_fingerprint=OLD,
        agent_kind=agent["agent_kind"],
        managed_agent_id=agent["id"],
        config_path_hash=PATH_HASH,
        now=utc_now_naive(),
    )
    crud_discovery_device.record_report(
        db,
        account_id=account_id,
        fingerprint=OLD,
        device=None,
        cli_version=None,
        reported_by_user_id=None,
    )
    db.commit()
    return str(agent["id"]), agent["agent_kind"]


def _report(kind: str, replaces: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "workstation_fingerprint": NEW,
        "cli_version": "0.18.0",
        "os": "linux",
        "candidates": [
            {
                "agent_kind": kind,
                "config_path_hash": PATH_HASH,
                "mcp_server_count": 0,
                "enrolled": True,
            }
        ],
    }
    if replaces is not None:
        body["replaces_workstation_fingerprint"] = replaces
    return body


def _candidates(db: Session, account_id: Any) -> list[models.DiscoveredAgentCandidate]:
    model = models.DiscoveredAgentCandidate
    return list(db.scalars(select(model).where(model.account_id == account_id)))


def test_report_folds_the_replaced_device_into_the_current_one(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=one container is one device, with its agent onboarded;
    fails_when=the replaced fingerprint keeps rows, or the current device's
    candidate is not onboarded; no_claim=merging OS machine ids (the CLI sends
    only its own fallback id).
    """
    account = test_user.account_id
    agent_id, kind = _onboard(client, db_session, account)

    response = client.post(REPORTS, json=_report(kind, OLD))
    assert response.status_code == 202, response.text

    db_session.expire_all()
    rows = _candidates(db_session, account)
    assert [(r.workstation_fingerprint, r.status) for r in rows] == [(NEW, "onboarded")]
    assert str(rows[0].managed_agent_id) == agent_id
    fingerprints = {
        d["fingerprint"]
        for d in crud_discovery_device.directory(db_session, account_id=account)
    }
    assert fingerprints == {NEW}
    inventory = build_inventory(
        crud_agent_approval.sightings(
            db_session, account_id=account, include_runner_versions=True
        ),
        [],
    )
    by_kind = {item["agent_kind"]: item for item in inventory}
    assert by_kind[kind]["device_count"] == 1
    assert by_kind[kind]["not_onboarded_count"] == 0


def test_report_does_not_absorb_another_users_device(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=a reporter cannot hide a colleague's device;
    fails_when=a device last reported by another member is merged;
    no_claim=runner-only devices.
    """
    account = test_user.account_id
    _, kind = _onboard(client, db_session, account)
    other = models.User(
        id=uuid4(),
        account_id=account,
        username=f"jane-{uuid4().hex[:6]}",
        email=f"jane-{uuid4().hex[:6]}@example.com",
        full_name="Jane Doe",
    )
    db_session.add(other)
    db_session.flush()
    row = db_session.scalar(
        select(models.DiscoveryDevice).where(
            models.DiscoveryDevice.workstation_fingerprint == OLD
        )
    )
    assert row is not None
    row.reported_by_user_id = other.id
    db_session.commit()

    assert client.post(REPORTS, json=_report(kind, OLD)).status_code == 202

    db_session.expire_all()
    assert OLD in {r.workstation_fingerprint for r in _candidates(db_session, account)}


def test_report_naming_itself_as_replaced_changes_nothing(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=a self-reference is harmless; fails_when=the current device's
    rows are deleted; no_claim=none.
    """
    account = test_user.account_id
    _, kind = _onboard(client, db_session, account)
    assert client.post(REPORTS, json=_report(kind, NEW)).status_code == 202
    db_session.expire_all()
    assert {r.workstation_fingerprint for r in _candidates(db_session, account)} == {
        OLD,
        NEW,
    }

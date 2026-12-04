"""One machine, one device: a report that proves the identity it replaces.

A container without a platform machine id first reported under the CLI's
random fallback id, then under an explicit device reference. The report under
the reference carries the fallback id itself; the server recomputes its
salted fingerprint and folds that device into the current one, so the machine
is counted once, its onboarded agent stays onboarded and an ignore decision
survives. Only the salted fingerprint is ever shown to members, so naming a
colleague's device would require its fallback id.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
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
SALT = "/api/v1/agents/discovery-salt"
FALLBACK_ID = "0f" * 16
NEW = "b" * 64
PATH_HASH = "4" * 64
IGNORED_HASH = "5" * 64


def _fingerprint(salt: str, machine_id: str) -> str:
    return hmac.new(
        salt.encode(), ("preloop-workstation:v1:" + machine_id).encode(), hashlib.sha256
    ).hexdigest()


def _old_fingerprint(client: Any) -> str:
    return _fingerprint(client.get(SALT).json()["salt"], FALLBACK_ID)


def _onboard(client: Any, db: Session, account_id: Any, old: str) -> tuple[str, str]:
    """Onboard one agent and ignore another under ``old``; return id and kind."""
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
        workstation_fingerprint=old,
        agent_kind=agent["agent_kind"],
        managed_agent_id=agent["id"],
        config_path_hash=PATH_HASH,
        now=utc_now_naive(),
    )
    seen = utc_now_naive()
    db.add(
        models.DiscoveredAgentCandidate(
            id=uuid4(),
            account_id=account_id,
            workstation_fingerprint=old,
            agent_kind="cursor",
            config_path_hash=IGNORED_HASH,
            status="ignored",
            first_seen_at=seen,
            last_seen_at=seen,
        )
    )
    db.add(
        models.ExtensionPolicyDelivery(
            account_id=account_id,
            agent_kind=agent["agent_kind"],
            workstation_fingerprint=old,
            platform="linux",
            state="delivered",
            reported_at=datetime.now(UTC),
        )
    )
    crud_discovery_device.record_report(
        db,
        account_id=account_id,
        fingerprint=old,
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
            },
            {
                "agent_kind": "cursor",
                "config_path_hash": IGNORED_HASH,
                "mcp_server_count": 0,
                "enrolled": False,
            },
        ],
    }
    if replaces is not None:
        body["replaces_workstation_id"] = replaces
    return body


def _candidates(db: Session, account_id: Any) -> list[models.DiscoveredAgentCandidate]:
    model = models.DiscoveredAgentCandidate
    return list(db.scalars(select(model).where(model.account_id == account_id)))


def _fingerprints(db: Session, account_id: Any) -> set[str]:
    return {r.workstation_fingerprint for r in _candidates(db, account_id)}


def test_report_folds_the_replaced_device_into_the_current_one(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=one container is one device, its agent onboarded and its
    ignore decision kept; fails_when=the earlier fingerprint keeps rows, the
    onboarded link or the ignore is lost, or Agent types counts two devices;
    no_claim=OS machine ids (the CLI sends only its random fallback id).
    """
    account = test_user.account_id
    old = _old_fingerprint(client)
    agent_id, kind = _onboard(client, db_session, account, old)

    response = client.post(REPORTS, json=_report(kind, FALLBACK_ID))
    assert response.status_code == 202, response.text

    db_session.expire_all()
    rows = {r.agent_kind: r for r in _candidates(db_session, account)}
    assert {r.workstation_fingerprint for r in rows.values()} == {NEW}
    assert rows[kind].status == "onboarded"
    assert str(rows[kind].managed_agent_id) == agent_id
    assert rows["cursor"].status == "ignored"
    devices = crud_discovery_device.directory(db_session, account_id=account)
    assert {d["fingerprint"] for d in devices} == {NEW}
    delivery = models.ExtensionPolicyDelivery
    assert not list(
        db_session.scalars(
            select(delivery).where(delivery.workstation_fingerprint == old)
        )
    )
    inventory = build_inventory(
        crud_agent_approval.sightings(
            db_session, account_id=account, include_runner_versions=True
        ),
        [],
    )
    by_kind = {item["agent_kind"]: item for item in inventory}
    assert by_kind[kind]["device_count"] == 1
    assert by_kind[kind]["not_onboarded_count"] == 0


def test_an_id_that_is_not_the_devices_folds_nothing(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=a reporter cannot fold a colleague's device by knowing its
    fingerprint; fails_when=any id other than the one behind the fingerprint
    moves or deletes its rows; no_claim=none.
    """
    account = test_user.account_id
    old = _old_fingerprint(client)
    _, kind = _onboard(client, db_session, account, old)

    assert client.post(REPORTS, json=_report(kind, "1e" * 16)).status_code == 202

    db_session.expire_all()
    assert old in _fingerprints(db_session, account)


def test_a_fingerprint_cannot_stand_in_for_the_id(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=the visible fingerprint is not accepted as proof;
    fails_when=the schema takes a 64-hex fingerprint; no_claim=none.
    """
    old = _old_fingerprint(client)
    body = _report("claude_code", None)
    body["replaces_workstation_id"] = old
    assert client.post(REPORTS, json=body).status_code == 422


def _runner(
    account: Any, user: models.User, old: str, **state: Any
) -> models.FlowRunner:
    return models.FlowRunner(
        account_id=account,
        registered_by_user_id=user.id,
        name="runner-old",
        hostname="host.example.com",
        token_hash=uuid4().hex,
        workstation_fingerprint=old,
        **state,
    )


def test_fold_waits_while_a_connected_runner_holds_the_earlier_identity(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=a running runner's cached heartbeat cannot undo a fold;
    fails_when=the fold proceeds while a connected runner still holds the
    earlier fingerprint; no_claim=the runner's own refresh (CLI side).
    """
    account = test_user.account_id
    old = _old_fingerprint(client)
    _, kind = _onboard(client, db_session, account, old)
    db_session.add(
        _runner(
            account,
            test_user,
            old,
            status="online",
            last_heartbeat=datetime.now(UTC),
        )
    )
    db_session.commit()

    assert client.post(REPORTS, json=_report(kind, FALLBACK_ID)).status_code == 202

    db_session.expire_all()
    assert old in _fingerprints(db_session, account)


def test_a_stopped_runner_moves_with_the_folded_device(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=a machine that once ran a runner can still converge;
    fails_when=an offline runner row blocks the fold forever or keeps the
    earlier fingerprint as a runner-only device; no_claim=none.
    """
    account = test_user.account_id
    old = _old_fingerprint(client)
    _, kind = _onboard(client, db_session, account, old)
    runner = _runner(
        account,
        test_user,
        old,
        status="offline",
        last_heartbeat=datetime.now(UTC) - timedelta(days=3),
    )
    db_session.add(runner)
    db_session.commit()

    assert client.post(REPORTS, json=_report(kind, FALLBACK_ID)).status_code == 202

    db_session.expire_all()
    assert _fingerprints(db_session, account) == {NEW}
    db_session.refresh(runner)
    assert runner.workstation_fingerprint == NEW
    devices = crud_discovery_device.directory(db_session, account_id=account)
    assert {d["fingerprint"] for d in devices} == {NEW}


def test_report_naming_its_own_id_changes_nothing(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """protects=a self-reference is harmless; fails_when=the current device's
    rows are deleted; no_claim=none.
    """
    account = test_user.account_id
    old = _old_fingerprint(client)
    _, kind = _onboard(client, db_session, account, old)
    body = _report(kind, FALLBACK_ID)
    body["workstation_fingerprint"] = old
    assert client.post(REPORTS, json=body).status_code == 202
    db_session.expire_all()
    assert _fingerprints(db_session, account) == {old}

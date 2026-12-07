"""Agent-type approvals: version policy, inventory, history and permissions."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.models import models
from preloop.services.agent_policy import (
    AgentPolicy,
    build_inventory,
    evaluate,
    version_key,
    version_matches,
)

INVENTORY = "/api/v1/agents/agent-inventory"
DECISIONS = "/api/v1/agents/agent-decisions"
APPROVAL = "/api/v1/agents/agent-approvals/claude_code"
NOW = datetime(2026, 11, 30, tzinfo=UTC)


def _candidate(
    db: Session, account_id: Any, device: str, version: str | None, **extra: Any
) -> None:
    """Store one synthetic discovered Claude Code on a device."""
    db.add(
        models.DiscoveredAgentCandidate(
            id=uuid4(),
            account_id=account_id,
            workstation_fingerprint=device * 64,
            agent_kind=extra.pop("agent_kind", "claude_code"),
            config_path_hash=device * 64,
            agent_version=version,
            status=extra.pop("status", "new"),
            first_seen_at=extra.pop("first_seen_at", NOW - timedelta(days=3)),
            last_seen_at=extra.pop("last_seen_at", NOW),
            **extra,
        )
    )
    db.commit()


@pytest.mark.parametrize(
    ("policy", "version", "expected"),
    [
        (None, "2.0.0", ("needs_decision", "undecided")),
        (AgentPolicy("unknown"), "2.0.0", ("needs_decision", "undecided")),
        (AgentPolicy("unapproved"), "2.0.0", ("not_allowed", "not_allowed")),
        (AgentPolicy("approved"), None, ("approved", "approved")),
        (AgentPolicy("approved", "2.0"), None, ("needs_decision", "version_unknown")),
        (AgentPolicy("approved", "2.0"), "1.9.9", ("not_allowed", "below_minimum")),
        (AgentPolicy("approved", "2.0"), "2.0.0", ("approved", "approved")),
        (AgentPolicy("approved", "2.0"), "v2.10.1", ("approved", "approved")),
        (
            AgentPolicy("approved", None, ("2.1.*",)),
            "2.1.4",
            ("not_allowed", "blocked_version"),
        ),
        (AgentPolicy("approved", None, ("2.1.*",)), "2.10.0", ("approved", "approved")),
        (
            AgentPolicy("approved", "2.0"),
            "unknown",
            ("needs_decision", "version_unknown"),
        ),
        (
            AgentPolicy("approved", None, ("2.0.9",)),
            "dev",
            ("needs_decision", "version_unknown"),
        ),
        (
            AgentPolicy("approved", None, ("2.0.9",)),
            "2.0.9",
            ("not_allowed", "blocked_version"),
        ),
    ],
)
def test_evaluate(
    policy: AgentPolicy | None, version: str | None, expected: tuple[str, str]
) -> None:
    """protects=the documented policy table; fails_when=a missing version
    disallows an agent, a numeric compare goes lexical (2.10 < 2.9) or a
    prefix entry matches 2.10 for 2.1.*; no_claim=pre-release ordering.
    """
    assert evaluate(policy, version) == expected


def test_version_helpers() -> None:
    """protects=numeric version keys; fails_when=trailing zeros or a v prefix
    change equality; no_claim=semver pre-release precedence.
    """
    assert version_key("v2.1.0") == version_key("2.1") == (2, 1)
    assert version_key("2.10.0") > version_key("2.9.9")
    assert version_matches("2.0", "2.0.0")
    assert not version_matches("2.1.4", "2.0.*")
    # A prefix or entry with no numbers never matches every version.
    assert not version_matches("2.1.4", "abc.*")
    assert not version_matches("unknown", "dev")


def test_build_inventory_merges_devices_and_keeps_decided_types() -> None:
    """protects=one row per type, worst device wins, devices deduped across
    sources; fails_when=a type with a decision but no sightings vanishes or a
    runner and a discovery report count one device twice; no_claim=SQL.
    """

    class Row:
        def __init__(self, kind: str, state: str, **kw: Any) -> None:
            self.agent_kind = kind
            self.approval_state = state
            self.min_version = kw.get("min_version")
            self.blocked_versions = kw.get("blocked_versions")

    base = {"first_seen_at": NOW, "last_seen_at": NOW, "candidate_id": None}
    items = build_inventory(
        [
            {**base, "agent_kind": "claude_code", "version": None, "device": "a",
             "source": "discovery", "onboarded": False},
            {**base, "agent_kind": "claude_code", "version": "1.0.0", "device": "a",
             "source": "runner", "onboarded": True},
            {**base, "agent_kind": "claude_code", "version": "2.1.0", "device": "b",
             "source": "discovery", "onboarded": False},
        ],
        [Row("claude_code", "approved", min_version="2.0"), Row("cursor", "unapproved")],
    )  # fmt: skip
    by_kind = {i["agent_kind"]: i for i in items}
    claude = by_kind["claude_code"]
    assert claude["device_count"] == 2
    assert claude["verdict"] == "not_allowed"
    assert claude["not_onboarded_count"] == 1
    assert [(v["version"], v["reason"]) for v in claude["versions"]] == [
        ("2.1.0", "approved"),
        ("1.0.0", "below_minimum"),
    ]
    assert by_kind["cursor"]["verdict"] == "not_allowed"
    assert by_kind["cursor"]["device_count"] == 0
    assert items[0]["verdict"] == "not_allowed"


def test_default_changes_nothing_until_a_policy_is_set(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=upgrade safety; fails_when=an account with no policy shows any
    agent as not allowed; no_claim=none beyond protects.
    """
    _candidate(db_session, test_user.account_id, "a", "1.0.0")
    _candidate(db_session, test_user.account_id, "b", None)
    body = client.get(INVENTORY).json()
    assert body["counts"] == {"needs_decision": 1, "approved": 0, "not_allowed": 0}
    assert body["items"][0]["decision"] is None
    assert body["items"][0]["not_onboarded_count"] == 2


def test_decision_is_evaluated_recorded_and_audited(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=a decision changes the verdict, appends history and writes an
    audit row; fails_when=the policy is stored but not applied, or a change
    leaves no trail; no_claim=enforcement (record and show only).
    """
    _candidate(db_session, test_user.account_id, "a", "1.0.0")
    _candidate(db_session, test_user.account_id, "b", "2.1.0")
    response = client.put(
        APPROVAL,
        json={
            "approval_state": "approved",
            "min_version": "2.0",
            "blocked_versions": ["2.1.0", " 2.1.0 ", ""],
            "note": "Security review",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["blocked_versions"] == ["2.1.0"]
    item = client.get(INVENTORY).json()["items"][0]
    assert item["verdict"] == "not_allowed"
    assert {d["reason"] for d in item["devices"]} == {
        "below_minimum",
        "blocked_version",
    }

    assert client.put(APPROVAL, json={"approval_state": "unknown"}).status_code == 200
    events = client.get(DECISIONS).json()["items"]
    assert [(e["previous_state"], e["new_state"]) for e in events] == [
        ("approved", "unknown"),
        (None, "approved"),
    ]
    assert events[1]["min_version"] == "2.0"
    assert events[1]["decided_by"]
    audits = db_session.scalars(
        select(models.AuditLog).where(
            models.AuditLog.account_id == test_user.account_id,
            models.AuditLog.resource_id == "agent_approval",
        )
    ).all()
    assert len(audits) == 2
    assert all(
        a.user_id == test_user.id
        and a.details["new_value"]["decided_by"]["id"] == str(test_user.id)
        for a in audits
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"approval_state": "maybe"},
        {"approval_state": "approved", "min_version": ">=2"},
        {"approval_state": "approved", "blocked_versions": ["2.*.1"]},
        {"approval_state": "approved", "blocked_versions": ["abc.*"]},
        {"approval_state": "approved", "blocked_versions": ["dev"]},
        {"approval_state": "approved", "extra": 1},
    ],
)
def test_rejects_invalid_policy(client: TestClient, payload: dict[str, Any]) -> None:
    """protects=the two-field policy grammar; fails_when=a range expression or
    a malformed wildcard is stored and silently never matches; no_claim=none.
    """
    assert client.put(APPROVAL, json=payload).status_code == 422


def test_permissions(
    client: TestClient, test_viewer_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=view vs manage; fails_when=a viewer changes agent policy or a
    user without view_agents reads the inventory; no_claim=EE RBAC itself.
    """
    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    monkeypatch.setattr(
        "preloop.utils.permissions.user_holds_permission",
        lambda db, user, permission: permission == "view_agents",
    )
    client.app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    assert client.get(INVENTORY).status_code == 200
    assert client.get(DECISIONS).status_code == 200
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 403
    monkeypatch.setattr(
        "preloop.utils.permissions.user_holds_permission",
        lambda db, user, permission: False,
    )
    assert client.get(INVENTORY).status_code == 403


def test_inventory_mixes_discovery_and_runner_timestamps(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the agent types section loads when one type is seen both by a
    discovery report (naive timestamp column) and a runner (aware column);
    fails_when=comparing the two raises "can't compare offset-naive and
    offset-aware datetimes"; no_claim=ordering between equal instants.
    """
    naive = NOW.replace(tzinfo=None)
    _candidate(
        db_session,
        test_user.account_id,
        "a",
        "1.0.0",
        first_seen_at=naive - timedelta(days=3),
        last_seen_at=naive,
    )
    db_session.add(
        models.FlowRunner(
            account_id=test_user.account_id,
            registered_by_user_id=test_user.id,
            name="runner",
            hostname="runner.example.com",
            token_hash=uuid4().hex,
            status="online",
            workstation_fingerprint="b" * 64,
            harness_inventory={
                "entries": [{"harness": "claude_code", "version": "2.0.0"}]
            },
            harness_inventory_updated_at=NOW + timedelta(hours=1),
        )
    )
    db_session.commit()
    response = client.get(INVENTORY)
    assert response.status_code == 200, response.text
    claude = response.json()["items"][0]
    assert claude["device_count"] == 2
    last = datetime.fromisoformat(claude["last_seen_at"].replace("Z", "+00:00"))
    first = datetime.fromisoformat(claude["first_seen_at"].replace("Z", "+00:00"))
    assert last == NOW + timedelta(hours=1)
    assert first == NOW - timedelta(days=3)


def test_inventory_dedupes_one_device_across_naive_and_aware_sightings(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=one device seen by discovery and by its runner counts once;
    fails_when=the per-device dedupe compares a naive discovery timestamp with
    an aware runner timestamp and raises; no_claim=version precedence (both
    rows here report no version).
    """
    naive = NOW.replace(tzinfo=None)
    _candidate(
        db_session,
        test_user.account_id,
        "a",
        None,
        first_seen_at=naive - timedelta(days=3),
        last_seen_at=naive,
    )
    db_session.add(
        models.FlowRunner(
            account_id=test_user.account_id,
            registered_by_user_id=test_user.id,
            name="runner",
            hostname="runner.example.com",
            token_hash=uuid4().hex,
            status="online",
            workstation_fingerprint="a" * 64,
            harness_inventory={"entries": [{"harness": "claude_code"}]},
            harness_inventory_updated_at=NOW + timedelta(hours=2),
        )
    )
    db_session.commit()
    response = client.get(INVENTORY)
    assert response.status_code == 200, response.text
    claude = response.json()["items"][0]
    assert claude["device_count"] == 1
    last = datetime.fromisoformat(claude["last_seen_at"].replace("Z", "+00:00"))
    assert last == NOW + timedelta(hours=2)


def test_seat_linked_candidate_counts_as_onboarded(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the compliance "Agents not onboarded" count and the device
    fleet table read one onboarded rule; fails_when=a candidate a Claude
    organization seat linked to a managed agent (status still ``new``) is
    counted as not onboarded; no_claim=runner inventory sightings.
    """
    from preloop.models.crud import crud_managed_agent

    agent = crud_managed_agent.upsert_external_agent(
        db_session,
        account_id=test_user.account_id,
        session_source_type="claude_org_device",
        session_source_id=str(uuid4()),
        agent_kind="claude_code",
        display_name="Claude Code",
    )
    _candidate(
        db_session, test_user.account_id, "a", "1.0.0", managed_agent_id=agent.id
    )
    _candidate(db_session, test_user.account_id, "b", "1.0.0")
    response = client.get(INVENTORY)
    assert response.status_code == 200, response.text
    claude = response.json()["items"][0]
    assert claude["device_count"] == 2
    assert claude["not_onboarded_count"] == 1
    by_device = {d["device"]: d["onboarded"] for d in claude["devices"]}
    assert by_device == {"a" * 64: True, "b" * 64: False}


def test_candidate_is_onboarded_rule() -> None:
    """protects=the single onboarded rule; fails_when=a linked or validated
    candidate reads as not onboarded; no_claim=status validation."""
    assert models.candidate_is_onboarded("onboarded", None)
    assert models.candidate_is_onboarded("new", uuid4())
    assert not models.candidate_is_onboarded("new", None)


def _report_key(db: Session, user: models.User) -> models.ApiKey:
    """Store one synthetic binding key for a Claude organization connection."""
    from preloop.models.crud import crud_api_key

    token = "pk_" + uuid4().hex + uuid4().hex[:8]
    key = models.ApiKey(
        name=f"binding {token[-6:]}",
        key=token,
        key_hash=crud_api_key.build_key_hash(token),
        key_prefix=crud_api_key.build_key_prefix(token),
        scopes=[],
        account_id=user.account_id,
        user_id=user.id,
    )
    db.add(key)
    db.commit()
    return key


def test_inventory_names_report_sources(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the compliance subtitle credits the reporter that actually
    sent the reports; fails_when=a Claude Code plugin report is credited to
    the Preloop CLI; no_claim=per-device reporter labels.
    """
    from preloop.models.crud import crud_discovery_device

    assert client.get(INVENTORY).json()["report_sources"] == []
    connection = models.ClaudeOrgConnection(
        account_id=test_user.account_id,
        name="Example Team",
        claude_organization_uuid=str(uuid4()),
        api_key_id=_report_key(db_session, test_user).id,
        allowed_email_domains=[],
    )
    db_session.add(connection)
    db_session.commit()
    org_device = models.ClaudeOrgDevice(
        account_id=test_user.account_id,
        connection_id=connection.id,
        plugin_device_ref="c" * 64,
        user_ref="d" * 64,
        identity_state="claimed",
        first_seen_at=NOW,
        last_seen_at=NOW,
    )
    db_session.add(org_device)
    db_session.commit()
    crud_discovery_device.record_report(
        db_session,
        account_id=test_user.account_id,
        fingerprint="a" * 64,
        device=None,
        cli_version=None,
        reported_by_user_id=test_user.id,
        reported_by_org_device_id=org_device.id,
    )
    db_session.commit()
    assert client.get(INVENTORY).json()["report_sources"] == ["claude_code_plugin"]
    crud_discovery_device.record_report(
        db_session,
        account_id=test_user.account_id,
        fingerprint="b" * 64,
        device=None,
        cli_version="0.15.0",
        reported_by_user_id=test_user.id,
    )
    db_session.commit()
    assert client.get(INVENTORY).json()["report_sources"] == [
        "claude_code_plugin",
        "cli",
    ]

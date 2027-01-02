"""The first observed inventory is independent of personal decisions."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_inbox,
    crud_discovered_extension,
    crud_extension_approval,
    discovery_review,
)
from preloop.models.crud.extension_risk_check import crud_extension_risk_check
from preloop.schemas.discovered_extension import (
    ExtensionApprovalUpdate,
    ExtensionPinCreate,
)
from tests.test_discovery_rules import MANAGER, save
from tests.test_extension_inventory import (
    EXTENSIONS,
    NOW,
    REPORTS,
    extension,
    report,
    store,
)


def inbox(db: Session, user: models.User) -> list[dict[str, Any]]:
    """Use the same page and badge as the console."""
    rows, _ = console_inbox.read_page(db, user, MANAGER, kind="discoveries")
    assert console_inbox.read_counts(db, user, MANAGER)["by_kind"][
        "discoveries"
    ] == len(rows)
    return rows


def test_quiet_inventory_and_changes(
    db_session: Session, test_user: models.User
) -> None:
    """Only later additions or changes ask for attention, including queued sends."""
    db, account = db_session, test_user.account_id
    original = extension(content_hash="sha256:" + "a" * 64)
    for device in ("a", "b"):
        payload = report([original])
        payload["workstation_fingerprint"] = device * 64
        store(db, account, payload)
    assert crud_discovered_extension.count_for_account(db, account_id=account) == 1
    assert inbox(db, test_user) == []
    assert not db.scalar(select(models.NotificationEvent).filter_by(account_id=account))
    assert not db.scalar(select(models.ExtensionApproval).filter_by(account_id=account))
    assert not db.scalar(select(models.AgentApproval).filter_by(account_id=account))
    for key in ("agent:claude_code", "discovery:claude_code:plugin:reviewer@community"):
        assert not console_inbox.can_act(db, test_user, MANAGER, key, "unknown")
    later = NOW + timedelta(hours=1)
    store(
        db,
        account,
        report(
            [extension(content_hash="sha256:" + "b" * 64), extension(id="new")],
            at=later,
        ),
        now=later,
    )
    assert {row["evidence"]["extension_id"] for row in inbox(db, test_user)} == {
        "reviewer@community",
        "new",
    }


def test_empty_first_scan(db_session: Session, test_user: models.User) -> None:
    """A later installation after an empty inventory is new."""
    store(db_session, test_user.account_id, report([]))
    later = NOW + timedelta(minutes=5)
    store(db_session, test_user.account_id, report(at=later), now=later)
    assert [row["id"] for row in inbox(db_session, test_user)] == [
        "discovery:claude_code:plugin:reviewer@community"
    ]


def test_grouped_inventory(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An explicit rule keeps exact reviews and groups the first report before paging."""
    save(db_session, test_user)
    payload = report(
        [
            extension(id=f"tool-{i}", content_hash="sha256:" + "a" * 64)
            for i in range(53)
        ]
    )
    payload["device"] = {"hostname": "Example-Laptop"}
    payload["candidates"][0]["agent_version"] = "1.0"
    assert client.post(REPORTS, json=payload).status_code == 202
    summary = client.get("/api/v1/agents/discovery-summary").json()
    assert summary["types"] == ["claude_code"]
    assert summary["definitions"] == 53
    rows = inbox(db_session, test_user)
    assert len(rows) == 1
    assert "example-laptop" in rows[0]["title"]
    assert rows[0]["evidence"]["inventory_count"] == 54
    path = "/api/v1/console/inbox/inventory/" + rows[0]["evidence"]["review_id"]
    preview = client.get(path)
    assert preview.status_code == 200
    assert len(preview.json()["items"]) == 54
    assert client.post(path, json={"token": "0" * 64}).status_code == 409
    assert not db_session.scalar(
        select(models.ExtensionApproval).filter_by(account_id=test_user.account_id)
    )
    with patch("preloop.utils.audit.log_config_change") as audit:
        response = client.post(path, json={"token": preview.json()["token"]})
    assert audit.call_count == 1
    assert audit.call_args.kwargs["new_value"]["approved"] == 54
    assert response.status_code == 200
    assert response.json()["approved"] == 54
    assert not inbox(db_session, test_user)
    assert client.post(path, json={"token": preview.json()["token"]}).status_code == 409
    agent = db_session.scalar(
        select(models.AgentApproval).filter_by(account_id=test_user.account_id)
    )
    assert agent and agent.exact_version == "1.0"
    assert agent.decided_by_user_id == test_user.id


def test_upgrade_keeps_later_changes_and_rule_holds(
    db_session: Session, test_user: models.User
) -> None:
    """Pre-upgrade rows have no start marker and no implied decision."""
    from preloop.models.crud import discovery_rule, inventory_review
    from tests.test_discovery_rules import report as install

    db, account = db_session, test_user.account_id
    original = install(db, test_user, "original")
    other = install(db, test_user, "other")
    later = install(db, test_user, "added")
    changed = install(db, test_user, "edited")
    for row in (original, other, later, changed):
        row.workstation_fingerprint = "d" * 64
        row.source_kind = "local"
        row.first_seen_at = NOW
    later.first_seen_at = NOW + timedelta(hours=1)
    changed.content_changed_at = later.first_seen_at
    db.flush()
    assert {row["evidence"]["extension_id"] for row in inbox(db, test_user)} == {
        "added",
        "edited",
    }
    save(db, test_user, mode="refuse", include_backlog=True)
    held = discovery_rule.refusals(db, account)
    assert {row.subject for row in held} == {"original", "other", "added", "edited"}
    assert len(inbox(db, test_user)) == 3
    anchor = next(row for row in held if row.subject == "original")
    preview = inventory_review.review(db, test_user, anchor.id)
    assert all(item["blocked"] for item in preview["items"])
    kinds, names, count = discovery_review.notice_facts(
        db, account, {f"review:{row.id}" for row in held}
    )
    assert count == len(kinds) == 4 and len(names) == 1
    assert not db.scalar(
        select(models.ExtensionDecisionEvent).filter_by(account_id=account)
    )


def test_changed_group_is_not_accepted(
    db_session: Session, test_user: models.User
) -> None:
    """A second computer reporting different content cannot widen a bulk approval."""
    from preloop.models.crud import inventory_review

    db, account = db_session, test_user.account_id
    save(db, test_user)
    original = [
        extension(id=name, content_hash="sha256:" + "a" * 64) for name in ("one", "two")
    ]
    store(db, account, report(original))
    discovery_review.reported(db, account, "a" * 64)
    anchor = db.scalar(
        select(models.DiscoveryReview).filter_by(account_id=account, state="waiting")
    )
    assert anchor
    preview = inventory_review.review(db, test_user, anchor.id)
    second = report(original)
    second["workstation_fingerprint"] = "b" * 64
    store(db, account, second)
    discovery_review.reported(db, account, "b" * 64)
    assert len(inbox(db, test_user)) == 1
    assert len(discovery_review.active_keys(db, account)) == 2
    with pytest.raises(ValueError):
        inventory_review.review(db, test_user, anchor.id, token=preview["token"])
    current = inventory_review.review(db, test_user, anchor.id)
    later = NOW + timedelta(hours=1)
    different = report(
        [original[0], extension(id="two", content_hash="sha256:" + "b" * 64)],
        at=later,
    )
    different["workstation_fingerprint"] = "b" * 64
    store(db, account, different, now=later)
    discovery_review.reported(db, account, "b" * 64)
    with pytest.raises(ValueError):
        inventory_review.review(db, test_user, anchor.id, token=current["token"])
    updated = inventory_review.review(db, test_user, anchor.id)
    assert [i["extension_id"] for i in updated["items"] if i["ready"]] == ["one"]
    assert not db.scalar(select(models.ExtensionApproval).filter_by(account_id=account))


def test_unverified_content_stays_open(
    db_session: Session, test_user: models.User
) -> None:
    """Apply the same stored evidence limits as individual bulk reviews."""
    from preloop.models.crud import inventory_review

    db, account = db_session, test_user.account_id
    save(db, test_user)
    content = "sha256:" + "a" * 64
    store(
        db,
        account,
        report(
            [
                extension(id="one", content_hash=content),
                extension(id="two", content_hash="sha256:" + "b" * 64),
            ]
        ),
    )
    discovery_review.reported(db, account, "a" * 64)
    db.add(
        models.ExtensionContent(
            account_id=account,
            extension_kind="plugin",
            content_hash=content,
            ciphertext=b"",
            verification="partial",
            stored_count=1,
            withheld_count=1,
        )
    )
    db.flush()
    anchor = db.scalar(
        select(models.DiscoveryReview).filter_by(account_id=account, subject="one")
    )
    assert anchor
    preview = inventory_review.review(db, test_user, anchor.id)
    assert [item["extension_id"] for item in preview["items"] if item["ready"]] == [
        "two"
    ]
    assert inventory_review.review(
        db, test_user, anchor.id, token=preview["token"]
    ) == {"approved": 1}
    assert [row["evidence"]["extension_id"] for row in inbox(db, test_user)] == ["one"]


def test_version_change_without_hash(
    db_session: Session, test_user: models.User
) -> None:
    """An updated release is visible even if the device reports no file hashes."""
    db, account = db_session, test_user.account_id
    store(db, account, report([extension(version="1.0")]))
    later = NOW + timedelta(hours=1)
    store(db, account, report([extension(version="2.0")], at=later), now=later)
    assert len(inbox(db, test_user)) == 1
    event = db.scalar(select(models.NotificationEvent).filter_by(account_id=account))
    assert event and console_inbox.can_act(
        db, test_user, MANAGER, event.item, event.phase
    )


@pytest.mark.parametrize("ruled", [False, True])
@pytest.mark.parametrize(
    "case", ["first", "added", "changed", "stale", "first_read", "changed_unread"]
)
def test_decision_surfaces(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    ruled: bool,
    case: str,
) -> None:
    """Compare one installed identity across Inbox, both consoles and the fleet."""
    db, account = db_session, test_user.account_id
    if ruled:
        save(db, test_user)
    original = "sha256:" + "a" * 64
    current = extension(content_hash="sha256:" + "b" * 64)
    if case == "stale":
        crud_extension_approval.set_state(
            db,
            account_id=account,
            agent_kind="claude_code",
            extension_kind="plugin",
            extension_id=current["id"],
            decided_by_user_id=test_user.id,
            payload=ExtensionApprovalUpdate(
                approval_state="approved",
                content_scope="exact",
                pin=ExtensionPinCreate(content_hash=original),
            ),
        )
    if case in ("added", "changed"):
        previous = [] if case == "added" else [extension(content_hash=original)]
        store(db, account, report(previous))
        discovery_review.reported(db, account, "a" * 64)
    if case in ("first_read", "changed_unread"):
        # An older CLI could not read it. Once its text was known, a later
        # unreadable scan must not hide a change.
        scans = [original, None] if case == "changed_unread" else [None]
        for minute, known in enumerate(scans):
            at = NOW + timedelta(minutes=minute)
            status = "ok" if known else "unreadable"
            row = extension(content_hash=known, content_hash_status=status)
            store(db, account, report([row], at=at), now=at)
            discovery_review.reported(db, account, "a" * 64)
    later = NOW + timedelta(hours=1)
    store(db, account, report([current], at=later), now=later)
    discovery_review.reported(db, account, "a" * 64)
    db.commit()

    expected = int(ruled or case not in ("first", "first_read"))
    assert len(inbox(db, test_user)) == expected
    if not ruled:
        key = "discovery:claude_code:plugin:" + current["id"]
        kinds, names, _ = discovery_review.notice_facts(db, account, {key})
        assert len(kinds) == len(names) == expected
    directory = EXTENSIONS + "/directory"
    for state in ("waiting", "waiting_on_devices"):
        params = {"state": state}
        assert len(client.get(directory, params=params).json()["items"]) == expected
        count = client.get(directory, params={**params, "count": True}).json()
        assert count["matched"] == expected
        assert count["total"] == 1
    detail = client.get(
        directory,
        params={
            "view": "review",
            "extension_kind": "plugin",
            "agent_kind": "claude_code",
            "extension_id": current["id"],
        },
    ).json()
    assert detail["decidable"] and detail["needs_decision"] == bool(expected)
    frozen = client.get(directory + "?state=waiting&freeze=true").json()
    assert len(frozen["items"]) == expected
    classic = client.get(EXTENSIONS + "?group=extension&verdict=needs_decision")
    assert len(classic.json()["items"]) == expected
    assert (
        client.get("/api/v1/agents/discovery-summary").json()["definitions"] == expected
    )
    (device,) = client.get(EXTENSIONS + "/device-counts").json()["items"]
    assert device["needs_decision"] == expected
    assert device["total"] == 1
    devices = crud_discovered_extension.device_fingerprints(
        account_id=account, verdict="needs_decision", require_evidence=True
    )
    assert len(db.scalars(devices).all()) == expected
    counts = client.get(EXTENSIONS + "/state-counts").json()
    assert counts["verdicts"]["needs_decision"] == 1
    (entry,) = crud_extension_risk_check.inventory(db, account_id=account)
    assert entry["content_hash"] == current["content_hash"]


def test_builtin_risk_advice(db_session: Session, test_user: models.User) -> None:
    """Only built-in plugins have no files by design."""
    db, account = db_session, test_user.account_id
    store(
        db,
        account,
        report(
            [
                extension(id="cc-plugin-agents-md@builtin", source_kind="builtin"),
                extension(id="other@builtin", source_kind="builtin"),
                extension(),
            ]
        ),
    )
    entries = crud_extension_risk_check.inventory(db, account_id=account)
    assert {e["extension_id"]: e["problem"] for e in entries} == {
        "cc-plugin-agents-md@builtin": "builtin_plugin",
        "other@builtin": "builtin_plugin",
        "reviewer@community": "ok",
    }

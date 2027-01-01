"""Discoveries say what happened and when, newest first, alike items together."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud
from tests.test_extension_inventory import report as report_of
from tests.test_extension_inventory import store

MANAGER = crud.InboxAccess(manage_agents=True, view_agents=True)
NOW = datetime(2027, 3, 1, 12, tzinfo=UTC)
A, B, C = (f"sha256:{c * 64}" for c in "abc")


@pytest.fixture(autouse=True)
def _agent_type_is_decided(db_session: Session, test_user: models.User) -> None:
    """Leave only extension rows."""
    db_session.add(
        models.AgentApproval(
            account_id=test_user.account_id,
            agent_kind="codex",
            approval_state="approved",
        )
    )
    db_session.flush()


def report(
    db: Session,
    user: models.User,
    ext: str,
    *,
    kind: str = "skill",
    content: str | None = A,
    first: datetime = NOW,
    changed: datetime | None = None,
    device: str | None = None,
    **details: Any,
) -> models.DiscoveredExtension:
    """Add one present extension reported by one device."""
    row = models.DiscoveredExtension(
        account_id=user.account_id,
        workstation_fingerprint=device or uuid4().hex,
        agent_kind="codex",
        extension_kind=kind,
        extension_id=ext,
        scope="user",
        source_kind="local",
        content_hash=content,
        content_changed_at=changed,
        first_seen_at=first,
        last_seen_at=NOW,
        details=details or None,
    )
    # These are later installations on computers already reporting inventory.
    if not db.scalar(
        select(models.DiscoveryStart.id).filter_by(
            account_id=user.account_id,
            workstation_fingerprint=row.workstation_fingerprint,
            agent_kind=row.agent_kind,
        )
    ):
        db.add(
            models.DiscoveryStart(
                account_id=user.account_id,
                workstation_fingerprint=row.workstation_fingerprint,
                agent_kind=row.agent_kind,
                received_at=row.first_seen_at - timedelta(days=180),
            )
        )
    db.add(row)
    db.flush()
    return row


def approve(
    db: Session, user: models.User, ext: str, *pins: str, at: datetime = NOW
) -> models.ExtensionApproval:
    """Approve exact versions, the last one most recently."""
    row = models.ExtensionApproval(
        account_id=user.account_id,
        agent_kind="codex",
        extension_kind="skill",
        extension_id=ext,
        approval_state="approved",
        content_scope="exact",
        revision=3,
        decided_at=at,
    )
    db.add(row)
    db.flush()
    for index, content in enumerate(pins):
        db.add(
            models.ExtensionApprovalPin(
                approval_id=row.id,
                content_hash=content,
                pinned_at=at + timedelta(minutes=index),
            )
        )
    db.flush()
    return row


def text(
    db: Session, user: models.User, content: str, verification: str = "verified"
) -> None:
    """Store text for one hash."""
    db.add(
        models.ExtensionContent(
            account_id=user.account_id,
            extension_kind="skill",
            content_hash=content,
            ciphertext=b"x",
            verification=verification,
            entry_count=2,
            stored_count=2 if verification == "verified" else 1,
            withheld_count=0 if verification == "verified" else 1,
        )
    )
    db.flush()


def rows(db: Session, user: models.User) -> list[dict[str, Any]]:
    """Waiting discovery rows."""
    return crud.read_page(db, user, MANAGER, kind="discoveries", limit=50)[0]


def test_changed_row_names_the_change_its_date_and_the_approved_version(
    db_session: Session, test_user: models.User
) -> None:
    """The date is that of the change, not of the first report."""
    changed = NOW - timedelta(days=2)
    report(
        db_session,
        test_user,
        "review-notes",
        content=C,
        first=NOW - timedelta(days=40),
        changed=changed,
    )
    approve(db_session, test_user, "review-notes", A, B, at=NOW - timedelta(days=30))
    text(db_session, test_user, C)
    text(db_session, test_user, B)
    (row,) = rows(db_session, test_user)
    assert row["title"] == "Changed skill: review-notes"
    assert row["requested_at"] == changed.isoformat()
    evidence = row["evidence"]
    assert evidence["change"] == "changed"
    assert evidence["changed_at"] == changed.isoformat()
    assert evidence["content_hash"] == C
    assert evidence["baseline_hash"] == B
    assert evidence["decision_revision"] == 3
    assert evidence["text"]["state"] == "full"
    assert evidence["baseline_text"] is True


def test_unknown_change_date_is_said_and_not_invented(
    db_session: Session, test_user: models.User
) -> None:
    """Before the date was recorded, only the last decision bounds it."""
    decided = NOW - timedelta(days=30)
    report(db_session, test_user, "old", content=C, first=NOW - timedelta(days=40))
    approve(db_session, test_user, "old", A, at=decided)
    (row,) = rows(db_session, test_user)
    assert row["evidence"]["changed_at"] is None
    assert row["evidence"]["decided_at"] == decided.isoformat()
    assert row["requested_at"] == decided.isoformat()


@pytest.mark.parametrize("legacy_first", [True, False])
@pytest.mark.parametrize("routed", [False, True])
def test_a_later_device_does_not_date_an_undated_change(
    db_session: Session, test_user: models.User, legacy_first: bool, routed: bool
) -> None:
    """A second device with the same version arrives now. The change is older."""
    decided = NOW - timedelta(days=30)
    for legacy in (legacy_first, not legacy_first):
        report(
            db_session,
            test_user,
            "old",
            content=C,
            first=NOW - timedelta(days=40) if legacy else NOW,
            changed=None if legacy else NOW,
        )
    approve(db_session, test_user, "old", A, at=decided)
    if routed:
        route(db_session, test_user)
    (row,) = rows(db_session, test_user)
    assert row["evidence"]["devices"] == 2
    assert row["evidence"]["changed_at"] is None
    assert row["requested_at"] == decided.isoformat()


def test_new_row_says_new_by_kind(db_session: Session, test_user: models.User) -> None:
    """A new item is named by its kind, also an MCP server."""
    report(db_session, test_user, "tickets", kind="mcp_server")
    (row,) = rows(db_session, test_user)
    assert row["title"] == "New MCP server: tickets"
    assert row["evidence"]["change"] == "new"
    assert row["evidence"]["text"]["state"] == "none"


def test_newest_change_first(db_session: Session, test_user: models.User) -> None:
    """Newest first, by the date of the change."""
    report(db_session, test_user, "a-old", first=NOW - timedelta(days=9), content=A)
    report(db_session, test_user, "b-new", first=NOW - timedelta(days=1), content=B)
    report(
        db_session,
        test_user,
        "c-changed",
        content=C,
        first=NOW - timedelta(days=60),
        changed=NOW - timedelta(days=3),
    )
    approve(db_session, test_user, "c-changed", A, at=NOW - timedelta(days=50))
    found = [row["evidence"]["extension_id"] for row in rows(db_session, test_user)]
    assert found == ["b-new", "c-changed", "a-old"]


def test_alike_items_stay_together_across_pages(
    db_session: Session, test_user: models.User
) -> None:
    """A marketplace is one group at the place of its newest item."""
    for index in range(4):
        report(
            db_session,
            test_user,
            f"market-{index}",
            first=NOW - timedelta(days=index * 5),
            content=f"sha256:{index:064d}",
            marketplace="example-market",
        )
    report(db_session, test_user, "single", first=NOW - timedelta(days=1), content=B)
    seen: list[dict[str, Any]] = []
    cursor = None
    while True:
        page, cursor = crud.read_page(
            db_session, test_user, MANAGER, kind="discoveries", limit=2, cursor=cursor
        )
        seen += page
        if cursor is None:
            break
    assert [row["evidence"]["extension_id"] for row in seen] == [
        *(f"market-{i}" for i in range(4)),
        "single",
    ]
    groups = {row["evidence"]["group"]["key"] for row in seen[:4]}
    assert len(groups) == 1
    assert seen[0]["evidence"]["group"]["label"] == "example-market"
    assert seen[0]["evidence"]["group"]["kind"] == "marketplace"
    assert seen[0]["evidence"]["group"]["count"] == 4


def test_same_content_without_a_source_is_one_group(
    db_session: Session, test_user: models.User
) -> None:
    """The same change under two names is decided together."""
    report(db_session, test_user, "one", content=A)
    report(db_session, test_user, "two", content=A)
    report(db_session, test_user, "three", content=B)
    found = {r["evidence"]["extension_id"]: r for r in rows(db_session, test_user)}
    key = {name: row["evidence"]["group"]["key"] for name, row in found.items()}
    assert key["one"] == key["two"] != key["three"]


def test_two_open_versions_name_no_single_hash(
    db_session: Session, test_user: models.User
) -> None:
    """One step approves one exact version, so two versions need a review."""
    report(db_session, test_user, "fork", content=A)
    report(db_session, test_user, "fork", content=B)
    (row,) = rows(db_session, test_user)
    assert row["evidence"]["content_hash"] is None
    assert row["evidence"]["open_versions"] == 2


def test_an_approved_version_still_in_use_leaves_one_open_version(
    db_session: Session, test_user: models.User
) -> None:
    """During a rollout one device still runs the approved version."""
    report(db_session, test_user, "roll", content=A)
    report(db_session, test_user, "roll", content=B, changed=NOW)
    approve(db_session, test_user, "roll", A)
    (row,) = rows(db_session, test_user)
    assert row["evidence"]["content_hash"] == B
    assert row["evidence"]["open_versions"] == 1


@pytest.mark.parametrize("kind", ["steps", "assignments"])
def test_other_items_nobody_waits_for_are_newest_first(kind: str) -> None:
    """Only a caller that waits right now keeps its deadline order."""

    def entry(name: str, days: int) -> crud.InboxEntry:
        return crud.InboxEntry(
            id=name,
            kind=kind,
            priority=1,
            deadline=None,
            requested=NOW - timedelta(days=days),
            revision="1",
            eligible=True,
            title="",
            detail="",
        )

    found = sorted(
        [entry("old", 9), entry("new", 1)], key=lambda e: e.key(crud.WAITING)
    )
    assert [e.id for e in found] == ["new", "old"]


def test_a_report_records_when_the_content_changed(
    db_session: Session, test_user: models.User
) -> None:
    """A heartbeat keeps the date; other content moves it."""

    def send(content: str, at: datetime) -> models.DiscoveredExtension:
        extension = {
            "kind": "skill",
            "id": "dated",
            "source_kind": "local",
            "scope": "user",
            "content_hash": content,
        }
        store(db_session, test_user.account_id, report_of([extension], at=at), now=at)
        return (
            db_session.query(models.DiscoveredExtension)
            .filter_by(account_id=test_user.account_id, extension_id="dated")
            .one()
        )

    first, beat, change = (NOW + timedelta(days=d) for d in (0, 1, 2))
    assert send(A, first).content_changed_at == first
    assert send(A, beat).content_changed_at == first
    assert send(B, change).content_changed_at == change


def route(db: Session, user: models.User) -> None:
    """Send every kind to the Inbox through an account rule."""
    from preloop.models.crud import discovery_rule
    from preloop.schemas.discovery_rule import DiscoveryRuleDraft

    draft = DiscoveryRuleDraft.model_validate(
        {
            "enabled": True,
            "include_backlog": True,
            "agent_kinds": ["codex"],
            "extension_kinds": ["skill"],
        }
    )
    token = discovery_rule.preview(db, user, draft)["token"]
    discovery_rule.save(db, user, draft, token)


def test_routed_reviews_use_the_same_words_dates_and_order(
    db_session: Session, test_user: models.User
) -> None:
    """An account with a discovery rule reads the same list, page by page."""
    for index in range(3):
        report(
            db_session,
            test_user,
            f"market-{index}",
            first=NOW - timedelta(days=index * 5),
            content=f"sha256:{index:064d}",
            marketplace="example-market",
        )
    report(db_session, test_user, "single", first=NOW - timedelta(days=1), content=B)
    changed = NOW - timedelta(days=2)
    report(
        db_session,
        test_user,
        "edited",
        content=C,
        first=NOW - timedelta(days=60),
        changed=changed,
    )
    approve(db_session, test_user, "edited", A, at=NOW - timedelta(days=50))
    text(db_session, test_user, C)
    unrouted = [
        (row["title"], row["requested_at"]) for row in rows(db_session, test_user)
    ]
    route(db_session, test_user)
    seen: list[dict[str, Any]] = []
    cursor = None
    while True:
        page, cursor = crud.read_page(
            db_session, test_user, MANAGER, kind="discoveries", limit=1, cursor=cursor
        )
        seen += page
        if cursor is None:
            break
    assert [(row["title"], row["requested_at"]) for row in seen] == unrouted
    assert [row["title"] for row in seen] == [
        "New skill: market-0",
        "New skill: market-1",
        "New skill: market-2",
        "New skill: single",
        "Changed skill: edited",
    ]
    assert seen[0]["evidence"]["group"]["count"] == 3
    edited = seen[-1]["evidence"]
    assert edited["changed_at"] == changed.isoformat()
    assert edited["baseline_hash"] == A
    assert edited["text"]["state"] == "full"

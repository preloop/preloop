"""Frozen extension decisions and scoped discovery projections."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.models import models
from preloop.models.crud import crud_account, crud_user, extension_review
from preloop.models.crud.extension_approval import PinConflictError
from preloop.models.crud.extension_policy_delivery import record
from preloop.schemas.discovered_extension import (
    ExtensionApprovalUpdate,
    ExtensionIdentity,
)
from tests.test_extension_approve_pins_content import (
    APPROVAL,
    BULK,
    H1,
    H2,
    H3,
    KEY,
    pinned,
    report_hashes,
)
from tests.test_extension_inventory import EXTENSIONS, NOW, REPORTS, extension, report
from tests.test_extension_load_evidence_api import _evidence

DIRECTORY = EXTENSIONS + "/directory"


def read(client: TestClient, **params: Any) -> dict[str, Any]:
    """Read a scoped directory page or count."""
    response = client.get(DIRECTORY, params=params)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def draft(client: TestClient, **identity: str) -> dict[str, Any]:
    """Freeze the displayed identity and its complete hash set."""
    row = read(client, view="review", **{**KEY, **identity})
    return dict(
        approval_state="approved",
        expected_revision=row["revision"],
        evidence_revision=row["evidence_revision"],
        hashes=row["hashes"],
        idempotency_key=str(uuid4()),
    )


def test_freeze_and_replay(client: TestClient) -> None:
    """A later discovery and a competing replacement cannot widen the approval."""
    report_hashes(client, H1)
    original = draft(client)
    report_hashes(client, H1, H2)
    assert client.put(APPROVAL, json=original).status_code == 409
    first, other = draft(client), draft(client)
    first["hashes"] = [H1]
    result = client.put(APPROVAL, json=first)
    assert result.status_code == 200, result.text
    assert pinned(client) == {H1}
    assert client.put(APPROVAL, json=other).status_code == 409
    assert client.put(APPROVAL, json={**first, "hashes": [H2]}).status_code == 409
    replace = {**draft(client), "hashes": [H2], "keep_existing_pins": True}
    assert client.put(APPROVAL, json=replace).status_code == 200
    assert pinned(client) == {H1, H2}
    assert client.put(APPROVAL, json=first).json() == result.json()
    assert pinned(client) == {H1, H2}
    assert read(client, view="history", count=True, **KEY)["matched"] == 4


def test_separate_reports(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A seat's reports neither identify a device nor consume an inventory row."""
    report_hashes(client, H1, H1)
    row = read(client)["items"][0]
    assert row["loaded"] is None and row["device_count"] == 2
    for name in [KEY["extension_id"], "redacted"]:
        _evidence(
            db_session,
            test_user.account_id,
            kind="plugin",
            ext_id=name,
            seat="seat@example.com",
        )
    counts = read(client, count=True)
    assert (counts["matched"], counts["installations"], counts["reported_only"]) == (
        2,
        2,
        1,
    )
    items = read(client)["items"]
    assert all(r["loaded"]["seats"] == 1 for r in items)
    assert all("seat@example" not in str(r) for r in items)
    assert not next(r for r in items if r["extension_id"] == "redacted")["decidable"]
    installations = read(client, view="installations", **KEY)["items"]
    assert all(r["received_at"] and not r["direct"] for r in installations)
    # Seat telemetry exists, but no authenticated load source does.
    assert {r["load_evidence"] for r in installations} == {"unavailable"}
    assert {r["receipt_source"] for r in installations} == {None}
    device = installations[0]["fingerprint"]
    observed = datetime.now(UTC) - timedelta(hours=1)
    manual = client.post(
        "/api/v1/agents/extension-policy/claude_code/deliveries",
        json={
            "workstation_fingerprint": device,
            "observed_at": observed.isoformat(),
            "platform": "linux",
            "state": "not_delivered",
            "reason": "permission denied",
        },
    )
    assert manual.status_code == 200, manual.text
    after = read(client, view="installations", **KEY)["items"]
    [snapshot] = [r for r in after if r["fingerprint"] == device]
    assert datetime.fromisoformat(snapshot["delivery_at"]) == observed
    assert {r["receipt_source"] for r in after if r["fingerprint"] == device} == {
        "manual"
    }

    # A legacy snapshot written at the same instant has no receipt of its own.
    record(
        db_session,
        account_id=test_user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint=device,
        platform="linux",
        state="removed",
        policy_revision_hash=None,
        reason=None,
        target_path=None,
        reported_at=datetime.fromisoformat(manual.json()["reported_at"]),
    )
    db_session.commit()
    legacy = read(client, view="installations", **KEY)["items"]
    assert {r["receipt_source"] for r in legacy if r["fingerprint"] == device} == {None}


def test_last_page_profiles_and_kinds(client: TestClient) -> None:
    """Page by distinct keys, despite overlapping profiles and identical labels."""
    kinds = ["plugin", "skill", "command", "subagent", "hook", "mcp_server"]
    rows = [
        extension(
            id=f"tool-{i:03d}",
            kind=kinds[i % 6],
            content_hash=H1,
            **({"event": "Before", "count": 1} if kinds[i % 6] == "hook" else {}),
        )
        for i in range(212)
    ]
    for index, batch in enumerate((rows[:150], rows[149:])):
        payload = report(batch, profile_ref=f"{index + 1:064x}")
        response = client.post(REPORTS, json=payload)
        assert response.status_code == 202, response.text[:300]
    counts = read(client, count=True)
    assert counts["matched"] == 212
    assert (
        counts["snapshot"]
        == read(client)["snapshot"]
        == read(client, freeze=True)["snapshot"]
    )
    assert (
        read(client, group="kind", count=True)["snapshot"]
        == read(client, group="kind")["snapshot"]
    )
    assert counts["installations"] == 213
    assert len(read(client, group="kind")["items"]) == 6
    filters = {"sort": "-devices"}
    results = []
    for size in [50, 50, 50, 50, 12]:
        page = read(client, **filters)
        assert len(page["items"]) == size
        results.extend(page["items"])
        filters["cursor"] = page["nextCursor"]
    assert filters["cursor"] is None
    cursor = read(client)["nextCursor"]
    assert (
        client.get(DIRECTORY, params={"cursor": cursor, "query": "tool-21"}).status_code
        == 422
    )
    assert len({r["id"] for r in results}) == 212
    assert all(r["device_count"] == 1 for r in results)
    assert read(client, query="tool-21", count=True)["matched"] == 2
    assert len(read(client, query="tool-21", freeze=True)["items"]) == 2
    assert (
        read(client, view="installations", extension_id="tool-149", count=True)[
            "matched"
        ]
        == 2
    )
    assert client.get(DIRECTORY, params={"cursor": "broken"}).status_code == 422


def test_unpin_reset_and_hashless(client: TestClient) -> None:
    """Removing a final pin approves no bytes. Name exceptions require reasons."""
    report_hashes(client, H1)
    assert client.put(APPROVAL, json=draft(client)).status_code == 200
    remove = {**draft(client), "hashes": [], "remove_pin": H1}
    result = client.put(APPROVAL, json=remove)
    assert result.status_code == 200, result.text
    assert result.json()["previous_hashes"] == [H1] and not pinned(client)
    assert read(client)["items"][0]["effective_state"] == "content_changed"
    report_hashes(client, None)
    assert read(client)["items"][0]["effective_state"] == "content_unverified"
    assert (
        read(client, view="review", **KEY)["verification_reason"]
        == "No accepted hashes"
    )
    bare = draft(client)
    assert client.put(APPROVAL, json=bare).status_code == 422
    name = {**bare, "content_scope": "any"}
    assert client.put(APPROVAL, json=name).status_code == 422
    assert (
        client.put(APPROVAL, json={**name, "note": "Trusted versions"}).json()[
            "approval_mode"
        ]
        == "any_version"
    )
    reset = {**draft(client), "approval_state": "unknown", "hashes": []}
    assert client.put(APPROVAL, json=reset).json()["approval_state"] == "unknown"
    assert (
        client.put(
            APPROVAL, json={"approval_state": "approved", "hashes": [H1]}
        ).status_code
        == 422
    )


def test_frozen_batch(client: TestClient) -> None:
    """A mixed result permits a focused retry without replaying saved rows."""
    keys = [{**KEY, "extension_id": name} for name in ("alpha", "beta", "gamma")]

    def send(names: list[tuple[str, str | None]]) -> None:
        """Replace one profile's inventory."""
        data = report([extension(id=name, content_hash=h) for name, h in names])
        assert client.post(REPORTS, json=data).status_code == 202

    send([("alpha", H1), ("beta", H2), ("gamma", None)])
    drafts: list[dict[str, Any]] = [
        {**key, "decision": draft(client, **key)} for key in keys
    ]
    drafts[2]["decision"]["approval_state"] = "unapproved"
    assert (
        client.put(
            APPROVAL.replace(KEY["extension_id"], "beta"),
            json={"approval_state": "unapproved"},
        ).status_code
        == 200
    )
    other = report([extension(id="late", content_hash=H3)], profile_ref="a" * 64)
    assert client.post(REPORTS, json=other).status_code == 202
    response = client.post(BULK, json={"decisions": drafts})
    assert response.status_code == 200, response.text
    assert [i["status"] for i in response.json()["items"]] == [
        "saved",
        "conflicted",
        "skipped",
    ]
    retry = {**keys[1], "decision": draft(client, **keys[1])}
    assert client.post(BULK, json={"decisions": [retry]}).json()["count"] == 1
    assert client.post(BULK, json={"decisions": [retry]}).json()["count"] == 0
    assert read(client, view="decisions", count=True)["matched"] == 2
    assert read(client, view="history", count=True, **keys[0])["matched"] == 2
    assert read(client, extension_id="late")["items"][0]["revision"] == 0


def test_review_does_not_disclose_text(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Preflight uses only account-local file counts. Only the reader logs access."""
    from tests.test_extension_content import (
        audit_actions,
        default_skill,
        inventory,
        upload,
    )
    from tests.test_extension_content import read as disclose

    item = default_skill()
    inventory(client, [item])
    assert upload(client, [item]).status_code == 200
    key = {**KEY, "extension_kind": "skill", "extension_id": "item-0"}
    scope = read(client, view="review", **key)
    assert scope["files"][0]["verification"] == "partial"
    assert "SKILL.md" not in str(scope) and "ciphertext" not in str(scope)
    assert audit_actions(db_session, test_user.account_id) == []
    assert disclose(client, item).status_code == 200
    assert len(audit_actions(db_session, test_user.account_id)) == 1


def test_removed_decision_and_scoped_history(client: TestClient) -> None:
    """History and saved decisions remain after the last device stops reporting."""
    report_hashes(client, H1)
    client.put(APPROVAL, json=draft(client)).raise_for_status()
    other = report([extension(id="replacement")], at=NOW + timedelta(minutes=1))
    assert client.post(REPORTS, json=other).status_code == 202
    assert read(client, view="decisions", **KEY)["items"][0]["revision"] == 1
    assert read(client, view="review", **KEY)["devices"] == []
    first = read(client, view="history", limit=1, **KEY)
    second = read(client, view="history", limit=1, cursor=first["nextCursor"], **KEY)
    assert (
        not second["nextCursor"] and first["items"][0]["id"] != second["items"][0]["id"]
    )
    assert second["items"][0]["devices"] == ["a" * 64]
    assert (
        client.get(
            DIRECTORY, params={"view": "history", "extension_id": "a"}
        ).status_code
        == 422
    )
    assert read(client, view="coverage", count=True)["matched"] == 1


def test_direct_requires_authenticated_binding(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Two devices sharing a seat cannot acquire a direct load through type matching."""
    from preloop.models.crud.base import CRUDBase
    from preloop.models.crud.console_inventory import insert_batch
    from preloop.models.crud.extension_load_link import record_load

    now = datetime.now(UTC)
    agent, session = uuid4(), uuid4()
    account = test_user.account_id
    report_hashes(client, H1, H1)
    _evidence(
        db_session,
        account,
        kind="plugin",
        ext_id=KEY["extension_id"],
        seat="seat@example.com",
    )
    insert_batch(
        db_session,
        CRUDBase(models.RuntimeSession),
        [
            dict(
                id=session,
                account_id=account,
                session_source_id=str(session),
                session_source_type="custom",
                started_at=now.replace(tzinfo=None),
            )
        ],
    )
    insert_batch(
        db_session,
        CRUDBase(models.ManagedAgent),
        [
            dict(
                id=agent,
                account_id=account,
                runtime_session_id=session,
                agent_kind="claude_code",
                display_name="Example agent",
                session_source_type="custom",
                session_source_id=str(session),
                last_seen_at=now.replace(tzinfo=None),
                lifecycle_updated_at=now.replace(tzinfo=None),
            )
        ],
    )
    db_session.commit()
    assert read(client, agent_id=str(agent), attribution="direct")["items"] == []
    assert read(client, agent_id=str(agent))["items"][0]["attribution"] == "type"
    insert_batch(
        db_session,
        CRUDBase(models.DiscoveredAgentCandidate),
        [
            dict(
                account_id=account,
                managed_agent_id=agent,
                agent_kind="claude_code",
                config_path_hash="c" * 64,
                workstation_fingerprint="a" * 64,
                first_seen_at=now,
                last_seen_at=now,
            )
        ],
    )
    db_session.commit()
    assert read(client, agent_id=str(agent))["items"][0]["attribution"] == "device"
    identity = ExtensionIdentity.model_validate(KEY)
    for wrong in (True, False):
        with pytest.raises(ValueError):
            record_load(
                db_session,
                account_id=uuid4() if wrong else account,
                agent_id=agent,
                session_id=session,
                fingerprint=("a" if wrong else "b") * 64,
                identity=identity,
                observed_at=now,
            )
    record_load(
        db_session,
        account_id=account,
        agent_id=agent,
        session_id=session,
        fingerprint="a" * 64,
        identity=identity,
        observed_at=now,
    )
    db_session.commit()
    assert read(client, agent_id=str(agent), attribution="direct")["items"][0]["direct"]
    installs = read(client, agent_id=str(agent), view="installations", **KEY)["items"]
    assert [r["fingerprint"] for r in installs if r["direct"]] == ["a" * 64]
    assert {r["fingerprint"]: r["load_evidence"] for r in installs}[
        "a" * 64
    ] == "linked"
    assert all(r["load_evidence"] == "none" for r in installs if not r["direct"])
    assert client.get(DIRECTORY, params={"agent_id": str(uuid4())}).status_code == 403


def test_read_only_and_refused(
    client: TestClient, test_viewer_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hide member data, preflights and writes outside the actor's permissions."""
    report_hashes(client, H1)
    body = draft(client)
    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    permissions = {"view_agents"}
    monkeypatch.setattr(
        "preloop.utils.permissions.user_holds_permission",
        lambda db, user, permission: permission in permissions,
    )
    cast(FastAPI, client.app).dependency_overrides[get_current_active_user] = lambda: (
        test_viewer_user
    )
    scope = read(client, view="review", **KEY)
    assert scope["devices"] == [] and not scope["files"] and not scope["hashes"]
    assert read(client, count=True)["matched"] == 0
    assert client.get(DIRECTORY, params={"person_id": str(uuid4())}).status_code == 403
    assert client.put(APPROVAL, json=body).status_code == 403
    assert (
        client.post(BULK, json={"decisions": [{**KEY, "decision": body}]}).status_code
        == 403
    )
    policy = "/api/v1/agents/extension-policy/claude_code"
    assert client.get(policy + "/receipts").status_code == 200
    assert (
        client.post(
            policy + "/deliveries",
            json={
                "workstation_fingerprint": "a" * 64,
                "platform": "linux",
                "state": "removed",
            },
        ).status_code
        == 403
    )
    permissions.clear()
    assert client.get(policy + "/receipts").status_code == 403
    assert client.get(DIRECTORY, params={"view": "review", **KEY}).status_code == 403
    assert client.get(DIRECTORY, params={"count": True}).status_code == 403


def test_report_name_with_slash(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Telemetry can name a path the collector cannot accept for a decision."""
    key = {**KEY, "extension_id": "scope/name"}
    _evidence(
        db_session,
        test_user.account_id,
        kind="plugin",
        ext_id=key["extension_id"],
        seat="seat@example.com",
    )
    assert not read(client, view="review", **key)["decidable"]
    assert read(client, view="loads", count=True, **key)["matched"] == 1
    assert not read(client, freeze=True)["items"][0]["decidable"]


def test_review_changes_when_a_file_arrives(client: TestClient) -> None:
    """The same reported hash gains new evidence between opening and confirming."""
    from tests.test_extension_content import default_skill, inventory, upload

    item = default_skill()
    inventory(client, [item])
    key = {**KEY, "extension_kind": "skill", "extension_id": "item-0"}
    body = draft(client, **key)
    assert upload(client, [item]).status_code == 200
    target = APPROVAL.rsplit("/", 2)[0] + "/skill/item-0"
    assert client.put(target, json=body).status_code == 409
    assert not read(client, view="history", **key)["items"]


def test_late_discovery_invalidates_continuation(client: TestClient) -> None:
    """A continuation cannot mix snapshots, even when the new row sorts later."""
    first = report([extension(id="a"), extension(id="b")])
    assert client.post(REPORTS, json=first).status_code == 202
    page = read(client, limit=1)
    more = report([extension(id="z")], profile_ref="a" * 64)
    assert client.post(REPORTS, json=more).status_code == 202
    assert (
        client.get(DIRECTORY, params={"cursor": page["nextCursor"]}).status_code == 422
    )
    assert page["snapshot"] != read(client, freeze=True)["snapshot"]


def test_competing_reviewers(db_engine: Engine) -> None:
    """Two administrators see one revision. Only one transaction can replace it."""
    from tests.test_extension_inventory import store

    identity = ExtensionIdentity.model_validate(KEY)
    with Session(db_engine) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": "Example review"}
        ).id
        actors = [
            crud_user.create(
                db,
                obj_in={
                    "account_id": account,
                    "username": f"user-{uuid4()}",
                    "email": f"{uuid4()}@example.com",
                    "hashed_password": "synthetic",
                },
            ).id
            for _ in range(2)
        ]
        store(db, account, report([extension(content_hash=H1)]))
        db.commit()
        scope = extension_review.review(db, account, identity)
    ready = Barrier(2)

    def replace(i: int) -> str:
        """Submit different decisions over exactly the same evidence."""
        with Session(db_engine) as db:
            decision = ExtensionApprovalUpdate(
                approval_state="approved" if i else "unapproved",
                hashes=[H1] if i else [],
                idempotency_key=uuid4(),
                expected_revision=0,
                evidence_revision=scope["evidence_revision"],
            )
            ready.wait(timeout=10)
            try:
                extension_review.apply_review(
                    db,
                    account_id=account,
                    actor_id=actors[i],
                    identity=identity,
                    decision=decision,
                )
            except PinConflictError:
                db.rollback()
                return "conflicted"
            db.commit()
            return "saved"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(replace, range(2))) == ["conflicted", "saved"]
        with Session(db_engine) as db:
            assert extension_review.review(db, account, identity)["revision"] == 1
    finally:
        with Session(db_engine) as db:
            crud_account.delete(db, id=account)


def test_batch_approves_the_new_version_beside_the_approved_one(
    client: TestClient,
) -> None:
    """During a rollout one device still runs what was approved before."""
    report_hashes(client, H1)
    client.put(APPROVAL, json=draft(client)).raise_for_status()
    newer = report([extension(content_hash=H2)], profile_ref="a" * 64)
    assert client.post(REPORTS, json=newer).status_code == 202
    body = {**draft(client), "hashes": [H2]}

    def send(**changes: Any) -> dict[str, Any]:
        payload = {"decisions": [{**KEY, "decision": {**body, **changes}}]}
        response = client.post(BULK, json=payload)
        assert response.status_code == 200, response.text
        return cast(dict[str, Any], response.json()["items"][0])

    # Without keeping it, the version still in use would silently lose approval.
    assert send(keep_existing_pins=False)["status"] == "skipped"
    # A hash that is approved already is not what this decision is about.
    assert send(hashes=[H1], keep_existing_pins=True)["status"] == "skipped"
    saved = send(keep_existing_pins=True)
    assert saved["status"] == "saved"
    assert {pin["content_hash"] for pin in saved["result"]["pins"]} == {H1, H2}


def test_batch_can_confirm_a_version_that_is_approved_already(
    client: TestClient,
) -> None:
    """Approving the current version again stays possible in a batch."""
    report_hashes(client, H1)
    client.put(APPROVAL, json=draft(client)).raise_for_status()
    again = {"decisions": [{**KEY, "decision": draft(client)}]}
    assert client.post(BULK, json=again).json()["items"][0]["status"] == "saved"

"""Approve pins the exact content by default; "any version" is explicit."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_extension_approval
from preloop.models.crud.extension_approval import (
    MAX_PINS_PER_APPROVAL,
    approval_mode,
    effective_state,
)
from preloop.schemas.discovered_extension import ExtensionApprovalUpdate
from preloop.services.extension_runtime_deny import call_target, denial_reason
from tests.test_extension_approval_pins import H1, H2, H3, device_report
from tests.test_extension_inventory import APPROVAL, EXTENSIONS, REPORTS

BULK = "/api/v1/agents/extension-approvals/bulk"
EXPORT = "/api/v1/agents/extension-approvals/export"
KEY = {
    "agent_kind": "claude_code",
    "extension_kind": "plugin",
    "extension_id": "reviewer@community",
}


def report_hashes(client: TestClient, *hashes: str | None) -> None:
    """Report the reviewer plugin from one device per hash."""
    for index, content_hash in enumerate(hashes):
        fingerprint = "abcdef"[index] * 64
        response = client.post(REPORTS, json=device_report(fingerprint, content_hash))
        assert response.status_code == 202, response.text


def pinned(client: TestClient) -> set[str]:
    """The hashes the stored approval is pinned to."""
    return {pin["content_hash"] for pin in client.get(APPROVAL).json()["pins"]}


def grouped(client: TestClient) -> dict[str, Any]:
    """The reviewer plugin's account-wide aggregate row."""
    items = client.get(EXTENSIONS, params={"group": "extension"}).json()["items"]
    return next(i for i in items if i["extension_id"] == KEY["extension_id"])


def test_approve_pins_every_hash_the_server_holds(client: TestClient) -> None:
    """protects=D-1203-04 a: Approve pins current content; fails_when=a plain
    approve stores no pin, or a null-hash device becomes a pin;
    no_claim=synthetic reports stand in for the collector.
    """
    report_hashes(client, H1, H2, None)
    response = client.put(APPROVAL, json={"approval_state": "approved"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert {p["content_hash"] for p in body["pins"]} == {H1, H2}
    assert body["content_scope"] == "exact"
    assert body["approval_mode"] == "pinned"
    assert grouped(client)["approval_mode"] == "pinned"


def test_changed_content_reads_changed_then_approving_replaces(
    client: TestClient,
) -> None:
    """protects=drift after a pinned approve, and approving the new content;
    fails_when=a new hash stays Approved, or re-approving keeps the old pin by
    default or drops it when asked to keep both; no_claim=one device.
    """
    report_hashes(client, H1)
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    report_hashes(client, H2)
    assert grouped(client)["effective_state"] == "content_changed"
    response = client.get(EXTENSIONS, params={"state": "content_changed"})
    assert [i["content_hash"] for i in response.json()["items"]] == [H2]

    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    assert pinned(client) == {H2}
    assert grouped(client)["effective_state"] == "approved"

    report_hashes(client, H3)
    keep = {"approval_state": "approved", "keep_existing_pins": True}
    assert client.put(APPROVAL, json=keep).status_code == 200
    assert pinned(client) == {H2, H3}


def test_any_version_without_a_reason_clears_pins(client: TestClient) -> None:
    """A name-only approval can omit its note and accepts later content."""
    report_hashes(client, H1)
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    bare = {"approval_state": "approved", "content_scope": "any"}
    response = client.put(APPROVAL, json=bare)
    assert response.status_code == 200, response.text
    assert response.json()["approval_mode"] == "any_version"
    assert response.json()["pins"] == []
    report_hashes(client, H2)
    row = grouped(client)
    assert row["effective_state"] == "approved"
    assert row["approval_mode"] == "any_version"


def test_any_version_rejects_a_pin() -> None:
    """protects=one meaning per decision; fails_when=any-version and a pin are
    accepted together; no_claim=schema only.
    """
    with pytest.raises(ValidationError):
        ExtensionApprovalUpdate(
            approval_state="approved",
            content_scope="any",
            note="Trusted",
            pin={"content_hash": H1},
        )


def test_legacy_name_approval_keeps_its_meaning(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=existing name-only approvals are not silently changed;
    fails_when=a pre-pinning approval starts denying new content, is not
    flagged as legacy, or Pin current content does not pin; no_claim=the
    legacy row is written directly, as rows from before this change were.
    """
    report_hashes(client, H1)
    db_session.add(
        models.ExtensionApproval(
            account_id=test_user.account_id, approval_state="approved", **KEY
        )
    )
    db_session.flush()
    report_hashes(client, H1, H2)
    row = grouped(client)
    assert row["effective_state"] == "approved"
    assert row["approval_mode"] == "legacy_any_version"
    legacy = {"approval_mode": "legacy_any_version", "group": "extension"}
    listed = client.get(EXTENSIONS, params=legacy)
    assert [i["extension_id"] for i in listed.json()["items"]] == [KEY["extension_id"]]
    assert client.get(EXTENSIONS + "/state-counts").json()["legacy_any_version"] == 1
    assert client.get(APPROVAL).json()["approval_mode"] == "legacy_any_version"

    # "Pin current content" is a plain approve.
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    assert pinned(client) == {H1, H2}
    assert grouped(client)["approval_mode"] == "pinned"
    assert client.get(EXTENSIONS, params=legacy).json()["items"] == []


def test_bulk_approve_pins_each_item(client: TestClient) -> None:
    """protects=bulk approve pins too; fails_when=bulk writes a name-only
    approval; no_claim=two items, one with content and one without.
    """
    report_hashes(client, H1)
    other = {**KEY, "extension_id": "another"}
    body = {"approval_state": "approved", "extensions": [KEY, other]}
    assert client.post(BULK, json=body).status_code == 200
    assert pinned(client) == {H1}
    assert client.get(APPROVAL).json()["approval_mode"] == "pinned"
    another = client.get(APPROVAL.replace(KEY["extension_id"], "another")).json()
    assert another["pins"] == [] and another["approval_mode"] == "pinned"


def test_current_hashes_endpoint(client: TestClient) -> None:
    """protects=the confirmation can list what Approve will pin;
    fails_when=null or absent devices are listed; no_claim=none.
    """
    report_hashes(client, H2, H1, None)
    response = client.get(APPROVAL + "/current-hashes")
    assert response.status_code == 200
    assert response.json()["content_hashes"] == [H1, H2]


def test_current_contents_name_version_and_device(client: TestClient) -> None:
    """protects=the pin dialog says what each hash is;
    fails_when=a hash has no version, count or device; no_claim=none.
    """
    report_hashes(client, H1, H2, H2)
    contents = {
        item["content_hash"]: item
        for item in client.get(APPROVAL + "/current-hashes").json()["contents"]
    }
    assert set(contents) == {H1, H2}
    assert contents[H1]["device_count"] == 1
    assert len(contents[H1]["device"]) == 12
    assert contents[H2]["device_count"] == 2 and contents[H2]["device"] is None
    assert contents[H1]["versions"] == contents[H2]["versions"] == ["1.4.0"]
    assert contents[H1]["last_seen_at"]


def test_export_reports_scope_only_when_asked(client: TestClient) -> None:
    """protects=export reflects pins and any-version without breaking older
    CLIs, which reject unknown fields; fails_when=the default file gains a
    field or the opt-in file omits the scope; no_claim=none.
    """
    report_hashes(client, H1)
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    entry = client.get(EXPORT).json()["entries"][0]
    assert entry["content_hashes"] == [H1] and "content_scope" not in entry
    entry = client.get(EXPORT, params={"content_scope": "true"}).json()["entries"][0]
    assert entry["content_scope"] == "exact"
    any_version = {"approval_state": "approved", "content_scope": "any", "note": "ok"}
    assert client.put(APPROVAL, json=any_version).status_code == 200
    entry = client.get(EXPORT, params={"content_scope": "true"}).json()["entries"][0]
    assert entry["content_scope"] == "any" and entry["content_hashes"] == []


MODES = [
    # (state, scope, pins, row hash, effective, mode)
    ("approved", "exact", [], H1, "content_changed", "pinned"),
    ("approved", "exact", [], None, "approved", "pinned"),
    ("approved", "any", [], H1, "approved", "any_version"),
    ("approved", None, [], H1, "approved", "legacy_any_version"),
    ("approved", None, [H1], H2, "content_changed", "pinned"),
    ("unapproved", "exact", [H1], H1, "unapproved", None),
]


@pytest.mark.parametrize(("state", "scope", "pins", "row_hash", "eff", "mode"), MODES)
def test_scope_truth_table(
    state: str,
    scope: str | None,
    pins: list[str],
    row_hash: str | None,
    eff: str,
    mode: str | None,
) -> None:
    """protects=an exact approval with nothing pinned still guards content;
    fails_when=a hash under an empty exact approval reads approved;
    no_claim=SimpleNamespace stands in for ORM rows.
    """
    approval = SimpleNamespace(approval_state=state, content_scope=scope)
    assert (
        effective_state(SimpleNamespace(content_hash=row_hash), approval, pins) == eff
    )
    assert approval_mode(state, scope, len(pins)) == mode


def test_runtime_denies_content_under_an_empty_exact_approval() -> None:
    """protects=the hook follows the scope; fails_when=an exact approval with
    no pins lets hashed content run, or any-version denies it; no_claim=pure.
    """
    rows = [
        SimpleNamespace(
            agent_kind="claude_code",
            extension_kind="skill",
            extension_id=name,
            approval_state="approved",
            content_scope=scope,
            pinned_hashes=frozenset(),
        )
        for name, scope in (("exact-kit", "exact"), ("trusted-kit", "any"))
    ]
    exact = call_target("Skill", {"skill": "exact-kit"}, content_hash=H1)
    reason = denial_reason(exact, {"claude_code"}, rows) if exact else None
    assert reason and "changed since it was approved" in reason
    trusted = call_target("Skill", {"skill": "trusted-kit"}, content_hash=H1)
    assert trusted and denial_reason(trusted, {"claude_code"}, rows) is None


def test_crud_set_state_replaces_pins_with_current(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=the CRUD contract the endpoints share; fails_when=pins for
    absent devices survive a replace; no_claim=none.
    """
    report_hashes(client, H1)
    row = crud_extension_approval.set_state(
        db_session,
        account_id=test_user.account_id,
        decided_by_user_id=test_user.id,
        payload=ExtensionApprovalUpdate(approval_state="approved"),
        **KEY,
    )
    assert row.content_scope == "exact"
    pins = crud_extension_approval.pins_for(db_session, approval_ids=[row.id])
    assert [p["content_hash"] for p in pins[row.id]] == [H1]


def test_decision_history_records_the_scope(client: TestClient) -> None:
    """protects=Compliance history can say "any version"; fails_when=a state
    change event omits the scope it approved with; no_claim=none.
    """
    report_hashes(client, H1)
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    any_version = {"approval_state": "approved", "content_scope": "any", "note": "ok"}
    assert client.put(APPROVAL, json=any_version).status_code == 200
    assert (
        client.put(APPROVAL, json={"approval_state": "unapproved"}).status_code == 200
    )
    items = client.get("/api/v1/agents/extension-decisions").json()["items"]
    scopes = [i["content_scope"] for i in items if i["action"] == "state_changed"]
    assert sorted(scopes, key=str) == sorted(["exact", "any", None], key=str)


def report_many(
    client: TestClient, count: int, kind_id: str = "reviewer@community"
) -> None:
    """Report ``count`` devices, each with its own content hash."""
    for index in range(count):
        payload = device_report(f"{index + 1:064x}", f"sha256:{index + 1:064x}")
        if kind_id != "reviewer@community":
            for item in (
                payload["candidates"][0]["extensions"]
                + payload["evidence"]["applications"][0]["extensions"]
            ):
                item["id"] = kind_id
        assert client.post(REPORTS, json=payload).status_code == 202


def test_approve_caps_pins_at_the_limit(client: TestClient) -> None:
    """protects=a widely forked extension can still be approved;
    fails_when=a single or bulk approve over 50 hashes fails (409/500), or
    keep-both silently passes the cap; no_claim=equal device counts.
    """
    report_many(client, MAX_PINS_PER_APPROVAL + 5)
    response = client.put(APPROVAL, json={"approval_state": "approved"})
    assert response.status_code == 200, response.text
    assert len(response.json()["pins"]) == MAX_PINS_PER_APPROVAL
    body = {"approval_state": "approved", "extensions": [KEY]}
    assert client.post(BULK, json=body).status_code == 200
    assert len(pinned(client)) == MAX_PINS_PER_APPROVAL
    hashes = client.get(APPROVAL + "/current-hashes").json()["content_hashes"]
    assert len(hashes) == MAX_PINS_PER_APPROVAL


def test_keep_both_past_the_limit_is_a_clear_409(client: TestClient) -> None:
    """protects=keep-both cannot exceed the pin limit; fails_when=it 500s or
    stores more than 50 pins; no_claim=none.
    """
    report_many(client, MAX_PINS_PER_APPROVAL)
    assert client.put(APPROVAL, json={"approval_state": "approved"}).status_code == 200
    # H1 on two devices outranks the one-device hashes, so Approve wants it.
    for fingerprint in ("e" * 64, "f" * 64):
        payload = device_report(fingerprint, H1)
        assert client.post(REPORTS, json=payload).status_code == 202
    keep = {"approval_state": "approved", "keep_existing_pins": True}
    response = client.put(APPROVAL, json=keep)
    assert response.status_code == 409 and "exceed" in response.text
    assert len(pinned(client)) == MAX_PINS_PER_APPROVAL


def test_pins_cannot_be_added_to_an_any_version_approval(client: TestClient) -> None:
    """protects=the export never pairs any-version with hashes, which the CLI
    rejects; fails_when=POST /pins succeeds on an any approval; no_claim=none.
    """
    report_hashes(client, H1)
    body = {"approval_state": "approved", "content_scope": "any", "note": "ok"}
    assert client.put(APPROVAL, json=body).status_code == 200
    response = client.post(APPROVAL + "/pins", json={"content_hash": H1})
    assert response.status_code == 422
    entry = client.get(EXPORT, params={"content_scope": "true"}).json()["entries"][0]
    assert entry["content_scope"] == "any" and entry["content_hashes"] == []


def test_bulk_approve_statement_count_does_not_grow_per_item(
    client: TestClient, db_session: Session
) -> None:
    """protects=bulk approve holds the account lock briefly; fails_when=the
    pinning work issues statements per item; no_claim=counts statements, not
    time.
    """
    names = [f"kit-{index}" for index in range(30)]
    for name in names:
        report_many(client, 1, kind_id=name)

    def statements(count: int) -> int:
        seen: list[str] = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", listener)
        try:
            body = {
                "approval_state": "approved",
                "extensions": [{**KEY, "extension_id": n} for n in names[:count]],
            }
            assert client.post(BULK, json=body).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return sum("extension_approval_pin" in s for s in seen)

    # Batched inserts may split into a couple of pages; never one per item.
    assert statements(3) <= 3 and statements(30) <= 3


def test_last_unpin_of_a_pre_pinning_approval_approves_any_content(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the last-unpin warning names both outcomes; fails_when=a
    pre-pinning approval stays exact after its last pin goes, which would make
    the "approves any content again" half of the warning wrong;
    no_claim=exact approvals, covered by test_http_pinned_states_and_repin.
    """
    report_hashes(client, H1)
    db_session.add(
        models.ExtensionApproval(
            account_id=test_user.account_id, approval_state="approved", **KEY
        )
    )
    db_session.flush()
    added = client.post(APPROVAL + "/pins", json={"content_hash": H1})
    assert added.status_code == 201, added.text
    report_hashes(client, H1, H2)
    assert grouped(client)["effective_state"] == "content_changed"
    response = client.delete(f"{APPROVAL}/pins/{added.json()['id']}")
    assert response.status_code == 204, response.text
    row = grouped(client)
    assert row["approval_mode"] == "legacy_any_version"
    assert row["effective_state"] == "approved"

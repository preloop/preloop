"""Append-only device receipts: order, scope, paging and what they never prove."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account
from preloop.models.crud import extension_policy_delivery as deliveries
from preloop.models.crud import extension_receipt as receipts

URL = "/api/v1/agents/extension-policy/claude_code"
DEVICE = "d" * 64
OTHER = "e" * 64


def _report(state: str = "delivered", **extra: object) -> dict[str, object]:
    """Build a synthetic delivery report."""
    body: dict[str, object] = {
        "workstation_fingerprint": DEVICE,
        "platform": "linux",
        "state": state,
    }
    if state == "delivered":
        body["policy_revision_hash"] = "a" * 64
    else:
        body["reason"] = "permission denied"
    return {**body, **extra}


def test_manual_report_is_kept_as_a_manual_receipt(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An administrator's report is labelled manual, never as the device's own."""
    saved = client.post(URL + "/deliveries", json=_report())
    assert saved.status_code == 200, saved.text
    page = client.get(URL + "/receipts").json()
    assert page["total"] == 1
    [item] = page["items"]
    assert item["source"] == "manual"
    assert item["result"] == "delivered"
    [row] = receipts.page(
        db_session, account_id=test_user.account_id, agent_kind="claude_code"
    )
    assert str(row.id) == item["id"]
    assert row is not None and row.reported_by_user_id == test_user.id
    assert row.runner_id is None
    snapshot = deliveries.latest(
        db_session,
        account_id=test_user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint=DEVICE,
    )
    assert snapshot is not None and snapshot.receipt_id == row.id


def test_out_of_order_receipts_keep_history_and_newest_snapshot(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A delayed older reply is stored but cannot replace a newer result."""
    now = datetime.now(UTC)
    newer = _report(
        "not_delivered", observed_at=(now - timedelta(minutes=1)).isoformat()
    )
    older = _report("delivered", observed_at=(now - timedelta(hours=2)).isoformat())
    assert client.post(URL + "/deliveries", json=newer).status_code == 200
    late = client.post(URL + "/deliveries", json=older)
    assert late.status_code == 200, late.text
    # The response is the device's latest snapshot, not the late reply.
    assert late.json()["state"] == "not_delivered"
    snapshot = deliveries.latest(
        db_session,
        account_id=test_user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint=DEVICE,
    )
    assert snapshot is not None and snapshot.state == "not_delivered"
    page = client.get(URL + "/receipts").json()
    assert [i["result"] for i in page["items"]] == ["not_delivered", "delivered"]


def test_future_device_clock_is_clamped_to_receipt_time(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A device clock ahead of the server cannot pin the snapshot forever."""
    ahead = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    assert (
        client.post(URL + "/deliveries", json=_report(observed_at=ahead)).status_code
        == 200
    )
    assert (
        client.post(URL + "/deliveries", json=_report("not_delivered")).status_code
        == 200
    )
    [first, second] = client.get(URL + "/receipts").json()["items"][::-1]
    assert datetime.fromisoformat(first["observed_at"]) <= datetime.fromisoformat(
        first["received_at"]
    )
    snapshot = deliveries.latest(
        db_session,
        account_id=test_user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint=DEVICE,
    )
    assert snapshot is not None and snapshot.state == "not_delivered"
    assert second["result"] == "not_delivered"


def test_fetching_the_overlay_is_never_a_receipt(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Reading the settings a device should hold records nothing about it."""
    for platform in ("linux", "darwin", "windows"):
        assert (
            client.get(URL + f"/device-overlay?platform={platform}").status_code == 200
        )
    assert (
        receipts.count(
            db_session, account_id=test_user.account_id, agent_kind="claude_code"
        )
        == 0
    )
    page = client.get(URL + "/receipts").json()
    assert (page["total"], page["items"]) == (0, [])


def test_receipts_page_by_cursor_with_independent_total(
    client: TestClient, test_user: models.User
) -> None:
    """Totals do not depend on loaded rows and the cursor never repeats a row."""
    base = datetime.now(UTC) - timedelta(hours=1)
    for minute in range(5):
        at = (base + timedelta(minutes=minute)).isoformat()
        assert (
            client.post(URL + "/deliveries", json=_report(observed_at=at)).status_code
            == 200
        )
    assert (
        client.post(
            URL + "/deliveries", json=_report(workstation_fingerprint=OTHER)
        ).status_code
        == 200
    )
    seen: list[str] = []
    cursor = None
    while True:
        query = f"?fingerprint={DEVICE}&limit=2" + (
            f"&cursor={cursor}" if cursor else ""
        )
        page = client.get(URL + "/receipts" + query).json()
        assert page["total"] == 5
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 5
    assert client.get(URL + "/receipts").json()["total"] == 6
    assert client.get(URL + "/receipts?cursor=%25bad").status_code == 400


def test_receipts_are_scoped_to_the_reader_account(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Another account's receipt for the same fingerprint is never visible."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other Org", "is_active": True}
    )
    receipts.append(
        db_session,
        account_id=other.id,
        agent_kind="claude_code",
        workstation_fingerprint=DEVICE,
        source="manual",
        platform="linux",
        result="delivered",
        policy_revision_hash="b" * 64,
        reason=None,
        target_path=None,
        observed_at=None,
    )
    db_session.flush()
    page = client.get(URL + f"/receipts?fingerprint={DEVICE}").json()
    assert (page["total"], page["items"]) == (0, [])
    assert (
        deliveries.latest(
            db_session,
            account_id=test_user.account_id,
            agent_kind="claude_code",
            workstation_fingerprint=DEVICE,
        )
        is None
    )


def test_delayed_first_receipt_preserves_pre_upgrade_snapshot(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An old observation must not supersede a snapshot from an earlier writer."""
    deliveries.record(
        db_session,
        account_id=test_user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint=DEVICE,
        platform="linux",
        state="not_delivered",
        policy_revision_hash=None,
        reason="unavailable",
        target_path=None,
    )
    db_session.commit()
    observed = datetime.now(UTC) - timedelta(hours=2)
    result = client.post(
        URL + "/deliveries", json=_report(observed_at=observed.isoformat())
    )
    assert result.status_code == 200
    assert result.json()["state"] == "not_delivered"
    assert client.get(URL + "/receipts").json()["total"] == 1


def test_observation_requires_an_offset(client: TestClient) -> None:
    """Time zone ambiguity must be rejected before comparing observation times."""
    result = client.post(
        URL + "/deliveries", json=_report(observed_at="2026-01-03T00:00:00")
    )
    assert result.status_code == 422
    assert client.get(URL + "/receipts").json()["total"] == 0

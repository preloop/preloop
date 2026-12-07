"""``loaded`` and evidence-only items on the extension inventory (issue #2869).

Every test names its card: ``protects`` (the observable), ``fails_when``
(the wrong result it rejects) and ``no_claim`` (what green does not prove).
Evidence rows are inserted directly; the OTLP path that writes them is
covered by ``tests/endpoints/test_telemetry_extension_evidence.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from tests.test_extension_inventory import REPORTS, extension, report

EXTENSIONS = "/api/v1/agents/discovery-extensions"
APPROVALS = "/api/v1/agents/extension-approvals"


def _evidence(
    db: Session,
    account_id: Any,
    *,
    kind: str,
    ext_id: str,
    seat: str,
    days_ago: int = 1,
) -> None:
    when = datetime.now(UTC) - timedelta(days=days_ago)
    db.add(
        models.ExtensionLoadEvidence(
            account_id=account_id,
            seat_email=seat,
            agent_kind="claude_code",
            extension_kind=kind,
            extension_id=ext_id,
            first_loaded_at=when,
            last_loaded_at=when,
        )
    )
    db.commit()


def _grouped(client: TestClient, **params: str) -> list[dict[str, Any]]:
    response = client.get(EXTENSIONS, params={"group": "extension", **params})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_loaded_is_null_without_any_evidence(
    client: TestClient, test_user: models.User
) -> None:
    """protects=an account that never sent telemetry gets ``loaded: null`` on
    grouped and device rows, so the console can tell "telemetry off" from
    "not loaded"; fails_when=a zero-seat object appears without evidence;
    no_claim=none beyond protects."""
    assert client.post(REPORTS, json=report()).status_code == 202
    assert _grouped(client)[0]["loaded"] is None
    assert client.get(EXTENSIONS).json()["items"][0]["loaded"] is None


def test_loaded_counts_distinct_seats_within_ninety_days(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=``loaded.seats`` counts distinct seats with evidence in the
    last 90 days and ``last_loaded_at`` is the latest of them; an inventory
    row without evidence gets zero seats and a null time once the account
    has any evidence; fails_when=older evidence is counted, seats are
    double counted, or the zero case is null; no_claim=time zones of the
    console's relative time (frontend tests)."""
    payload = report([extension(), extension(id="formatter@community")])
    assert client.post(REPORTS, json=payload).status_code == 202
    account = test_user.account_id
    for seat, days in (
        ("jane.doe@example.com", 2),
        ("john.doe@example.com", 1),
        ("old.seat@example.com", 91),
    ):
        _evidence(
            db_session,
            account,
            kind="plugin",
            ext_id="reviewer@community",
            seat=seat,
            days_ago=days,
        )
    rows = {row["extension_id"]: row for row in _grouped(client)}
    loaded = rows["reviewer@community"]["loaded"]
    assert loaded["seats"] == 2
    last = datetime.fromisoformat(loaded["last_loaded_at"])
    assert datetime.now(UTC) - last < timedelta(days=1, hours=1)
    assert rows["formatter@community"]["loaded"] == {
        "seats": 0,
        "last_loaded_at": None,
    }
    assert not rows["reviewer@community"]["evidence_only"]


def test_mcp_server_seen_only_in_telemetry_is_listed_and_approvable(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=an MCP server present only in evidence appears in the account
    view as ``evidence_only`` with zero devices, accepts an approval, and
    then shows as approved; it is hidden under device or source filters and
    on later pages; fails_when=it is missing, claims devices, cannot be
    decided, or leaks into a single device's list; no_claim=hooks the
    runtime check enforces from that decision (C5)."""
    assert client.post(REPORTS, json=report()).status_code == 202
    _evidence(
        db_session,
        test_user.account_id,
        kind="mcp_server",
        ext_id="example-docs",
        seat="jane.doe@example.com",
    )
    rows = {row["extension_id"]: row for row in _grouped(client)}
    server = rows["example-docs"]
    assert server["evidence_only"] is True
    assert server["device_count"] == 0
    assert server["source_kinds"] == []
    assert server["approval_state"] == "unknown"
    assert server["loaded"]["seats"] == 1

    decided = client.put(
        f"{APPROVALS}/claude_code/mcp_server/example-docs",
        json={"approval_state": "approved"},
    )
    assert decided.status_code == 200, decided.text
    approved = _grouped(client, state="approved")
    assert [row["extension_id"] for row in approved] == ["example-docs"]
    assert "example-docs" not in {
        row["extension_id"] for row in _grouped(client, state="unknown")
    }
    filtered = _grouped(client, source_kind="third_party_marketplace")
    assert "example-docs" not in {row["extension_id"] for row in filtered}
    device_rows = client.get(EXTENSIONS, params={"fingerprint": "a" * 64}).json()
    assert "example-docs" not in {row["extension_id"] for row in device_rows["items"]}


def test_evidence_for_an_inventoried_extension_is_not_duplicated(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=evidence for an extension a device inventory lists only fills
    that row's ``loaded``; fails_when=a second, evidence-only row appears
    for the same identity; no_claim=none beyond protects."""
    assert client.post(REPORTS, json=report()).status_code == 202
    _evidence(
        db_session,
        test_user.account_id,
        kind="plugin",
        ext_id="reviewer@community",
        seat="jane.doe@example.com",
    )
    rows = _grouped(client)
    assert [row["extension_id"] for row in rows] == ["reviewer@community"]
    assert rows[0]["loaded"]["seats"] == 1

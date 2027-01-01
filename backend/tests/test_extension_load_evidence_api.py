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


def test_evidence_only_rows_page_through_the_cursor_within_the_limit(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=telemetry-only extensions follow the device rows through the
    same ``next_cursor``, every page holds at most ``limit`` items, and each
    extension appears exactly once; fails_when=rows past a fixed cap are
    never listed, a page exceeds the caller's limit, or a page repeats
    rows; no_claim=ordering between device and telemetry-only rows beyond
    "device rows first"."""
    assert client.post(REPORTS, json=report()).status_code == 202
    names = [f"server-{n:02d}" for n in range(7)]
    for name in names:
        _evidence(
            db_session,
            test_user.account_id,
            kind="mcp_server",
            ext_id=name,
            seat="jane.doe@example.com",
        )
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params = {"group": "extension", "limit": "3"}
        if cursor:
            params["cursor"] = cursor
        page = client.get(EXTENSIONS, params=params)
        assert page.status_code == 200, page.text
        body = page.json()
        assert len(body["items"]) <= 3
        seen += [row["extension_id"] for row in body["items"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert seen == ["reviewer@community", *names]
    bad = client.get(
        EXTENSIONS, params={"group": "extension", "cursor": "ev.not-base64!"}
    )
    assert bad.status_code == 422


def test_evidence_only_approval_states_cost_no_query_per_row(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the account view reads the decisions of telemetry-only rows
    in the same query, so the statement count does not grow with them, and
    the ``state`` filter still applies; fails_when=one approval lookup runs
    per evidence-only row; no_claim=query plans or index use."""
    from sqlalchemy import event

    assert client.post(REPORTS, json=report()).status_code == 202
    engine = db_session.get_bind()

    def count_statements() -> int:
        statements: list[str] = []

        def record(*args: Any) -> None:
            if args[2].lstrip().upper().startswith("SELECT"):
                statements.append(args[2])

        event.listen(engine, "before_cursor_execute", record)
        try:
            _grouped(client)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return len(statements)

    _evidence(
        db_session,
        test_user.account_id,
        kind="mcp_server",
        ext_id="server-a",
        seat="jane.doe@example.com",
    )
    few = count_statements()
    for n in range(6):
        _evidence(
            db_session,
            test_user.account_id,
            kind="mcp_server",
            ext_id=f"server-b{n}",
            seat="jane.doe@example.com",
        )
        client.put(
            f"{APPROVALS}/claude_code/mcp_server/server-b{n}",
            json={"approval_state": "approved"},
        )
    assert count_statements() == few
    approved = _grouped(client, state="approved")
    assert sorted(row["extension_id"] for row in approved) == [
        f"server-b{n}" for n in range(6)
    ]


def test_waiting_extensions_split_by_where_they_were_seen(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=the directory's waiting total is the installed part, which is
    the number Agents and Devices state, plus the part only reports name, and
    each part lists its own rows; fails_when=a part counts or lists a row of
    the other; no_claim=the strip's words (frontend tests)."""
    from tests.test_extension_inventory import NOW

    first = report([], at=NOW - timedelta(minutes=1))
    assert client.post(REPORTS, json=first).status_code == 202
    assert client.post(REPORTS, json=report()).status_code == 202
    for name in ("only-reported", "also-reported"):
        _evidence(
            db_session,
            test_user.account_id,
            kind="mcp_server",
            ext_id=name,
            seat="jane.doe@example.com",
        )
    directory = EXTENSIONS + "/directory"

    def read(state: str) -> tuple[int, set[str]]:
        params = {"state": state}
        count = client.get(directory, params={**params, "count": "true"})
        rows = client.get(directory, params=params)
        assert count.status_code == rows.status_code == 200, rows.text
        return count.json()["matched"], {
            row["extension_id"] for row in rows.json()["items"]
        }

    assert read("waiting_on_devices") == (1, {"reviewer@community"})
    assert read("waiting_reported") == (2, {"only-reported", "also-reported"})
    total, rows = read("waiting")
    assert total == len(rows) == 3
    summary = client.get("/api/v1/agents/discovery-summary").json()
    assert summary["definitions"] == 1

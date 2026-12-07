"""Extension load evidence from Claude Code telemetry (issue #2869).

The fixture is an OTLP logs export with the shapes Claude Code 2.1.337 sent
to a local sink on 2026-12-07, identities replaced with synthetic values.
Every test names its card: ``protects`` (the observable), ``fails_when``
(the wrong result it rejects) and ``no_claim`` (what green does not prove).
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from preloop.api.auth.key_scopes import TELEMETRY_INGEST_SCOPE
from preloop.api.endpoints import telemetry_otlp
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_claude_org_connection,
    crud_claude_org_device,
    crud_extension_load_evidence,
)
from preloop.models.models.api_usage import ApiUsage
from preloop.services import otlp_telemetry as otlp

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures/otlp/claude_code_extension_events.json"
)
LOGS = "/api/v1/telemetry/otlp/v1/logs"
ORG = "11111111-2222-4333-8444-555555555555"
OTHER_ORG = "99999999-2222-4333-8444-555555555555"
SESSION_1 = "5f0c2a8e-0000-4000-8000-000000000001"
SESSION_2 = "5f0c2a8e-0000-4000-8000-000000000002"
SEAT = "jane.doe@example.com"
#: Content markers in the fixture that must never be stored or logged.
FIXTURE_SECRETS = ("FIXTURE-PROMPT", "FIXTURE-BASH-COMMAND", "FIXTURE-TOOL-INPUT")

EXPECTED = {
    ("plugin", "preloop@preloop"),
    ("plugin", "cc-plugin-sec-default@builtin"),
    ("hook", "SessionStart"),
    ("hook", "PreToolUse"),
    ("mcp_server", "preloop"),
    ("mcp_server", "claude.ai Example Docs"),
    ("skill", "example-probe"),
}


@pytest.fixture(autouse=True)
def _reset_rate_limits() -> Any:
    telemetry_otlp.reset_rate_limits()
    yield
    telemetry_otlp.reset_rate_limits()


def _payload(
    *, org: str = ORG, session: str = SESSION_1, redact: bool = False
) -> dict[str, Any]:
    raw = FIXTURE.read_text(encoding="utf-8")
    raw = (
        raw.replace("{{ORG_ID}}", org)
        .replace("{{SESSION_ID}}", session)
        .replace("{{ACCOUNT_UUID}}", "00000000-0000-4000-8000-0000000000aa")
    )
    doc = json.loads(raw)
    doc.pop("_comment", None)
    if redact:
        names = {
            "plugin.name",
            "marketplace.name",
            "server_name",
            "skill.name",
        }
        for record in doc["resourceLogs"][0]["scopeLogs"][0]["logRecords"]:
            for attr in record["attributes"]:
                if attr["key"] in names:
                    attr["value"] = {"stringValue": "third-party"}
    return doc


def _key(db: Session, user: models.User, context: dict[str, Any] | None = None) -> str:
    token = "pk_" + uuid.uuid4().hex + uuid.uuid4().hex[:8]
    db.add(
        models.ApiKey(
            name=f"otlp ingest {token[-6:]}",
            key=token,
            key_hash=crud_api_key.build_key_hash(token),
            key_prefix=crud_api_key.build_key_prefix(token),
            scopes=[TELEMETRY_INGEST_SCOPE],
            account_id=user.account_id,
            user_id=user.id,
            context_data=context,
        )
    )
    db.commit()
    return token


@pytest.fixture
def connection(
    db_session: Session, test_user: models.User
) -> models.ClaudeOrgConnection:
    binding = _key(db_session, test_user)
    binding_row = crud_api_key.get_by_key(db_session, key=binding)
    row = models.ClaudeOrgConnection(
        account_id=test_user.account_id,
        name="Example Team",
        claude_organization_uuid=ORG,
        api_key_id=binding_row.id,
        allowed_email_domains=[],
    )
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def bound_key(
    db_session: Session, test_user: models.User, connection: models.ClaudeOrgConnection
) -> str:
    return _key(db_session, test_user, {"claude_org_connection_id": str(connection.id)})


def _post(client: TestClient, token: str, doc: dict[str, Any]) -> Any:
    return client.post(
        LOGS,
        content=json.dumps(doc).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )


def _rows(db: Session, account_id: Any) -> list[models.ExtensionLoadEvidence]:
    return list(
        db.execute(
            select(models.ExtensionLoadEvidence).where(
                models.ExtensionLoadEvidence.account_id == account_id
            )
        ).scalars()
    )


def _snapshot(db: Session, account_id: Any) -> dict[tuple[str, str], tuple]:
    db.expire_all()
    return {
        (row.extension_kind, row.extension_id): (
            row.seat_email,
            row.version,
            row.scope,
            row.session_count,
            row.last_session_id,
            row.first_loaded_at,
            row.last_loaded_at,
        )
        for row in _rows(db, account_id)
    }


# --- unit: event reduction -------------------------------------------------


def _attrs(**extra: Any) -> dict[str, Any]:
    return {
        "session.id": SESSION_1,
        "organization.id": ORG,
        "user.email": "Jane.Doe@Example.com",
        **extra,
    }


NOW = datetime(2026, 12, 7, 1, 0)


@pytest.mark.parametrize(
    ("event", "attrs", "expected"),
    [
        (
            "plugin_loaded",
            {
                "plugin.name": "preloop",
                "marketplace.name": "preloop",
                "plugin.version": "0.3.0",
                "plugin.scope": "org",
            },
            ("plugin", "preloop@preloop", "0.3.0", "org"),
        ),
        (
            "hook_registered",
            {"hook_event": "PreToolUse", "hook_source": "pluginHook"},
            ("hook", "PreToolUse", None, "pluginHook"),
        ),
        (
            "mcp_server_connection",
            {
                "server_name": "preloop",
                "server_scope": "managed",
                "status": "connected",
            },
            ("mcp_server", "preloop", None, "managed"),
        ),
        (
            "skill_activated",
            {"skill.name": "example-probe", "skill.source": "projectSettings"},
            ("skill", "example-probe", None, "projectSettings"),
        ),
    ],
)
def test_evidence_event_reduces_each_kind(
    event: str, attrs: dict[str, Any], expected: tuple
) -> None:
    """protects=each of the four load events maps to kind, id, version and
    scope as the device collector names them, with the email lowercased;
    fails_when=a plugin id lacks its marketplace, a hook is named by its
    plugin, or the email keeps its case; no_claim=events from a Claude Code
    version whose attribute names differ from the 2.1.337 capture."""
    reduced = otlp.evidence_event(event, _attrs(**attrs), NOW)
    assert reduced is not None
    assert (
        reduced.extension_kind,
        reduced.extension_id,
        reduced.version,
        reduced.scope,
    ) == expected
    assert reduced.seat_email == "jane.doe@example.com"
    assert reduced.session_id == SESSION_1


@pytest.mark.parametrize("withheld", ["third-party", "<redacted>"])
def test_evidence_event_stores_withheld_names_as_redacted(withheld: str) -> None:
    """protects=a name Claude Code withheld is stored under the id
    ``redacted`` for every kind; fails_when=the placeholder is stored as a
    name or the event is dropped (losing the count); no_claim=placeholders
    other than the two observed values."""
    for event, attrs in (
        ("plugin_loaded", {"plugin.name": withheld, "marketplace.name": withheld}),
        ("mcp_server_connection", {"server_name": withheld, "status": "connected"}),
        ("skill_activated", {"skill.name": withheld}),
    ):
        reduced = otlp.evidence_event(event, _attrs(**attrs), NOW)
        assert reduced is not None and reduced.extension_id == "redacted", event


def test_evidence_event_skips_servers_that_did_not_connect() -> None:
    """protects=only a connected MCP server counts as loaded; fails_when=a
    failed or disconnected server is recorded as loaded; no_claim=statuses
    Claude Code may add later."""
    for status in ("failed", "disconnected"):
        attrs = _attrs(server_name="example", status=status)
        assert otlp.evidence_event("mcp_server_connection", attrs, NOW) is None


def test_drop_foreign_organizations_filters_only_bound_keys() -> None:
    """protects=a bound key keeps only events of its organization (case
    folded) and counts the rest; an unbound key keeps everything;
    fails_when=a foreign or org-less event survives, or an account-wide key
    loses events; no_claim=none beyond protects."""

    def extraction() -> otlp.Extraction:
        result = otlp.Extraction()
        for org in (ORG.upper(), OTHER_ORG, None):
            attrs = {"organization.id": org} if org else {}
            result.logs.append(otlp.LogEvent("api_request", attrs, NOW, "k"))
            item = otlp.evidence_event(
                "skill_activated", _attrs(**{"skill.name": "s"}), NOW
            )
            assert item is not None
            item.organization_id = org
            result.evidence.append(item)
        return result

    before = otlp.metrics_snapshot().get("org_mismatch_dropped", 0)
    bound = extraction()
    assert otlp.drop_foreign_organizations(bound, ORG) == 4
    assert len(bound.logs) == 1 and len(bound.evidence) == 1
    assert bound.org_mismatch == 4 and bound.rejected == 4
    assert otlp.metrics_snapshot()["org_mismatch_dropped"] == before + 4
    unbound = extraction()
    assert otlp.drop_foreign_organizations(unbound, None) == 0
    assert len(unbound.logs) == 3 and len(unbound.evidence) == 3


# --- integration: the OTLP route -------------------------------------------


def test_fixture_creates_rows_and_resend_changes_nothing(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    bound_key: str,
    connection: models.ClaudeOrgConnection,
) -> None:
    """protects=the recorded export yields one row per (seat, extension) for
    the seven loaded extensions, bound to the connection, and posting it
    again leaves every row identical; fails_when=a non-connected MCP server
    or tool_decision is stored, a re-send bumps session_count or times, or
    rows lose the connection; no_claim=exports split across several
    requests out of order."""
    response = _post(client, bound_key, _payload())
    assert response.status_code == 200, response.text
    rows = _rows(db_session, test_user.account_id)
    assert {(row.extension_kind, row.extension_id) for row in rows} == EXPECTED
    assert {row.connection_id for row in rows} == {connection.id}
    assert {row.seat_email for row in rows} == {SEAT}
    assert {row.agent_kind for row in rows} == {"claude_code"}
    assert {row.session_count for row in rows} == {1}
    plugin = next(row for row in rows if row.extension_id == "preloop@preloop")
    assert (plugin.version, plugin.scope) == ("0.3.0", "org")
    before = _snapshot(db_session, test_user.account_id)

    again = _post(client, bound_key, _payload())
    assert again.status_code == 200
    assert _snapshot(db_session, test_user.account_id) == before


def test_new_session_increments_session_count(
    client: TestClient, db_session: Session, test_user: models.User, bound_key: str
) -> None:
    """protects=a new session id raises session_count by one on every row and
    moves last_session_id, and re-sending the first session does not count
    it again; fails_when=the count stays at one, doubles, or the older
    session is counted twice; no_claim=sessions older than the 7-day dedup
    window replayed later."""
    assert _post(client, bound_key, _payload()).status_code == 200
    assert _post(client, bound_key, _payload(session=SESSION_2)).status_code == 200
    assert _post(client, bound_key, _payload()).status_code == 200
    db_session.expire_all()
    rows = _rows(db_session, test_user.account_id)
    assert {row.session_count for row in rows} == {2}
    assert {row.last_session_id for row in rows} == {SESSION_2}


def test_foreign_organization_events_are_dropped_and_counted(
    client: TestClient, db_session: Session, test_user: models.User, bound_key: str
) -> None:
    """protects=a bound key's export stamped with another organization stores
    nothing (evidence or usage), reports the records as rejected and raises
    the org mismatch counter; fails_when=any row lands or the drop is
    silent; no_claim=a member forging the right organization id, which this
    check cannot stop (documented)."""
    before = otlp.metrics_snapshot().get("org_mismatch_dropped", 0)
    response = _post(client, bound_key, _payload(org=OTHER_ORG))
    assert response.status_code == 200
    partial = response.json()["partialSuccess"]
    # Seven evidence events and the api_request carried the wrong org.
    assert otlp.metrics_snapshot()["org_mismatch_dropped"] == before + 8
    assert "another organization" in partial["errorMessage"]
    assert _rows(db_session, test_user.account_id) == []
    usage = db_session.execute(
        select(ApiUsage).where(ApiUsage.account_id == test_user.account_id)
    ).all()
    assert usage == []


def test_unbound_key_stores_evidence_without_org_check(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=an account-wide ingest key (no connection) keeps its events
    whatever organization they carry, with a null connection; fails_when=the
    org check also applies to unbound keys; no_claim=none beyond
    protects."""
    token = _key(db_session, test_user)
    assert _post(client, token, _payload(org=OTHER_ORG)).status_code == 200
    rows = _rows(db_session, test_user.account_id)
    assert {(row.extension_kind, row.extension_id) for row in rows} == EXPECTED
    assert {row.connection_id for row in rows} == {None}


def test_redacted_export_keeps_counts_under_redacted(
    client: TestClient, db_session: Session, test_user: models.User, bound_key: str
) -> None:
    """protects=with tool details off the named kinds collapse into one
    ``redacted`` row per kind and hooks keep their event names;
    fails_when=``third-party`` is stored as a name or redacted events are
    dropped; no_claim=how the console renders the rows (frontend tests)."""
    assert _post(client, bound_key, _payload(redact=True)).status_code == 200
    ids = {
        (row.extension_kind, row.extension_id)
        for row in _rows(db_session, test_user.account_id)
    }
    assert ids == {
        ("plugin", "redacted"),
        ("mcp_server", "redacted"),
        ("skill", "redacted"),
        ("hook", "SessionStart"),
        ("hook", "PreToolUse"),
    }


def test_evidence_leaves_claimed_device_claimed(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    bound_key: str,
    connection: models.ClaudeOrgConnection,
) -> None:
    """protects=an export carrying a claimed device's session id and email
    leaves the device ``claimed``; fails_when=telemetry verifies (or
    rejects) a device; no_claim=the routed-request path that does verify."""
    device = models.ClaudeOrgDevice(
        account_id=test_user.account_id,
        connection_id=connection.id,
        plugin_device_ref="a" * 64,
        user_ref="b" * 64,
        seat_email=SEAT,
        last_session_id=SESSION_1,
        identity_state="claimed",
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db_session.add(device)
    db_session.commit()
    assert _post(client, bound_key, _payload()).status_code == 200
    db_session.expire_all()
    stored = crud_claude_org_device.get(db_session, id=device.id)
    assert stored.identity_state == "claimed"
    assert stored.verified_at is None


def test_api_request_in_the_same_export_is_still_reconciled(
    client: TestClient, db_session: Session, test_user: models.User, bound_key: str
) -> None:
    """protects=the usage event riding in the same export still becomes one
    imported usage row; fails_when=evidence routing swallows api_request or
    sends a load event into usage reconciliation; no_claim=the full usage
    rules, covered by test_telemetry_otlp.py unchanged."""
    assert _post(client, bound_key, _payload()).status_code == 200
    rows = (
        db_session.execute(
            select(ApiUsage).where(
                ApiUsage.account_id == test_user.account_id,
                ApiUsage.action_type == "imported_usage",
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].meta_data["otlp_request_id"] == "req_01EXAMPLEAPI"


def test_no_prompt_command_or_tool_input_is_stored_or_logged(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    bound_key: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects=no table and no log line holds the fixture's prompt, Bash
    command or tool input; fails_when=any row of any table or any captured
    log record contains one of them; no_claim=logs written by processes
    other than this test's app (proxies, access logs)."""
    caplog.set_level(logging.DEBUG)
    assert _post(client, bound_key, _payload()).status_code == 200
    assert _rows(db_session, test_user.account_id)
    tables = db_session.execute(
        text(
            "SELECT quote_ident(table_name) FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
    ).scalars()
    for table in tables:
        for marker in FIXTURE_SECRETS:
            hits = db_session.execute(
                text(f"SELECT count(*) FROM {table} t WHERE t::text LIKE :m"),
                {"m": f"%{marker}%"},
            ).scalar()
            assert hits == 0, f"{marker} stored in {table}"
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for marker in FIXTURE_SECRETS:
        assert marker not in logged


def test_purge_removes_rows_older_than_ninety_days(
    db_session: Session, test_user: models.User
) -> None:
    """protects=the discovery purge's evidence step deletes rows last loaded
    more than 90 days ago and keeps newer ones; fails_when=old rows survive
    or recent rows go; no_claim=the sweeper's schedule."""
    now = datetime.now(timezone.utc)
    for ext_id, age in (("old", 91), ("recent", 89)):
        db_session.add(
            models.ExtensionLoadEvidence(
                account_id=test_user.account_id,
                seat_email=SEAT,
                extension_kind="skill",
                extension_id=ext_id,
                first_loaded_at=now - timedelta(days=age),
                last_loaded_at=now - timedelta(days=age),
            )
        )
    db_session.commit()
    assert crud_extension_load_evidence.purge_expired(db_session, now=now) == 1
    assert [row.extension_id for row in _rows(db_session, test_user.account_id)] == [
        "recent"
    ]


def test_connection_delete_keeps_evidence_with_null_connection(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    bound_key: str,
    connection: models.ClaudeOrgConnection,
) -> None:
    """protects=deleting a connection keeps its evidence rows with a null
    connection (ON DELETE SET NULL); fails_when=the delete fails on the
    foreign key or cascades the evidence away; no_claim=none beyond
    protects."""
    assert _post(client, bound_key, _payload()).status_code == 200
    crud_claude_org_connection.delete_connection(db_session, connection=connection)
    db_session.expire_all()
    rows = _rows(db_session, test_user.account_id)
    assert len(rows) == len(EXPECTED)
    assert {row.connection_id for row in rows} == {None}


def test_connection_delete_folds_into_existing_unbound_rows(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    bound_key: str,
    connection: models.ClaudeOrgConnection,
) -> None:
    """protects=deleting a connection whose seats also have unbound rows for
    the same extensions (an account-wide key, or an earlier connection to
    the same organization) succeeds and leaves one row per (seat,
    extension) with both rows' sessions summed; fails_when=SET NULL hits
    the NULLS NOT DISTINCT key and the delete raises; no_claim=none
    beyond protects."""
    unbound = _key(db_session, test_user)
    assert _post(client, unbound, _payload(session=SESSION_1)).status_code == 200
    assert _post(client, bound_key, _payload(session=SESSION_2)).status_code == 200
    assert len(_rows(db_session, test_user.account_id)) == 2 * len(EXPECTED)

    crud_claude_org_connection.delete_connection(db_session, connection=connection)
    db_session.expire_all()
    rows = _rows(db_session, test_user.account_id)
    assert {(row.extension_kind, row.extension_id) for row in rows} == EXPECTED
    assert len(rows) == len(EXPECTED)
    assert {row.connection_id for row in rows} == {None}
    assert {row.session_count for row in rows} == {2}


def test_reduced_event_keeps_no_other_attribute() -> None:
    """protects=the reduced event has exactly the evidence row's fields, so
    tool details in a load event cannot reach storage or logs;
    fails_when=a field outside the table is added to the reduction;
    no_claim=none beyond protects."""
    fields = set(otlp.EvidenceEvent.__dataclass_fields__)
    assert fields == {
        "extension_kind",
        "extension_id",
        "version",
        "scope",
        "seat_email",
        "session_id",
        "organization_id",
        "timestamp",
    }
    assert copy.copy(otlp.EVIDENCE_LOG_EVENTS).isdisjoint({"tool_decision"})

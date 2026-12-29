"""Plugin reports, decision set and connection policy (issue #2865).

Real routes and models; the device token comes from a real claim. Each test
docstring carries its card (protects / fails_when / no_claim).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_claude_org_device,
    crud_extension_approval,
    crud_flow_runner,
)
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.models.models.audit_log import AuditLog
from preloop.models.models.flow_runner import INVENTORY_ONLY_SOURCE
from preloop.schemas.discovered_extension import (
    ExtensionApprovalUpdate,
    ExtensionPinCreate,
)
from preloop.schemas.extension_policy import EnforcementOptions, PolicyUpdate
from preloop.services import extension_runtime_deny
from preloop.services.claude_org_plugin_report import bootstrap_action
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    API,
    _claim,
    _claim_body,
    _ref,
    account_admin,
    org,
)

REPORT = "/api/v1/claude-org/devices/report"
DECISIONS = "/api/v1/claude-org/devices/decisions"
STATUS = "/api/v1/claude-org/devices/status"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/claude_org_plugin"
H1 = "sha256:" + "1" * 64
H2 = "sha256:" + "2" * 64
TSV = {"Accept": "text/tab-separated-values"}


def _ext(kind: str, ident: str, content_hash: str | None = H1, **extra: Any) -> dict:
    return {
        "kind": kind,
        "id": ident,
        "scope": "user",
        "project_ref": None,
        "version": None,
        "content_hash": content_hash,
        "content_hash_status": "ok",
        **extra,
    }


def _report(extensions: list[dict], **extra: Any) -> dict:
    body = {
        "schema": "preloop.plugin-report.v1",
        "session_id": "5f0c2a8e-0000-4000-8000-000000000001",
        "rev": None,
        "plugin_version": "1.0.0",
        "claude_code_version": "2.1.337",
        "trigger": "session_start",
        "kind_completeness": {
            "skill": "complete",
            "command": "complete",
            "subagent": "complete",
            "plugin": "complete",
            "hook": "failed",
            "mcp_server": "failed",
        },
        "extensions": extensions,
        "bootstrap": {"state": "none", "reason": None, "cli_version": None},
    }
    body.update(extra)
    return body


@pytest.fixture
def device(client: TestClient, org: dict) -> dict[str, Any]:  # noqa: F811 (imported fixture)
    """A claimed device on a connection with discovery on."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    return {
        **claimed,
        "org": org,
        "auth": {"Authorization": f"Bearer {claimed['token']}"},
    }


def _post(client: TestClient, device: dict, body: dict) -> Any:
    return client.post(REPORT, json=body, headers=device["auth"])


def _rows(client: TestClient) -> list[dict]:
    response = client.get("/api/v1/agents/discovery-extensions?limit=200")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _runtime_deny(db: Session, user: models.User, on: bool = True) -> None:
    row = policies.get(db, account_id=user.account_id, agent_kind="claude_code")
    policies.upsert(
        db,
        account_id=user.account_id,
        agent_kind="claude_code",
        payload=PolicyUpdate(
            marketplaces=[],
            options=EnforcementOptions(deny_unapproved_at_runtime=on),
        ),
        expected_revision=row.revision if row else 0,
        user_id=user.id,
    )
    db.commit()


def _decide(
    db: Session, user: models.User, kind: str, ident: str, state: str, **extra: Any
) -> models.ExtensionApproval:
    row = crud_extension_approval.set_state(
        db,
        account_id=user.account_id,
        agent_kind="claude_code",
        extension_kind=kind,
        extension_id=ident,
        decided_by_user_id=user.id,
        payload=ExtensionApprovalUpdate(approval_state=state, **extra),
    )
    db.commit()
    return row


def _tsv_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if not line.startswith("#")]


# --------------------------------------------------------------------------
# Report route
# --------------------------------------------------------------------------


def test_report_creates_rows_once(client: TestClient, device: dict) -> None:
    """protects=criterion 1: two skills and one plugin become three discovered
    extension rows with effective_state unknown, and an identical second report
    adds none; fails_when=rows are missing, duplicated or pre-approved;
    no_claim=how Compliance renders them (same list endpoint it reads)."""
    body = _report(
        [
            _ext("skill", "release-notes"),
            _ext("skill", "pdf-tools"),
            _ext("plugin", "formatter@example-market", version="1.4.0"),
        ]
    )
    first = _post(client, device, body)
    assert first.status_code == 200, first.text
    rows = _rows(client)
    assert sorted(r["extension_id"] for r in rows) == [
        "formatter@example-market",
        "pdf-tools",
        "release-notes",
    ]
    assert {r["effective_state"] for r in rows} == {"unknown"}
    assert _post(client, device, body).status_code == 200
    assert len(_rows(client)) == 3


def test_removal_follows_kind_completeness(client: TestClient, device: dict) -> None:
    """protects=criterion 2: a skill missing from a report with skill complete is
    marked absent, while a kind reported as failed is untouched (mcp_server
    here: the plugin layer never lists hooks, see the next test);
    fails_when=absence is inferred for a kind the plugin could not list;
    no_claim=subagent removals (the discovery models never prove them)."""
    everything = {
        k: "complete"
        for k in ("skill", "command", "subagent", "plugin", "hook", "mcp_server")
    }
    first = _report(
        [_ext("skill", "old-skill"), _ext("mcp_server", "example-db", None)],
        kind_completeness=everything,
    )
    assert _post(client, device, first).status_code == 200
    assert {r["extension_id"] for r in _rows(client)} == {"old-skill", "example-db"}
    later = _report([], kind_completeness={**everything, "mcp_server": "failed"})
    assert _post(client, device, later).status_code == 200
    assert {r["extension_id"] for r in _rows(client)} == {"example-db"}


def test_subset_completeness_keeps_unlisted_kinds(
    client: TestClient, device: dict
) -> None:
    """protects=a report listing only some kinds as complete never proves the
    absence of a kind it did not list; fails_when=the app is treated as
    complete and an unlisted kind's rows are marked absent; no_claim=none
    beyond protects."""
    everything = {
        k: "complete"
        for k in ("skill", "command", "subagent", "plugin", "hook", "mcp_server")
    }
    first = _report(
        [_ext("skill", "kept-skill"), _ext("plugin", "gone@example-market")],
        kind_completeness=everything,
    )
    assert _post(client, device, first).status_code == 200
    later = _report([], kind_completeness={"plugin": "complete"})
    assert _post(client, device, later).status_code == 200
    assert {r["extension_id"] for r in _rows(client)} == {"kept-skill"}


def test_hook_entries_are_refused(client: TestClient, device: dict) -> None:
    """protects=hook rows never come from the plugin layer, so hook absence can
    never be inferred from it; fails_when=a hook entry is accepted or answers
    500; no_claim=none beyond protects."""
    response = _post(client, device, _report([_ext("hook", "PreToolUse")]))
    assert response.status_code == 422
    assert _rows(client) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(unexpected=True),
        lambda b: b.update(extensions=[_ext("skill", f"s{i}") for i in range(201)]),
        lambda b: b.update(extensions=[_ext("skill", "bad\x07id")]),
        lambda b: b.update(extensions=[_ext("skill", "s", content_hash="sha256:XYZ")]),
        lambda b: b.update(extensions=[_ext("skill", "s", unexpected=1)]),
        lambda b: b.update(extensions=[_ext("skill", "é" * 65)]),
    ],
    ids=[
        "unknown-field",
        "201-extensions",
        "control-char",
        "bad-hash",
        "ext-field",
        "id-bytes",
    ],
)
def test_report_body_rejected(client: TestClient, device: dict, mutate: Any) -> None:
    """protects=criterion 3: malformed reports are refused with 422 and store
    nothing; fails_when=any of them is accepted; no_claim=none beyond protects."""
    body = _report([_ext("skill", "ok")])
    mutate(body)
    assert _post(client, device, body).status_code == 422
    assert _rows(client) == []


def test_report_over_size_limit_is_413(client: TestClient, device: dict) -> None:
    """protects=bodies over 256 KiB with a declared length are refused with 413;
    fails_when=an oversized body is processed; no_claim=none beyond protects."""
    body = json.dumps(_report([_ext("skill", "x")], rev="r" * 80)) + " " * 300_000
    response = client.post(
        REPORT,
        content=body,
        headers={**device["auth"], "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_oversized_malformed_body_is_413_not_422(
    client: TestClient, device: dict
) -> None:
    """protects=the limit applies before the body is parsed, so an oversized
    malformed body is refused for its size; fails_when=FastAPI parses it first
    and answers 422; no_claim=none beyond protects."""
    response = client.post(
        REPORT,
        content=b"{" * 300_000,
        headers={**device["auth"], "Content-Type": "application/json"},
    )
    assert response.status_code == 413


@pytest.mark.asyncio
async def test_report_over_size_limit_stops_reading_chunked_body(
    client: TestClient, device: dict
) -> None:
    """protects=oversized streamed inventory is rejected at the byte limit;
    fails_when=the endpoint keeps reading or omits the 413 report_too_large;
    no_claim=ASGI transport supplies chunks without a network proxy.
    """

    async def chunks() -> AsyncIterator[bytes]:
        yield b"[" + b" " * (128 * 1024 - 1)
        yield b" " * (128 * 1024 + 1)
        pytest.fail("the oversized report body was read past the limit")

    async with AsyncClient(
        transport=ASGITransport(app=client.app), base_url="http://testserver"
    ) as async_client:
        response = await async_client.post(
            REPORT,
            content=chunks(),
            headers={**device["auth"], "Content-Type": "application/json"},
        )
    assert "content-length" not in response.request.headers
    assert response.status_code == 413
    assert response.json() == {"detail": {"code": "report_too_large"}}


def test_chunked_body_within_limit_is_accepted(
    client: TestClient, device: dict
) -> None:
    """protects=the bounded read hands the buffered body to validation intact;
    fails_when=a streamed report is lost or refused; no_claim=none beyond
    protects."""
    body = json.dumps(_report([_ext("skill", "streamed")])).encode()

    def chunks() -> Any:
        yield body[:10]
        yield body[10:]

    response = client.post(
        REPORT,
        content=chunks(),
        headers={**device["auth"], "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert [r["extension_id"] for r in _rows(client)] == ["streamed"]


def test_report_response_policy_notice_and_block(
    client: TestClient, device: dict
) -> None:
    """protects=the response carries the connection policy, a notice pending on
    the first report only, bootstrap start in auto mode, and block.stale when
    the seat's rev differs; fails_when=any field is missing or the notice
    repeats; no_claim=how the plugin displays the notice (#2863)."""
    first = _post(client, device, _report([], rev="sha256:" + "0" * 64)).json()
    assert first["policy"] == {
        "discovery": True,
        "fail_mode": "open",
        "decision_max_age_s": 86400,
        "unknown_policy": "allow",
        "allow_opt_out": True,
        "notice": {"pending": True, "org_name": "Example Team", "mode": "auto"},
    }
    assert first["bootstrap"] == {"action": "start", "mode": "auto"}
    assert first["block"]["stale"] is True
    current = first["block"]["current_rev"]
    second = _post(client, device, _report([], rev=current)).json()
    assert second["policy"]["notice"]["pending"] is False
    assert second["block"] == {"current_rev": current, "stale": False}


def test_runner_device_stores_no_rows(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=criterion 8: once the device has a runner, plugin extensions are
    not stored and policy still returns; fails_when=both layers report rows;
    no_claim=the CLI's own report (#2866)."""
    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Example runner",
            "token_hash": "0" * 64,
        },
    )
    row = crud_claude_org_device.get(db_session, id=device["device_id"])
    row.runner_id = runner.id
    db_session.commit()
    response = _post(client, device, _report([_ext("skill", "release-notes")]))
    assert response.status_code == 200
    assert response.json()["policy"]["discovery"] is True
    assert response.json()["bootstrap"]["action"] == "none"
    assert _rows(client) == []


def test_discovery_off_stores_nothing(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=criterion 9: with discovery off the report stores nothing and
    says discovery false, and decisions is empty even with runtime deny on;
    fails_when=rows are stored or denials are served; no_claim=none."""
    _runtime_deny(db_session, test_user)
    _decide(db_session, test_user, "skill", "release-notes", "unapproved")
    org = device["org"]  # noqa: F811 (imported fixture)
    assert (
        client.patch(
            f"{API}/{org['id']}", json={"discovery_enabled": False}
        ).status_code
        == 200
    )
    response = _post(client, device, _report([_ext("skill", "release-notes")]))
    assert response.status_code == 200
    assert response.json()["policy"]["discovery"] is False
    assert response.json()["bootstrap"]["action"] == "none"
    assert _rows(client) == []
    tsv = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert _tsv_lines(tsv.text) == []


def test_cross_device_isolation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,  # noqa: F811 (imported fixture)
) -> None:
    """protects=criterion 10: a device's report touches only its own rows and its
    pinned decisions use only its own hashes; fails_when=device B's empty
    complete report removes device A's skill, or A's hash allows B;
    no_claim=none beyond protects."""
    a = _claim(client, org["key"], _claim_body(org["id"])).json()
    b = _claim(
        client, org["key"], _claim_body(org["id"], plugin_device_ref=_ref("machine-2"))
    ).json()
    ha = {"Authorization": f"Bearer {a['token']}"}
    hb = {"Authorization": f"Bearer {b['token']}"}
    assert (
        client.post(
            REPORT, json=_report([_ext("skill", "shared", H1)]), headers=ha
        ).status_code
        == 200
    )
    assert (
        client.post(
            REPORT, json=_report([_ext("skill", "shared", H2)]), headers=hb
        ).status_code
        == 200
    )
    assert client.post(REPORT, json=_report([]), headers=hb).status_code == 200
    rows = _rows(client)
    assert [(r["extension_id"], r["content_hash"]) for r in rows] == [("shared", H1)]
    _runtime_deny(db_session, test_user)
    _decide(
        db_session,
        test_user,
        "skill",
        "shared",
        "approved",
        pin=ExtensionPinCreate(content_hash=H1),
    )
    assert "allow" in client.get(DECISIONS, headers={**ha, **TSV}).text.splitlines()[1]
    assert "deny" in client.get(DECISIONS, headers={**hb, **TSV}).text.splitlines()[1]


# --------------------------------------------------------------------------
# Decision set
# --------------------------------------------------------------------------


def test_decisions_empty_without_runtime_deny(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=criterion 4 (first half): with deny_unapproved_at_runtime off the
    set has zero entry lines even when a skill is unapproved;
    fails_when=a decision is served the account did not turn on;
    no_claim=none beyond protects."""
    _decide(db_session, test_user, "skill", "release-notes", "unapproved")
    response = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/tab-separated-values")
    header = response.text.splitlines()[0].split("\t")
    assert header[0] == "#preloop.decisions.v1"
    assert "unknown=allow" in header
    assert _tsv_lines(response.text) == []


def test_unapproved_skill_is_the_only_deny_line(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=criterion 4: with runtime deny on and one skill unapproved the TSV
    has exactly that line with deny and an org-named reason that never carries
    the admin's note; fails_when=extra lines, wrong decision, or the note leaks;
    no_claim=none beyond protects."""
    _runtime_deny(db_session, test_user)
    _decide(
        db_session,
        test_user,
        "skill",
        "release-notes",
        "unapproved",
        note="internal note text",
    )
    _decide(db_session, test_user, "skill", "other-agent-skill", "unapproved")
    row = crud_extension_approval.get(
        db_session,
        account_id=test_user.account_id,
        agent_kind="claude_code",
        extension_kind="skill",
        extension_id="other-agent-skill",
    )
    row.agent_kind = "codex"
    db_session.commit()
    response = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert _tsv_lines(response.text) == [
        "skill\trelease-notes\tdeny\tNot approved by Example Team"
    ]
    assert "internal note text" not in response.text


def test_review_link_falls_back_to_the_request_base_url(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    device: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=review of #2941: with no PRELOOP_URL configured the report and
    decisions routes build the review link from the request's base URL (the
    report route used to raise NameError on that path); fails_when=either
    route errors or links to an empty host; no_claim=a configured URL (test
    above)."""
    from preloop.config import settings

    monkeypatch.setattr(settings, "preloop_url", "")
    _runtime_deny(db_session, test_user)
    response = _post(client, device, _report([_ext("skill", "deploy-check")]))
    assert response.status_code == 200, response.text
    tsv = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert tsv.status_code == 200, tsv.text
    (line,) = [x for x in _tsv_lines(tsv.text) if "deploy-check" in x]
    assert (
        "(http://testserver/console/settings/compliance/extensions/claude_code/"
        "skill/deploy-check)"
    ) in line


def test_block_denies_reported_extensions_nobody_decided(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=issue #2872 gap 1: under Block an extension the device reported
    with no decision is denied with the shared undecided reason and the console
    link, as the CLI route words it; built-ins never reported, the managed MCP
    server, a definition of an approved plugin and the namesake of a decided
    skill stay allowed; fails_when=an undecided skill runs under Block or Block
    breaks a built-in; no_claim=the hook's lookup (plugin tests)."""
    _runtime_deny(db_session, test_user)
    for kind, ident in (
        ("plugin", "formatter@example-market"),
        ("skill", "release-notes"),
    ):
        _decide(db_session, test_user, kind, ident, "approved", content_scope="any")
    body = _report(
        [
            _ext("skill", "deploy-check"),
            _ext("subagent", "helper"),
            _ext("mcp_server", "preloop"),
            _ext("skill", "formatter:fmt"),
            _ext("command", "release-notes"),
            _ext("plugin", "other@example-market"),
        ]
    )
    response = _post(client, device, body)
    assert response.status_code == 200, response.text
    assert response.json()["decisions"]["changed"] is True
    tsv = client.get(DECISIONS, headers={**device["auth"], **TSV})
    lines = _tsv_lines(tsv.text)
    assert "unknown=allow" in tsv.text.splitlines()[0].split("\t")
    from preloop.config import settings

    root = ((settings.preloop_url or "").strip() or "http://testserver").rstrip("/")
    base = f"{root}/console/settings/compliance/extensions/claude_code"
    hint = (
        "The tool did not run. Ask an administrator to review it in Console > "
        "Extensions ({url}) before asking Claude to retry."
    )
    skill = (
        "Blocked by Preloop: the skill 'deploy-check' has not been reviewed for "
        "this account yet, and this account blocks extensions nobody has approved."
    )
    agent = (
        "Blocked by Preloop: the custom subagent 'helper' has not been reviewed "
        "for this account yet, and this account blocks extensions nobody has "
        "approved."
    )
    assert sorted(lines) == sorted(
        [
            "plugin\tformatter@example-market\tallow\t",
            "skill\trelease-notes\tallow\t",
            "skill\tdeploy-check\tdeny\t"
            + skill
            + " "
            + hint.format(url=f"{base}/skill/deploy-check"),
            "subagent\thelper\tdeny\t"
            + agent
            + " "
            + hint.format(url=f"{base}/subagent/helper"),
        ]
    )
    as_json = client.get(DECISIONS, headers=device["auth"]).json()
    denied = {e["id"]: e for e in as_json["entries"] if e["decision"] == "deny"}
    assert set(denied) == {"deploy-check", "helper"}
    # Approving it removes the deny line; the next fetch says so.
    _decide(
        db_session, test_user, "skill", "deploy-check", "approved", content_scope="any"
    )
    again = _tsv_lines(client.get(DECISIONS, headers={**device["auth"], **TSV}).text)
    assert "skill\tdeploy-check\tallow\t" in again


def test_warn_allows_and_reports_undecided_extensions(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=issue #2872 gap 1 (Warn): with runtime deny off the undecided
    skill is reported as a row and gets no deny line; fails_when=Warn blocks a
    call or drops the report; no_claim=the fleet finding (fleet tests)."""
    _runtime_deny(db_session, test_user, on=False)
    response = _post(client, device, _report([_ext("skill", "deploy-check")]))
    assert response.status_code == 200, response.text
    assert {r["extension_id"] for r in _rows(client)} >= {"deploy-check"}
    tsv = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert _tsv_lines(tsv.text) == []


def test_denial_messages_fixture_mirrors_the_source() -> None:
    """protects=one source of truth for the denial wording: the fixture the CLI
    tests read equals extension_runtime_deny.MESSAGES; fails_when=the server
    and the CLI word a denial differently; no_claim=none beyond protects."""
    fixture = json.loads((FIXTURES / "denial_messages.json").read_text())
    assert fixture == extension_runtime_deny.MESSAGES


@pytest.mark.parametrize(
    ("kind", "ident"),
    [
        ("skill", "release-notes"),
        ("plugin", "formatter@example-market"),
        ("mcp_server", "example-db"),
    ],
)
def test_pinned_approval_follows_reported_hash(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    device: dict,
    kind: str,
    ident: str,
) -> None:
    """protects=criterion 5: reported h1 with pin h1 is allow; after the device
    reports h2 both formats deny with the content-changed reason and the
    revision differs; the JSON form also carries the pin;
    fails_when=the pin is ignored or the revision does not move;
    no_claim=hashing on the device (#2863)."""
    _runtime_deny(db_session, test_user)
    _decide(
        db_session,
        test_user,
        kind,
        ident,
        "approved",
        pin=ExtensionPinCreate(content_hash=H1),
    )
    reason = "Content changed since approval by Example Team"
    missing = client.get(DECISIONS, headers=device["auth"]).json()["entries"][0]
    assert (missing["decision"], missing["reason"]) == ("deny", reason)
    assert _post(client, device, _report([_ext(kind, ident, H1)])).status_code == 200
    first = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert _tsv_lines(first.text) == [f"{kind}\t{ident}\tallow\t"]
    approved = client.get(DECISIONS, headers=device["auth"]).json()["entries"][0]
    assert (approved["decision"], approved["reason"]) == ("allow", "")
    assert _post(client, device, _report([_ext(kind, ident, H2)])).status_code == 200
    second = client.get(DECISIONS, headers={**device["auth"], **TSV})
    assert _tsv_lines(second.text) == [f"{kind}\t{ident}\tdeny\t{reason}"]
    assert second.headers["etag"] != first.headers["etag"]
    as_json = client.get(
        DECISIONS, headers={**device["auth"], "Accept": "application/json"}
    ).json()
    assert as_json["entries"] == [
        {
            "kind": kind,
            "id": ident,
            "decision": "deny",
            "reason": reason,
            "pins": [H1],
            "content_scope": "exact",
        }
    ]


def test_if_none_match_gives_304_and_report_says_changed(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=criterion 6: If-None-Match with the current revision returns 304
    with an empty body, and the report's decisions.changed turns false once the
    device fetched the revision and true when it moves; fails_when=the cache
    can never be reused or never refreshed; no_claim=none beyond protects."""
    assert _post(client, device, _report([])).json()["decisions"]["changed"] is True
    fetched = client.get(DECISIONS, headers={**device["auth"], **TSV})
    etag = fetched.headers["etag"]
    again = client.get(
        DECISIONS, headers={**device["auth"], **TSV, "If-None-Match": etag}
    )
    assert again.status_code == 304
    assert again.content == b""
    assert _post(client, device, _report([])).json()["decisions"]["changed"] is False
    _runtime_deny(db_session, test_user)
    _decide(db_session, test_user, "skill", "release-notes", "unapproved")
    assert _post(client, device, _report([])).json()["decisions"]["changed"] is True


def test_revision_is_stable_and_truncates(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=the revision ignores the generated time and the set is cut at the
    line cap with truncated=1; fails_when=every fetch looks changed or the cap
    is ignored; no_claim=the 2,000 default itself (lowered here)."""
    from preloop.services import extension_decision_set as builder

    entries = [builder.Entry("skill", f"s{i}", "deny", "x") for i in range(3)]
    a = builder.DecisionSet(
        entries,
        "allow",
        False,
        builder._revision(entries, "allow", False),
        datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    b = builder.DecisionSet(
        entries, "allow", False, a.revision, datetime(2026, 1, 2, tzinfo=timezone.utc)
    )
    assert (
        builder.render_tsv(a).splitlines()[1:] == builder.render_tsv(b).splitlines()[1:]
    )
    _runtime_deny(db_session, test_user)
    for i in range(3):
        _decide(db_session, test_user, "skill", f"s{i}", "unapproved")
    monkeypatch.setattr(builder, "MAX_LINES", 2)
    device = SimpleNamespace(
        account_id=test_user.account_id,
        workstation_fingerprint=None,
        plugin_device_ref="a" * 64,
        user_ref="b" * 64,
    )
    built = builder.build(db_session, device=device, org_name="Example Org")
    assert built.truncated is True and len(built.entries) == 2
    assert "truncated=1" in builder.render_tsv(built).splitlines()[0]


def test_truncation_keeps_deny_and_pinned_lines(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=the line cap cuts plain allows first, so a deny or a pinned allow
    sorted after them is still served; fails_when=a deny past the cap is
    dropped and the extension falls back to allow; no_claim=more denies than
    the cap (the fail mode then applies, as the contract says)."""
    from preloop.services import extension_decision_set as builder

    _runtime_deny(db_session, test_user)
    for ident in ("a-allow", "b-allow", "c-allow"):
        _decide(
            db_session,
            test_user,
            "skill",
            ident,
            "approved",
            content_scope="any",
            note="any version",
        )
    _decide(db_session, test_user, "skill", "z-deny", "unapproved")
    monkeypatch.setattr(builder, "MAX_LINES", 2)
    device = SimpleNamespace(
        account_id=test_user.account_id,
        workstation_fingerprint=None,
        plugin_device_ref="a" * 64,
        user_ref="b" * 64,
    )
    built = builder.build(db_session, device=device, org_name="Example Org")
    assert built.truncated is True
    assert [(e.extension_id, e.decision) for e in built.entries] == [
        ("a-allow", "allow"),
        ("z-deny", "deny"),
    ]


# --------------------------------------------------------------------------
# Bootstrap action, status and policy
# --------------------------------------------------------------------------

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
RECENT = NOW - timedelta(hours=1)
OLD = NOW - timedelta(hours=7)


@pytest.mark.parametrize(
    ("mode", "runner", "state", "reason", "changed", "expected"),
    [
        ("auto", False, "none", None, None, "start"),
        ("offer", False, "none", None, None, "none"),
        ("off", False, "none", None, None, "none"),
        ("auto", True, "enrolled", None, None, "none"),
        ("auto", False, "opted_out", None, None, "none"),
        ("auto", False, "offboarding", None, None, "remove"),
        ("off", True, "offboarding", None, None, "remove"),
        ("auto", False, "offboarded", None, None, "none"),
        ("auto", False, "skipped", "container", OLD, "none"),
        ("auto", False, "skipped", "offline", RECENT, "none"),
        ("auto", False, "skipped", "offline", OLD, "start"),
        ("auto", False, "failed", "download_failed", RECENT, "none"),
        ("auto", False, "failed", "download_failed", OLD, "start"),
        ("auto", False, "failed", "checksum_mismatch", OLD, "none"),
        ("auto", False, "running", None, RECENT, "none"),
        ("auto", False, "running", None, OLD, "start"),
    ],
)
def test_bootstrap_action_truth_table(
    mode: str,
    runner: bool,
    state: str,
    reason: str | None,
    changed: datetime | None,
    expected: str,
) -> None:
    """protects=criterion 7: one row per (mode, runner, state, retry window);
    fails_when=a device is told to start while opted out, enrolled, skipped for
    good, or inside its retry window, or not told to remove while offboarding;
    no_claim=the plugin's own lock and timers (#2863)."""
    connection = SimpleNamespace(bootstrap_mode=mode)
    device = SimpleNamespace(
        runner_id="r" if runner else None,
        bootstrap_state=state,
        bootstrap_reason=reason,
        bootstrap_changed_at=changed,
    )
    assert bootstrap_action(connection, device, NOW) == expected


def test_opt_out_follows_connection_policy(client: TestClient, device: dict) -> None:
    """protects=opted_out is refused with 403 opt_out_disallowed when the
    connection disallows it and accepted otherwise; fails_when=a developer
    opts out against policy; no_claim=none beyond protects."""
    org = device["org"]  # noqa: F811 (imported fixture)
    assert (
        client.patch(
            f"{API}/{org['id']}", json={"allow_device_opt_out": False}
        ).status_code
        == 200
    )
    body = {"bootstrap": {"state": "opted_out"}}
    refused = client.post(STATUS, json=body, headers=device["auth"])
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "opt_out_disallowed"
    assert (
        client.patch(
            f"{API}/{org['id']}", json={"allow_device_opt_out": True}
        ).status_code
        == 200
    )
    accepted = client.post(STATUS, json=body, headers=device["auth"])
    assert accepted.json()["bootstrap_state"] == "opted_out"


def test_policy_patch_validates_and_audits(
    client: TestClient,
    db_session: Session,
    org: dict,  # noqa: F811 (imported fixture)
) -> None:
    """protects=the five policy fields are settable, validated and audited, and
    the report reflects them; fails_when=an invalid mode is stored or a change
    is not audited; no_claim=console controls (#2868)."""
    assert (
        client.patch(
            f"{API}/{org['id']}", json={"bootstrap_mode": "sometimes"}
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"{API}/{org['id']}", json={"decision_max_age_seconds": 10}
        ).status_code
        == 422
    )
    changed = client.patch(
        f"{API}/{org['id']}",
        json={
            "bootstrap_mode": "offer",
            "hook_fail_mode": "closed",
            "decision_max_age_seconds": 3600,
        },
    )
    assert changed.status_code == 200
    body = changed.json()
    assert (
        body["bootstrap_mode"],
        body["hook_fail_mode"],
        body["decision_max_age_seconds"],
    ) == ("offer", "closed", 3600)
    audit = (
        db_session.execute(
            select(AuditLog)
            .where(AuditLog.action == "claude_org_connection_updated")
            .order_by(AuditLog.timestamp.desc())
        )
        .scalars()
        .first()
    )
    assert audit.details["hook_fail_mode"] == "closed"
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    report = client.post(
        REPORT, json=_report([]), headers={"Authorization": f"Bearer {token}"}
    ).json()
    assert report["policy"]["fail_mode"] == "closed"
    assert report["policy"]["decision_max_age_s"] == 3600
    assert report["bootstrap"] == {"action": "none", "mode": "offer"}


def test_reject_hides_plugin_rows(client: TestClient, device: dict) -> None:
    """protects=rejecting a device hides the rows its plugin reported;
    fails_when=a rejected device's claimed inventory stays on Compliance;
    no_claim=none beyond protects."""
    _post(client, device, _report([_ext("skill", "release-notes")]))
    assert len(_rows(client)) == 1
    org = device["org"]  # noqa: F811 (imported fixture)
    client.post(f"{API}/{org['id']}/devices/{device['device_id']}/reject")
    assert _rows(client) == []


def test_reject_hides_rows_of_a_linked_device(
    client: TestClient, db_session: Session, device: dict
) -> None:
    """protects=rejecting a device whose CLI fingerprint is linked hides the rows
    stored under that fingerprint as well as the earlier plugin-ref rows;
    fails_when=reject retires only the plugin reference and linked rows stay on
    Compliance; no_claim=none beyond protects."""
    _post(client, device, _report([_ext("skill", "before-link")]))
    row = crud_claude_org_device.get(db_session, id=device["device_id"])
    row.workstation_fingerprint = "c" * 64
    db_session.commit()
    _post(client, device, _report([_ext("skill", "after-link")]))
    assert {r["extension_id"] for r in _rows(client)} >= {"after-link"}
    org = device["org"]  # noqa: F811 (imported fixture)
    client.post(f"{API}/{org['id']}/devices/{device['device_id']}/reject")
    assert _rows(client) == []


def test_device_token_cannot_read_other_devices_decisions_by_header(
    client: TestClient, device: dict
) -> None:
    """protects=the decision set is always the caller's own; the route takes no
    device parameter; fails_when=a query parameter selects another device;
    no_claim=none beyond protects."""
    response = client.get(DECISIONS + "?device_id=other", headers=device["auth"])
    assert response.status_code == 200
    assert response.json()["entries"] == []


# --------------------------------------------------------------------------
# Contract
# --------------------------------------------------------------------------


def test_tool_input_fixture_matches_call_target() -> None:
    """protects=the sample tool inputs resolve to the same (kinds, id) in
    call_target, in the exported table and in the published fixture the plugin
    and CLI test against; fails_when=any of the three drifts;
    no_claim=the plugin's sed extraction itself (#2863)."""
    published = json.loads((FIXTURES / "tool_inputs.json").read_text())["cases"]
    for case, (tool, tool_input, expected) in zip(
        published, extension_runtime_deny.SAMPLE_TOOL_INPUTS, strict=True
    ):
        assert (case["tool_name"], case["tool_input"]) == (tool, tool_input)
        target = extension_runtime_deny.call_target(tool, tool_input)
        got = (
            None
            if target is None
            else {"kinds": list(target.kinds), "id": target.extension_id}
        )
        want = (
            None
            if expected is None
            else {"kinds": list(expected[0]), "id": expected[1]}
        )
        assert got == want == case["expected"], tool


def test_contract_report_example_is_accepted(client: TestClient, device: dict) -> None:
    """protects=the published report request is accepted and the response has
    the published keys; fails_when=the route and the fixture drift;
    no_claim=the plugin's serializer (#2863)."""
    contract = json.loads((FIXTURES / "contract.json").read_text())
    response = _post(client, device, contract["report"]["request"])
    assert response.status_code == 200, response.text
    published = contract["report"]["response_200"]
    assert set(response.json()) == set(published)
    for key in published:
        assert set(response.json()[key]) == set(published[key]), key


def test_project_ref_maps_to_project_ref_hash(client: TestClient, device: dict) -> None:
    """protects=a project-scoped extension is stored under sha256:<project_ref>,
    never a path; fails_when=the ref is dropped or stored raw;
    no_claim=the plugin's derivation of project_ref (#2863)."""
    ref = hashlib.sha256(b"preloop-plugin-project:v1:example").hexdigest()
    _post(
        client,
        device,
        _report([_ext("skill", "local-skill", scope="project", project_ref=ref)]),
    )
    rows = _rows(client)
    assert rows[0]["scope"] == "project"
    assert rows[0]["project_ref_hash"] == f"sha256:{ref}"


def _listed_stateless(client: TestClient, device: dict) -> bool:
    page = client.get(f"{API}/{device['org']['id']}/devices").json()
    (row,) = [i for i in page["items"] if i["id"] == device["device_id"]]
    return row["stateless"]


def test_stateless_report_is_stored_and_latest_wins(
    client: TestClient, device: dict
) -> None:
    """protects=issue #2870 criterion 7: a report with ``stateless: true`` is
    accepted, the device list shows it, and a later report without it resets
    the flag; fails_when=the field is refused, not stored, not listed, or
    sticks after a non-stateless report; no_claim=how the plugin detects a
    read-only data directory."""
    assert _listed_stateless(client, device) is False
    response = _post(client, device, _report([_ext("skill", "s")], stateless=True))
    assert response.status_code == 200, response.text
    assert _listed_stateless(client, device) is True
    response = _post(client, device, _report([_ext("skill", "s")]))
    assert response.status_code == 200, response.text
    assert _listed_stateless(client, device) is False


def test_stateless_report_still_refuses_unknown_fields(
    client: TestClient, device: dict
) -> None:
    """protects=adding ``stateless`` kept the report body closed to unknown
    fields; fails_when=a stateless report with an extra field is accepted or
    stored; no_claim=which fields future plugin versions may add."""
    body = _report([_ext("skill", "ok")], stateless=True, read_only=True)
    assert _post(client, device, body).status_code == 422
    assert _rows(client) == []
    assert _listed_stateless(client, device) is False


def test_plugin_claim_supplies_default_agent_name(
    client: TestClient,
    org: dict,  # noqa: F811 (imported fixture)
    db_session: Session,
) -> None:
    """protects=each OS user on a shared host gets a distinct agent name;
    fails_when=the first report conflates users or loses the host label;
    no_claim=hostname and OS user come from synthetic claims.
    """
    for user in ("jane", "alex"):
        claim = _claim(
            client,
            org["key"],
            _claim_body(
                org["id"],
                hostname="Shared.Example.com",
                os_user=user,
                user_ref=_ref(user),
            ),
        )
        assert claim.status_code == 200, claim.text
        report = client.post(
            REPORT,
            json=_report([]),
            headers={"Authorization": f"Bearer {claim.json()['token']}"},
        )
        assert report.status_code == 200, report.text

    agents = db_session.scalars(
        select(models.ManagedAgent).where(
            models.ManagedAgent.session_source_type == "claude_org_device"
        )
    ).all()
    assert {agent.display_name for agent in agents} == {
        "Claude Code on shared",
        "Claude Code on shared (alex)",
    }
    assert all(agent.name_is_default for agent in agents)

    directory = client.get("/api/v1/agents")
    assert directory.status_code == 200, directory.text
    by_id = {item["id"]: item for item in directory.json()["items"]}
    for agent in agents:
        item = by_id[str(agent.id)]
        assert item["onboarding_state"] == "organization_managed"
        assert item["mcp_proxy_configured"] is False
        assert item["model_gateway_configured"] is False


def test_block_denies_undecided_skill_reported_by_the_enrolled_cli(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=Block on an enrolled org device: once the CLI layer reports with
    the device's runner under its own profile reference, an undecided skill it
    reported is a deny line and the JSON form asks the CLI to deny undecided
    local definitions; fails_when=the set only looks under the plugin's
    ``user_ref`` and an unapproved teammate skill runs after its report (the
    second and third runs of the retest); no_claim=the first run before any
    report (CLI hook tests)."""
    _runtime_deny(db_session, test_user)
    _post(client, device, _report([_ext("skill", "teammate-skill")]))
    row = crud_claude_org_device.get(db_session, id=device["device_id"])
    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": row.account_id,
            "registered_by_user_id": test_user.id,
            "flow_execution_consent": "never",
            "enrollment_source": INVENTORY_ONLY_SOURCE,
            "claude_org_device_id": row.id,
            "name": "Organization device",
            "workstation_fingerprint": "c" * 64,
            "labels": [],
            "ephemeral": False,
            "status": "offline",
            "token_hash": "x" * 64,
            "capabilities": {"inventory_only": True},
        },
        commit=False,
    )
    row.workstation_fingerprint, row.runner_id = "c" * 64, runner.id
    # Simulate the CLI's runner report: same rows, the CLI's fingerprint and
    # profile reference, last observed from the runner.
    extensions = db_session.scalars(
        select(models.DiscoveredExtension).where(
            models.DiscoveredExtension.account_id == row.account_id
        )
    ).all()
    assert extensions
    for ext in extensions:
        obs = db_session.get(models.DiscoveryObservation, ext.last_observation_id)
        obs.source_ref = runner.id
        obs.workstation_fingerprint = "c" * 64
        ext.workstation_fingerprint = "c" * 64
        ext.profile_ref = "d" * 64
    db_session.commit()

    as_json = client.get(DECISIONS, headers=device["auth"]).json()
    denied = {e["id"] for e in as_json["entries"] if e["decision"] == "deny"}
    assert "teammate-skill" in denied
    assert as_json["undecided_local"] == "deny"


def test_undecided_local_follows_block_and_changes_revision(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=the CLI learns Block is on even when the device has reported
    nothing yet, because the revision changes with it; fails_when=a cached
    empty set (304) keeps allowing a fresh skill under Block; no_claim=none."""
    off = client.get(DECISIONS, headers=device["auth"])
    assert off.json()["undecided_local"] == "allow"
    _runtime_deny(db_session, test_user)
    on = client.get(DECISIONS, headers=device["auth"])
    assert on.json()["undecided_local"] == "deny"
    assert on.headers["ETag"] != off.headers["ETag"]


def test_local_setup_requires_verified_member_and_explicit_auto_policy(
    client: TestClient, db_session: Session, test_user: models.User, device: dict
) -> None:
    """protects=local setup needs explicit automatic policy and a verified member;
    fails_when=inventory, an unverified claim or offer mode enables setup;
    no_claim=the response targets a fixture runner, no local hooks are installed.
    """
    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Test runner",
            "token_hash": "0" * 64,
        },
    )
    row = crud_claude_org_device.get(db_session, id=device["device_id"])
    row.runner_id = runner.id
    row.bootstrap_state = "enrolled"
    row.member_user_id = test_user.id
    db_session.commit()
    url = f"{API}/{device['org']['id']}"

    def policy() -> dict[str, Any]:
        response = _post(client, device, _report([]))
        assert response.status_code == 200, response.text
        return response.json()["policy"]

    assert "local_setup" not in policy()
    assert (
        client.patch(
            url, json={"block_sections": ["discovery", "local_setup"]}
        ).status_code
        == 200
    )
    assert "local_setup" not in policy()
    row.identity_state = "verified"
    row.verified_via = "admin"
    db_session.commit()
    assert policy()["local_setup"] == {
        "member_id": str(test_user.id),
        "account_id": str(test_user.account_id),
        "runner_id": str(runner.id),
        "connection_id": device["org"]["id"],
    }
    assert client.patch(url, json={"bootstrap_mode": "offer"}).status_code == 200
    assert "local_setup" not in policy()

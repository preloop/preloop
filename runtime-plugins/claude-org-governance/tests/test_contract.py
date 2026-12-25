"""The plugin against the server's published contract (#2864, #2865).

`fixtures/contract/server-contract.json` is a copy of
backend/tests/fixtures/claude_org_plugin/contract.json, which the server's own
tests validate against the live routes. These tests check that what the
plugin sends has the contract's shape and that it consumes the contract's
example responses.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

import pytest

from conftest import FIXTURES_DIR, ORG, Device, posix_only
from fake_server import Route

CONTRACT = json.loads((FIXTURES_DIR / "server-contract.json").read_text())
SCRIPTS = FIXTURES_DIR.parent.parent.parent / "plugins" / "preloop" / "scripts"


def first_session(device: Device) -> None:
    """Claim and report once, in the foreground."""
    assert device.run_script("inventory.sh").code == 0


@posix_only
def test_claim_request_matches_contract(device: Device) -> None:
    """protects=the claim body has exactly the contract's fields and the
    derivations it documents (user_ref from the connection and the numeric
    uid; refs are 64 lowercase hex); fails_when=a field is added (the server
    answers 422), dropped or derived differently; no_claim=plugin_device_ref's
    machine id source is not checked against the server."""
    first_session(device)
    body = json.loads(
        device.server.calls("POST /api/v1/claude-org/devices/claim")[0].body
    )
    assert set(body) == set(CONTRACT["claim"]["request"])
    for ref in ("plugin_device_ref", "user_ref"):
        assert re.fullmatch(r"[0-9a-f]{64}", body[ref])
    want = hashlib.sha256(f"preloop-plugin-user:v1:{ORG}:{os.getuid()}".encode())
    assert body["user_ref"] == want.hexdigest()
    assert body["org"] == ORG


def test_claim_retries_older_server_without_display_metadata(device: Device) -> None:
    """protects=A server with the earlier schema can still issue a device token;
    fails_when=a 422 retry still sends display metadata or loses the token;
    no_claim=fixture server.
    """
    claim = "POST /api/v1/claude-org/devices/claim"
    naming_fields = {"hostname", "os_user"}
    success = device.server.routes[claim]

    def respond(body: bytes) -> Route:
        if naming_fields & json.loads(body).keys():
            return Route(status=422)
        return success

    device.server.responders[claim] = respond
    first_session(device)
    original, retry = device.server.calls(claim)
    assert naming_fields <= json.loads(original.body).keys()
    assert not naming_fields & json.loads(retry.body).keys()
    assert (device.data / "device.json").is_file()


@pytest.mark.parametrize("http_status", [200, 403])
def test_claim_uses_http_status_with_a_token_in_the_body(
    device: Device, http_status: int
) -> None:
    """protects=Only a successful HTTP response can persist a token or start reporting;
    fails_when=a failed HTTP response persists a token; no_claim=fixture server.
    """
    claim = "POST /api/v1/claude-org/devices/claim"
    response = dict(CONTRACT["claim"]["response_200"], token="cod_Example422")
    device.server.set_json(claim, response, http_status)
    first_session(device)

    assert len(device.server.calls(claim)) == 1
    assert (device.data / "device.json").is_file() == (http_status == 200)


def test_report_request_matches_contract(device: Device) -> None:
    """protects=the report body has exactly the contract's fields, enums and
    hash pattern; fails_when=a field or enum value the server rejects (422)
    appears; no_claim=limits (200 rows, 256 KiB) are enforced by the plugin
    but only the shape is compared here."""
    device.write(".claude/skills/release-notes/SKILL.md", "x")
    device.write(".claude/commands/deploy.md", "y")
    capture = device.root / "report.json"
    device.env["PRELOOP_PLUGIN_TEST_CAPTURE"] = str(capture)
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.run_script("inventory.sh")
    body = json.loads(capture.read_text())
    spec = CONTRACT["report"]
    assert set(body) == set(spec["request"])
    assert body["schema"] == spec["request"]["schema"]
    assert body["trigger"] in spec["enums"]["trigger"]
    assert set(body["kind_completeness"]) == set(spec["request"]["kind_completeness"])
    assert set(body["kind_completeness"].values()) <= set(
        spec["enums"]["kind_completeness"]
    )
    assert set(body["bootstrap"]) == set(spec["request"]["bootstrap"])
    template = set(spec["request"]["extensions"][0])
    assert body["extensions"]
    for ext in body["extensions"]:
        assert set(ext) == template
        assert ext["kind"] in spec["enums"]["kind"]
        assert ext["scope"] in spec["enums"]["scope"]
        assert ext["content_hash_status"] in spec["enums"]["content_hash_status"]
        assert ext["content_hash"] is None or re.fullmatch(
            r"sha256:[0-9a-f]{64}", ext["content_hash"]
        )


def test_contract_responses_drive_the_cache(device: Device) -> None:
    """protects=the contract's example report response and TSV decision set
    produce a cache that denies release-notes with the contract's reason;
    fails_when=a field name in the contract is read under another name;
    no_claim=bootstrap start from the example is neutralised (no manifest)."""
    response = json.loads(json.dumps(CONTRACT["report"]["response_200"]))
    device.server.set_json("POST /api/v1/claude-org/devices/report", response)
    device.server.routes["GET /api/v1/claude-org/devices/decisions"] = Route(
        body=CONTRACT["decisions"]["tsv"]["example"].encode(),
        content_type="text/tab-separated-values",
    )
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.run_script("inventory.sh")
    policy = json.loads((device.data / "policy.json").read_text())
    assert policy["revision"] == response["decisions"]["revision"]
    assert policy["fail_mode"] == "open" and policy["notice_pending"] is True
    call = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Skill",
            "tool_input": {"skill": "release-notes"},
        }
    )
    out = json.loads(device.run_hook("PreToolUse", call).stdout)
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == (
        "Not approved by Example Org"
    )


def test_offer_notice_shows_inventory_message(device: Device) -> None:
    """protects=Show the offer-mode report notice once using its published fields;
    fails_when=the notice repeats or omits the organization; no_claim=fixture
    policy.
    """
    response = json.loads(json.dumps(CONTRACT["report"]["response_200"]))
    response["policy"]["notice"]["mode"] = "offer"
    response["bootstrap"] = {"mode": "offer", "action": "none"}
    device.server.set_json("POST /api/v1/claude-org/devices/report", response)
    first_session(device)
    run = device.run_hook("SessionStart")
    assert run.code == 0
    assert json.loads(run.stdout) == {
        "systemMessage": "Your organization (Example Org) uses Preloop to inventory "
        "AI agents and their extensions on this device."
    }
    assert device.run_hook("SessionStart").stdout == ""


@pytest.mark.parametrize("route", ["report", "status"])
def test_unauthorized_token_is_forgotten(device: Device, route: str) -> None:
    """protects=a 401 on a device route (token replaced, rejected or
    offboarded) deletes device.json so the next session claims again, as the
    contract says; fails_when=a dead token is kept and every report fails
    forever; no_claim=none beyond protects."""
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    key = f"POST /api/v1/claude-org/devices/{route}"
    device.server.set_json(key, {"detail": "Invalid API key"}, 401)
    if route == "report":
        device.run_script("inventory.sh")
    else:
        device.run_script("bootstrap.sh", "remove")
    assert not (device.data / "device.json").exists()


def test_reported_states_and_reasons_are_in_the_contract() -> None:
    """protects=Bootstrap emits accepted states and reasons or a known local
    diagnostic; fails_when=a new code has no contract entry; no_claim=static
    comparison only.
    """
    states = set(CONTRACT["status"]["states"])
    # The current server maps this local offboarding diagnostic to "other".
    reasons = set(CONTRACT["status"]["reasons"]) | {"remove_failed"}
    for name in ("bootstrap.sh", "bootstrap.ps1"):
        text = "\n".join(
            line
            for line in (SCRIPTS / name).read_text().splitlines()
            if not line.lstrip().startswith("#")
        )
        used_reasons = set(re.findall(r"(?:skip|Skip|fail|Fail) '?([a-z_]+)'?", text))
        used_reasons |= set(re.findall(r"status failed ([a-z_]+)", text))
        used_reasons |= set(re.findall(r"Send-Status 'failed' '([a-z_]+)'", text))
        used_states = set(re.findall(r"(?:status|Send-Status) '?([a-z_]+)'? ", text))
        assert used_reasons, name
        assert used_reasons <= reasons, (name, used_reasons - reasons)
        assert used_states - {"failed"} <= states, (name, used_states - states)

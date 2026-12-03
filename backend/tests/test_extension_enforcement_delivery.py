"""Device delivery, per-extension status and runtime denial of Unapproved extensions."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from preloop.schemas.extension_policy import EnforcementOptions
from preloop.services.extension_enforcement_status import explain
from preloop.services.extension_runtime_deny import call_target, denial_reason

URL = "/api/v1/agents/extension-policy/claude_code"
APPROVALS = "/api/v1/agents/extension-approvals"
FINGERPRINT = "f" * 64


def decision(
    kind: str, identifier: str, state: str = "unapproved", agent: str = "claude_code"
) -> SimpleNamespace:
    """Build a decision-shaped row."""
    return SimpleNamespace(
        agent_kind=agent,
        extension_kind=kind,
        extension_id=identifier,
        approval_state=state,
    )


@pytest.mark.parametrize(
    "tool,args,expected",
    [
        ("Skill", {"skill": "evil-skill"}, ("skill", "evil-skill")),
        ("Skill", {"command": "/evil-skill"}, ("skill", "evil-skill")),
        ("mcp__evil__ping", {}, ("mcp_server", "evil")),
        ("mcp__plugin_x_y__ping", {}, None),
        ("Bash", {"command": "ls"}, None),
        ("Skill", {}, None),
        ("SlashCommand", {"command": "/receipt-info now"}, ("skill", "receipt-info")),
        ("Agent", {"subagent_type": "reviewer"}, ("subagent", "reviewer")),
        ("Task", {"subagent_type": "kit:reviewer"}, ("subagent", "kit:reviewer")),
        ("Agent", {"prompt": "no type"}, None),
    ],
)
def test_call_target(
    tool: str, args: dict[str, Any], expected: tuple[str, str] | None
) -> None:
    """Skill and MCP calls name the identity the decision is keyed on."""
    target = call_target(tool, args)
    if expected is None:
        assert target is None
    else:
        assert target is not None
        assert (target.kinds[0], target.extension_id) == expected


def test_denial_reason_matches_only_unapproved_for_this_agent() -> None:
    """Approved, unknown and other agents' decisions never deny."""
    rows = [
        decision("skill", "evil-skill"),
        decision("mcp_server", "good", "approved"),
        decision("mcp_server", "other", agent="codex"),
        decision("plugin", "bad@market"),
    ]
    kinds = {"claude_code"}
    skill = call_target("Skill", {"skill": "evil-skill"})
    assert skill and "Unapproved" in (denial_reason(skill, kinds, rows) or "")
    good = call_target("mcp__good__x", {})
    assert good and denial_reason(good, kinds, rows) is None
    other = call_target("mcp__other__x", {})
    assert other and denial_reason(other, kinds, rows) is None
    assert other and denial_reason(other, {"codex_cli", "codex"}, rows)
    plugin_skill = call_target("Skill", {"skill": "bad:review"})
    assert plugin_skill and "bad@market" in (
        denial_reason(plugin_skill, kinds, rows) or ""
    )


PINNED = "sha256:" + "a" * 64
CHANGED = "sha256:" + "b" * 64


def pinned(kind: str, identifier: str, *hashes: str) -> SimpleNamespace:
    """Build an approved decision with its pinned hashes."""
    row = decision(kind, identifier, "approved")
    row.pinned_hashes = frozenset(hashes)
    return row


def test_denial_reason_denies_drift_from_an_approved_pin() -> None:
    """An approved, pinned definition runs only with a reviewed hash."""
    kinds = {"claude_code"}
    rows = [
        pinned("skill", "reviewer-kit", PINNED),
        pinned("command", "receipt-info", PINNED),
        pinned("subagent", "reviewer", PINNED),
        decision("skill", "unpinned", "approved"),
    ]
    for tool, args in (
        ("Skill", {"skill": "reviewer-kit"}),
        ("Skill", {"skill": "receipt-info"}),
        ("Agent", {"subagent_type": "reviewer"}),
    ):
        same = call_target(tool, args, content_hash=PINNED)
        assert same and denial_reason(same, kinds, rows) is None
        changed = call_target(tool, args, content_hash=CHANGED)
        reason = denial_reason(changed, kinds, rows) if changed else None
        assert reason and "changed since it was approved" in reason
        assert "review" in reason and CHANGED[7:19] in reason
        # Without a hash from the device there is nothing to compare.
        unknown = call_target(tool, args)
        assert unknown and denial_reason(unknown, kinds, rows) is None
    # A name approval without pins keeps approving any content.
    loose = call_target("Skill", {"skill": "unpinned"}, content_hash=CHANGED)
    assert loose and denial_reason(loose, kinds, rows) is None


def test_denial_reason_compares_only_the_hashed_kind() -> None:
    """A skill and a command sharing a name keep separate pins."""
    kinds = {"claude_code"}
    rows = [pinned("command", "deploy", PINNED), pinned("skill", "deploy", CHANGED)]
    for kind, current in (("skill", CHANGED), ("command", PINNED)):
        target = call_target(
            "Skill", {"skill": "deploy"}, content_hash=current, content_kind=kind
        )
        assert target and denial_reason(target, kinds, rows) is None
    drifted = call_target(
        "Skill", {"skill": "deploy"}, content_hash=PINNED, content_kind="skill"
    )
    reason = denial_reason(drifted, kinds, rows) if drifted else None
    assert reason and "changed since it was approved" in reason
    # The other kind's Unapproved decision does not block the resolved one.
    for approved, other in (("skill", "command"), ("command", "skill")):
        mixed = [
            pinned(approved, "deploy", PINNED),
            decision(other, "deploy", "unapproved"),
        ]
        resolved = call_target(
            "Skill", {"skill": "deploy"}, content_hash=PINNED, content_kind=approved
        )
        assert resolved and denial_reason(resolved, kinds, mixed) is None
        blocked = call_target(
            "Skill", {"skill": "deploy"}, content_hash=PINNED, content_kind=other
        )
        reason = denial_reason(blocked, kinds, mixed) if blocked else None
        assert reason and "Unapproved" in reason
        # Without a resolved kind both decisions still apply.
        unknown = call_target("Skill", {"skill": "deploy"})
        assert unknown and denial_reason(unknown, kinds, mixed)


def test_denial_reason_names_unapproved_subagents_and_plugin_subagents() -> None:
    """Custom subagents and plugin-provided subagents follow their decisions."""
    rows = [decision("subagent", "rogue"), decision("plugin", "bad@market")]
    kinds = {"claude_code"}
    rogue = call_target("Agent", {"subagent_type": "rogue"})
    reason = denial_reason(rogue, kinds, rows) if rogue else None
    assert reason and "custom subagent 'rogue'" in reason
    bundled = call_target("Agent", {"subagent_type": "bad:helper"})
    assert bundled and "bad@market" in (denial_reason(bundled, kinds, rows) or "")
    builtin = call_target("Agent", {"subagent_type": "general-purpose"})
    assert builtin and denial_reason(builtin, kinds, rows) is None


def test_explain_states() -> None:
    """Each kind says blocked, will block, runtime denied or cannot block."""
    off = EnforcementOptions()
    on = EnforcementOptions(
        deliver_to_devices=True,
        block_unapproved_plugins=True,
        block_unapproved_mcp_servers=True,
    )
    common: dict[str, Any] = {
        "approval_state": "unapproved",
        "installed_on": {"a", "b", "c"},
        "delivered_current": {"a", "b"},
    }
    plugin = explain(
        agent_kind="claude_code",
        extension_kind="plugin",
        extension_id="p@m",
        options=on,
        **common,
    )
    assert (plugin.status, plugin.blocked_devices, plugin.total_devices) == (
        "blocked",
        2,
        3,
    )
    assert plugin.reason.startswith("Blocked on 2 of 3 devices")
    pending = explain(
        agent_kind="claude_code",
        extension_kind="mcp_server",
        extension_id="evil",
        options=off,
        **common,
    )
    assert pending.status == "will_block"
    assert "Deliver to devices" in pending.reason
    hook = explain(
        agent_kind="claude_code",
        extension_kind="hook",
        extension_id="PreToolUse",
        options=on,
        **common,
    )
    assert hook.status == "cannot_block"
    assert "Allow only managed hooks" in hook.reason
    codex_skill = explain(
        agent_kind="codex",
        extension_kind="skill",
        extension_id="s",
        options=EnforcementOptions(deny_unapproved_at_runtime=True),
        **common,
    )
    assert codex_skill.status == "runtime_denied"
    codex_plugin = explain(
        agent_kind="codex",
        extension_kind="plugin",
        extension_id="p",
        options=on,
        **common,
    )
    assert codex_plugin.status == "cannot_block"
    assert codex_plugin.reason.startswith("Cannot be blocked for plugin on codex")
    approved = explain(
        agent_kind="claude_code",
        extension_kind="plugin",
        extension_id="p@m",
        options=on,
        **{**common, "approval_state": "approved"},
    )
    assert approved.status == "n_a"


def _unapprove(client: TestClient, kind: str, identifier: str) -> None:
    """Mark one Claude Code identity Unapproved."""
    response = client.put(
        f"{APPROVALS}/claude_code/{kind}/{identifier}",
        json={"approval_state": "unapproved"},
    )
    assert response.status_code == 200, response.text


def test_device_overlay_delivery_round_trip(client: TestClient) -> None:
    """Off by default; on, devices get exact bytes and reports count as current."""
    off = client.get(URL + "/device-overlay?platform=linux")
    assert off.status_code == 200, off.text
    assert off.json()["action"] == "remove"
    assert "off" in off.json()["reason"]

    _unapprove(client, "plugin", "bad@market")
    _unapprove(client, "mcp_server", "evil")
    saved = client.put(
        URL,
        json={
            "options": {
                "deliver_to_devices": True,
                "block_unapproved_plugins": True,
                "block_unapproved_mcp_servers": True,
            }
        },
        headers={"If-Match": "0"},
    )
    assert saved.status_code == 200, saved.text
    overlay = client.get(URL + "/device-overlay?platform=linux").json()
    assert overlay["action"] == "write"
    assert overlay["target_path"].startswith("/etc/claude-code/managed-settings.d/")
    assert '"deniedMcpServers"' in overlay["settings_json"]
    assert '"bad@market": false' in overlay["settings_json"]

    report = {
        "workstation_fingerprint": FINGERPRINT,
        "platform": "linux",
        "state": "delivered",
        "policy_revision_hash": overlay["policy_revision_hash"],
        "target_path": overlay["target_path"],
    }
    assert client.post(URL + "/deliveries", json=report).status_code == 200
    failed = {
        **report,
        "workstation_fingerprint": "e" * 64,
        "state": "not_delivered",
        "policy_revision_hash": None,
        "reason": "permission denied: run as administrator",
    }
    assert client.post(URL + "/deliveries", json=failed).status_code == 200
    summary = client.get(URL + "/deliveries").json()
    assert summary["enabled"] is True
    assert (summary["delivered_current"], summary["not_delivered"]) == (1, 1)

    statuses = client.post(
        URL.rsplit("/", 1)[0] + "/status",
        json=[
            {
                "agent_kind": "claude_code",
                "extension_kind": "plugin",
                "extension_id": "bad@market",
            },
            {
                "agent_kind": "codex",
                "extension_kind": "skill",
                "extension_id": "other",
            },
        ],
    )
    assert statuses.status_code == 200, statuses.text
    assert [s["status"] for s in statuses.json()] == ["blocked", "n_a"]

    # A new decision changes the bytes, so the earlier delivery goes stale.
    _unapprove(client, "plugin", "worse@market")
    summary = client.get(URL + "/deliveries").json()
    assert (summary["delivered_current"], summary["stale"]) == (0, 1)


def test_delivery_report_rejects_bad_shape(client: TestClient) -> None:
    """A malformed hash or state is refused rather than counted."""
    bad = {
        "workstation_fingerprint": FINGERPRINT,
        "platform": "linux",
        "state": "installed",
    }
    assert client.post(URL + "/deliveries", json=bad).status_code == 422


def test_refused_policy_keeps_and_empty_policy_removes(client: TestClient) -> None:
    """An unsafe refusal keeps the device file; an emptied policy removes it."""
    _unapprove(client, "plugin", "bad@market")
    saved = client.put(
        URL,
        json={
            "options": {"deliver_to_devices": True, "block_unapproved_plugins": True}
        },
        headers={"If-Match": "0"},
    )
    assert saved.status_code == 200, saved.text
    assert client.get(URL + "/device-overlay?platform=linux").json()["action"] == (
        "write"
    )
    # Approving the last Unapproved identity leaves nothing to enforce.
    approved = client.put(
        f"{APPROVALS}/claude_code/plugin/bad@market",
        json={"approval_state": "approved"},
    )
    assert approved.status_code == 200, approved.text
    assert client.get(URL + "/device-overlay?platform=linux").json()["action"] == (
        "remove"
    )
    # An empty marketplace allow-list is refused as unsafe: keep the file.
    client.put(
        URL,
        json={"options": {"deliver_to_devices": True, "restrict_marketplaces": True}},
        headers={"If-Match": "1"},
    )
    unsafe = client.get(URL + "/device-overlay?platform=linux").json()
    assert unsafe["action"] == "keep"
    assert "marketplace" in unsafe["reason"]


def test_unrepresentable_mcp_name_is_omitted_not_fatal(client: TestClient) -> None:
    """One odd server name cannot stop the rest of the overlay being delivered."""
    _unapprove(client, "mcp_server", "My Server")
    _unapprove(client, "mcp_server", "evil")
    client.put(
        URL,
        json={
            "options": {
                "deliver_to_devices": True,
                "block_unapproved_mcp_servers": True,
            }
        },
        headers={"If-Match": "0"},
    )
    overlay = client.get(URL + "/device-overlay?platform=linux").json()
    assert overlay["action"] == "write"
    assert '"evil"' in overlay["settings_json"]
    assert "My Server" not in overlay["settings_json"]
    status = client.post(
        URL.rsplit("/", 1)[0] + "/status",
        json=[
            {
                "agent_kind": "claude_code",
                "extension_kind": "mcp_server",
                "extension_id": "My Server",
            }
        ],
    ).json()[0]
    assert status["status"] != "blocked"


def test_denial_reason_denies_a_pinned_definition_the_device_cannot_hash() -> None:
    """A pinned definition too large or unreadable to hash is not verified."""
    rows = [pinned("skill", "reviewer-kit", PINNED)]
    for status in ("too_large", "unreadable"):
        target = call_target("Skill", {"skill": "reviewer-kit"}, content_status=status)
        reason = denial_reason(target, {"claude_code"}, rows) if target else None
        assert reason and "could not be verified" in reason
    loose = call_target("Skill", {"skill": "other"}, content_status="too_large")
    assert loose and denial_reason(loose, {"claude_code"}, rows) is None

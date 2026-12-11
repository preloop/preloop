"""Composition of the one Claude organization block (issue #2868).

Pure functions: no database, no network. Every test names its card:
``protects`` (the observable), ``fails_when`` (the wrong result it rejects)
and ``no_claim`` (what green does not prove).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from preloop.schemas.extension_policy import EnforcementPolicy
from preloop.services import claude_org_settings as composer
from preloop.services.claude_org_settings import (
    PRELOOP_MARKETPLACE_SOURCE,
    CompositionError,
    OverlayInputs,
    build_composed,
    revision_of,
)

BASE = "https://preloop.example.com"
CONNECTION = "0b6f3a52-8f3e-4d1c-9a51-2f1f0f4b7c11"
HEADER = f"{CONNECTION}.signature"
KEY = "enro_SyntheticEnrollmentKey0000000000000000000000"


def _approval(identifier: str, kind: str = "plugin") -> SimpleNamespace:
    return SimpleNamespace(
        extension_id=identifier,
        approval_state="unapproved",
        agent_kind="claude_code",
        extension_kind=kind,
        updated_at=datetime(2026, 12, 6, tzinfo=UTC),
    )


def _overlay(
    approvals: list[SimpleNamespace] | None = None,
    marketplaces: list[dict[str, Any]] | None = None,
    **options: bool,
) -> OverlayInputs:
    policy = EnforcementPolicy(
        options=options, marketplaces=marketplaces or [], revision=1
    )
    return OverlayInputs(policy=policy, approvals=approvals or [])


def _compose(sections: list[str], **overrides: Any) -> composer.ComposedBlock:
    kwargs: dict[str, Any] = {
        "sections": sections,
        "base_url": BASE + "/",
        "connection_id": CONNECTION,
        "connection_header": HEADER,
        "discovery_available": True,
        "hook_fail_mode": "open",
        "enrollment_key": KEY,
        "overlay": None,
    }
    kwargs.update(overrides)
    return build_composed(**kwargs)


def test_tools_and_discovery_have_exactly_their_keys() -> None:
    """protects=criterion 1: tools plus discovery yields managedMcpServers,
    extraKnownMarketplaces, enabledPlugins, pluginConfigs and the sync-install
    variable, with the plugin options url, org and rev and the enrollment
    key once, in env;
    fails_when=a key is missing, an extra key (routing env, overlay) leaks in,
    or the output is not JSON-serialisable;
    no_claim=that claude.ai accepts the block (criterion 10 live run)."""
    block = _compose(["tools", "discovery"])
    settings = json.loads(json.dumps(block.settings))
    assert set(settings) == {
        "managedMcpServers",
        "extraKnownMarketplaces",
        "enabledPlugins",
        "pluginConfigs",
        "hooks",
        "env",
    }
    assert settings["env"] == {
        "CLAUDE_CODE_SYNC_PLUGIN_INSTALL": "1",
        "PRELOOP_ORG_HOOKS": "1",
        "PRELOOP_ORG_ENROLL": KEY,
    }
    assert json.dumps(settings).count(KEY) == 1
    assert set(settings["hooks"]) == {
        "SessionStart",
        "PreToolUse",
        "UserPromptExpansion",
        "UserPromptSubmit",
        "ConfigChange",
    }
    assert settings["managedMcpServers"]["preloop"]["url"] == f"{BASE}/mcp/v1"
    assert settings["extraKnownMarketplaces"] == {
        "preloop": {
            "source": {"source": "github", "repo": "preloop/claude-plugins"},
            "autoUpdate": True,
        }
    }
    assert settings["enabledPlugins"] == {"preloop@preloop": True}
    assert settings["pluginConfigs"]["preloop@preloop"]["options"] == {
        "url": BASE,
        "org": CONNECTION,
        "rev": block.revision,
    }
    discovery = next(s for s in block.sections if s.id == "discovery")
    assert discovery.keys == [
        "extraKnownMarketplaces",
        "enabledPlugins",
        "pluginConfigs",
        "hooks",
        "env.CLAUDE_CODE_SYNC_PLUGIN_INSTALL",
        "env.PRELOOP_ORG_HOOKS",
        "env.PRELOOP_ORG_ENROLL",
    ]
    assert discovery.review_items == [
        "Run commands (1)",
        "Load plugins or other code (1)",
        "Set environment variables (3)",
    ]
    assert block.warnings == []


def test_every_section_merges_env_variable_by_variable() -> None:
    """protects=criterion 1: with every section on, env holds the routing
    variables and the sync-install variable together;
    fails_when=one section's env replaces another's;
    no_claim=telemetry variables (C7 is not in this change)."""
    block = _compose(
        ["tools", "routing", "discovery", "overlay"],
        overlay=_overlay(
            [_approval("formatter@example-market")], block_unapproved_plugins=True
        ),
    )
    assert block.settings["env"] == {
        "ANTHROPIC_BASE_URL": f"{BASE}/anthropic",
        "ANTHROPIC_CUSTOM_HEADERS": f"X-Preloop-Claude-Org: {HEADER}",
        "CLAUDE_CODE_SYNC_PLUGIN_INSTALL": "1",
        "PRELOOP_ORG_HOOKS": "1",
        "PRELOOP_ORG_ENROLL": KEY,
    }
    assert block.settings["enabledPlugins"] == {
        "preloop@preloop": True,
        "formatter@example-market": False,
    }


def test_closed_fail_mode_enables_only_the_strict_twin() -> None:
    """protects=the strict plugin replaces the default one when the fail mode
    is closed, never both;
    fails_when=both ids are enabled or options sit under the wrong id;
    no_claim=that the strict twin's hooks block (plugin repo, C1)."""
    block = _compose(["discovery"], hook_fail_mode="closed")
    assert block.settings["enabledPlugins"] == {"preloop-strict@preloop": True}
    assert set(block.settings["pluginConfigs"]) == {"preloop-strict@preloop"}


def test_colliding_sections_raise() -> None:
    """protects=a key two sections both write with different values is a
    server error, not a silent overwrite;
    fails_when=the later section wins quietly;
    no_claim=collisions in keys the sections do not write today."""
    with pytest.raises(CompositionError, match="extraKnownMarketplaces.preloop"):
        _compose(
            ["discovery", "overlay"],
            overlay=_overlay(
                marketplaces=[
                    {
                        "name": "preloop",
                        "state": "allowed",
                        "register": True,
                        "source": {"source": "github", "repo": "example/other"},
                    }
                ],
                restrict_marketplaces=True,
            ),
        )
    with pytest.raises(CompositionError, match="managedMcpServers"):
        composer._merge({"managedMcpServers": {}}, {"managedMcpServers": {}}, "x")


def test_strict_marketplaces_always_include_preloop() -> None:
    """protects=criterion 3: with marketplaces restricted, the allow-list also
    holds the Preloop marketplace source, so the org plugin still installs;
    fails_when=the allow-list omits it and locks the plugin out;
    no_claim=that the vendor matches the source the way we wrote it."""
    block = _compose(
        ["discovery", "overlay"],
        overlay=_overlay(
            marketplaces=[
                {
                    "name": "internal",
                    "state": "allowed",
                    "source": {"source": "github", "repo": "example/plugins"},
                }
            ],
            restrict_marketplaces=True,
        ),
    )
    strict = block.settings["strictKnownMarketplaces"]
    assert {"source": "github", "repo": "example/plugins"} in strict
    assert PRELOOP_MARKETPLACE_SOURCE in strict


def test_hooks_only_needs_discovery() -> None:
    """protects=criterion 4: allowManagedHooksOnly is left out with discovery
    off, and the warning says why; with discovery on it is kept;
    fails_when=the key ships without the org plugin (it would block Preloop's
    own user-level hooks) or is dropped silently;
    no_claim=that the vendor exempts plugin hooks (2026-12-05 run)."""
    inputs = _overlay(managed_hooks_only=True, disable_sideload_flags=True)
    off = _compose(["tools", "overlay"], overlay=inputs)
    assert "allowManagedHooksOnly" not in off.settings
    assert off.settings["disableSideloadFlags"] is True
    assert composer.WARN_HOOKS_ONLY in off.warnings
    on = _compose(["tools", "discovery", "overlay"], overlay=inputs)
    assert on.settings["allowManagedHooksOnly"] is True
    assert composer.WARN_HOOKS_ONLY not in on.warnings


def test_revision_is_stable_and_excludes_rev() -> None:
    """protects=criterion 2: the same inputs give the same revision, and the
    revision is the hash of the block without rev;
    fails_when=the revision depends on dict order, time, or on itself;
    no_claim=stability across server versions that change the block."""
    first = _compose(["tools", "discovery"])
    second = _compose(["discovery", "tools"])
    assert first.revision == second.revision
    assert first.settings == second.settings
    assert revision_of(first.settings) == first.revision
    assert first.revision.startswith("sha256:") and len(first.revision) == 71


@pytest.mark.parametrize(
    "change",
    [
        {"sections": ["tools", "discovery", "routing"]},
        {"enrollment_key": "enro_RotatedSyntheticKey00000000000000000000000"},
        {"hook_fail_mode": "closed"},
        {
            "sections": ["tools", "discovery", "overlay"],
            "overlay": _overlay(
                [_approval("other@example-market")], block_unapproved_plugins=True
            ),
        },
    ],
    ids=["option", "enrollment-key", "fail-mode", "approval"],
)
def test_revision_changes_with_inputs(change: dict[str, Any]) -> None:
    """protects=criterion 2: a section, the enrollment key, the fail mode or
    an approval that reaches the overlay changes the revision;
    fails_when=any of them leaves the revision unchanged (devices would never
    look stale);
    no_claim=bootstrap mode and opt-out, which the plugin fetches and which
    therefore do not need a re-paste."""
    base = _compose(
        ["tools", "discovery", "overlay"]
        if "overlay" in change
        else ["tools", "discovery"],
        overlay=(
            _overlay(
                [_approval("formatter@example-market")], block_unapproved_plugins=True
            )
            if "overlay" in change
            else None
        ),
    )
    assert _compose(**{"sections": ["tools", "discovery"], **change}).revision != (
        base.revision
    )


def test_discovery_unavailable_or_keyless_warns() -> None:
    """protects=a block never claims to deliver the plugin when discovery is
    off, and a block without a usable key says so;
    fails_when=the plugin is enabled for a connection that refuses claims, or
    an empty enroll option ships without a warning;
    no_claim=how the plugin reacts to an empty key (C1)."""
    off = _compose(["tools", "discovery"], discovery_available=False)
    assert "enabledPlugins" not in off.settings
    assert off.warnings == [composer.WARN_NO_DISCOVERY]
    keyless = _compose(["discovery"], enrollment_key=None)
    assert keyless.settings["env"]["PRELOOP_ORG_ENROLL"] == ""
    assert keyless.warnings == [composer.WARN_NO_KEY]


def test_plugin_denial_does_not_add_a_vendor_review_item() -> None:
    """protects=disabling a plugin leaves the plugin-load count at one;
    fails_when=the preview adds a plugin review for the disabled plugin;
    no_claim=other policy combinations or future vendor dialog wording.
    Discovery still lists its own hooks and both install env variables."""
    overlay = _overlay(
        [_approval("formatter@example-market")], block_unapproved_plugins=True
    )
    block = _compose(["discovery", "overlay"], overlay=overlay)
    assert block.settings["enabledPlugins"] == {
        "preloop@preloop": True,
        "formatter@example-market": False,
    }
    assert [item for section in block.sections for item in section.review_items] == [
        "Run commands (1)",
        "Load plugins or other code (1)",
        "Set environment variables (3)",
    ]


def test_overlay_cannot_silently_override_approval() -> None:
    """protects=an explicit plugin denial survives when discovery is off;
    fails_when=the composer erases the denial or emits conflicting instructions;
    no_claim=vendor plugin loading."""
    overlay = _overlay([_approval("preloop@preloop")], block_unapproved_plugins=True)
    with pytest.raises(CompositionError, match="enabledPlugins.preloop@preloop"):
        _compose(["discovery", "overlay"], overlay=overlay)
    assert _compose(["overlay"], overlay=overlay).settings["enabledPlugins"] == {
        "preloop@preloop": False
    }


def test_empty_overlay_is_reported_not_refused() -> None:
    """protects=an account with no restrictions gets a block and a warning,
    not a 409 like the device file preview;
    fails_when=the composer raises "nothing to enforce";
    no_claim=none beyond protects."""
    block = _compose(["tools", "overlay"], overlay=_overlay())
    overlay = next(s for s in block.sections if s.id == "overlay")
    assert overlay.enabled and overlay.keys == []
    assert composer.WARN_NOTHING_TO_ENFORCE in block.warnings


# --------------------------------------------------------------------------
# Telemetry section (issue #2869)
# --------------------------------------------------------------------------

TELEMETRY_KEY = "otel_SyntheticTelemetryKey000000000000000000000"


def test_telemetry_section_points_claude_code_at_the_receiver() -> None:
    """protects=the telemetry section adds exactly the six OTel variables,
    with the receiver URL and the ingest key as a bearer header, merged
    next to the routing variables; fails_when=a variable is missing, the
    endpoint path is wrong (Claude Code appends /v1/logs), metrics or
    traces exporters are switched on, or routing env is replaced;
    no_claim=that Claude Code exports with these values (live run)."""
    block = _compose(["routing", "telemetry"], telemetry_key=TELEMETRY_KEY)
    assert block.settings["env"] == {
        "ANTHROPIC_BASE_URL": f"{BASE}/anthropic",
        "ANTHROPIC_CUSTOM_HEADERS": f"X-Preloop-Claude-Org: {HEADER}",
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"{BASE}/api/v1/telemetry/otlp",
        "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {TELEMETRY_KEY}",
        "OTEL_LOG_TOOL_DETAILS": "1",
    }
    telemetry = next(s for s in block.sections if s.id == "telemetry")
    assert telemetry.enabled
    assert telemetry.review_items == ["Set environment variables (6)"]
    assert block.warnings == []


def test_telemetry_without_tool_details_omits_the_variable() -> None:
    """protects=with tool details off the block does not ask for names;
    fails_when=OTEL_LOG_TOOL_DETAILS is still set; no_claim=none beyond
    protects."""
    block = _compose(
        ["telemetry"], telemetry_key=TELEMETRY_KEY, telemetry_tool_details=False
    )
    assert "OTEL_LOG_TOOL_DETAILS" not in block.settings["env"]
    assert len(block.settings["env"]) == 5


def test_telemetry_without_key_is_left_out_with_a_warning() -> None:
    """protects=a telemetry section with no ingest key is omitted and said
    so; fails_when=the block carries an empty bearer header;
    no_claim=none beyond protects."""
    block = _compose(["tools", "telemetry"])
    assert "env" not in block.settings
    assert composer.WARN_NO_TELEMETRY_KEY in block.warnings
    assert not next(s for s in block.sections if s.id == "telemetry").enabled

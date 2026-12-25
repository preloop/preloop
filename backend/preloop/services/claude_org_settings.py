"""The JSON a Claude organization admin pastes into claude.ai managed settings.

The routing block is what makes
org delivery work without per-device onboarding. The hooks block is
separate because each hook command authenticates with a Preloop credential
on the device; a seat's Claude token never reaches a hook.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_extension_approval
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.schemas.extension_policy import EnforcementPolicy
from preloop.services import (
    claude_org_devices,
    claude_org_hooks,
    gateway_claude_seat_auth,
)
from preloop.services.extension_policy_render import (
    Approval,
    render_overlay_keys,
)

#: Where the install script puts the CLI; hooks run through a shell.
DEFAULT_HOOK_EXECUTABLE = '"$HOME/.local/bin/preloop"'
APPROVAL_HOOK_TIMEOUT_SECONDS = 300
SESSION_HOOK_TIMEOUT_SECONDS = 10
APPROVAL_STATUS_MESSAGE = "Waiting for Preloop approval"
#: Must match ``gateway_claude_seat_auth.CONNECTION_HEADER`` (case-insensitive).
CONNECTION_HEADER_NAME = "X-Preloop-Claude-Org"

NOTES = [
    "Treat the signed routing header value like a credential. "
    "Disconnecting and reconnecting retires the old value.",
]


def build_org_managed_settings(
    base_url: str, connection_header: str | None = None
) -> dict[str, Any]:
    """Build managed MCP settings, optionally with seat routing.

    Args:
        base_url: The Preloop server's public base URL.
        connection_header: Signed value naming the connection for model routing.

    Returns:
        The settings object to paste.
    """
    base_url = base_url.rstrip("/")
    settings: dict[str, Any] = {
        "managedMcpServers": {"preloop": {"type": "http", "url": f"{base_url}/mcp/v1"}}
    }
    if connection_header is not None:
        settings["env"] = {
            "ANTHROPIC_BASE_URL": f"{base_url}/anthropic",
            "ANTHROPIC_CUSTOM_HEADERS": (
                f"{CONNECTION_HEADER_NAME}: {connection_header}"
            ),
        }
    return settings


def build_org_hooks_block(executable: str = DEFAULT_HOOK_EXECUTABLE) -> dict[str, Any]:
    """Return Preloop's Claude Code hooks as a managed settings block.

    Args:
        executable: Shell word that runs the Preloop CLI on each device.

    Returns:
        A ``{"hooks": ...}`` object.
    """
    approval = f"{executable} agents permission-hook --source claude-code"
    session = f"{executable} agents permission-hook session --source claude-code"
    session_group = [
        {
            "hooks": [
                {
                    "type": "command",
                    "command": session,
                    "timeout": SESSION_HOOK_TIMEOUT_SECONDS,
                }
            ]
        }
    ]
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": approval,
                            "timeout": APPROVAL_HOOK_TIMEOUT_SECONDS,
                            "statusMessage": APPROVAL_STATUS_MESSAGE,
                        }
                    ],
                }
            ],
            "SessionStart": session_group,
            "UserPromptSubmit": [dict(group) for group in session_group],
        }
    }


# --------------------------------------------------------------------------
# The composed block (issue #2868)
# --------------------------------------------------------------------------

#: Sections in the order the console shows them.
SECTION_IDS = ("tools", "routing", "discovery", "overlay", "telemetry")
#: The public marketplace that serves the Preloop plugin.
PRELOOP_MARKETPLACE = "preloop"
PRELOOP_MARKETPLACE_SOURCE: dict[str, str] = {
    "source": "github",
    "repo": "preloop/claude-plugins",
}
PLUGIN_ID = "preloop@preloop"
#: Twin whose hooks carry ``onFailure: block``; used when the fail mode is
#: closed. A block never enables both.
STRICT_PLUGIN_ID = "preloop-strict@preloop"
SYNC_INSTALL_ENV = "CLAUDE_CODE_SYNC_PLUGIN_INSTALL"
#: Object-valued keys that two sections may both fill, entry by entry.
MERGEABLE_KEYS = frozenset({"env", "enabledPlugins", "extraKnownMarketplaces"})

#: Wording of claude.ai's save dialog as observed on the date below. The
#: vendor can change it, so the console labels it with that date.
REVIEW_ITEMS_AS_OF = "2026-12-06"
REVIEW_MCP = "Connect MCP servers"
REVIEW_CODE = "Load plugins or other code"
REVIEW_ENV = "Set environment variables"
REVIEW_RESTRICT = "Restrict what users can install"
#: Listed for a ``hooks`` key, counted once (observed 2026-12-07).
REVIEW_RUN = "Run commands"

WARN_NO_DISCOVERY = (
    "Discovery is off for this connection, so the plugin section is left out. "
    "Turn on discovery first."
)
WARN_NO_KEY = (
    "No enrollment key can be shown, so devices cannot enroll from this block. "
    "Rotate the key to put a new one in."
)
WARN_HOOKS_ONLY = (
    "allowManagedHooksOnly is left out: with discovery off, nothing in this "
    "block keeps Preloop's own hooks running."
)
WARN_NO_TELEMETRY_KEY = (
    "No telemetry ingest key can be shown, so the telemetry section is left "
    "out. Save the telemetry option again, or rotate the enrollment key, to "
    "put a new one in."
)
#: Path of the OTLP receiver; Claude Code appends ``/v1/logs``.
OTLP_PATH = "/api/v1/telemetry/otlp"
#: Environment variables the telemetry section sets (issue #2869).
TELEMETRY_TOOL_DETAILS_ENV = "OTEL_LOG_TOOL_DETAILS"
WARN_NOTHING_TO_ENFORCE = (
    "Your extension approvals add no managed settings yet, so the overlay "
    "section is empty."
)


class CompositionError(ValueError):
    """Two sections write different values to the same setting."""


@dataclass
class ComposedSection:
    """One section of the composed block.

    Attributes:
        id: Section id, one of :data:`SECTION_IDS`.
        enabled: Whether the section contributed to the block.
        keys: Dotted settings keys the section wrote.
        review_items: What claude.ai's save dialog lists for this section.
    """

    id: str
    enabled: bool
    keys: list[str] = field(default_factory=list)
    review_items: list[str] = field(default_factory=list)


@dataclass
class ComposedBlock:
    """The one block an admin pastes.

    Attributes:
        settings: The settings object, ``rev`` included.
        revision: ``sha256:`` of the canonical settings without ``rev``.
        sections: Every section, enabled or not.
        warnings: Plain-language reasons something was left out.
    """

    settings: dict[str, Any]
    revision: str
    sections: list[ComposedSection]
    warnings: list[str]


@dataclass
class OverlayInputs:
    """The account's extension policy, for the overlay section.

    Attributes:
        policy: The Claude Code enforcement policy.
        approvals: The account's extension approvals.
    """

    policy: EnforcementPolicy
    approvals: Sequence[Approval]


def _review_items(fragment: dict[str, Any]) -> list[str]:
    counts: dict[str, int] = {}

    def add(item: str, count: int) -> None:
        if count:
            counts[item] = counts.get(item, 0) + count

    add(REVIEW_RUN, 1 if fragment.get("hooks") else 0)
    add(REVIEW_MCP, len(fragment.get("managedMcpServers", {})))
    plugins = [k for k, v in fragment.get("enabledPlugins", {}).items() if v is True]
    add(REVIEW_CODE, len(plugins))
    add(REVIEW_ENV, len(fragment.get("env", {})))
    restricting = {
        "strictKnownMarketplaces",
        "blockedMarketplaces",
        "deniedMcpServers",
        "allowManagedHooksOnly",
        "strictPluginOnlyCustomization",
        "disableSkillShellExecution",
        "disableSideloadFlags",
    }
    add(REVIEW_RESTRICT, len(restricting & set(fragment)))
    return [f"{item} ({count})" for item, count in counts.items()]


def _keys(fragment: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for key, value in fragment.items():
        if key == "env":
            keys.extend(f"env.{name}" for name in value)
        else:
            keys.append(key)
    return keys


def _merge(target: dict[str, Any], fragment: dict[str, Any], section: str) -> None:
    for key, value in fragment.items():
        if key not in target:
            target[key] = copy.deepcopy(value)
            continue
        if key not in MERGEABLE_KEYS:
            raise CompositionError(f"{section} writes {key}, which is already set")
        for entry, entry_value in value.items():
            if entry in target[key] and target[key][entry] != entry_value:
                raise CompositionError(
                    f"{section} sets {key}.{entry} to a different value"
                )
            target[key][entry] = copy.deepcopy(entry_value)


def revision_of(settings: dict[str, Any]) -> str:
    """Revision of a composed block: its canonical JSON without ``rev``.

    Args:
        settings: The composed settings, with or without ``rev``.

    Returns:
        ``sha256:<hex>``.
    """
    body = copy.deepcopy(settings)
    for config in body.get("pluginConfigs", {}).values():
        config.get("options", {}).pop("rev", None)
    for groups in body.get("hooks", {}).values():
        for group in groups:
            for hook in group.get("hooks", []):
                if isinstance(hook.get("command"), str):
                    hook["command"] = claude_org_hooks.normalize_revision(
                        hook["command"]
                    )
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _discovery(
    base_url: str, connection_id: str, hook_fail_mode: str, enrollment_key: str
) -> dict[str, Any]:
    plugin = STRICT_PLUGIN_ID if hook_fail_mode == "closed" else PLUGIN_ID
    # The block's own hooks run the plugin's scripts: org settings reach a
    # seat after its plugins loaded, so plugin hooks alone miss headless
    # runs, a fresh container's first session and a read-only plugins
    # directory (see claude_org_hooks).
    hooks = claude_org_hooks.block_hooks(
        plugin=plugin.split("@", 1)[0],
        options={
            "url": base_url,
            "org": connection_id,
            "rev": claude_org_hooks.REV_PLACEHOLDER,
        },
        closed=hook_fail_mode == "closed",
    )
    return {
        "extraKnownMarketplaces": {
            PRELOOP_MARKETPLACE: {
                "source": dict(PRELOOP_MARKETPLACE_SOURCE),
                "autoUpdate": True,
            }
        },
        "enabledPlugins": {plugin: True},
        "pluginConfigs": {
            plugin: {
                "options": {
                    "url": base_url,
                    "org": connection_id,
                }
            }
        },
        "hooks": hooks,
        # The key's one copy in the block: every hook reads it from here, so
        # it is never repeated in a command and the console masks one value.
        "env": {
            SYNC_INSTALL_ENV: "1",
            claude_org_hooks.ORG_HOOKS_ENV: "1",
            claude_org_hooks.ENROLL_ENV: enrollment_key,
        },
    }


def build_telemetry_section(
    base_url: str, ingest_key: str, *, tool_details: bool
) -> dict[str, Any]:
    """Point Claude Code's own event log at Preloop's OTLP receiver.

    Args:
        base_url: The Preloop server's public base URL.
        ingest_key: The connection's ``telemetry:ingest`` key.
        tool_details: Ask for extension and tool names. Without them names
            arrive redacted and the evidence is counts only.

    Returns:
        An ``{"env": ...}`` fragment.
    """
    env = {
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"{base_url.rstrip('/')}{OTLP_PATH}",
        "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {ingest_key}",
    }
    if tool_details:
        env[TELEMETRY_TOOL_DETAILS_ENV] = "1"
    return {"env": env}


def _overlay(
    inputs: OverlayInputs, *, discovery: bool, warnings: list[str]
) -> dict[str, Any]:
    policy = inputs.policy
    if policy.options.managed_hooks_only and not discovery:
        policy = policy.model_copy(
            update={
                "options": policy.options.model_copy(
                    update={"managed_hooks_only": False}
                )
            }
        )
        warnings.append(WARN_HOOKS_ONLY)
    # With discovery on, the org plugin's hooks are managed hooks, so
    # allowManagedHooksOnly keeps them and blocks only user hooks.
    keys, omitted = render_overlay_keys(
        policy,
        inputs.approvals,
        hook_requirement="Turn on discovery and enforcement",
        hook_registered=discovery,
    )
    warnings.extend(
        f"{item.key}: {item.subject or item.key} ({item.reason})" for item in omitted
    )
    fragment: dict[str, Any] = dict(keys)
    strict = fragment.get("strictKnownMarketplaces")
    if isinstance(strict, list) and PRELOOP_MARKETPLACE_SOURCE not in strict:
        fragment["strictKnownMarketplaces"] = [
            *strict,
            dict(PRELOOP_MARKETPLACE_SOURCE),
        ]
    if not fragment:
        warnings.append(WARN_NOTHING_TO_ENFORCE)
    return fragment


def build_composed(
    *,
    sections: Iterable[str],
    base_url: str,
    connection_id: str,
    connection_header: str,
    discovery_available: bool,
    hook_fail_mode: str,
    enrollment_key: str | None,
    overlay: OverlayInputs | None,
    telemetry_key: str | None = None,
    telemetry_tool_details: bool = True,
) -> ComposedBlock:
    """Compose the one block an admin pastes into claude.ai.

    ``env`` merges variable by variable, and so do ``enabledPlugins`` and
    ``extraKnownMarketplaces`` (the overlay and the plugin both fill them);
    any other key two sections both write raises.

    Args:
        sections: Section ids the admin chose.
        base_url: The Preloop server's public base URL.
        connection_id: The connection's id (the plugin's ``org`` option).
        connection_header: Signed connection value for model routing.
        discovery_available: Whether discovery is on for the connection.
        hook_fail_mode: ``open`` or ``closed``; picks the plugin twin.
        enrollment_key: The org enrollment key, or ``None`` when none can be
            shown.
        overlay: The account's extension policy, needed for ``overlay``.
        telemetry_key: The connection's telemetry ingest key, needed for
            ``telemetry``; ``None`` leaves the section out with a warning.
        telemetry_tool_details: Whether the telemetry section asks for tool
            details.

    Returns:
        The composed block.

    Raises:
        CompositionError: Two sections write different values to one key.
        RenderRefusalError: The extension policy cannot be rendered safely.
    """
    base_url = base_url.rstrip("/")
    chosen = set(sections)
    warnings: list[str] = []
    discovery = "discovery" in chosen and discovery_available
    if "discovery" in chosen and not discovery_available:
        warnings.append(WARN_NO_DISCOVERY)
    fragments: dict[str, dict[str, Any]] = {}
    if "tools" in chosen:
        fragments["tools"] = build_org_managed_settings(base_url)
    if "routing" in chosen:
        routed = build_org_managed_settings(base_url, connection_header)
        fragments["routing"] = {"env": routed["env"]}
    if discovery:
        if not enrollment_key:
            warnings.append(WARN_NO_KEY)
        fragments["discovery"] = _discovery(
            base_url, connection_id, hook_fail_mode, enrollment_key or ""
        )
        if "local_setup" in chosen:
            fragments["discovery"]["env"]["PRELOOP_ORG_LOCAL_SETUP"] = connection_id
    if "overlay" in chosen and overlay is not None:
        fragments["overlay"] = _overlay(overlay, discovery=discovery, warnings=warnings)
    if "telemetry" in chosen:
        if telemetry_key:
            fragments["telemetry"] = build_telemetry_section(
                base_url, telemetry_key, tool_details=telemetry_tool_details
            )
        else:
            warnings.append(WARN_NO_TELEMETRY_KEY)
    settings: dict[str, Any] = {}
    result_sections: list[ComposedSection] = []
    for section_id in SECTION_IDS:
        fragment = fragments.get(section_id)
        if fragment is None:
            result_sections.append(ComposedSection(id=section_id, enabled=False))
            continue
        _merge(settings, fragment, section_id)
        result_sections.append(
            ComposedSection(
                id=section_id,
                enabled=True,
                keys=_keys(fragment),
                review_items=_review_items(fragment),
            )
        )
    revision = revision_of(settings)
    for config in settings.get("pluginConfigs", {}).values():
        config["options"]["rev"] = revision
    for groups in settings.get("hooks", {}).values():
        for group in groups:
            for hook in group["hooks"]:
                hook["command"] = claude_org_hooks.stamp_revision(
                    hook["command"], revision
                )
    return ComposedBlock(
        settings=settings,
        revision=revision,
        sections=result_sections,
        warnings=warnings,
    )


def compose_connection_block(
    db: Session,
    connection: models.ClaudeOrgConnection,
    base_url: str,
    sections: Sequence[str] | None = None,
) -> tuple[ComposedBlock, datetime | None]:
    """Build the same current block for an admin preview or a reporting device."""
    chosen = connection.block_sections if sections is None else sections
    if connection.bootstrap_mode != "auto":
        chosen = [section for section in chosen if section != "local_setup"]
    keys = claude_org_devices.active_enrollment_keys(db, connection=connection)
    current = next((key for key in keys if key.expires_at is None), None)
    telemetry_key = None
    if "telemetry" in chosen and connection.enabled:
        telemetry_keys = claude_org_devices.active_telemetry_keys(
            db, connection=connection
        )
        if any(key.expires_at is None for key in telemetry_keys):
            telemetry_key = connection.telemetry_key_sealed
    overlay = None
    if "overlay" in chosen:
        row = policies.get(
            db, account_id=connection.account_id, agent_kind="claude_code"
        )
        overlay = OverlayInputs(
            policy=EnforcementPolicy.model_validate(row)
            if row
            else EnforcementPolicy(),
            approvals=crud_extension_approval.list_all(
                db, account_id=connection.account_id
            ),
        )
    block = build_composed(
        sections=chosen,
        base_url=base_url,
        connection_id=str(connection.id),
        connection_header=gateway_claude_seat_auth.connection_header_value(
            connection.id
        ),
        discovery_available=connection.enabled and connection.discovery_enabled,
        hook_fail_mode=connection.hook_fail_mode,
        enrollment_key=connection.enrollment_key_sealed if current else None,
        overlay=overlay,
        telemetry_key=telemetry_key,
        telemetry_tool_details=connection.telemetry_tool_details,
    )
    return block, current.created_at if current else None

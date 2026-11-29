"""The JSON a Claude organization admin pastes into claude.ai managed settings.

Pure functions: no database, no network. The routing block is what makes
org delivery work without per-device onboarding. The hooks block is
separate because each hook command authenticates with a Preloop credential
on the device; a seat's Claude token never reaches a hook.
"""

from __future__ import annotations

from typing import Any

#: Where the install script puts the CLI; hooks run through a shell.
DEFAULT_HOOK_EXECUTABLE = '"$HOME/.local/bin/preloop"'
APPROVAL_HOOK_TIMEOUT_SECONDS = 300
SESSION_HOOK_TIMEOUT_SECONDS = 10
APPROVAL_STATUS_MESSAGE = "Waiting for Preloop approval"
#: Must match ``gateway_claude_seat_auth.CONNECTION_HEADER`` (case-insensitive).
CONNECTION_HEADER_NAME = "X-Preloop-Claude-Org"

NOTES = [
    "Paste managed_settings into claude.ai > Organization settings > Claude Code "
    "> Managed settings. If settings are already there, merge the env keys into "
    "them.",
    "The X-Preloop-Claude-Org header value identifies this connection. Treat it "
    "like a credential for routing: anyone who can put it in their Claude "
    "settings and who has a seat in this organization is attributed to it. "
    "Disconnecting and reconnecting retires the old value.",
    "Seats keep their own Claude subscription: Preloop forwards each seat's "
    "token to Anthropic and attributes the request to the seat's email.",
    "Claude Code applies org settings fully in interactive sessions after the "
    "user accepts the managed-settings prompt. The first `claude -p` run on a "
    "device can still go to Anthropic directly.",
    "Do not also onboard these devices with a user-level ANTHROPIC_BASE_URL: "
    "Claude Code stops fetching org managed settings when the user sets one.",
    "Do not add allowedMcpServers just for Preloop: it is an allowlist and "
    "blocks every server not listed. If your settings already have one, add "
    '{"serverName": "preloop"} to it.',
    "hooks_block is optional. Every hook command needs a Preloop credential on "
    "the device and denies tool calls without one, so add it only once every "
    "seat's device holds that credential.",
]


def build_org_managed_settings(base_url: str, connection_header: str) -> dict[str, Any]:
    """Return the routing block for Claude org managed settings.

    Args:
        base_url: The Preloop server's public base URL.
        connection_header: Signed value naming this connection; every seat
            sends it so the gateway knows which connection the seat uses.

    Returns:
        The settings object to paste.
    """
    return {
        "env": {
            "ANTHROPIC_BASE_URL": f"{base_url.rstrip('/')}/anthropic",
            "ANTHROPIC_CUSTOM_HEADERS": (
                f"{CONNECTION_HEADER_NAME}: {connection_header}"
            ),
        }
    }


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

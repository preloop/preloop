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
    "Treat the signed routing header value like a credential. "
    "Disconnecting and reconnecting retires the old value.",
    "If you already maintain an allowedMcpServers list, add "
    '{"serverName": "preloop"} to that list.',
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

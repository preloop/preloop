"""Hosted clients wait for a handoff, independently of the answer deadline."""

from typing import Any

DEFAULT_MCP_TOOL_TIMEOUT_SECONDS = 600


async def resolve_mcp_tool_timeout(execution_context: dict[str, Any]) -> int:
    """Allow slow tools to finish without tying a process to a human timer."""
    return DEFAULT_MCP_TOOL_TIMEOUT_SECONDS

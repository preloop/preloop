"""Read-only Codex runs can write their own flow state and file proposals.

The read-only sandbox runs Codex with ``approval_policy = "never"``. Codex
refuses every MCP tool call it would ask a person about, before the call
reaches Preloop. These tests render the real config.toml for the weekly flow
review preset and evaluate each of its tools with the same decision rule the
pinned Codex release applies (``codex-rs/core/src/mcp_tool_call.rs``:
``requires_mcp_tool_approval_for_mode``, then a ``never`` policy denies).
"""

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from preloop.agents.codex import CodexAgent
from preloop.tools.builtin_defs import (
    BUILTIN_TOOL_ANNOTATIONS,
    READ_ONLY_SANDBOX_FLOW_WRITES,
)

PRESET = Path(__file__).parents[2] / "presets" / "026-weekly-flow-review.yaml"


def _config_toml(script: str) -> dict[str, Any]:
    """Extract and parse the config.toml heredoc from the setup script."""
    match = re.search(r"cat > ~/\.codex/config\.toml << EOF\n(.*?)EOF", script, re.S)
    assert match, script
    # Shell variables are expanded at run time; any string stands in.
    body = re.sub(r"\$[A-Z_]+", '"x"', match.group(1))
    body = body.replace('url = ""x""', 'url = "x"')
    return tomllib.loads(body)


def _codex_requires_approval(annotations: dict[str, Any], mode: str) -> bool:
    """Mirror Codex's per-tool approval rule for MCP calls."""
    if mode == "approve":
        return False
    if mode == "prompt":
        return True
    read_only = annotations.get("readOnlyHint") is True
    if mode == "writes":
        return not read_only
    destructive = annotations.get("destructiveHint")
    if destructive is True:
        return True
    if read_only:
        return False
    return destructive is not False or annotations.get("openWorldHint") is not False


def _permitted(config: dict[str, Any], tool: str) -> bool:
    """Return whether Codex would run ``tool`` without asking anyone."""
    server = config["mcp_servers"]["preloop"]
    mode = server.get("tools", {}).get(tool, {}).get("approval_mode", "auto")
    if not _codex_requires_approval(BUILTIN_TOOL_ANNOTATIONS[tool], mode):
        return True
    # A call that needs approval is refused when the policy is "never".
    return config["approval_policy"] != "never"


@pytest.fixture(scope="module")
def read_only_config() -> dict[str, Any]:
    """The config.toml a read-only Codex run of the preset gets."""
    preset = yaml.safe_load(PRESET.read_text())
    assert preset["agent_config"]["sandbox_type"] == "read-only"
    agent = CodexAgent({})
    assert agent._shell_locked({"agent_config": preset["agent_config"]})
    script = agent._build_codex_auth_config(
        "gpt-5.4", "openai", "", attach_mcp=True, shell_locked=True
    )
    return _config_toml(script)


def test_preset_tool_set_runs_under_read_only(read_only_config: dict[str, Any]) -> None:
    """Every tool the weekly review grants runs, including both writes."""
    assert read_only_config["approval_policy"] == "never"
    assert read_only_config["sandbox_mode"] == "read-only"
    preset = yaml.safe_load(PRESET.read_text())
    tools = [entry["name"] for entry in preset["allowed_mcp_tools"]]
    assert {"put_flow_state", "propose_flow_change"} <= set(tools)
    refused = [tool for tool in tools if not _permitted(read_only_config, tool)]
    assert refused == []


def test_put_flow_state_was_refused_without_the_approval(
    read_only_config: dict[str, Any],
) -> None:
    """The ledger write is a destructive tool: only the pin lets it through."""
    bare = {
        **read_only_config,
        "mcp_servers": {"preloop": {"url": "x"}},
    }
    assert not _permitted(bare, "put_flow_state")
    assert _permitted(read_only_config, "put_flow_state")


@pytest.mark.parametrize(
    "tool",
    [
        "update_issue",
        "create_issue",
        "add_comment",
        "create_pull_request",
        "run_flow",
        "ci_health_report",
        "get_approval_status",
    ],
)
def test_other_writes_stay_refused(read_only_config: dict[str, Any], tool: str) -> None:
    """A genuine write outside the flow's own records is still refused."""
    assert not _permitted(read_only_config, tool)


def test_only_flow_writes_are_pre_approved(read_only_config: dict[str, Any]) -> None:
    """The pre-approval list is exactly the flow-scoped writes."""
    pinned = read_only_config["mcp_servers"]["preloop"].get("tools", {})
    assert sorted(pinned) == sorted(READ_ONLY_SANDBOX_FLOW_WRITES)
    assert all(v == {"approval_mode": "approve"} for v in pinned.values())


def test_unlocked_runs_get_no_per_tool_approvals() -> None:
    """The exec sandbox (--yolo) path is unchanged."""
    script = CodexAgent({})._build_codex_auth_config(
        "gpt-5.4", "openai", "", attach_mcp=True, shell_locked=False
    )
    assert "approval_mode" not in script

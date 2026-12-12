"""Check canary startup without launching Codex or a backend."""

import tomllib
from pathlib import Path

from preloop.agents.codex import CODEX_MCP_STARTUP_TIMEOUT_SECONDS
from tests.integration.test_codex_mcp_canary import (
    _CanaryEnv,
    _UpstreamScript,
    _write_codex_home,
)


def test_canary_requires_initial_mcp_catalog(tmp_path: Path) -> None:
    """The first model request must wait for MCP just like the agent runner."""
    env = _CanaryEnv(
        script=_UpstreamScript(),
        gateway_base="http://127.0.0.1:1/v1",
        mcp_url="http://127.0.0.1:1/mcp",
        token="synthetic",
        backend_log=tmp_path / "unused.log",
    )
    _write_codex_home(tmp_path, env)
    with (tmp_path / "config.toml").open("rb") as config:
        server = tomllib.load(config)["mcp_servers"]["preloop"]
    assert server.get("required") is True
    assert server["startup_timeout_sec"] == CODEX_MCP_STARTUP_TIMEOUT_SECONDS

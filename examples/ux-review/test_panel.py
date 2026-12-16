"""Run from the example directory using a Preloop development environment."""

import base64
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp import Client, FastMCP

from panel import render
from upload import upload
from preloop.models.schemas.flow import FlowCreate
from preloop.services.host_exec import host_exec_flow_error


def test_saved_routes() -> None:
    config = json.loads(Path(__file__).with_name("panel.json").read_text())
    *children, parent = [FlowCreate(**flow) for flow in render(config)]
    assert [entry.flow for entry in parent.callable_flows] == [
        child.name for child in children
    ]
    for flow in [parent, *children]:
        assert not host_exec_flow_error(
            agent_type=flow.agent_type,
            agent_config=flow.agent_config,
            runner_pool=flow.runner_pool,
            uses_mcp=True,
        )
    config["evaluators"]["ux-review-b"]["runner_pool"] = "server"
    with pytest.raises(ValueError, match="private runner"):
        render(config)


@pytest.mark.asyncio
async def test_upload(tmp_path: Path) -> None:
    server = FastMCP("fixture")
    names = set()

    @server.tool
    def deposit_artifact(name: str, kind: str, content: dict) -> dict:
        assert kind == "screenshot"
        names.add(name)
        return {
            "id": str(uuid4()),
            "sha256": hashlib.sha256(base64.b64decode(content["data"])).hexdigest(),
        }

    for variant in ["clear", "silent"]:
        for width in [390, 1280]:
            for state in ["direct-sent", "retry-failed", "retry-sent"]:
                (tmp_path / f"{variant}-{width}-{state}.png").write_bytes(b"fixture")
    async with Client(server) as client:
        assert len(await upload(client, tmp_path)) == len(names) == 12

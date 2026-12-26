"""Each version restricts the gateway, independently of other tasks."""

import asyncio
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from preloop.services import mcp_code_pins as pins
from preloop.services.mcp_code_contract import CodeExecute
from preloop.services.mcp_code_flows import CodeFlowSnapshot

SOURCE = "async (tools, inputs) => inputs.issue"


def snapshot(issue: int) -> CodeFlowSnapshot:
    return CodeFlowSnapshot(
        source=SOURCE,
        source_digest=sha256(SOURCE.encode()).hexdigest(),
        inputs={"issue": issue},
        mode="read",
        owner_id=uuid4(),
        limits={"calls": 16},
        tools={"id": "lookup"},
        schemas={"id": "digest"},
        effects={"id": "read"},
        servers={"id": "server"},
    )


@pytest.mark.asyncio
async def test_task_isolation() -> None:
    async def run(issue: int) -> None:
        version = snapshot(issue)
        with pins.run_pinned(version):
            version.inputs.clear()
            await asyncio.sleep(0)
            assert pins.inputs() == {"issue": issue}
        assert pins.inputs() == {}

    await asyncio.gather(run(1), run(2))


def test_binding_drift() -> None:
    version = snapshot(1)
    caller = SimpleNamespace(
        user_id=str(version.owner_id), flow_execution_id=str(uuid4())
    )
    request = CodeExecute(source=SOURCE, request_id=caller.flow_execution_id)
    with pins.run_pinned(version):
        assert pins.bindings(caller, request, version.limits) == ("id",)
        with pytest.raises(PermissionError):
            pins.bindings(caller, request, {"calls": 32})
        for field in ("source", "mode", "request_id"):
            with pytest.raises(PermissionError):
                pins.bindings(
                    caller,
                    request.model_copy(update={field: "changed"}),
                    version.limits,
                )
        caller.user_id = str(uuid4())
        with pytest.raises(PermissionError):
            pins.bindings(caller, request, version.limits)
        expected = dict(
            id="id",
            schema_digest="digest",
            public_name="lookup",
            server_id="server",
            effect="read",
        )
        pins.verify(SimpleNamespace(**expected))
        for name in expected:
            with pytest.raises(PermissionError):
                pins.verify(SimpleNamespace(**{**expected, name: "changed"}))
        with pytest.raises(PermissionError):
            pins.verify(None)

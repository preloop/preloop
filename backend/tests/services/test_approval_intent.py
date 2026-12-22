"""Approval intent follows the concrete route advertised to the client."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from preloop.models import models
from preloop.models.crud.tool_sets import ToolSurface
from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
from preloop.schemas.subject_governance import AccountGovernanceDefaults
from preloop.services.approval_intent import justification_modes
from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.subject_governance import (
    get_account_governance_defaults,
    set_account_governance_defaults,
)


def test_intent_defaults_and_explicit_off() -> None:
    """An explicit tool opt-out differs from inheriting the account mode."""
    defaults = AccountGovernanceDefaults.model_validate(
        {"justification_mode": "required"}
    )
    meta = set_account_governance_defaults({}, defaults=defaults.model_dump())
    assert get_account_governance_defaults(meta)["justification_mode"] == "required"
    tool = ToolConfigurationCreate.model_validate(
        {
            "account_id": str(uuid4()),
            "tool_name": "query",
            "tool_source": "mcp",
            "justification_mode": "off",
        }
    )
    assert tool.justification_mode == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("name, field", [("execute", "code"), ("query", "sql")])
@pytest.mark.parametrize("override", [None, "optional", "off"])
async def test_intent_on_prefixed_tool_set(
    name: str, field: str, override: str | None
) -> None:
    """Inherited set rules can gate a tool with no workflow on its own row."""
    server = SimpleNamespace(
        id=uuid4(), name="server", tool_prefix="data", connection_mode="service"
    )
    schema = {
        "type": "object",
        "properties": {field: {"type": "string"}},
        "required": [field],
    }
    tool = SimpleNamespace(
        name=name, input_schema=schema, annotations=None, description="Run a query"
    )
    context = UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="tester",
        has_tracker=False,
        enabled_default_tools=[],
        enabled_proxied_tools=[],
        tracker_types=[],
    )
    members = frozenset({(server.id, name)})
    context.tool_surface = ToolSurface(
        True,
        False,
        members,
        inherited=(
            ToolSurface(
                True, False, members, rules={(server.id, name): "require_approval"}
            ),
        ),
    )
    config = SimpleNamespace(
        id=uuid4(),
        managed_agent_id=None,
        tool_name="old_" + name,
        tool_source="mcp",
        mcp_server_id=server.id,
        upstream_name=name,
        justification_mode=override,
        approval_workflow_id=None,
        is_enabled=True,
    )
    account = SimpleNamespace(
        meta_data=set_account_governance_defaults(
            {}, defaults={"justification_mode": "required"}
        )
    )
    mcp = DynamicFastMCP(name="test")
    mcp.set_user_context_provider(lambda: context)
    exposed = "data_" + name
    with (
        # A first import of tool_set_access during dispatch must retain the
        # real accessor for subsequent approval rechecks.
        patch("preloop.models.db.session._session_factory", MagicMock()),
        patch(
            "preloop.services.dynamic_fastmcp.get_db",
            side_effect=lambda: iter([MagicMock()]),
        ),
        patch(
            "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
            return_value=[(server, tool)],
        ),
        patch(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
            return_value=[config] if override else [],
        ),
        patch("preloop.models.crud.crud_account.get", return_value=account),
        patch(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            return_value=server,
        ),
        patch(
            "preloop.services.dynamic_fastmcp.kill_switch_service.tools_halted",
            return_value=False,
        ),
    ):
        listed = next(t for t in await mcp.list_tools() if t.name == exposed)
        assert ("justification" in listed.parameters["properties"]) == (
            override != "off"
        )
        assert ("justification" in listed.parameters["required"]) == (override is None)
        assert "justification" not in schema["properties"]
        if override is None:
            for empty in (None, "   ", 1):
                result = await mcp.call_tool(
                    exposed, {field: "test", "justification": empty}
                )
                assert result.is_error
                assert '"justification":' in result.content[0].text


def test_intent_settings_survive_independent_edits(client: TestClient) -> None:
    """A native approvals edit cannot clear an MCP default or vice versa."""
    url = "/api/v1/account/governance-defaults"
    assert client.put(url, json={"native_tool_approvals": "enforce"}).is_success
    assert client.put(url, json={"justification_mode": "optional"}).is_success
    assert client.get(url).json()["defaults"]["native_tool_approvals"] == "enforce"
    assert client.put(url, json={"native_tool_approvals": "off"}).is_success
    assert client.get(url).json()["defaults"]["justification_mode"] == "optional"
    assert client.put(url, json={"justification_mode": "sometimes"}).status_code == 422


def test_intent_only_on_approval_capable_routes() -> None:
    """A conditional rule covers a route even before arguments are known."""
    context = UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="tester",
        has_tracker=False,
    )
    meta = set_account_governance_defaults(
        {}, defaults={"justification_mode": "optional"}
    )
    row = models.ToolConfiguration(
        id=uuid4(),
        tool_name="search",
        tool_source="builtin",
        is_enabled=True,
    )
    server_id = uuid4()
    proxies = [("query", server_id, "query", "data")]
    with patch(
        "preloop.models.crud.crud_tool_access_rule.approval_config_ids",
        return_value={row.id},
    ):
        modes = justification_modes(
            MagicMock(), context, meta, [row], ["search", "query"], proxies
        )
    assert modes[(True, "search")] == "optional"
    assert (False, "query") not in modes and (True, "query") not in modes
    meta["policy_defaults"] = {
        "unknown_tools": "require_approval",
        "default_approval_workflow": "review",
    }
    modes = justification_modes(MagicMock(), context, meta, [], ["query"], proxies)
    assert modes == {(False, "query"): "optional"}


def test_unrelated_server_cannot_opt_out_an_approval() -> None:
    """An old same-name config cannot weaken the selected server's policy."""
    context = UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="tester",
        has_tracker=False,
    )
    server = uuid4()
    meta = set_account_governance_defaults(
        {}, defaults={"justification_mode": "required"}
    )
    other = models.ToolConfiguration(
        id=uuid4(),
        tool_name="execute",
        tool_source="mcp",
        mcp_server_id=uuid4(),
        justification_mode="off",
    )
    selected = models.ToolConfiguration(
        id=uuid4(),
        tool_name="execute",
        tool_source="mcp",
        mcp_server_id=server,
        upstream_name="execute",
        approval_workflow_id=uuid4(),
    )
    modes = justification_modes(
        MagicMock(),
        context,
        meta,
        [selected, other],
        [],
        [("execute", server, "execute", "example")],
    )
    assert modes == {(False, "execute"): "required"}


def test_client_only_hold_requires_justification() -> None:
    """A scoped hold activates the account default on that connection only."""
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_MCP_CLIENTS,
        set_subject_governance,
    )

    caller = UserContext(
        str(uuid4()),
        str(uuid4()),
        "member",
        runtime_principal_type="mcp_oauth",
        oauth_client_id="first",
    )
    meta = set_subject_governance(
        set_account_governance_defaults(
            {}, defaults={"justification_mode": "required"}
        ),
        subject_type=SUBJECT_TYPE_MCP_CLIENTS,
        subject_id=f"{caller.user_id}:first",
        config={
            "tool_rules": {
                "search": [{"action": "require_approval", "source": "builtin"}]
            }
        },
    )
    assert justification_modes(MagicMock(), caller, meta, [], ["search"], []) == {
        (True, "search"): "required"
    }
    caller.oauth_client_id = "second"
    assert not justification_modes(MagicMock(), caller, meta, [], ["search"], [])


@pytest.mark.parametrize("default", [None, "optional", "required"])
@pytest.mark.parametrize("agent", [False, True])
def test_one_tool_resolves_as_it_does_among_all(
    default: str | None, agent: bool
) -> None:
    """Dispatch asks about the called tool alone and must get the same answer."""
    own, servers = uuid4(), [uuid4(), uuid4()]
    context = UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="tester",
        has_tracker=False,
        managed_agent_id=str(own) if agent else None,
    )
    meta = set_account_governance_defaults({}, defaults={"justification_mode": default})
    proxies = [
        (f"s{index}_{name}", server, name, f"server {index}")
        for index, server in enumerate(servers)
        for name in ("plain", "held", "off", "overridden", "legacy")
    ]
    review = uuid4()

    def row(name: str, **values: Any) -> models.ToolConfiguration:
        values = {"tool_source": "mcp", "mcp_server_id": servers[0], **values}
        return models.ToolConfiguration(id=uuid4(), tool_name=name, **values)

    configs = [
        row("held", upstream_name="held", approval_workflow_id=review),
        row("off", upstream_name="off", justification_mode="off"),
        row("overridden", upstream_name="overridden", justification_mode="required"),
        # Rows from before upstream names: one matches its server, one does not.
        row("s0_legacy", justification_mode="required"),
        row("s1_legacy", justification_mode="required"),
        row("search", tool_source="builtin", mcp_server_id=None)
        if default
        else row(
            "search",
            tool_source="builtin",
            mcp_server_id=None,
            justification_mode="optional",
        ),
    ]
    if agent:
        configs.append(
            row(
                "overridden",
                upstream_name="overridden",
                justification_mode="optional",
                managed_agent_id=own,
            )
        )
    builtins = ["search", "get_issue"]
    with patch(
        "preloop.models.crud.crud_tool_access_rule.approval_config_ids",
        return_value={configs[5].id},
    ):
        every = justification_modes(
            MagicMock(), context, meta, configs, builtins, proxies
        )
        for proxy in proxies:
            alone = justification_modes(
                MagicMock(), context, meta, configs, [], [proxy]
            )
            assert alone.get((False, proxy[0])) == every.get((False, proxy[0]))
        for name in builtins:
            alone = justification_modes(MagicMock(), context, meta, configs, [name], [])
            assert alone.get((True, name)) == every.get((True, name))
    assert every.get((False, "s0_held")) == default
    assert every[(False, "s0_overridden")] == ("optional" if agent else "required")
    assert every[(False, "s0_legacy")] == "required"
    assert (False, "s0_off") not in every
    assert (False, "s1_legacy") not in every
    assert every[(True, "search")] == (default or "optional")

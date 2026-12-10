"""Approval policies stay attached to their discovered MCP tool."""

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_mcp_server
from preloop.services.policy_evaluator import evaluate_policy


@pytest.fixture
def configured_tool(
    db_session: Session,
    test_user: models.User,
) -> tuple[models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow]:
    """Create one harmless fixture tool with an explicit approval rule."""
    account = test_user.account
    server = models.MCPServer(
        account_id=account.id,
        name="Documents",
        url="https://example.com/mcp",
        status="active",
    )
    workflow = models.ApprovalWorkflow(
        account_id=account.id, name="Review", approver_user_ids=[test_user.id]
    )
    db_session.add_all([server, workflow])
    db_session.flush()
    tool = models.MCPTool(
        mcp_server_id=server.id, name="preview", input_schema={}, discovered_at="today"
    )
    config = models.ToolConfiguration(
        account_id=account.id,
        tool_source="mcp",
        mcp_server_id=server.id,
        tool_name="preview",
    )
    db_session.add_all([tool, config])
    db_session.flush()
    db_session.add(
        models.ToolAccessRule(
            account_id=account.id,
            tool_configuration_id=config.id,
            action="require_approval",
            approval_workflow_id=workflow.id,
        )
    )
    db_session.flush()
    return server, config, workflow


def test_policy_follows_server_edits(
    db_session: Session,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """Each published name requires the original workflow throughout the edits."""
    server, config, workflow = configured_tool
    for changes, name in [
        ({"tool_prefix": "docs"}, "docs_preview"),
        ({"name": "Library"}, "docs_preview"),
        ({"tool_prefix": "library"}, "library_preview"),
        ({"tool_prefix": None}, "preview"),
    ]:
        crud_mcp_server.update(db_session, db_obj=server, obj_in=changes)
        decision = evaluate_policy(
            db_session,
            account_id=server.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            tool_name=name,
            tool_args={},
            record=False,
        )
        assert (decision.action, decision.approval_workflow_id) == (
            "require_approval",
            workflow.id,
        )
        assert config.tool_name == name


def test_yaml_round_trip_after_prefix_edit(
    db_session: Session,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """A portable export restores the rule and its own workflow after a prefix edit."""
    from preloop.services.policy.loader import (
        PolicyApplier,
        export_current_policy,
        export_policy_to_yaml,
        load_policy_from_string,
    )

    server, config, workflow = configured_tool
    crud_mcp_server.update(db_session, db_obj=server, obj_in={"tool_prefix": "docs"})
    exported = export_current_policy(
        db_session, server.account_id, include_mcp_servers=False
    )
    policy, validation = load_policy_from_string(export_policy_to_yaml(exported))
    assert policy and validation.is_valid
    crud_mcp_server.update(
        db_session, db_obj=server, obj_in={"name": "Library", "tool_prefix": "library"}
    )
    result = PolicyApplier(db_session, server.account_id).apply(policy, prune=True)
    assert result.success, result.errors
    db_session.refresh(config)
    assert config.tool_name == "library_preview"
    assert len(config.access_rules) == 1
    assert config.access_rules[0].approval_workflow_id == workflow.id


@pytest.mark.asyncio
async def test_rescan_retains_missing_policy(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """Rescanning replaces inventory while keeping the retired rule visible and editable."""
    from unittest.mock import AsyncMock
    from mcp.types import Tool
    from preloop.api.endpoints.tools import _list_tools
    from preloop.services import mcp_tool_discovery

    server, config, _ = configured_tool
    pool = AsyncMock()
    pool.get_client.return_value.list_tools.return_value = [
        Tool(name="new_preview", inputSchema={})
    ]
    monkeypatch.setattr(mcp_tool_discovery, "get_mcp_client_pool", lambda: pool)
    inventory = await mcp_tool_discovery.scan_mcp_server_tools(server.id, db_session)
    assert [tool.name for tool in inventory] == ["new_preview"]
    rows = {r["name"]: r for r in _list_tools(server.account, db_session)}
    assert rows["preview"]["missing_tool"]
    assert rows["preview"]["config_id"] == str(config.id)
    assert rows["preview"]["access_rules"][0]["action"] == "require_approval"
    assert not rows["new_preview"]["access_rules"]


@pytest.mark.parametrize(
    "duplicate, extra_rule", [(False, False), (True, False), (True, True)]
)
def test_repair_counts_and_preserves_rules(
    db_session: Session,
    duplicate: bool,
    extra_rule: bool,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """Exercise both legacy data shapes and repeat the repair on the same connection."""
    from importlib import import_module
    from sqlalchemy import text

    migration = import_module(
        "preloop.models.alembic.versions.20270215_mcp_tool_identity"
    )
    server, config, workflow = configured_tool
    # Stage rows in the shape that predates binding and publishing triggers.
    db_session.execute(
        text("ALTER TABLE tool_configuration DISABLE TRIGGER bind_mcp_config_name")
    )
    db_session.execute(
        text("ALTER TABLE mcp_server DISABLE TRIGGER publish_mcp_config_names")
    )
    server.tool_prefix = "docs"
    db_session.execute(
        text("UPDATE tool_configuration SET upstream_name = NULL WHERE id = :id"),
        {"id": config.id},
    )
    if duplicate:
        other = models.ToolConfiguration(
            account_id=server.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            tool_name="docs_preview",
            is_enabled=not extra_rule,
        )
        db_session.add(other)
        db_session.flush()
    if extra_rule:
        db_session.add(
            models.ToolAccessRule(
                account_id=server.account_id,
                tool_configuration_id=other.id,
                action="deny",
            )
        )
    db_session.flush()
    bind = db_session.connection()
    assert migration.repair(bind, dry_run=True) == 1 + int(duplicate)
    assert migration.repair(bind) == 1 + int(duplicate)
    assert migration.repair(bind) == 0
    db_session.expire_all()
    assert config.upstream_name == "preview"
    assert config.tool_name == "docs_preview"
    assert config.is_enabled is not extra_rule
    assert len(config.access_rules) == 1 + int(extra_rule)
    assert any(r.approval_workflow_id == workflow.id for r in config.access_rules)


@pytest.mark.parametrize(
    "source, stored, called",
    [
        ("builtin", "search", "search_issues"),
        ("agent", "Read", "Read"),
    ],
)
def test_native_and_builtin_policy_identity(
    db_session: Session,
    source: str,
    stored: str,
    called: str,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """Native and builtin settings retain their own source through MCP server edits."""
    server, _, workflow = configured_tool
    config = models.ToolConfiguration(
        account_id=server.account_id, tool_name=stored, tool_source=source
    )
    db_session.add(config)
    db_session.flush()
    db_session.add(
        models.ToolAccessRule(
            account_id=server.account_id,
            tool_configuration_id=config.id,
            action="require_approval",
            approval_workflow_id=workflow.id,
        )
    )
    crud_mcp_server.update(db_session, db_obj=server, obj_in={"tool_prefix": "docs"})
    decision = evaluate_policy(
        db_session,
        account_id=server.account_id,
        tool_source=source,
        tool_name=called,
        tool_args={},
        record=False,
    )
    assert (decision.action, decision.approval_workflow_id) == (
        "require_approval",
        workflow.id,
    )


def test_flow_and_scoped_settings_move_in_transaction(
    db_session: Session,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """A flow keeps its selected tool and independent native-source rule."""
    server, config, _ = configured_tool
    flow = models.Flow(
        account_id=server.account_id,
        name="Documents",
        prompt_template="Preview",
        agent_config={},
        allowed_mcp_servers=["Documents"],
        allowed_mcp_tools=[
            {"server_name": "preloop-mcp", "tool_name": "preview"},
            {"server_name": "Other", "tool_name": "preview"},
        ],
    )
    db_session.add(flow)
    db_session.flush()
    native = {"source": "agent", "action": "deny"}
    external = {"source": "mcp", "action": "require_approval"}
    server.account.meta_data = {
        "subject_governance": {
            "flows": {
                str(flow.id): {
                    "tool_rules": {"preview": [native, external]},
                    "tool_enabled_overrides": {"preview": False},
                }
            }
        }
    }
    db_session.flush()
    with db_session.begin_nested() as transaction:
        crud_mcp_server.update(
            db_session,
            db_obj=server,
            obj_in={"name": "Library", "tool_prefix": "docs"},
            commit=False,
        )
        db_session.refresh(config)
        assert config.tool_name == "docs_preview"
        assert flow.allowed_mcp_tools[0]["tool_name"] == "docs_preview"
        assert flow.allowed_mcp_tools[1]["tool_name"] == "preview"
        assert flow.allowed_mcp_servers == ["Library"]
        settings = server.account.meta_data["subject_governance"]["flows"][str(flow.id)]
        assert settings["tool_rules"] == {
            "preview": [native],
            "docs_preview": [external],
        }
        assert settings["tool_enabled_overrides"] == {"docs_preview": False}
        transaction.rollback()
    db_session.refresh(config)
    assert config.tool_name == "preview"
    assert flow.allowed_mcp_servers == ["Documents"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["mcp", "builtin", "agent"])
async def test_settings_edit_cannot_retarget_rules(
    db_session: Session,
    test_user: models.User,
    source: str,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
) -> None:
    """Changing settings by ID cannot move the attached policies to another tool."""
    from fastapi import HTTPException
    from preloop.api.endpoints.tools import update_tool_configuration
    from preloop.models.schemas.tool_configuration import ToolConfigurationUpdate

    server, config, _ = configured_tool
    if source != "mcp":
        config = models.ToolConfiguration(
            account_id=server.account_id, tool_source=source, tool_name="preview"
        )
        db_session.add(config)
        db_session.flush()
    with pytest.raises(HTTPException) as exc:
        await update_tool_configuration(
            config_id=config.id,
            config_update=ToolConfigurationUpdate(tool_name="other"),
            account=test_user.account,
            current_user=test_user,
            db=db_session,
        )
    assert exc.value.status_code == 422
    db_session.refresh(config)
    assert config.tool_name == "preview"

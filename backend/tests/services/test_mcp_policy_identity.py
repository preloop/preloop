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
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock
    from mcp.types import Tool
    from preloop.api.endpoints.tools import _list_tools
    from preloop.services import mcp_tool_discovery

    server, config, _ = configured_tool
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = models.ManagedAgent(
        account_id=server.account_id,
        display_name="Document reader",
        agent_kind="local",
        session_source_type="local",
        session_source_id="example-reader",
        lifecycle_updated_at=now,
        last_seen_at=now,
    )
    scoped = models.ToolConfiguration(
        account_id=server.account_id,
        managed_agent=agent,
        tool_source="mcp",
        mcp_server_id=server.id,
        tool_name="preview",
        approval_workflow_id=config.access_rules[0].approval_workflow_id,
    )
    db_session.add(scoped)
    db_session.flush()
    pool = AsyncMock()
    pool.get_client.return_value.list_tools.return_value = [
        Tool(name="new_preview", inputSchema={})
    ]
    monkeypatch.setattr(mcp_tool_discovery, "get_mcp_client_pool", lambda: pool)
    inventory = await mcp_tool_discovery.scan_mcp_server_tools(server.id, db_session)
    assert [tool.name for tool in inventory] == ["new_preview"]
    catalogue = _list_tools(server.account, db_session)
    rows = {r["name"]: r for r in catalogue if r["config_id"] != str(scoped.id)}
    (agent_row,) = [r for r in catalogue if r["config_id"] == str(scoped.id)]
    assert agent_row["managed_agent_name"] == agent.display_name
    assert rows["preview"]["enabled_for_agents"] == [str(agent.id)]
    assert rows["preview"]["missing_tool"]
    assert rows["preview"]["config_id"] == str(config.id)
    assert rows["preview"]["access_rules"][0]["action"] == "require_approval"
    assert not rows["new_preview"]["access_rules"]


@pytest.mark.parametrize(
    "duplicate_count, extra_rule", [(0, False), (1, False), (1, True), (2, True)]
)
def test_repair_counts_and_preserves_rules(
    db_session: Session,
    duplicate_count: int,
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
    if duplicate_count == 2:
        # Exercise databases restored from before per-scope name uniqueness.
        db_session.execute(
            text(
                "ALTER TABLE tool_configuration DROP CONSTRAINT IF EXISTS uq_account_tool_source"
            )
        )
        db_session.execute(text("DROP INDEX IF EXISTS uq_account_tool_source"))
        third = models.ToolConfiguration(
            account_id=server.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            tool_name="docs_preview",
            approval_workflow_id=workflow.id,
            custom_config={"third": True},
        )
        db_session.add(third)
        db_session.flush()
        db_session.add(
            models.ToolAccessRule(
                account_id=server.account_id,
                tool_configuration_id=third.id,
                action="allow",
            )
        )
    if duplicate_count:
        other = models.ToolConfiguration(
            account_id=server.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            tool_name="docs_preview",
            is_enabled=not extra_rule,
            custom_config={"other": True},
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
    assert migration.repair(bind, dry_run=True) == 1 + duplicate_count
    assert migration.repair(bind) == 1 + duplicate_count
    assert migration.repair(bind) == 0
    db_session.expire_all()
    assert config.upstream_name == "preview"
    assert config.tool_name == "docs_preview"
    assert config.is_enabled is not extra_rule
    assert len(config.access_rules) == 1 + duplicate_count * int(extra_rule)
    if duplicate_count == 2:
        assert config.approval_workflow_id == workflow.id
        assert config.custom_config == {"other": True, "third": True}
        assert len({r.priority for r in config.access_rules}) == 3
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


@pytest.mark.parametrize("ambiguous", [False, True])
def test_shared_flow_follows_server_edit(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
    ambiguous: bool,
) -> None:
    """Rewrite a shared consumer's grant or roll back an ambiguous edit."""
    from unittest.mock import Mock
    from preloop.models.crud.mcp_tool_references import MCPReferenceConflictError
    from preloop.plugins import account_hooks

    server, config, _ = configured_tool
    consumer, unrelated = models.Account(), models.Account()
    db_session.add_all([consumer, unrelated])
    db_session.flush()
    flows = [
        models.Flow(
            account_id=account.id,
            name="Read documents",
            prompt_template="Preview",
            agent_config={},
            allowed_mcp_servers=["Documents"],
            allowed_mcp_tools=[{"server_name": "preloop-mcp", "tool_name": "preview"}],
        )
        for account in (consumer, unrelated)
    ]
    db_session.add_all(flows)
    db_session.flush()
    provider = Mock(spec=account_hooks.VisibilityProvider)
    provider.extra_visible_ids.side_effect = lambda db, account_id, kind: (
        [server.id]
        if str(account_id) == str(consumer.id)
        and kind == account_hooks.VISIBLE_MCP_SERVER
        else []
    )
    monkeypatch.setattr(account_hooks, "_visibility_provider", provider)
    if ambiguous:
        other = models.MCPServer(
            account_id=consumer.id,
            name="Notes",
            tool_prefix="docs",
            url="https://example.com/notes",
            status="active",
        )
        db_session.add(other)
        db_session.flush()
        db_session.add(
            models.MCPTool(
                mcp_server_id=other.id,
                name="preview",
                input_schema={},
                discovered_at="today",
            )
        )
        with pytest.raises(MCPReferenceConflictError), db_session.begin_nested():
            crud_mcp_server.update(
                db_session, db_obj=server, obj_in={"tool_prefix": "docs"}
            )
        assert config.tool_name == "preview"
        assert flows[0].allowed_mcp_tools[0]["tool_name"] == "preview"
    else:
        crud_mcp_server.update(
            db_session, db_obj=server, obj_in={"name": "Library", "tool_prefix": "docs"}
        )
        assert flows[0].allowed_mcp_tools[0]["tool_name"] == "docs_preview"
        assert flows[0].allowed_mcp_servers == ["Library"]
    assert flows[1].allowed_mcp_tools[0]["tool_name"] == "preview"
    assert flows[1].allowed_mcp_servers == ["Documents"]


@pytest.mark.parametrize("edit_owner", [True, False])
def test_flow_tracks_first_visible_server(
    db_session: Session,
    configured_tool: tuple[
        models.MCPServer, models.ToolConfiguration, models.ApprovalWorkflow
    ],
    edit_owner: bool,
) -> None:
    """A flow follows the first server when either side of a collision gains a prefix."""
    from datetime import timedelta

    owner, _, _ = configured_tool
    other = models.MCPServer(
        account_id=owner.account_id,
        name="Archive",
        created_at=owner.created_at + timedelta(seconds=1),
        url="https://example.com/archive",
        status="active",
    )
    db_session.add(other)
    db_session.flush()
    flow = models.Flow(
        account_id=owner.account_id,
        name="Read documents",
        prompt_template="Preview",
        agent_config={},
        allowed_mcp_tools=["preview"],
    )
    db_session.add_all(
        [
            flow,
            models.MCPTool(
                mcp_server_id=other.id,
                name="preview",
                input_schema={},
                discovered_at="today",
                shadowed=True,
            ),
        ]
    )
    db_session.flush()
    crud_mcp_server.update(
        db_session,
        db_obj=owner if edit_owner else other,
        obj_in={"tool_prefix": "docs"},
    )
    assert flow.allowed_mcp_tools == (["docs_preview"] if edit_owner else ["preview"])

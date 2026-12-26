"""Tool summaries preserve policy semantics without sending input definitions."""

import asyncio
import inspect
import json
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import tools
from preloop.models import models


@pytest.fixture
def catalogue(mocker: Any) -> tuple[Any, ...]:
    """Include external, native, configured and agent-scoped tool variants."""
    account = SimpleNamespace(id=uuid4(), meta_data={})
    servers = [models.MCPServer(id=uuid4(), name=f"Server {i}") for i in range(20)]
    external = [
        models.MCPTool(
            mcp_server_id=server.id,
            name=f"external_{i}",
            shadowed=i == 1,
            description="External tool",
            annotations={"readOnlyHint": False, "destructiveHint": True},
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "x" * 4096}},
            },
        )
        for i, server in enumerate(servers)
    ]
    config_id, workflow_id, agent_id = uuid4(), uuid4(), uuid4()
    configs = [
        SimpleNamespace(
            id=config_id,
            tool_name="external_0",
            tool_source="mcp",
            mcp_server_id=servers[0].id,
            managed_agent_id=None,
            is_enabled=False,
            approval_workflow_id=workflow_id,
            justification_mode="required",
        ),
        SimpleNamespace(
            id=uuid4(),
            tool_name="permission_prompt",
            tool_source="builtin",
            mcp_server_id=None,
            managed_agent_id=agent_id,
            is_enabled=True,
        ),
    ]
    rule = SimpleNamespace(
        id=uuid4(),
        tool_configuration_id=config_id,
        action="require_approval",
        condition_expression="amount > 10",
        condition_type="cel",
        priority=1,
        description="Review large calls",
        approval_behavior="every_call",
        is_enabled=True,
        approval_workflow_id=workflow_id,
    )
    mocker.patch.object(
        tools.crud_tool_configuration, "get_multi_by_account", return_value=configs
    )
    mocker.patch.object(
        tools.crud_tool_access_rule, "get_multi_by_account", return_value=[rule]
    )
    mocker.patch.object(tools.crud_tracker, "get_for_account", return_value=[])
    mocker.patch.object(
        tools.crud_mcp_server, "get_active_by_account", return_value=servers
    )
    batch = mocker.patch.object(
        tools.crud_mcp_tool, "get_by_servers_for_account", return_value=external
    )
    individual = mocker.patch.object(
        tools.crud_mcp_tool, "get_by_server", side_effect=AssertionError("N+1 lookup")
    )
    return account, servers, batch, individual, agent_id


def test_rules_index_names_the_route_both_ways_inside_each_rule(
    catalogue: tuple[Any, ...],
) -> None:
    """Nested rules carry the new route name, not only the tool row."""
    account = catalogue[0]
    rows = tools.list_tool_rules(
        account=account, current_user=MagicMock(), db=MagicMock()
    )
    rules = [rule for row in rows for rule in row.access_rules]
    assert rules
    for rule in rules:
        assert rule["approval_workflow_id"]
        assert rule["approval_route_id"] == rule["approval_workflow_id"]


def test_summary_preserves_policy_and_token_estimates_without_schemas(
    catalogue: tuple[Any, ...],
) -> None:
    account, servers, batch, individual, agent_id = catalogue
    db, user = MagicMock(), MagicMock()
    full = tools.list_all_tools(account=account, current_user=user, db=db)
    batch.reset_mock()
    summary = tools.list_tool_summaries(
        response=Response(), account=account, current_user=user, db=db
    )
    batch.assert_called_once_with(
        db, account_id=str(account.id), server_ids=[s.id for s in servers]
    )
    individual.assert_not_called()
    assert len(summary) == len(full)
    for original, projected in zip(full, summary, strict=True):
        row = projected.model_dump(by_alias=True)
        assert "schema" not in row
        assert "parameters" not in row
        for key, value in original.items():
            if key not in {"schema", "parameters"}:
                assert row[key] == value
    external = next(row for row in summary if row.name == "external_0")
    assert external.is_enabled is False
    assert external.has_approval_condition is True
    assert external.access_rules[0]["approval_behavior"] == "every_call"
    assert external.justification_mode == "required"
    assert external.access_rules[0]["condition_expression"] == "amount > 10"
    assert external.schema_tokens_estimate > 100
    assert external.read_only_hint is False
    assert external.destructive_hint is True
    prompt = next(row for row in summary if row.name == "permission_prompt")
    assert prompt.is_enabled is False
    assert prompt.enabled_for_agents == [str(agent_id)]
    assert (
        len(json.dumps([row.model_dump() for row in summary]))
        < len(json.dumps(full)) / 2
    )


def test_summary_has_typed_openapi_response() -> None:
    app = FastAPI()
    app.include_router(tools.router)
    schema = app.openapi()
    summary_response = schema["paths"]["/tools/summary"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]
    assert summary_response["items"]["$ref"].endswith("/ToolSummaryResponse")
    properties = schema["components"]["schemas"]["ToolSummaryResponse"]["properties"]
    assert "schema" not in properties
    assert "parameters" not in properties


def test_new_account_default_disabled_builtins_carry_no_configuration(
    mocker: Any,
) -> None:
    """A shipped default is not a restriction somebody made.

    The Overview's "Restrict a tool" step counts a tool only when it has a
    configuration (`config_id`). On a brand new account the builtins that
    ship disabled report `is_enabled: False` with `config_id: None`, which is
    what lets the console tell them apart from a tool a person turned off.
    """
    from preloop.api.endpoints.tools import BUILTIN_TOOLS

    account = SimpleNamespace(id=uuid4(), meta_data={})
    for target in (
        (tools.crud_tool_configuration, "get_multi_by_account"),
        (tools.crud_tool_access_rule, "get_multi_by_account"),
        (tools.crud_tracker, "get_for_account"),
        (tools.crud_mcp_server, "get_active_by_account"),
        (tools.crud_mcp_tool, "get_by_servers_for_account"),
    ):
        mocker.patch.object(*target, return_value=[])
    summary = tools.list_tool_summaries(
        response=Response(), account=account, current_user=MagicMock(), db=MagicMock()
    )
    shipped_off = {
        tool["name"]
        for tool in BUILTIN_TOOLS
        if tool.get("default_enabled", True) is False
    }
    assert shipped_off, "the catalogue ships some builtins disabled"
    rows = [row for row in summary if row.name in shipped_off]
    assert rows
    for row in rows:
        assert row.is_enabled is False
        assert row.config_id is None
        assert row.approval_workflow_id is None
        assert row.access_rules == []
    assert all(row.config_id is None for row in summary)


def test_rules_index_carries_policy_state_without_descriptions(
    catalogue: tuple[Any, ...],
) -> None:
    """Policies builds its rules list from names, sources and access rules only."""
    account, _servers, _batch, _individual, _agent_id = catalogue
    db, user = MagicMock(), MagicMock()
    full = tools.list_all_tools(account=account, current_user=user, db=db)
    index = tools.list_tool_rules(account=account, current_user=user, db=db)
    assert [row.name for row in index] == [row["name"] for row in full]
    row = next(r for r in index if r.name == "external_0").model_dump()
    assert row["inspection_profile"] is None
    assert set(row) == {
        "name",
        "inspection_profile",
        "upstream_name",
        "shadowed",
        "free_form_code",
        "missing_tool",
        "managed_agent_name",
        "source",
        "source_id",
        "source_name",
        "is_enabled",
        "approval_workflow_id",
        "config_id",
        "has_approval_condition",
        "access_rules",
        "caller_rules",
    }
    assert next(r for r in index if r.name == "external_1").shadowed
    assert row["upstream_name"] == "external_0"
    assert row["missing_tool"] is False
    assert row["is_enabled"] is False
    assert row["has_approval_condition"] is True
    assert row["access_rules"][0]["condition_expression"] == "amount > 10"
    summary = tools.list_tool_summaries(
        response=Response(), account=account, current_user=user, db=db
    )
    assert (
        len(json.dumps([r.model_dump() for r in index]))
        < len(json.dumps([r.model_dump() for r in summary])) / 2
    )


def test_rules_index_has_typed_openapi_response() -> None:
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(tools.router)
    schema = app.openapi()
    response = schema["paths"]["/tools/rules"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert response["items"]["$ref"].endswith("/ToolRuleIndexRow")


def test_duplicate_rule_conflicts_document_the_existing_rule_link() -> None:
    """Both write routes expose the conflict fields used to open the existing rule."""
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(tools.router)
    schema = app.openapi()
    for path, method in (
        ("/tool-configurations/{config_id}/access-rules", "post"),
        ("/access-rules/{rule_id}", "put"),
    ):
        reply = schema["paths"][path][method]["responses"]["409"]
        assert reply["content"]["application/json"]["schema"]["$ref"].endswith(
            "/AccessRuleConflict"
        )
    schemas = schema["components"]["schemas"]
    choices = schemas["AccessRuleConflict"]["properties"]["detail"]["anyOf"]
    assert {"$ref": "#/components/schemas/DuplicateAccessRuleDetail"} in choices
    assert {"type": "string"} in choices
    detail = schemas["DuplicateAccessRuleDetail"]
    assert set(detail["required"]) == {"code", "message", "rule_id"}
    assert detail["properties"]["code"]["const"] == "duplicate_access_rule"
    assert detail["properties"]["rule_id"]["format"] == "uuid"


def test_tool_stats_passes_include_agents_through(mocker: Any) -> None:
    """``tools/stats?include_agents=false`` skips the per-agent breakdown."""
    service = mocker.patch.object(tools, "ToolUsageStatsService")
    service.return_value.get_account_usage_by_tool.return_value = []
    result = tools.get_tool_usage_stats(
        start_date=None,
        end_date=None,
        include_agents=False,
        account=SimpleNamespace(id=uuid4()),
        current_user=MagicMock(),
        db=MagicMock(),
    )
    if inspect.isawaitable(result):
        asyncio.run(result)
    kwargs = service.return_value.get_account_usage_by_tool.call_args.kwargs
    assert kwargs["include_agents"] is False


@pytest.fixture
def large_catalogue(db_session: Session, test_user: models.User) -> models.Account:
    """Create 150 configured tools and active rules on one server."""
    account = test_user.account
    server = models.MCPServer(
        account_id=account.id, name="Example", url="https://example.com/mcp"
    )
    db_session.add(server)
    db_session.flush()
    for i in range(150):
        name = f"example_{i}"
        config = models.ToolConfiguration(
            account_id=account.id,
            tool_name=name,
            tool_source="mcp",
            mcp_server_id=server.id,
        )
        config.access_rules.append(
            models.ToolAccessRule(
                account_id=account.id,
                action="require_approval",
                condition_expression="true",
            )
        )
        db_session.add_all(
            [
                config,
                models.MCPTool(
                    mcp_server_id=server.id,
                    name=name,
                    input_schema={"type": "object"},
                    discovered_at="2026-01-01",
                ),
            ]
        )
    db_session.flush()
    return account


@pytest.mark.parametrize("endpoint", [tools.list_all_tools, tools.list_tool_rules])
def test_large_catalogue_lists_every_rule(
    db_session: Session,
    test_user: models.User,
    large_catalogue: models.Account,
    endpoint: Any,
) -> None:
    """Return all policies in both the full catalogue and rules index."""
    result = endpoint(account=large_catalogue, current_user=test_user, db=db_session)
    rows = [row if isinstance(row, dict) else row.model_dump() for row in result]
    external = {row["name"]: row for row in rows if row["source"] == "mcp"}
    assert external.keys() == {f"example_{i}" for i in range(150)}
    configured = [
        row for row in external.values() if row["config_id"] and row["access_rules"]
    ]
    assert len(configured) == 150
    assert all(
        row["access_rules"][0]["action"] == "require_approval" for row in configured
    )


def test_large_catalogue_exports_every_rule(
    db_session: Session, large_catalogue: models.Account
) -> None:
    """Export the full set of rules so a policy round-trip can preserve them."""
    from preloop.services.policy.loader import export_current_policy

    exported = export_current_policy(db_session, large_catalogue.id)
    assert exported.tools is not None
    assert {tool.name for tool in exported.tools} == {
        f"example_{i}" for i in range(150)
    }
    for tool in exported.tools:
        assert tool.source == "Example"
        assert tool.conditions is not None and len(tool.conditions) == 1
        assert tool.conditions[0].action == "require_approval"


@pytest.mark.asyncio
async def test_create_access_rule_rejects_an_active_duplicate(
    db_session: Session, test_user: models.User
) -> None:
    """Reject the same active condition, action and workflow on one config."""
    from fastapi import HTTPException

    account = test_user.account
    config = models.ToolConfiguration(
        account_id=account.id, tool_name="example", tool_source="builtin"
    )
    db_session.add(config)
    db_session.flush()
    kwargs = dict(
        config_id=config.id, account=account, current_user=test_user, db=db_session
    )
    rule = tools.AccessRuleCreate(action="deny", condition_expression="true")
    first = await tools.create_access_rule(**kwargs, rule_in=rule)
    with pytest.raises(HTTPException) as conflict:
        await tools.create_access_rule(
            **kwargs, rule_in=rule.model_copy(update={"priority": 2})
        )
    assert conflict.value.status_code == 409
    assert conflict.value.detail == {
        "code": "duplicate_access_rule",
        "rule_id": first.id,
        "message": "example already has an active rule to deny every call.",
    }
    rules = tools.crud_tool_access_rule.get_multi_by_config(
        db_session, config_id=str(config.id), account_id=str(account.id)
    )
    assert [str(row.id) for row in rules] == [first.id]


@pytest.mark.asyncio
async def test_existing_tool_configuration_is_returned(
    db_session: Session, test_user: models.User, large_catalogue: models.Account
) -> None:
    """Repeated creates return the existing configuration and preserve its rules."""
    rows = tools.list_all_tools(
        account=large_catalogue, current_user=test_user, db=db_session
    )
    existing = next(row for row in rows if row["name"] == "example_149")
    returned = await tools.create_tool_configuration(
        config_data=tools.ToolConfigurationCreate(
            account_id=str(large_catalogue.id),
            tool_name=existing["name"],
            tool_source="mcp",
            mcp_server_id=existing["source_id"],
            is_enabled=False,
        ),
        account=large_catalogue,
        current_user=test_user,
        db=db_session,
    )
    assert str(returned.id) == existing["config_id"]
    assert returned.is_enabled is True


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [{}, {"account_id": str(uuid4())}])
async def test_first_tool_configuration_uses_the_callers_account(
    db_session: Session, test_user: models.User, sent: dict[str, str]
) -> None:
    """The rule editor names no account, and a foreign one is never used."""
    created = await tools.create_tool_configuration(
        config_data=tools.ToolConfigurationCreate.model_validate(
            {"tool_name": "example", "tool_source": "builtin", **sent}
        ),
        account=test_user.account,
        current_user=test_user,
        db=db_session,
    )
    stored = db_session.get(models.ToolConfiguration, UUID(str(created.id)))
    assert stored is not None
    assert stored.account_id == test_user.account_id


@pytest.mark.asyncio
@pytest.mark.parametrize("reactivate", [False, True])
async def test_update_access_rule_rejects_an_active_duplicate(
    db_session: Session, test_user: models.User, reactivate: bool
) -> None:
    """Reject duplicate rules created by editing or reactivating a rule."""
    from fastapi import HTTPException

    account = test_user.account
    config = models.ToolConfiguration(
        account_id=account.id, tool_name="example", tool_source="builtin"
    )
    db_session.add(config)
    db_session.flush()
    kwargs = dict(account=account, current_user=test_user, db=db_session)
    original = tools.AccessRuleCreate(action="deny", condition_expression="true")
    first = await tools.create_access_rule(
        **kwargs, config_id=config.id, rule_in=original
    )
    edited = await tools.create_access_rule(
        **kwargs,
        config_id=config.id,
        rule_in=original.model_copy(
            update={
                "action": "deny" if reactivate else "allow",
                "is_enabled": not reactivate,
            }
        ),
    )
    with pytest.raises(HTTPException) as conflict:
        await tools.update_access_rule(
            **kwargs,
            rule_id=UUID(edited.id),
            rule_in=tools.AccessRuleUpdate(is_enabled=True)
            if reactivate
            else tools.AccessRuleUpdate(action="deny"),
        )
    assert conflict.value.status_code == 409
    assert conflict.value.detail == {
        "code": "duplicate_access_rule",
        "rule_id": first.id,
        "message": "example already has an active rule to deny every call.",
    }
    updated = await tools.update_access_rule(
        **kwargs,
        rule_id=UUID(first.id),
        rule_in=tools.AccessRuleUpdate(description="Example rule"),
    )
    assert updated.description == "Example rule"


@pytest.mark.asyncio
async def test_editing_action_keeps_the_saved_condition_evaluator(
    db_session: Session, test_user: models.User
) -> None:
    """A method name inside a literal is still a simple field comparison."""
    from preloop.models.schemas import ToolConfigurationCreate

    account = test_user.account
    config = tools.crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(
            account_id=str(account.id), tool_name="example", tool_source="builtin"
        ),
    )
    expression = 'record_id == "example.contains(value)"'
    rule = tools.crud_tool_access_rule.create(
        db_session,
        obj_in={
            "tool_configuration_id": config.id,
            "account_id": account.id,
            "action": "deny",
            "condition_type": "simple",
            "condition_expression": expression,
        },
    )
    saved = await tools.update_access_rule(
        rule_id=rule.id,
        account=account,
        current_user=test_user,
        db=db_session,
        rule_in=tools.AccessRuleUpdate(
            action="allow", condition_expression=expression, condition_type="simple"
        ),
    )
    assert saved.condition_type == "simple"
    assert saved.condition_expression == expression


@pytest.mark.asyncio
async def test_insert_rule_before_prompting_approval(
    db_session: Session, test_user: models.User
) -> None:
    """A call-specific decision precedes the prompt and follows earlier rules."""
    from fastapi import HTTPException
    from preloop.models.schemas import ToolConfigurationCreate

    account = test_user.account
    config = tools.crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(
            account_id=str(account.id), tool_name="example", tool_source="builtin"
        ),
    )
    kwargs = dict(
        config_id=config.id, account=account, current_user=test_user, db=db_session
    )
    for priority, action in enumerate(("deny", "require_approval", "allow")):
        existing = await tools.create_access_rule(
            **kwargs, rule_in=tools.AccessRuleCreate(action=action, priority=priority)
        )
        if action == "require_approval":
            anchor = UUID(existing.id)
    draft = tools.AccessRuleCreate(
        action="allow",
        condition_expression='args["limit"] == 5',
        before_approval_rule_id=anchor,
    )
    with pytest.raises(HTTPException) as missing:
        await tools.create_access_rule(
            **kwargs,
            rule_in=draft.model_copy(update={"before_approval_rule_id": uuid4()}),
        )
    assert missing.value.status_code == 409
    inserted = await tools.create_access_rule(**kwargs, rule_in=draft)
    rows = tools.crud_tool_access_rule.get_multi_by_config(
        db_session, account_id=str(account.id), config_id=str(config.id)
    )
    assert [row.action for row in rows] == [
        "deny",
        "allow",
        "require_approval",
        "allow",
    ]
    assert str(rows[1].id) == inserted.id

    # An evaluation error can belong to a deny rule. Check its current
    # action before placing the call-specific decision in front of it.
    failing = draft.model_copy(
        update={
            "before_approval_rule_id": rows[0].id,
            "condition_expression": 'args["limit"] == 10',
        }
    )
    with pytest.raises(HTTPException) as changed:
        await tools.create_access_rule(**kwargs, rule_in=failing)
    assert changed.value.status_code == 409
    exception = await tools.create_access_rule(
        **kwargs, rule_in=failing.model_copy(update={"before_rule_action": "deny"})
    )
    assert exception.priority == 0


@pytest.mark.parametrize(
    ("name", "properties", "expected"),
    [
        ("execute", {"code": {"type": "string"}}, True),
        ("exec", {"script": {"type": "string"}}, True),
        ("search", {"code": {"type": "string"}}, False),
        ("execute_job", {"code": {"type": "string"}}, False),
        ("exec", {"command": {"type": "string"}}, False),
        ("execute", {"code": {"type": "string", "enum": ["list"]}}, False),
        ("execute", {"code": {"type": "object"}}, False),
        ("execute", {"code": {"type": "string"}, "action": {}}, False),
    ],
)
def test_only_code_executors_with_a_free_form_program_are_marked(
    catalogue: tuple[Any, ...], name: str, properties: dict[str, Any], expected: bool
) -> None:
    """Summaries and the rule index use the upstream schema despite prefixes."""
    account, servers, batch, _, _ = catalogue
    servers[1].tool_prefix = "demo"
    tool = batch.return_value[1]
    tool.name = name
    tool.input_schema = {"type": "object", "properties": properties}
    for listing in (
        partial(tools.list_tool_summaries, response=Response()),
        tools.list_tool_rules,
    ):
        rows = listing(account=account, current_user=MagicMock(), db=MagicMock())
        row = next(item for item in rows if item.name == f"demo_{name}")
        assert row.free_form_code is expected


@pytest.fixture
def summary_client(catalogue: tuple[Any, ...]) -> TestClient:
    """Serve the summary route over the mocked catalogue."""
    account = catalogue[0]
    user = MagicMock(is_superuser=True)
    app = FastAPI()
    app.include_router(tools.router)
    app.dependency_overrides[tools.get_account_for_user] = lambda: account
    app.dependency_overrides[tools.get_current_active_user] = lambda: user
    app.dependency_overrides[tools.get_db_session] = lambda: MagicMock()
    return TestClient(app)


def _names(rows: list[dict[str, Any]]) -> list[str]:
    return [row["name"] for row in rows]


def test_summary_without_paging_is_unchanged(summary_client: TestClient) -> None:
    """Callers that never page still read every row, without a count header."""
    response = summary_client.get("/tools/summary")
    assert response.status_code == 200
    assert "X-Total-Count" not in response.headers
    rows = response.json()
    assert {row["source"] for row in rows} == {"builtin", "mcp", "agent"}
    assert sum(row["source"] == "mcp" for row in rows) == 20


def test_summary_pages_cover_every_match_once(summary_client: TestClient) -> None:
    """Pages join up into the filtered list and report its full size."""
    params = {"source": ["builtin", "mcp"]}
    every = summary_client.get("/tools/summary", params=params).json()
    assert {row["source"] for row in every} == {"builtin", "mcp"}
    paged: list[str] = []
    for offset in range(0, len(every), 10):
        response = summary_client.get(
            "/tools/summary", params={**params, "limit": 10, "offset": offset}
        )
        assert response.headers["X-Total-Count"] == str(len(every))
        assert len(response.json()) <= 10
        paged += _names(response.json())
    assert len(paged) == len(every)
    assert sorted(paged) == sorted(_names(every))
    past = summary_client.get(
        "/tools/summary", params={**params, "limit": 10, "offset": 10_000}
    )
    assert past.json() == []
    assert past.headers["X-Total-Count"] == str(len(every))


def test_summary_pages_ignore_database_row_order(
    summary_client: TestClient, catalogue: tuple[Any, ...]
) -> None:
    """The tool query has no order, so a page cannot depend on it."""
    _account, servers, batch, _individual, _agent_id = catalogue
    batch.return_value = batch.return_value + [
        models.MCPTool(mcp_server_id=servers[0].id, name=name, input_schema={})
        for name in ("tool_c", "tool_a", "tool_d", "tool_b")
    ]
    params = {"source": "mcp", "q": "tool_", "limit": 2}
    first = summary_client.get("/tools/summary", params=params).json()
    batch.return_value = list(reversed(batch.return_value))
    second = summary_client.get("/tools/summary", params={**params, "offset": 2}).json()
    assert _names(first) + _names(second) == ["tool_a", "tool_b", "tool_c", "tool_d"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("EXTERNAL_7", ["external_7"]),
        ("  server 12 ", ["external_12"]),
        ("no such tool", []),
    ],
)
def test_summary_searches_name_and_server(
    summary_client: TestClient, query: str, expected: list[str]
) -> None:
    """Search ignores case and outer spaces, and counts only the matches."""
    response = summary_client.get("/tools/summary", params={"q": query, "limit": 10})
    assert _names(response.json()) == expected
    assert response.headers["X-Total-Count"] == str(len(expected))


def test_summary_searches_description(summary_client: TestClient) -> None:
    """A word found only in the description still matches."""
    response = summary_client.get(
        "/tools/summary", params={"q": "external tool", "source": "mcp", "limit": 5}
    )
    assert len(response.json()) == 5
    assert response.headers["X-Total-Count"] == "20"


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"source": "other"}],
)
def test_summary_rejects_invalid_paging(
    summary_client: TestClient, params: dict[str, Any]
) -> None:
    """Out of range paging is refused instead of returning a surprising page."""
    assert summary_client.get("/tools/summary", params=params).status_code == 422

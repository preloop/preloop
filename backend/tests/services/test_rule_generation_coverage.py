"""Server-wide rule drafts and preview coverage with a stubbed model."""

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

from preloop.services.mcp_catalog import CatalogServer
from preloop.services.mcp_tool_collisions import exposed_tool_name
from preloop.services.policy.schema import PolicyDocument
from preloop.services.policy_generation import PolicyGenerationService, PromptPlan
from preloop.services.policy_references import (
    InventoryServer,
    InventoryTool,
    ToolInventory,
)

DEMO = {
    "count_words": None,
    "get_random_number": None,
    "pay": None,
    "rollback_deployment": None,
    "send_money": None,
    "create_invoice": None,
    "delete_record": None,
    "update_status": None,
}
EDGE = {
    "search_docs": True,
    "docs": True,
    "submit_feedback": False,
    "zones": True,
    "analytics": True,
    "get_token": False,
    "list_keys": None,
    "purge_cache": False,
}


def server_fixture(
    name: str, hints: dict[str, bool | None], prefix: str = ""
) -> InventoryServer:
    """Create an inventory with the names exposed by the gateway."""
    server = InventoryServer(name, "https://example.com", prefix, None)
    if prefix:
        server.catalog = CatalogServer(
            id="edge",
            name="Edge",
            description="Edge tools",
            url=server.url,
            docs_url=server.url,
        )
    for upstream, hint in hints.items():
        name = exposed_tool_name(prefix, upstream)
        server.tools[name] = InventoryTool(
            name, upstream, "", {}, {"readOnlyHint": hint} if hint is not None else {}
        )
    return server


def draft(
    server: InventoryServer,
    prompt: str,
    answer: dict[str, str],
    enabled: set[str] | None = None,
    *,
    include: bool = True,
    existing: dict[str, str] | None = None,
) -> tuple[dict[str, Any], MagicMock]:
    """Generate from an exported policy and a canned scoped answer."""
    other = server_fixture("Edge (other)", {"pay": False}, "other")
    service = PolicyGenerationService(MagicMock(), "example")
    service._inventory = ToolInventory({server.name: server, other.name: other})
    current = PolicyDocument.model_validate(
        {
            "metadata": {"name": "current"},
            "tools": [
                {
                    "name": name,
                    "source": server.name,
                    "enabled": enabled is None or name in enabled,
                    "conditions": [{"expression": "true", "action": existing[name]}]
                    if existing and name in existing
                    else None,
                }
                for name in server.tools
            ],
        }
    )
    response = json.dumps(
        {
            "rules": [
                {"tool": name, "expression": "true", "action": action}
                for name, action in answer.items()
            ]
        }
    )
    with (
        patch.object(service, "_resolve_model", return_value=MagicMock()),
        patch.object(service, "_current_policy", return_value=current),
        patch.object(
            service, "_call_llm", side_effect=AssertionError("Expected scoped edit")
        ),
        patch.object(service, "_complete", return_value=response) as model,
    ):
        return service.generate_from_prompt(
            prompt, include_current_config=include
        ), model


@pytest.mark.parametrize("include", [True, False])
def test_disabled_tools_receive_rules_without_enabling_them(include: bool) -> None:
    """Every tool gets a decision, even if only one can run today."""
    server = server_fixture("Demo MCP", DEMO)
    expected = {
        name: "allow"
        if name in {"count_words", "get_random_number"}
        else "require_approval"
        for name in server.tools
    }
    result, model = draft(
        server,
        "Allow read-only tools on Demo MCP, require approval for anything that changes data",
        expected,
        {"pay"},
        include=include,
    )
    rows = result["tool_matches"]
    assert {row["tool"]: row["action"] for row in rows} == expected
    assert {row["tool"] for row in rows if row["enabled"]} == {"pay"}
    tools = yaml.safe_load(result["yaml"])["tools"]
    assert {t["name"] for t in tools if t["enabled"]} == {"pay"}
    assert {t["name"]: t["conditions"][0]["action"] for t in tools} == expected
    model.assert_not_called()


def test_explicit_allows_warn_for_disabled_writes_and_show_gaps() -> None:
    """A partial answer must make both risky allows and uncovered tools visible."""
    server = server_fixture("Demo MCP", DEMO)
    writes = {"pay", "rollback_deployment", "send_money"}
    result, _ = draft(
        server,
        "Allow pay, rollback_deployment and send_money on Demo MCP",
        {name: "allow" for name in writes},
        {"pay"},
    )
    rows = result["tool_matches"]
    assert {row["tool"] for row in rows if row["write_warning"]} == writes
    assert {row["tool"] for row in rows if row["action"] == "unmatched"} == set(
        DEMO
    ) - writes
    assert len(rows) == 8


@pytest.mark.parametrize(
    "prompt",
    [
        "Allow read-only tools on Edge (test), require approval for anything that changes data",
        "On Edge (test), read-only allowed, writes need approval",
    ],
)
def test_hint_preset_covers_prefixed_inventory(prompt: str) -> None:
    """Only explicit reads are allowed on a server with mixed hint coverage."""
    server = server_fixture("Edge (test)", EDGE, "lab")
    result, model = draft(
        server,
        prompt,
        {name: "require_approval" for name in list(server.tools)[:3]},
    )
    model.assert_not_called()
    expected = {
        f"lab_{name}": "allow" if hint else "require_approval"
        for name, hint in EDGE.items()
    }
    assert {m["tool"]: m["action"] for m in result["tool_matches"]} == expected
    assert {m["server"] for m in result["tool_matches"]} == {server.name}
    assert {c["server_label"] for c in result["changes"]} == {server.name}
    tools = yaml.safe_load(result["yaml"])["tools"]
    assert {t["source"] for t in tools} == {server.name}
    assert {t["name"]: t["conditions"][0]["action"] for t in tools} == expected


def test_preserved_blocks_and_repeated_rules_are_visible() -> None:
    """An unchanged rule on a targeted server still decides calls."""
    service = PolicyGenerationService(MagicMock(), "example")
    servers = [server_fixture(name, DEMO) for name in ("North", "South")]
    service._inventory = ToolInventory({s.name: s for s in servers})
    current = PolicyDocument.model_validate(
        {
            "metadata": {"name": "current"},
            "tools": [
                {
                    "source": "North",
                    "name": name,
                    "enabled": False,
                    "conditions": [
                        {
                            "expression": "true",
                            "action": "deny" if name == "pay" else "allow",
                        }
                    ],
                }
                for name in DEMO
            ],
        }
    )
    with (
        patch.object(service, "_resolve_model", return_value=MagicMock()),
        patch.object(service, "_current_policy", return_value=current),
        patch.object(service, "_complete", side_effect=AssertionError),
    ):
        result = service.generate_from_prompt("Allow reads and writes")
    rows = {(m["server"], m["tool"]): m for m in result["tool_matches"]}
    assert len(rows) == 16
    assert rows["North", "pay"]["action"] == "deny"
    assert not rows["North", "pay"]["write_warning"]
    assert rows["North", "send_money"]["write_warning"]
    assert rows["South", "pay"]["action"] == "allow"
    assert {t["source"] for t in yaml.safe_load(result["yaml"])["tools"]} == {
        "North",
        "South",
    }


def test_model_sees_exact_source_and_prefix_for_qualified_request() -> None:
    """Preserve restrictions outside the unconditional preset."""
    server = server_fixture("Edge (test)", EDGE, "lab")
    result, model = draft(
        server,
        "Allow read-only tools on Edge (test) except search",
        {"lab_docs": "allow"},
    )
    system = model.call_args.args[1][0]["content"]
    assert "Use `source: Edge (test)`" in system
    assert "MCP server `Edge (test)` (Edge)" not in system
    assert "tool `lab_docs`" in system
    assert len(result["tool_matches"]) == len(EDGE)
    assert result["changes"][0]["server_label"] == server.name


def test_scoped_preview_includes_shadowed_names_without_redirecting_calls() -> None:
    """A duplicate name still belongs to the targeted server for rule editing."""
    from preloop.services.policy_references import crud_mcp_server, crud_mcp_tool

    servers = [
        MagicMock(id=index, tool_prefix=None, url="https://example.com")
        for index in range(2)
    ]
    servers[0].name, servers[1].name = "Secondary", "Primary"
    tools = [
        MagicMock(
            mcp_server_id=index,
            shadowed=index == 0,
            description="",
            input_schema={},
            annotations={},
        )
        for index in range(2)
    ]
    for tool in tools:
        tool.name = "pay"
    with (
        patch.object(crud_mcp_server, "get_active_by_account", return_value=servers),
        patch.object(crud_mcp_tool, "get_by_servers_for_account", return_value=tools),
    ):
        inventory = PolicyGenerationService(MagicMock(), "example").inventory()
    assert inventory.find("mcp", "pay")[0] is inventory.servers["Primary"]
    result, _ = draft(
        inventory.servers["Secondary"], "Allow pay on Secondary", {"pay": "allow"}
    )
    [row] = result["tool_matches"]
    assert row["server"] == "Secondary" and row["shadowed"]
    assert row["write_warning"]


def test_wildcard_entry_keeps_disabled_state_and_yields_to_specific_rule() -> None:
    """Resolve the exposed owner once, independent of document order."""
    server = server_fixture("Demo MCP", {"pay": None, "send_money": None})
    inventory = ToolInventory({server.name: server})
    policy = """
metadata: {name: draft}
tools:
  - name: pay
    source: mcp
    enabled: false
    conditions: [{expression: "true", action: allow}]
  - name: send_money
    source: Demo MCP
    conditions: [{expression: "true", action: deny}]
  - name: send_money
    source: mcp
    enabled: false
    conditions: [{expression: "true", action: allow}]
"""
    rows = PolicyGenerationService.tool_matches(policy, inventory, None, "")
    assert len(rows) == 2
    by_name = {row["tool"]: row for row in rows}
    assert by_name["pay"]["server"] == "Demo MCP"
    assert not by_name["pay"]["enabled"]
    assert by_name["pay"]["write_warning"]
    assert by_name["send_money"]["action"] == "deny"
    assert by_name["send_money"]["enabled"]


def test_workflow_applies_when_no_condition_is_enabled() -> None:
    """A disabled condition does not override the tool's approval workflow."""
    server = server_fixture("Demo MCP", {"pay": None})
    inventory = ToolInventory({server.name: server})
    policy = """
metadata: {name: draft}
approval_workflows: [{name: Review, timeout_seconds: 300}]
tools:
  - name: pay
    source: Demo MCP
    approval_workflow: Review
    conditions: [{expression: "true", action: allow, enabled: false}]
"""
    [row] = PolicyGenerationService.tool_matches(policy, inventory, None, "")
    assert row["action"] == "require_approval"
    assert not row["write_warning"]


def test_named_decisions_match_without_notice() -> None:
    """Compare exact names, even across different verbs in one request."""
    result, model = draft(
        server_fixture("Demo MCP", DEMO),
        "Allow pay and block send_money on Demo MCP",
        {"pay": "allow", "send_money": "deny"},
    )
    model.assert_called_once()
    assert not result.get("deviations")
    assert not result.get("requested_draft")


def test_dropped_tool_can_be_added_without_enabling_it() -> None:
    """A missing decision is visible and the revised preview warns about writes."""
    result, model = draft(
        server_fixture("Demo MCP", DEMO),
        "Allow every call to pay, rollback_deployment, and send_money on Demo MCP without approval",
        {"pay": "allow", "send_money": "allow"},
        {"pay"},
    )
    model.assert_called_once()
    [notice] = result["deviations"]
    assert "allow rollback_deployment" in notice and "no matching rule" in notice
    revised = result["requested_draft"]
    row = next(m for m in revised["tool_matches"] if m["tool"] == "rollback_deployment")
    assert row["action"] == "allow" and row["write_warning"] and not row["enabled"]
    assert {c["tool"] for c in revised["changes"]} == {
        "pay",
        "rollback_deployment",
        "send_money",
    }
    assert not revised.get("checks")


@pytest.mark.parametrize(
    ("verb", "requested", "actual"),
    [
        ("Allow", "allow", "require_approval"),
        ("Require approval for", "require_approval", "allow"),
        ("Deny", "deny", "allow"),
        ("Block", "deny", "require_approval"),
    ],
)
def test_opposite_decision_is_an_optional_edit(
    verb: str, requested: str, actual: str
) -> None:
    """Keep the original and change only the named tool in the alternative."""
    result, model = draft(
        server_fixture("Demo MCP", DEMO),
        f"{verb} pay on Demo MCP",
        {"pay": actual, "send_money": "deny"},
    )
    model.assert_called_once()
    assert len(result["deviations"]) == 1
    for policy, action in [(result, actual), (result["requested_draft"], requested)]:
        tools = {t["name"]: t for t in yaml.safe_load(policy["yaml"])["tools"]}
        assert tools["pay"]["conditions"][0]["action"] == action
        assert tools["send_money"]["conditions"][0]["action"] == "deny"


def test_tool_not_on_target_is_reported_but_never_added() -> None:
    """A missing name must not redirect an edit to another server."""
    result, _ = draft(
        server_fixture("Demo MCP", DEMO),
        "Allow pay and other_pay on Demo MCP",
        {"pay": "allow"},
    )
    [notice] = result["deviations"]
    assert "other_pay" in notice and "Demo MCP" in notice
    assert not result.get("requested_draft")


def test_qualified_request_never_offers_blanket_allow() -> None:
    """A filter or negation makes a blanket decision unsafe to infer."""
    for prompt in (
        "Allow pay on Demo MCP if amount < 10",
        "Do not allow pay on Demo MCP",
    ):
        result, _ = draft(server_fixture("Demo MCP", DEMO), prompt, {"pay": "deny"})
        assert not result.get("requested_draft")


def test_matching_decision_omitted_from_prose_is_listed() -> None:
    """An unchanged allow needs a mention, but no replacement."""
    result, _ = draft(
        server_fixture("Demo MCP", DEMO),
        "Allow pay and send_money on Demo MCP",
        {"pay": "allow", "send_money": "allow"},
        existing={"pay": "allow"},
    )
    [notice] = result["deviations"]
    assert "allow pay" in notice and "summary" in notice
    assert not result.get("requested_draft")


def test_revision_keeps_missing_name_visible_and_scopes_edits() -> None:
    """Two incorrect actions are fixed while an unknown tool stays unavailable."""
    result, _ = draft(
        server_fixture("Demo MCP", DEMO),
        "On Demo MCP, allow pay and unknown_tool, but block send_money",
        {"pay": "require_approval", "send_money": "allow"},
    )
    assert len(result["deviations"]) == 3
    revised = result["requested_draft"]
    [notice] = revised["deviations"]
    assert "unknown_tool" in notice
    actions = {row["tool"]: row["action"] for row in revised["tool_matches"]}
    assert actions["pay"] == "allow" and actions["send_money"] == "deny"
    assert "unknown_tool" not in revised["yaml"]


def test_same_as_current_can_still_differ_from_request() -> None:
    """An unchanged draft can preserve approval instead of granting an allow."""
    current = {"pay": "require_approval"}
    result, _ = draft(
        server_fixture("Demo MCP", DEMO),
        "Allow pay on Demo MCP",
        current,
        existing=current,
    )
    assert result["already"]
    assert "requires approval" in result["deviations"][0]
    assert result["requested_draft"]["changes"][0]["rules"][0]["action"] == "allow"


@pytest.mark.parametrize("has_writes_tool", [True, False])
def test_mixed_class_request_is_not_a_tool_list(has_writes_tool: bool) -> None:
    """A class clause must never be treated as an individual named tool."""
    tools: dict[str, bool | None] = {"pay": False}
    if has_writes_tool:
        tools["writes"] = False
    result, _ = draft(
        server_fixture("Demo MCP", tools),
        "Allow pay and require approval for writes on Demo MCP",
        {"pay": "require_approval"},
    )
    assert not result.get("deviations")
    assert not result.get("requested_draft")


def test_catalog_display_name_uses_configured_server_for_revision() -> None:
    """The preview and edit use the server resolved from the catalog name."""
    server = server_fixture("Payments (test)", {"pay": False}, "lab")
    assert server.catalog
    server.catalog.name = "Payments"
    result, _ = draft(
        server,
        "Allow lab_pay on Payments",
        {"lab_pay": "require_approval"},
    )
    assert "allow lab_pay" in result["deviations"][0]
    [row] = result["requested_draft"]["tool_matches"]
    assert row["server"] == "Payments (test)"
    assert row["tool"] == "lab_pay" and row["action"] == "allow"
    assert row["write_warning"]


def test_rejected_revision_does_not_hide_valid_preview() -> None:
    """An access-class guard on an optional edit must not discard the original."""
    result, _ = draft(
        server_fixture("Writes", {"pay": False}),
        "Allow pay on Writes",
        {"pay": "require_approval"},
    )
    assert result["tool_matches"][0]["action"] == "require_approval"
    assert result["deviations"]
    assert not result.get("requested_draft")


def test_scoped_allow_risk_stays_on_the_exact_tool_in_both_drafts() -> None:
    """Keep the editor's potential Allow risk separate from an actual Allow."""
    server = server_fixture("Demo", {"pay": False, "send_money": False})
    other = server_fixture("Other", {"pay": False})
    inventory = ToolInventory({s.name: s for s in (server, other)})
    plan = PromptPlan(
        model=MagicMock(),
        prompt="Allow pay and send_money",
        system_prompt="",
        user_message="",
        inventory=inventory,
        current=None,
        scope_mcp_server_name=server.name,
        scope_tool_name="pay",
    )
    text = """
metadata: {name: draft}
tools:
  - name: pay
    source: Demo
    enabled: false
    conditions: [{expression: "true", action: deny}]
  - name: pay
    source: Other
    conditions: [{expression: "true", action: deny}]
"""
    result = PolicyGenerationService(MagicMock(), "example").finish_prompt(
        plan, {"yaml": text, "changes": []}
    )
    for draft, action in [(result, "deny"), (result["requested_draft"], "allow")]:
        rows = {(m["server"], m["tool"]): m for m in draft["tool_matches"]}
        selected = rows.pop(("Demo", "pay"))
        assert selected["action"] == action and not selected["enabled"]
        assert selected["allow_warning"] == server.tools["pay"].access.warning
        assert selected["allow_warning"]
        assert bool(selected["write_warning"]) == (action == "allow")
        assert rows["Demo", "send_money"]["action"] == "unmatched"
        assert rows["Other", "pay"]["action"] == "deny"
        assert not any(row.get("allow_warning") for row in rows.values())

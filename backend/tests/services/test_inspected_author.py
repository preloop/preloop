"""Replay nine English requests against the final generated policies, offline.

Use synthetic intent responses at the model boundary. Generation, rule ordering,
serialization, inspection and decisions all use the production implementations.
"""

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import yaml

from preloop.services.mcp_catalog import get_catalog_server, match_catalog_server
from preloop.services.policy.schema import PolicyDocument, PolicyMetadata
from preloop.services.policy_generation import PolicyGenerationService
from preloop.services.policy_references import (
    InventoryServer,
    InventoryTool,
    ToolInventory,
)
from preloop.services.rule_edit import _decide

ALLOW = "allow"
ASK = "require_approval"
DENY = "deny"


def _object(**fields: Any) -> dict[str, Any]:
    """Build the required arguments of one synthetic tool."""
    return {
        "type": "object",
        "properties": {
            name: {"type": value} if isinstance(value, str) else value
            for name, value in fields.items()
        },
        "required": list(fields),
    }


def _author(
    server: str,
    host: str,
    tool: str,
    schema: dict[str, Any],
    description: str,
    prompt: str,
    *,
    inspection: str | None = None,
    reply: dict[str, Any] | None = None,
) -> Callable[[dict[str, Any]], str]:
    """Run the scoped author and replay the exported YAML in the rule evaluator."""
    url = f"https://{host}/mcp"
    entry = InventoryServer(server, url, None, match_catalog_server(url, [tool]))
    entry.tools[tool] = InventoryTool(
        tool, tool, description, schema, inspection_setting=inspection
    )
    inventory = ToolInventory(servers={server: entry})
    current = PolicyDocument(metadata=PolicyMetadata(name="Test"))
    service = PolicyGenerationService(MagicMock(), str(uuid4()))
    service._inventory = inventory

    with (
        patch.object(service, "_current_policy", return_value=current),
        patch.object(service, "_resolve_model"),
        patch.object(service, "_complete") as complete,
    ):
        if reply is None:
            complete.side_effect = AssertionError("Unexpected model call")
        else:
            complete.return_value = json.dumps(reply)
        result = service.generate_from_prompt(
            prompt, scope_mcp_server_name=server, scope_tool_name=tool
        )
    policy = PolicyDocument.model_validate(yaml.safe_load(result["yaml"]))
    key = (server.lower(), tool)
    assert [(t.source, t.name) for t in policy.tools or []] == [(server, tool)]

    def decide(args: dict[str, Any]) -> str:
        return _decide(policy, key, args, inventory)

    return decide


@pytest.mark.parametrize(
    ("prompt", "reply", "list_action", "delete_action"),
    [
        ("Allow reads, require approval for writes.", None, ALLOW, ASK),
        (
            "Let agents list zones without asking. Deny deletes, ask for approval "
            "for other changes and anything unclear.",
            {"intent": "get_only", "path": "/zones", "deny_delete": True},
            ALLOW,
            DENY,
        ),
        (
            "Require approval for every call.",
            {"rules": [{"tool": "execute", "expression": "true", "action": ASK}]},
            ASK,
            ASK,
        ),
        (
            "Allow scripts that only make GET requests to /zones. "
            "Require approval for everything else.",
            {"intent": "get_only", "path": "/zones"},
            ALLOW,
            ASK,
        ),
    ],
    ids=["reads", "deny-deletes", "always-ask", "get-zones-only"],
)
def test_cloudflare(
    prompt: str, reply: dict[str, Any] | None, list_action: str, delete_action: str
) -> None:
    """The decision covers every request, including an incomplete upload."""
    decide = _author(
        "Cloudflare",
        "mcp.cloudflare.com",
        "execute",
        _object(code="string"),
        "Run an async JavaScript function using cloudflare.request({method,path}).",
        prompt,
        reply=reply,
    )

    def run(body: str) -> str:
        return decide({"code": "async () => { " + body + " }"})

    read = 'await cloudflare.request({method:"GET",path:"/zones"});'
    delete = 'return cloudflare.request({method:"DELETE",path:"/zones/demo"});'
    assert (
        run(f"const zones = {read} return zones.result.map(z => z.name);")
        == list_action
    )
    assert run(delete) == delete_action
    assert run(read + delete) == delete_action
    assert (
        run(
            read
            + 'return cloudflare.request({method:"PUT",path:"/zones/demo/settings/ssl", body:{value:"strict"}});'
        )
        == ASK
    )
    assert (
        run(
            'const body = new FormData(); body.append("worker.js",new Blob(["// example"])); '
            'return cloudflare.request({method:"PUT",path:"/accounts/demo/workers/scripts/site",body});'
        )
        == ASK
    )
    assert (
        run('return cloudflare.request({method:options.method,path:"/zones/demo"});')
        == ASK
    )
    if reply and reply.get("path") == "/zones":
        other = 'return cloudflare.request({method:"GET",path:"/accounts"});'
        assert run(other) == ASK
        assert run(read + other) == ASK
        assert run('return cloudflare.request({method:"HEAD",path:"/zones"});') == ASK


def test_posthog_discovery() -> None:
    """An unconditional approval must not shadow the discovery exception."""
    decide = _author(
        "PostHog",
        "mcp.posthog.com",
        "exec",
        _object(command="string"),
        "Run a PostHog CLI command. Use tools for discovery.",
        "Allow tool discovery only. Require approval for all other commands.",
        reply={"intent": "discovery"},
    )
    assert decide({"command": "tools"}) == ALLOW
    assert decide({"command": "help"}) == ASK
    assert decide({"command": "tools; other"}) == ASK


def test_strict_sql() -> None:
    """A read-looking function call and a trailing write still need approval."""
    decide = _author(
        "Supabase",
        "mcp.supabase.com",
        "execute_sql",
        _object(query="string"),
        "Execute PostgreSQL queries.",
        "Allow read-only SQL, ask for writes and any function that is not known to be safe.",
        reply={"intent": "strict_sql"},
    )
    read = "SELECT count(*) FROM orders"
    write = "UPDATE orders SET status = 'paid' WHERE id = 42"
    assert decide({"query": read}) == ALLOW
    assert decide({"query": "SELECT custom_report()"}) == ASK
    assert decide({"query": write}) == ASK
    assert decide({"query": f"{read}; {write}"}) == ASK


def test_composio_slack_batch() -> None:
    """Check all operations and channels, including empty and incomplete batches."""
    item = _object(
        tool_slug="string", arguments=_object(channel="string", text="string")
    )
    decide = _author(
        "Composio",
        "connect.composio.dev",
        "COMPOSIO_MULTI_EXECUTE_TOOL",
        _object(tools={"type": "array", "items": item}),
        "Run a batch of tools.",
        "Only allow nonempty batches where every action sends a Slack message with "
        "SLACK_SEND_MESSAGE to channel C_SUPPORT. Require approval for anything else.",
        reply={"intent": "slack_batch", "channel": "C_SUPPORT"},
    )
    send = {
        "tool_slug": "SLACK_SEND_MESSAGE",
        "arguments": {"channel": "C_SUPPORT", "text": "Demo"},
    }
    other = {**send, "arguments": {"channel": "C_OTHER", "text": "Demo"}}
    assert decide({"tools": [send]}) == ALLOW
    assert decide({"tools": [send, send]}) == ALLOW
    for batch in (
        [],
        [send, other],
        [other, send],
        [{**send, "tool_slug": "OTHER"}],
        [{}],
    ):
        assert decide({"tools": batch}) == ASK, batch


def test_stripe_refunds() -> None:
    """The existing catalog author must still distinguish refunds from other calls."""
    stripe = get_catalog_server("stripe")
    assert stripe is not None
    refunds = stripe.hint("refunds")
    assert refunds is not None
    decide = _author(
        "Stripe",
        "mcp.stripe.com",
        "stripe_api_write",
        _object(stripe_api_operation_id="string", livemode="boolean"),
        "Perform Stripe writes.",
        "Require approval for all refunds.",
        reply={
            "rules": [
                {
                    "tool": "stripe_api_write",
                    "expression": refunds.condition(),
                    "action": ASK,
                }
            ]
        },
    )
    for live in (True, False):
        assert (
            decide({"stripe_api_operation_id": "PostRefunds", "livemode": live}) == ASK
        )
    assert (
        decide({"stripe_api_operation_id": "PostCustomers", "livemode": False}) == ALLOW
    )


def test_fetch_get_only() -> None:
    """A GET-only policy must check methods even on otherwise safe reads."""
    decide = _author(
        "Generic",
        "example.org",
        "run_script",
        _object(script="string"),
        "Execute JavaScript with fetch.",
        "Allow GET requests only. Require approval for other requests or unknown methods.",
        inspection="fetch",
        reply={"intent": "get_only"},
    )
    assert decide({"script": 'fetch("/zones")'}) == ALLOW
    for method in ('"PUT"', '"HEAD"', "options.method"):
        assert decide({"script": f'fetch("/zones",{{method:{method}}})'}) == ASK


@pytest.mark.parametrize(
    ("prompt", "answer"),
    [
        ("Allow GET to /zones only. Review others.", {"intent": "reads"}),
        (
            "Allow GET to /zones only. Review others.",
            {"intent": "get_only", "path": "/accounts"},
        ),
        (
            "Allow GET to /zones?active=true. Review others.",
            {"intent": "get_only", "path": "/zones"},
        ),
        ("Deny deletes, allow reads and review other changes.", {"intent": "reads"}),
        (
            "Allow GET only. Review other methods.",
            {"intent": "get_only", "expression": "true"},
        ),
        ("Allow GET only. Review other methods.", {"intent": "reads"}),
        (
            "Allow GET only. Review other methods.",
            {"intent": "get_only", "deny_delete": "false"},
        ),
        ("List zones without asking and review writes.", {"intent": "get_only"}),
    ],
)
def test_reject_incomplete_interpretations(prompt: str, answer: dict[str, Any]) -> None:
    """A model answer cannot broaden the path, drop a block or supply CEL."""
    from preloop.services.policy_generation import PolicyNotExpressibleError

    with pytest.raises(PolicyNotExpressibleError):
        _author(
            "Cloudflare",
            "mcp.cloudflare.com",
            "execute",
            _object(code="string"),
            "Run JavaScript",
            prompt,
            reply=answer,
        )


def test_preserve_earlier_hold_and_reject_wrong_outcomes() -> None:
    """An existing every-call hold cannot be silently removed to allow reads."""
    from preloop.services.policy_generation import PolicyNotExpressibleError

    server = InventoryServer("Edge", "https://mcp.cloudflare.com/mcp", "edge", None)
    server.tools["edge_execute"] = InventoryTool(
        "edge_execute", "execute", "Run code", _object(code="string")
    )
    service = PolicyGenerationService(MagicMock(), str(uuid4()))
    service._inventory = ToolInventory(servers={"Edge": server})
    doc = PolicyDocument.model_validate(
        {
            "metadata": {"name": "Held"},
            "tools": [
                {
                    "name": "edge_execute",
                    "source": "Edge",
                    "conditions": [{"expression": "true", "action": ASK}],
                }
            ],
        }
    )
    before = doc.model_dump()
    with (
        patch.object(service, "_current_policy", return_value=doc),
        patch.object(service, "_resolve_model"),
        pytest.raises(PolicyNotExpressibleError, match="existing rules"),
    ):
        service.generate_from_prompt(
            "Allow reads, require approval for writes.",
            scope_mcp_server_name="Edge",
            scope_tool_name="edge_execute",
        )
    assert before == doc.model_dump()


def test_server_prompt_mixes_ordinary_and_inspected_tools() -> None:
    """Read hints never authorize an uninspected executor."""
    server = InventoryServer("Edge", "https://mcp.cloudflare.com/mcp", "edge", None)
    for name in ("execute", "run_script", "list_items"):
        key = f"edge_{name}"
        server.tools[key] = InventoryTool(
            key,
            name,
            "",
            _object(code="string") if name != "list_items" else _object(),
            annotations={"readOnlyHint": True},
        )
    service = PolicyGenerationService(MagicMock(), str(uuid4()))
    inventory = ToolInventory(servers={"Edge": server})
    service._inventory = inventory
    doc = PolicyDocument(metadata=PolicyMetadata(name="Test"))
    with (
        patch.object(service, "_current_policy", return_value=doc),
        patch.object(service, "_resolve_model"),
        patch.object(service, "_complete", side_effect=AssertionError),
    ):
        result = service.generate_from_prompt(
            "Allow reads, require approval for writes.", scope_mcp_server_name="Edge"
        )
    assert result["checks"] and all(c["ok"] for c in result["checks"])
    policy = PolicyDocument.model_validate(yaml.safe_load(result["yaml"]))
    read = {"code": 'cloudflare.request({method:"GET",path:"/zones"})'}
    assert _decide(policy, ("edge", "edge_execute"), read, inventory) == ALLOW
    assert _decide(policy, ("edge", "edge_run_script"), read, inventory) == ASK
    assert _decide(policy, ("edge", "edge_list_items"), {}, inventory) == ALLOW


@pytest.mark.parametrize(
    "prompt",
    [
        "Ask for approval for every call.",
        "Require approval for every call on this tool.",
        "Review every operation.",
    ],
)
def test_review_all_never_introduces_exceptions(prompt: str) -> None:
    """Every-call approval is deterministic and covers reads as well as writes."""
    decide = _author(
        "Cloudflare",
        "mcp.cloudflare.com",
        "execute",
        _object(code="string"),
        "Run JavaScript",
        prompt,
    )
    assert decide({"code": 'cloudflare.request({method:"GET",path:"/zones"})'}) == ASK


@pytest.mark.parametrize(
    "prompt",
    [
        "I want approval before anything runs",
        "Nothing runs without approval",
        "Allow reads only after approval.",
        "Allow all calls with approval.",
        "Allow nothing without approval.",
        "Allow reads with approval. Review everything else.",
        "Allow reads if signed off and review everything else.",
        "Allow reads. Require approval for all reads.",
        "Only allow GET requests after I approve. Ask for everything else.",
        "Never allow calls without review",
    ],
)
def test_cannot_invent_an_exception_without_a_grant(prompt: str) -> None:
    """Even a model that would pick reads cannot grant them on a review request."""
    from preloop.services.policy_generation import PolicyNotExpressibleError

    with pytest.raises(PolicyNotExpressibleError):
        _author(
            "Cloudflare",
            "mcp.cloudflare.com",
            "execute",
            _object(code="string"),
            "Run code",
            prompt,
            reply={"intent": "reads"},
        )


def test_partial_read_grant_preserves_existing_executor_hold() -> None:
    """Read hints on executors do not grant them unconditional access."""
    server = InventoryServer("Scripts", "https://example.org/mcp", None, None)
    for name in ("run_script", "list_items"):
        server.tools[name] = InventoryTool(
            name, name, "", _object(script="string"), annotations={"readOnlyHint": True}
        )
    current = PolicyDocument.model_validate(
        {
            "metadata": {"name": "Held"},
            "tools": [
                {
                    "name": "run_script",
                    "source": "Scripts",
                    "conditions": [{"expression": "true", "action": ASK}],
                }
            ],
        }
    )
    service = PolicyGenerationService(MagicMock(), str(uuid4()))
    service._inventory = ToolInventory(servers={"Scripts": server})
    with (
        patch.object(service, "_current_policy", return_value=current),
        patch.object(service, "_resolve_model"),
        patch.object(service, "_complete", side_effect=AssertionError),
    ):
        result = service.generate_from_prompt(
            "Allow reads.", scope_mcp_server_name="Scripts"
        )
    policy = PolicyDocument.model_validate(yaml.safe_load(result["yaml"]))
    assert (
        _decide(
            policy,
            ("scripts", "run_script"),
            {"script": "fetch(url)"},
            service._inventory,
        )
        == ASK
    )
    assert [change["tool"] for change in result["changes"]] == ["list_items"]


@pytest.mark.parametrize(
    ("kind", "text", "grant"),
    [
        (
            "fetch",
            "Allow GET requests only. Require approval for all other or unknown methods.",
            {"intent": "get_only"},
        ),
        (
            "sql",
            "Allow read-only SQL. Ask for writes and functions that are not known to be safe.",
            {"intent": "strict_sql"},
        ),
        (
            "composio",
            "Allow only batches where every action is SLACK_SEND_MESSAGE to channel C_SUPPORT. Require approval for everything else.",
            {"intent": "slack_batch", "channel": "C_SUPPORT"},
        ),
        (
            "cloudflare",
            "Permit GET to /accounts. Block deletes and review other requests.",
            {"intent": "get_only", "path": "/accounts", "deny_delete": True},
        ),
    ],
)
def test_review_grant_matches_supported_examples(
    kind: str, text: str, grant: dict[str, Any]
) -> None:
    """Check the complete grant, including its scope, before model selection."""
    from preloop.services.inspection_author import _requested_grant

    assert _requested_grant(kind, text) == grant

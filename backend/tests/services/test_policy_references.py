"""The AI rule author may only reference the account's real MCP tools.

Covers the tool inventory prompt block, the reference check that rejects
invented tools and arguments, the plain-words summary, and generation with a
fake model client (no real provider is called).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest
import yaml

from preloop.services.mcp_catalog import (
    get_catalog_server,
    load_catalog,
    match_catalog_server,
)
from preloop.services.policy.schema import PolicyDocument
from preloop.services.policy_generation import (
    PolicyGenerationError,
    PolicyGenerationService,
    PolicyNotExpressibleError,
    PolicyReferenceError,
)
from preloop.services.policy_references import (
    InventoryServer,
    InventoryTool,
    ToolInventory,
    describe_changes,
    describe_condition,
    find_reference_problems,
    render_inventory_block,
)

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "stripe_mcp_tools.json"
STRIPE_TOOLS: List[Dict[str, Any]] = json.loads(FIXTURE.read_text())["tools"]

REFUND_HINT = get_catalog_server("stripe").hint("refunds")  # type: ignore[union-attr]
REFUND_CONDITION = REFUND_HINT.condition()  # type: ignore[union-attr]

WORKFLOWS = """\
approval_workflows:
  - name: Default Approval Route
    timeout_seconds: 300
    is_default: true
"""


def stripe_inventory(
    prefix: str | None = None, url: str = "http://127.0.0.1:1/mcp"
) -> ToolInventory:
    """An account with the Stripe MCP server added under the name ``stripe``."""
    server = InventoryServer(
        name="stripe",
        url=url,
        tool_prefix=prefix,
        catalog=match_catalog_server(url, [t["name"] for t in STRIPE_TOOLS]),
    )
    for tool in STRIPE_TOOLS:
        exposed = f"{prefix}_{tool['name']}" if prefix else tool["name"]
        server.tools[exposed] = InventoryTool(
            name=exposed,
            upstream_name=tool["name"],
            description=tool["description"],
            input_schema=tool["input_schema"],
        )
    return ToolInventory(servers={"stripe": server})


def current_policy() -> PolicyDocument:
    return PolicyDocument(
        **yaml.safe_load('version: "1.0"\nmetadata:\n  name: current\n' + WORKFLOWS)
    )


def proposal(tools_yaml: str) -> PolicyDocument:
    text = 'version: "1.0"\nmetadata:\n  name: proposal\n' + WORKFLOWS + tools_yaml
    return PolicyDocument(**yaml.safe_load(text))


REFUND_RULE_YAML = f"""\
tools:
  - name: stripe_api_write
    source: stripe
    approval_workflow: Default Approval Route
    conditions:
      - expression: '{REFUND_CONDITION}'
        action: require_approval
        description: Refunds need approval
"""

INVENTED_TOOL_YAML = """\
tools:
  - name: create_refund
    source: stripe
    approval_workflow: Default Approval Route
    conditions:
      - expression: 'true'
        action: require_approval
"""


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


class TestCatalog:
    def test_refund_operation_ids_come_from_the_stripe_spec(self) -> None:
        assert REFUND_HINT is not None
        assert REFUND_HINT.tool == "stripe_api_write"
        assert REFUND_HINT.argument == "stripe_api_operation_id"
        assert "PostRefunds" in (REFUND_HINT.values or [])
        assert "PostChargesChargeRefunds" in (REFUND_HINT.values or [])
        # Test helpers are not real refunds.
        assert not any("TestHelpers" in v for v in REFUND_HINT.values or [])

    def test_every_starter_rule_resolves(self) -> None:
        for server in load_catalog().servers:
            ids = [rule.id for rule in server.starter_rules]
            assert len(ids) == len(set(ids)), server.id
            for rule in server.starter_rules:
                if rule.hint:
                    assert server.hint(rule.hint) is not None, (server.id, rule.id)

    def test_every_entry_cites_vendor_docs(self) -> None:
        for server in load_catalog().servers:
            assert server.docs_url.startswith("https://"), server.id
            assert server.url.startswith("https://"), server.id

    def test_matches_by_host_or_by_tool_signature(self) -> None:
        assert match_catalog_server("https://mcp.stripe.com", []).id == "stripe"  # type: ignore[union-attr]
        names = [t["name"] for t in STRIPE_TOOLS]
        assert match_catalog_server("http://127.0.0.1:9/mcp", names).id == "stripe"  # type: ignore[union-attr]
        assert match_catalog_server("http://127.0.0.1:9/mcp", ["other"]) is None


# ---------------------------------------------------------------------------
# What the model is given
# ---------------------------------------------------------------------------


class TestInventoryBlock:
    def test_lists_real_tools_schemas_and_hints(self) -> None:
        block = render_inventory_block(stripe_inventory())
        assert "MCP server `stripe`" in block
        assert "tool `stripe_api_write`" in block
        assert "stripe_api_operation_id" in block
        assert "livemode" in block
        assert 'Known intent "refunds"' in block
        assert "PostRefunds" in block

    def test_uses_the_names_agents_see_on_a_prefixed_server(self) -> None:
        block = render_inventory_block(stripe_inventory(prefix="pay"))
        assert "tool `pay_stripe_api_write`" in block
        assert "tool `stripe_api_write`" not in block
        # The hint still applies to the prefixed tool.
        assert 'Known intent "refunds"' in block

    def test_scope_to_one_tool(self) -> None:
        block = render_inventory_block(
            stripe_inventory(), scope_server="stripe", scope_tool="stripe_api_read"
        )
        assert "tool `stripe_api_read`" in block
        assert "tool `stripe_api_write`" not in block

    def test_empty_account_has_no_block(self) -> None:
        assert render_inventory_block(ToolInventory()) == ""


# ---------------------------------------------------------------------------
# Reference check
# ---------------------------------------------------------------------------


class TestReferenceProblems:
    def test_invented_tool_is_rejected(self) -> None:
        problems = find_reference_problems(
            proposal(INVENTED_TOOL_YAML), current_policy(), stripe_inventory()
        )
        assert [(p.kind, p.tool) for p in problems] == [
            ("unknown_tool", "create_refund")
        ]

    def test_refund_rule_on_the_real_tool_passes(self) -> None:
        assert (
            find_reference_problems(
                proposal(REFUND_RULE_YAML), current_policy(), stripe_inventory()
            )
            == []
        )

    def test_unknown_argument_is_rejected(self) -> None:
        tools = REFUND_RULE_YAML.replace(REFUND_CONDITION, "args.refund_amount > 100")
        problems = find_reference_problems(
            proposal(tools), current_policy(), stripe_inventory()
        )
        assert [(p.kind, p.argument) for p in problems] == [
            ("unknown_argument", "refund_amount")
        ]

    def test_paths_inside_a_free_form_object_are_allowed(self) -> None:
        tools = REFUND_RULE_YAML.replace(
            REFUND_CONDITION, "args.parameters.amount > 10000"
        )
        assert (
            find_reference_problems(
                proposal(tools), current_policy(), stripe_inventory()
            )
            == []
        )

    def test_unknown_server_is_rejected(self) -> None:
        tools = REFUND_RULE_YAML.replace("source: stripe", "source: payments")
        [problem] = find_reference_problems(
            proposal(tools), current_policy(), stripe_inventory()
        )
        assert problem.kind == "unknown_server"

    def test_unprefixed_name_on_a_prefixed_server_is_rejected(self) -> None:
        problems = find_reference_problems(
            proposal(REFUND_RULE_YAML), current_policy(), stripe_inventory(prefix="pay")
        )
        assert [p.kind for p in problems] == ["unknown_tool"]

    def test_builtin_tools_and_unchanged_entries_are_not_checked(self) -> None:
        stale = INVENTED_TOOL_YAML + "  - name: send_note\n    source: builtin\n"
        current = proposal(INVENTED_TOOL_YAML)
        assert (
            find_reference_problems(proposal(stale), current, stripe_inventory()) == []
        )


# ---------------------------------------------------------------------------
# Plain words
# ---------------------------------------------------------------------------


class TestPlainWords:
    def test_refund_rule_sentence(self) -> None:
        [change] = describe_changes(
            proposal(REFUND_RULE_YAML), current_policy(), stripe_inventory()
        )
        assert change["sentences"] == [
            "When any agent calls stripe stripe_api_write for a refund: ask for "
            "approval using Default Approval Route."
        ]
        [rule] = change["rules"]
        assert rule["expression"] == REFUND_CONDITION
        assert rule["new"] is True

    def test_live_mode_condition_uses_the_hint_label(self) -> None:
        hints = get_catalog_server("stripe").hints  # type: ignore[union-attr]
        assert (
            describe_condition("args.livemode == true", hints)
            == "for a live-mode write"
        )

    def test_conditions_without_a_hint(self) -> None:
        assert describe_condition("true") == ""
        assert (
            describe_condition("args.region in ['eu', 'us', 'ap', 'sa']")
            == "when region is one of eu, us, ap and 1 more"
        )
        assert describe_condition("args.env == 'prod'") == "when env is prod"


# ---------------------------------------------------------------------------
# Generation with a fake model client
# ---------------------------------------------------------------------------


def _response(content: str) -> MagicMock:
    response = MagicMock()
    response.choices = [MagicMock()]
    response.choices[0].message.content = content
    return response


@pytest.fixture
def service() -> PolicyGenerationService:
    svc = PolicyGenerationService(MagicMock(), str(uuid.uuid4()))
    svc._inventory = stripe_inventory()
    return svc


def scoped(tools_yaml: str) -> str:
    """The scoped author's answer shape for a ``tools:`` YAML fragment."""
    rules = []
    for tool in yaml.safe_load(tools_yaml)["tools"]:
        for condition in tool.get("conditions") or []:
            rule = {"tool": tool["name"], **condition}
            if "source" in tool:
                rule["source"] = tool["source"]
            rules.append(rule)
    return yaml.safe_dump({"rules": rules}, sort_keys=False)


def _generate(
    service: PolicyGenerationService, answers: List[str]
) -> tuple[Dict[str, Any], MagicMock]:
    model = MagicMock(provider_name="openai", model_identifier="fake", api_key="x")
    with (
        patch.object(service, "_resolve_model", return_value=model),
        patch.object(service, "_current_policy", return_value=current_policy()),
        patch.object(service, "_build_context_block", return_value=""),
        patch(
            "preloop.services.policy_generation.export_current_policy",
            return_value=current_policy(),
        ),
        patch(
            "preloop.services.policy_generation.resolve_model_call_credentials",
            return_value={},
        ),
        patch("preloop.services.policy_generation.litellm") as fake,
    ):
        fake.completion.side_effect = [_response(scoped(a)) for a in answers]
        result = service.generate_from_prompt(
            "any refunds on stripe should require human approval"
        )
    return result, fake


class TestGenerateWithFakeModel:
    def test_prompt_carries_the_real_tools(
        self, service: PolicyGenerationService
    ) -> None:
        _, fake = _generate(service, [REFUND_RULE_YAML])
        system = fake.completion.call_args.kwargs["messages"][0]["content"]
        assert "tool `stripe_api_write`" in system
        assert "PostRefunds" in system
        assert "Only use tools and `args.` paths listed" in system

    def test_invented_tool_is_retried_with_the_real_names(
        self, service: PolicyGenerationService
    ) -> None:
        result, fake = _generate(service, [INVENTED_TOOL_YAML, REFUND_RULE_YAML])
        assert fake.completion.call_count == 2
        feedback = fake.completion.call_args.kwargs["messages"][-1]["content"]
        assert 'There is no tool "create_refund"' in feedback
        assert "stripe/stripe_api_write" in feedback
        names = [t["name"] for t in yaml.safe_load(result["yaml"])["tools"]]
        assert names == ["stripe_api_write"]
        assert result["changes"][0]["sentences"][0].endswith(
            "for a refund: ask for approval using Default Approval Route."
        )

    def test_invented_tool_twice_is_never_returned(
        self, service: PolicyGenerationService
    ) -> None:
        with pytest.raises(PolicyReferenceError) as excinfo:
            _generate(service, [INVENTED_TOOL_YAML, INVENTED_TOOL_YAML])
        assert [p.tool for p in excinfo.value.problems] == ["create_refund"]


# ---------------------------------------------------------------------------
# Amounts in the smallest currency unit
# ---------------------------------------------------------------------------

AMOUNT_RULE_YAML = REFUND_RULE_YAML.replace(
    REFUND_CONDITION,
    REFUND_CONDITION + " && (!has(args.parameters) || !has(args.parameters.amount) "
    "|| args.parameters.amount > 5000)",
)


class TestAmounts:
    def test_whole_document_checks_only_new_thresholds(self) -> None:
        unguarded = REFUND_RULE_YAML.replace(
            REFUND_CONDITION, REFUND_CONDITION + " && args.parameters.amount > 5000"
        )
        draft = {
            "version": "1.0",
            "metadata": {"name": "Example"},
            **yaml.safe_load(unguarded),
        }
        current = PolicyDocument.model_validate(draft)
        check = PolicyGenerationService.reference_checker(stripe_inventory(), current)
        condition = draft["tools"][0]["conditions"][0]
        condition["description"] = "Review large refunds"
        condition["condition_type"] = "cel"
        check(yaml.safe_dump(draft))

        condition["expression"] = condition["expression"].replace("5000", "6000")
        with pytest.raises(PolicyGenerationError, match="full refund"):
            check(yaml.safe_dump(draft))

    def test_prompt_says_amounts_are_in_minor_units(self) -> None:
        block = render_inventory_block(stripe_inventory())
        assert "`args.parameters.amount` is in the smallest currency unit" in block
        assert "`args.parameters.amount > 5000`" in block

    def test_sentence_states_both_units(self) -> None:
        amounts = get_catalog_server("stripe").amounts  # type: ignore[union-attr]
        assert (
            describe_condition("args.parameters.amount > 5000", (), amounts)
            == "when the amount is over 50.00 in the payment's currency (5000 cents)"
        )

    def test_refunds_over_50_dollars_with_a_fake_model(
        self, service: PolicyGenerationService
    ) -> None:
        result, fake = _generate(service, [AMOUNT_RULE_YAML])
        assert (
            "args.parameters.amount > 5000"
            in fake.completion.call_args.kwargs["messages"][0]["content"]
        )
        [change] = result["changes"]
        assert change["sentences"] == [
            "When any agent calls stripe stripe_api_write for a refund when the "
            "amount is over 50.00 in the payment's currency (5000 cents) or "
            "when no amount is provided: ask for approval using "
            "Default Approval Route."
        ]


# ---------------------------------------------------------------------------
# Requests a rule cannot check
# ---------------------------------------------------------------------------


class TestNotExpressible:
    def test_unsupported_answer_is_reported_not_retried(
        self, service: PolicyGenerationService
    ) -> None:
        model = MagicMock(provider_name="openai")
        with (
            patch.object(service, "_resolve_model", return_value=model),
            patch.object(service, "_current_policy", return_value=current_policy()),
            patch.object(service, "_build_context_block", return_value=""),
            patch(
                "preloop.services.policy_generation.resolve_model_call_credentials",
                return_value={},
            ),
            patch("preloop.services.policy_generation.litellm") as fake,
        ):
            fake.completion.return_value = _response(
                "UNSUPPORTED: the weekday and the customer's mood"
            )
            with pytest.raises(PolicyNotExpressibleError) as excinfo:
                service.generate_from_prompt(
                    "only allow refunds on tuesdays when the customer is happy"
                )
        assert fake.completion.call_count == 1
        [problem] = excinfo.value.problems
        assert problem.kind == "not_expressible"
        assert "weekday" in problem.message

    def test_made_up_keys_inside_free_form_objects_are_flagged(
        self, service: PolicyGenerationService
    ) -> None:
        invented = REFUND_RULE_YAML.replace(
            REFUND_CONDITION,
            REFUND_CONDITION + ' && args.parameters.refund_day == "tuesday"',
        )
        result, _ = _generate(service, [invented])
        assert any("parameters.refund_day" in w for w in result["warnings"])
        # A money argument the catalog knows is not flagged.
        result, _ = _generate(service, [AMOUNT_RULE_YAML])
        assert result["warnings"] == []


class TestReviewRegressions:
    def test_invented_tool_without_a_source_is_rejected(self) -> None:
        no_source = INVENTED_TOOL_YAML.replace("    source: stripe\n", "")
        problems = find_reference_problems(
            proposal(no_source), current_policy(), stripe_inventory()
        )
        assert [(p.kind, p.tool) for p in problems] == [
            ("unknown_tool", "create_refund")
        ]

    def test_real_tool_without_a_source_is_saved_on_its_server(
        self, service: PolicyGenerationService
    ) -> None:
        """Checked as MCP and saved as MCP: the proposal names the server."""
        no_source = REFUND_RULE_YAML.replace("    source: stripe\n", "")
        result, _ = _generate(service, [no_source])
        [tool] = [
            t
            for t in PolicyDocument(**yaml.safe_load(result["yaml"])).tools or []
            if t.name == "stripe_api_write"
        ]
        assert tool.source == "stripe"
        assert "source" in tool.model_fields_set

    def test_real_tool_without_a_source_passes(self) -> None:
        no_source = REFUND_RULE_YAML.replace("    source: stripe\n", "")
        assert (
            find_reference_problems(
                proposal(no_source), current_policy(), stripe_inventory()
            )
            == []
        )

    def test_path_below_a_string_argument_is_rejected(self) -> None:
        tools = REFUND_RULE_YAML.replace(
            REFUND_CONDITION, "args.stripe_context.foo == 1"
        )
        problems = find_reference_problems(
            proposal(tools), current_policy(), stripe_inventory()
        )
        assert [(p.kind, p.argument) for p in problems] == [
            ("unknown_argument", "stripe_context.foo")
        ]


BATCH = (
    'size(args.tools) > 0 && args.tools.all(t, t.tool_slug == "SLACK_SEND_MESSAGE" '
    '&& t.arguments.channel in ["C_SUPPORT"])'
)


def _batch_inventory() -> ToolInventory:
    """A synthetic structured batch tool with declared item fields."""
    server = InventoryServer("Composio", "https://example.org", None, None)
    item = {
        "type": "object",
        "properties": {
            "tool_slug": {"type": "string"},
            "arguments": {
                "type": "object",
                "properties": {"channel": {"type": "string"}},
            },
        },
    }
    server.tools["batch"] = InventoryTool(
        "batch",
        "batch",
        "Send actions",
        {"type": "object", "properties": {"tools": {"type": "array", "items": item}}},
    )
    return ToolInventory(servers={"Composio": server})


def _batch_document(expression: str) -> PolicyDocument:
    from preloop.services.policy.loader import load_policy_from_string

    content = (
        REFUND_RULE_YAML.replace("stripe_api_write", "batch")
        .replace("source: stripe", "source: Composio")
        .replace(REFUND_CONDITION, expression)
    )
    doc, result = load_policy_from_string(
        'version: "1.0"\nmetadata:\n  name: batch\n' + WORKFLOWS + content
    )
    assert doc is not None, result.errors
    return doc


def test_batch_prompt_and_reference_validation() -> None:
    from preloop.services.policy_references import unlisted_argument_warnings
    from preloop.services.server_rule_suggestions import DraftRule, rule_problem

    inventory = _batch_inventory()
    block = render_inventory_block(inventory)
    assert '"channel": {"type": "string"}' in block
    draft = _batch_document(BATCH)
    assert not find_reference_problems(draft, None, inventory)
    assert not unlisted_argument_warnings(draft, None, inventory)
    rule = DraftRule(tool="batch", expression=BATCH, action="allow")
    assert rule_problem(rule, inventory.servers["Composio"], inventory) is None


@pytest.mark.parametrize(
    ("expr", "bad"),
    [
        (BATCH.replace("t.tool_slug", "t.slug"), "tools[].slug"),
        (
            BATCH.replace("t.arguments.channel", "t.arguments.name"),
            "tools[].arguments.name",
        ),
        ('args.tools.exists(t, t.arguments["name"] == "A")', "tools[].arguments.name"),
        ('args.tools.all(args, args.tool_slug.bad == "A")', "tools[].tool_slug.bad"),
        ('args.tools.all(t, t.tool_slug == "A") && args.slug == "A"', "slug"),
    ],
)
def test_batch_rejects_unknown_item_paths(expr: str, bad: str) -> None:
    problems = find_reference_problems(_batch_document(expr), None, _batch_inventory())
    assert [problem.argument for problem in problems] == [bad]


def test_batch_warns_about_unknown_fields_in_free_form_arguments() -> None:
    from preloop.services.policy_references import unlisted_argument_warnings

    inventory = _batch_inventory()
    schema = inventory.servers["Composio"].tools["batch"].input_schema
    item = schema["properties"]["tools"]["items"]
    item["properties"]["arguments"] = {"type": "object"}
    doc = _batch_document(BATCH)
    assert not find_reference_problems(doc, None, inventory)
    [warning] = unlisted_argument_warnings(doc, None, inventory)
    assert "tools[].arguments.channel" in warning


def test_inventory_uses_account_wide_settings_for_the_exposed_route() -> None:
    """One scoped lookup distinguishes identical executors on different servers."""
    from types import SimpleNamespace
    from preloop.services.policy_references import build_tool_inventory

    account, db = str(uuid.uuid4()), MagicMock()
    server = SimpleNamespace(
        id=uuid.uuid4(), name="Provider", url="https://example.org", tool_prefix="work"
    )
    tools = [
        SimpleNamespace(
            mcp_server_id=server.id, name=name, description="", input_schema={}
        )
        for name in ("execute", "query")
    ]
    configs = [
        SimpleNamespace(
            mcp_server_id=server.id,
            tool_name="work_execute",
            custom_config={"code_inspection": "fetch"},
        ),
        SimpleNamespace(
            mcp_server_id=server.id,
            tool_name="work_query",
            custom_config={"sql_inspection": {"argument": "statement"}},
        ),
        SimpleNamespace(
            mcp_server_id=uuid.uuid4(),
            tool_name="work_execute",
            custom_config={"code_inspection": "other"},
        ),
    ]
    module = "preloop.services.policy_references"
    with (
        patch(f"{module}.crud_mcp_server.get_active_by_account", return_value=[server]),
        patch(f"{module}.crud_mcp_tool.get_by_servers_for_account", return_value=tools),
        patch(
            f"{module}.crud_tool_configuration.get_multi_by_account",
            return_value=configs,
        ) as lookup,
    ):
        inventory = build_tool_inventory(db, account)
    lookup.assert_called_once_with(
        db, account_id=account, limit=None, account_wide_only=True
    )
    by_name = inventory.servers["Provider"].tools
    assert by_name["work_execute"].inspection_setting == "fetch"
    assert by_name["work_execute"].sql_setting is None
    assert by_name["work_query"].sql_setting == {"argument": "statement"}

"""Suggested rules for a newly added server: checked before they are shown.

The model is faked: ``RuleSuggestionService.ask_model`` is patched, so no
provider is called.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.policy_evaluator import evaluate_policy
from preloop.services.server_rule_suggestions import NO_SUGGESTIONS
from tests.services.test_rule_edit import FIFTY, OVER_50, REFUNDS, answer, rule

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "stripe_mcp_tools.json"
STRIPE_TOOLS: List[Dict[str, Any]] = json.loads(FIXTURE.read_text())["tools"]

ASK = "preloop.services.server_rule_suggestions.RuleSuggestionService.ask_model"
MODEL = "preloop.services.server_rule_suggestions.RuleSuggestionService._model"


@pytest.fixture(autouse=True)
def _only_this_accounts_model(db_session: Session) -> Iterator[None]:
    """The model the service sees is the one a test adds, never a seeded one."""

    def own(self: Any) -> Any:
        return (
            db_session.query(models.AIModel)
            .filter(models.AIModel.account_id == self.account_id)
            .first()
        )

    with patch(MODEL, own):
        yield


BILLING_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "create_refund",
        "description": "Refund a payment.",
        "input_schema": {
            "type": "object",
            "properties": {
                "payment_id": {"type": "string"},
                "amount": {"type": "integer"},
            },
            "required": ["payment_id", "amount"],
        },
    },
    {
        "name": "delete_customer",
        "description": "Delete a customer.",
        "input_schema": {
            "type": "object",
            "properties": {"customer_id": {"type": "string"}},
            "required": ["customer_id"],
        },
    },
    {
        "name": "list_invoices",
        "description": "List invoices.",
        "input_schema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
        },
    },
]


def _server(
    db: Session,
    user: Any,
    *,
    name: str = "billing",
    url: str = "https://billing.example.com/mcp",
    tools: List[Dict[str, Any]] = BILLING_TOOLS,
    model: bool = True,
) -> Any:
    server = models.MCPServer(
        name=name,
        url=url,
        transport="http-streaming",
        auth_type="none",
        account_id=user.account_id,
        status="active",
    )
    db.add(server)
    db.flush()
    for tool in tools:
        db.add(
            models.MCPTool(
                mcp_server_id=server.id,
                name=tool["name"],
                description=tool["description"],
                input_schema=tool["input_schema"],
                annotations=tool.get("annotations"),
                discovered_at="2026-12-01T00:00:00Z",
            )
        )
    db.add(
        models.ApprovalWorkflow(
            account_id=user.account_id,
            name="Default Approval Route",
            is_default=True,
        )
    )
    if model:
        db.add(
            models.AIModel(
                account_id=user.account_id,
                name="Example Model",
                provider_name="openai",
                model_identifier="example-model",
                is_default=True,
            )
        )
    db.commit()
    db.refresh(server)
    return server


GOOD_REFUND_RULE = """
rules:
  - tool: create_refund
    expression: "args.amount > 5000"
    action: require_approval
    description: large refunds
examples:
  - label: a 80.00 refund
    tool: create_refund
    args: {payment_id: pay_1, amount: 8000}
    expected: require_approval
  - label: a $5.00 refund
    tool: create_refund
    args: {payment_id: pay_1, amount: 500}
    expected: allow
  - label: a read
    tool: list_invoices
    args: {limit: 5}
    expected: allow
"""


def _suggest(client: TestClient, server: Any, **body: Any) -> Dict[str, Any]:
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions", json=body
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_model_rule_that_passes_every_check_is_offered_unticked(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    with patch(ASK, return_value=GOOD_REFUND_RULE):
        body = _suggest(client, server)
    assert body["origin"] == "model"
    assert body["origin_line"] == ("Suggested by Example Model")
    assert [r["tool"] for r in body["rules"]] == ["create_refund"]
    rule = body["rules"][0]
    assert rule["ticked"] is False
    assert rule["sentence"] == (
        "When any agent calls billing create_refund when amount is over 5000: "
        "ask for approval using Default Approval Route."
    )
    outcomes = {
        c["label"]: (c["matches"][0]["action"] if c["matches"] else "allow")
        for c in body["checks"]
    }
    assert outcomes == {
        "a 80.00 refund": "require_approval",
        "a $5.00 refund": "allow",
        "a read": "allow",
    }
    assert body["reads_line"] == "Reads run without approval: list_invoices"
    assert body["otherwise_line"] == "Everything else runs without approval."


def test_server_draft_keeps_normal_rules_and_drops_code_conditions(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A matching example cannot validate a predicate over a free-form program."""
    code_tool = {
        "name": "execute",
        "description": "Run code",
        "input_schema": {"type": "object", "properties": {"code": {"type": "string"}}},
    }
    server = _server(db_session, test_user, tools=[*BILLING_TOOLS, code_tool])
    answer = (
        GOOD_REFUND_RULE.replace(
            "rules:\n",
            "rules:\n  - tool: execute\n    expression: \"args.code == 'edit'\"\n    action: require_approval\n",
        )
        + "\n  - label: edit records\n    tool: execute\n    args: {code: edit}\n    expected: require_approval\n"
    )
    with patch(ASK, return_value=answer):
        body = _suggest(client, server, instruction="Review writes")
    assert [r["tool"] for r in body["rules"]] == ["create_refund"]
    assert any("free-form code" in reason for reason in body["dropped"])


def test_unknown_tool_or_argument_is_dropped(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    answer = (
        GOOD_REFUND_RULE
        + """
  - label: a deletion
    tool: delete_customer
    args: {customer_id: cus_1}
    expected: require_approval
"""
    ).replace(
        "rules:\n",
        """rules:
  - tool: refund_everything
    expression: "true"
    action: deny
  - tool: delete_customer
    expression: "args.reason == 'fraud'"
    action: require_approval
""",
    )
    with patch(ASK, return_value=answer):
        body = _suggest(client, server)
    assert [r["tool"] for r in body["rules"]] == ["create_refund"]
    assert any("refund_everything" in d for d in body["dropped"])
    assert any("reason" in d for d in body["dropped"])
    assert "rules:" not in json.dumps(body["rules"])


def test_condition_that_does_not_type_check_is_dropped(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    answer = GOOD_REFUND_RULE.replace("args.amount > 5000", "args.amount > 'fifty'")
    with patch(ASK, return_value=answer):
        body = _suggest(client, server)
    assert body["rules"] == []
    assert body["message"] == NO_SUGGESTIONS


def test_rule_that_fails_its_example_calls_is_dropped(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    # The model says a $5.00 refund waits for approval; the rule says it runs.
    answer = GOOD_REFUND_RULE.replace(
        "amount: 500}\n    expected: allow",
        "amount: 500}\n    expected: require_approval",
    )
    with patch(ASK, return_value=answer):
        body = _suggest(client, server)
    assert body["rules"] == []
    assert body["message"] == NO_SUGGESTIONS
    assert any("a $5.00 refund" in d for d in body["dropped"])


@pytest.mark.parametrize("expression", ["true", "args.customer_id == 'example'"])
def test_example_coverage_for_unconditional_and_conditional_rules(
    client: TestClient, db_session: Session, test_user: Any, expression: str
) -> None:
    server = _server(db_session, test_user)
    answer = GOOD_REFUND_RULE.replace(
        "rules:\n",
        f"""rules:
  - tool: delete_customer
    expression: "{expression}"
    action: require_approval
""",
    )
    with patch(ASK, return_value=answer):
        body = _suggest(client, server)
    tools = {r["tool"] for r in body["rules"]}
    if expression == "true":
        assert tools == {"create_refund", "delete_customer"}
        assert not body["dropped"]
    else:
        assert tools == {"create_refund"}
        assert "delete_customer: no example call checks it" in body["dropped"]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [("{}", "require_approval"), ("{customer_id: example}", "allow")],
)
def test_bad_example_preserves_unconditional_rule(
    client: TestClient,
    db_session: Session,
    test_user: Any,
    arguments: str,
    expected: str,
) -> None:
    """Invalid arguments and incorrect predictions cannot invalidate a constant."""
    server = _server(db_session, test_user)
    answer = f"""
rules:
  - tool: delete_customer
    action: require_approval
examples:
  - label: example deletion
    tool: delete_customer
    args: {arguments}
    expected: {expected}
"""
    with patch(ASK, return_value=answer):
        body = _suggest(client, server)
    assert [r["tool"] for r in body["rules"]] == ["delete_customer"]
    assert body["checks"] == []
    assert body["dropped"]


def test_model_allow_rule_that_changes_nothing_is_dropped(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    answer = GOOD_REFUND_RULE.replace(
        "rules:\n",
        """rules:
  - tool: list_invoices
    expression: "true"
    action: allow
""",
    )
    with patch(ASK, return_value=answer):
        body = _suggest(client, server)
    assert [r["tool"] for r in body["rules"]] == ["create_refund"]
    assert any("changes nothing" in d for d in body["dropped"])


def test_slow_model_completes_without_suggestions(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)

    def slow(_plan: Any) -> str:
        time.sleep(3)
        return GOOD_REFUND_RULE

    started = time.monotonic()
    with patch(ASK, side_effect=slow):
        body = _suggest(client, server, wait_seconds=1)
    assert time.monotonic() - started < 2.5
    assert body["rules"] == []
    assert body["origin"] == "none"
    assert body["message"] == NO_SUGGESTIONS


def test_no_model_means_no_suggestions(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user, model=False)
    with patch(ASK) as ask:
        body = _suggest(client, server)
    ask.assert_not_called()
    assert body["rules"] == []
    assert body["message"] == NO_SUGGESTIONS


def test_server_without_tools_gets_no_block(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user, tools=[])
    with patch(ASK) as ask:
        body = _suggest(client, server)
    ask.assert_not_called()
    assert body["has_tools"] is False
    assert body["rules"] == []
    assert body["message"] is None


def test_server_with_catalog_tools_added_manually_gets_curated_rules(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(
        db_session,
        test_user,
        name="payments",
        url="https://payments.example.com/mcp",
        tools=STRIPE_TOOLS,
    )
    with patch(ASK) as ask:
        body = _suggest(client, server)
    ask.assert_not_called()
    assert body["origin"] == "catalog"
    assert body["origin_line"] == "From the Preloop catalog"
    assert {r["description"] for r in body["rules"]} == {
        "Refunds need approval",
        "Any live-mode write needs approval",
        "Reads run without approval",
    }
    assert all(r["ticked"] for r in body["rules"])
    refund = next(
        r for r in body["rules"] if r["description"] == "Refunds need approval"
    )
    assert refund["sentence"].startswith("When any agent calls Stripe")
    assert refund["sentence"].endswith("ask for approval using Default Approval Route.")
    by_label = {c["label"]: c for c in body["checks"]}
    assert by_label["an $80.00 refund"]["matches"][0]["action"] == "require_approval"


def test_plain_words_revision_keeps_ticks_and_ticks_what_it_adds(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    draft = [
        {
            "tool": "create_refund",
            "expression": "args.amount > 5000",
            "action": "require_approval",
            "ticked": False,
        }
    ]
    revised = GOOD_REFUND_RULE.replace(
        "rules:\n",
        """rules:
  - tool: delete_customer
    expression: "true"
    action: require_approval
    description: deletions
""",
    ) + (
        "  - label: a deletion\n    tool: delete_customer\n"
        "    args: {customer_id: cus_1}\n    expected: require_approval\n"
    )
    with patch(ASK, return_value=revised):
        body = _suggest(
            client, server, draft=draft, instruction="also ask before deleting"
        )
    assert body["origin"] == "revision"
    assert body["origin_line"].startswith("Revised by Example Model")
    ticks = {r["tool"]: r["ticked"] for r in body["rules"]}
    assert ticks == {"create_refund": False, "delete_customer": True}


def test_catalog_explains_unavailable_live_mode_rule(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    tools = copy.deepcopy(STRIPE_TOOLS)
    write = next(t for t in tools if t["name"] == "stripe_api_write")
    write["input_schema"]["properties"].pop("livemode")
    write["input_schema"]["required"].remove("livemode")
    server = _server(
        db_session, test_user, name="stripe", url="https://mcp.stripe.com", tools=tools
    )
    body = _suggest(client, server)
    assert {r["description"] for r in body["rules"]} == {
        "Refunds need approval",
        "Reads run without approval",
    }
    assert body["message"].startswith("Not offered: Any live-mode write needs approval")
    assert not any("live-mode" in check["label"] for check in body["checks"])


def test_failed_revision_says_so(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    with patch(ASK, return_value="not: [valid"):
        body = _suggest(client, server, instruction="only big refunds")
    assert body["rules"] == []
    assert "could not be made" in body["message"]


def test_catalog_revision_uses_the_rule_authors_examples(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Scoped answers use catalog labels and leave the other draft rules intact."""
    server = _server(
        db_session,
        test_user,
        name="stripe",
        url="https://mcp.stripe.com",
        tools=STRIPE_TOOLS,
    )
    initial = _suggest(client, server)
    examples = {
        "a $5.00 refund": "allow",
        "a $50.00 refund": "allow",
        "an $80.00 refund": "require_approval",
        "refund with no amount (full refund)": "require_approval",
    }
    with patch(ASK, return_value=answer([rule(OVER_50)], examples)) as ask:
        body = _suggest(client, server, draft=initial["rules"], instruction=FIFTY)

    assert body["message"] is None
    expected_rules = [
        r for r in initial["rules"] if r["description"] != "Refunds need approval"
    ]
    assert len(body["rules"]) == len(initial["rules"])
    assert all(r in body["rules"] for r in expected_rules)
    [threshold] = [r for r in body["rules"] if r not in expected_rules]
    assert threshold["expression"] == OVER_50
    assert "or when no amount is provided" in threshold["sentence"]
    assert threshold["ticked"]
    checks = {
        c["label"]: c["matches"][0]["action"] if c["matches"] else "allow"
        for c in body["checks"]
    }
    assert checks == {
        **examples,
        "a live-mode write": "require_approval",
        "a $5.00 live-mode refund": "require_approval",
        "a $100.00 payout": "allow",
        "a subscription cancellation": "allow",
        "a read": "allow",
    }
    system_prompt = ask.call_args.args[0].call_kwargs["messages"][0]["content"]
    assert "RULES THIS REQUEST CONCERNS" in system_prompt
    assert "refund with no amount (full refund)" in system_prompt

    saved = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={"rules": body["rules"]},
    )
    assert saved.status_code == 200, saved.text

    def decide(args: Dict[str, Any]) -> str:
        return evaluate_policy(
            db_session,
            tool_name="stripe_api_write",
            tool_args=args,
            account_id=test_user.account_id,
            mcp_server_id=server.id,
            tool_source="mcp",
            server_name=server.name,
            record=False,
        ).action

    refund = {"stripe_api_operation_id": "PostRefunds", "livemode": False}
    assert decide({**refund, "parameters": {"charge": "ch_example"}}) == (
        "require_approval"
    )
    assert decide(refund) == "require_approval"
    assert decide({**refund, "parameters": {"amount": 5000}}) == "allow"
    assert decide({**refund, "stripe_api_operation_id": "PostPayouts"}) == "allow"


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("args.unknown_amount > 5000", "unknown_amount"),
        ("true", "a $100.00 payout"),
        (f"{REFUNDS} && args.parameters.amount > 5000", "full refund"),
    ],
)
def test_catalog_revision_names_the_failed_check(
    client: TestClient,
    db_session: Session,
    test_user: Any,
    expression: str,
    reason: str,
) -> None:
    server = _server(
        db_session,
        test_user,
        name="stripe",
        url="https://mcp.stripe.com",
        tools=STRIPE_TOOLS,
    )
    initial = _suggest(client, server)
    with patch(ASK, return_value=answer([rule(expression)])):
        body = _suggest(client, server, draft=initial["rules"], instruction=FIFTY)
    assert not body["rules"]
    assert reason in body["message"]


def test_saving_creates_the_rules_the_evaluator_then_applies(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    path = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    payload = {
        "rules": [
            {
                "tool": "create_refund",
                "expression": "args.amount > 5000",
                "action": "require_approval",
            }
        ]
    }
    response = client.post(path, json=payload)
    assert response.status_code == 200, response.text
    assert [r["status"] for r in response.json()["results"]] == ["created"]
    repeated = client.post(path, json=payload)
    assert repeated.status_code == 200, repeated.text
    assert [r["status"] for r in repeated.json()["results"]] == ["exists"]

    def decide(args: Dict[str, Any]) -> str:
        return evaluate_policy(
            db_session,
            tool_name="create_refund",
            tool_args=args,
            account_id=test_user.account_id,
            mcp_server_id=server.id,
            tool_source="mcp",
            server_name=server.name,
            record=False,
        ).action

    assert decide({"payment_id": "pay_1", "amount": 8000}) == "require_approval"
    assert decide({"payment_id": "pay_1", "amount": 500}) == "allow"

    again = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={
            "rules": [
                {
                    "tool": "create_refund",
                    "expression": "args.amount > 5000",
                    "action": "require_approval",
                }
            ]
        },
    )
    assert [r["status"] for r in again.json()["results"]] == ["exists"]


def test_saving_rejects_a_rule_that_fails_the_checks(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={
            "rules": [
                {
                    "tool": "create_refund",
                    "expression": "args.reason == 'x'",
                    "action": "deny",
                }
            ]
        },
    )
    assert response.status_code == 400
    assert "reason" in response.json()["detail"]


def test_condition_on_a_free_form_object_key_is_kept(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """``parameters`` is a free-form object: ``parameters.amount`` is valid."""
    server = _server(
        db_session,
        test_user,
        name="payments",
        url="https://payments.example.com/mcp",
        tools=STRIPE_TOOLS,
    )
    rule = {
        "tool": "stripe_api_write",
        "expression": "args.parameters.amount > 5000",
        "action": "require_approval",
    }
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={"rules": [rule]},
    )
    assert response.status_code == 200, response.text
    # A genuine type error on a typed argument is still refused.
    bad = {**rule, "expression": "args.stripe_context > 5"}
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={"rules": [bad]},
    )
    assert response.status_code == 400


def test_coverage_lines_count_the_rules_the_server_already_has(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _server(db_session, test_user)
    saved = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={
            "rules": [{"tool": "list_invoices", "expression": None, "action": "deny"}]
        },
    )
    assert saved.status_code == 200, saved.text
    with patch(ASK, return_value=GOOD_REFUND_RULE.split("  - label: a read")[0]):
        body = _suggest(client, server)
    assert body["reads_line"] is None
    assert "existing rules" in body["otherwise_line"]


def test_stripe_writes_keep_uncertain_tools(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Missing hints keep even mixed-purpose tools in the approval draft."""
    server = _server(db_session, test_user, tools=STRIPE_TOOLS, model=False)
    body = _suggest(
        client, server, instruction="all tools that change data need approval"
    )
    names = {tool["name"] for tool in STRIPE_TOOLS}
    reads = {
        "list_available_accounts_or_orgs",
        "search_stripe_documentation",
        "stripe_api_read",
        "stripe_api_search",
    }
    writes = {"stripe_api_write", "send_stripe_feedback"}
    assert set(body["uncertain_tools"]) == names - reads - writes
    assert {rule["tool"] for rule in body["rules"] if rule["ticked"]} == names - reads
    assert set(body["excluded_tools"]) == reads
    assert body["dropped"] == []
    assert body["otherwise_line"] == (
        "Other calls follow your existing rules and account defaults."
    )


@pytest.mark.parametrize("annotated", [True, False])
def test_class_approval_covers_large_server(
    client: TestClient, db_session: Session, test_user: Any, annotated: bool
) -> None:
    """Every write is checked, and reads stay visible in the excluded list."""
    from fastmcp import Client, FastMCP

    from preloop.services.mcp_tool_discovery import upstream_annotations

    upstream = FastMCP("Record tools")

    def record_operation(record_id: int) -> int:
        """Return the record identifier for the fixture operation."""
        return record_id

    for number in range(300):
        read_only = number % 2 == 0
        upstream.tool(
            name=f"operation_{number}",
            description="Read a record" if read_only else "Update a record",
            annotations={"readOnlyHint": read_only} if annotated else None,
        )(record_operation)

    async def inventory() -> List[Dict[str, Any]]:
        """List the fixture tools over an in-process MCP connection."""
        async with Client(upstream) as connection:
            return [
                {
                    "name": item.name,
                    "description": item.description,
                    "annotations": upstream_annotations(item),
                    "input_schema": item.input_schema,
                }
                for item in await connection.list_tools()
            ]

    server = _server(
        db_session, test_user, tools=asyncio.run(inventory()), model=not annotated
    )

    options = {
        "instruction": "All tools that change data should require approval",
        "paged": True,
    }
    rules = []
    excluded = []
    started = time.monotonic()
    with patch(ASK) as mock:
        while True:
            body = _suggest(client, server, **options)
            assert body["tool_class"] == "writes"
            if annotated:
                assert body["uncertain_tools"] == []
                assert body["excluded_reasons"] == {
                    name: "Marked read-only by the server"
                    for name in body["excluded_tools"]
                }
            rules.extend(body["rules"])
            excluded.extend(body["excluded_tools"])
            if not body["next_tool"]:
                break
            options["start_tool"] = body["next_tool"]
    elapsed = time.monotonic() - started
    print(
        f"300 tools, annotations={annotated}: {elapsed:.3f}s, {mock.call_count} calls"
    )
    assert {r["tool"] for r in rules} == {
        f"operation_{i}" for i in (range(1, 300, 2) if annotated else range(300))
    }
    assert set(excluded) == {
        f"operation_{i}" for i in (range(0, 300, 2) if annotated else [])
    }
    mock.assert_not_called()
    saved = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save", json={"rules": rules}
    )
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["results"]) == (150 if annotated else 300)


def test_bulk_save_rolls_back_new_configs_on_failure(
    client: TestClient,
    db_session: Session,
    test_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed batch leaves no new configs or rules; retrying saves each rule once."""
    from preloop.models.crud import crud_tool_access_rule, crud_tool_configuration

    server = _server(db_session, test_user)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    payload = {
        "rules": [
            {"tool": t["name"], "action": "require_approval"} for t in BILLING_TOOLS
        ]
    }

    def fail_after_staging(db: Session, *, rules: List[Dict[str, Any]]) -> None:
        """Simulate a failure after the first insert in the transaction."""
        db.add(models.ToolAccessRule(**rules[0]))
        db.flush()
        raise ValueError("Fixture batch failure")

    with monkeypatch.context() as context:
        context.setattr(crud_tool_access_rule, "save_batch", fail_after_staging)
        assert client.post(route, json=payload).status_code == 400
    assert not crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
    assert {
        r["status"] for r in client.post(route, json=payload).json()["results"]
    } == {"created"}
    assert {
        r["status"] for r in client.post(route, json=payload).json()["results"]
    } == {"exists"}


def test_disabled_rule_does_not_count_as_an_explicit_access_choice(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Saving a choice creates an active rule even if its old copy is disabled."""
    from preloop.models.crud import crud_tool_access_rule, crud_tool_configuration

    server = _server(db_session, test_user)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    payload = {"rules": [{"tool": "create_refund", "action": "require_approval"}]}
    assert client.post(route, json=payload).status_code == 200
    [config] = crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
    [rule] = crud_tool_access_rule.get_multi_by_config(
        db_session, config_id=config.id, account_id=test_user.account_id
    )
    crud_tool_access_rule.update(db_session, db_obj=rule, obj_in={"is_enabled": False})

    assert client.post(route, json=payload).json()["results"][0]["status"] == "created"
    assert client.post(route, json=payload).json()["results"][0]["status"] == "exists"


def test_ask_for_all_without_hints(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Read back all three unconditional Ask rules from discovery without hints."""
    names = ["read_wiki_structure", "read_wiki_contents", "ask_question"]
    tools = [
        dict(tool, name=name) for tool, name in zip(BILLING_TOOLS, names, strict=False)
    ]
    server = _server(db_session, test_user, tools=tools, model=False)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    rules = [{"tool": name, "action": "require_approval"} for name in names]
    payload = {
        "read_only_preset": True,
        "rules": rules,
        "expected_rules": dict.fromkeys(names),
    }
    rules[0]["action"] = "allow"
    assert client.post(route, json=payload).status_code == 400
    rules[0]["action"] = "require_approval"
    result = client.post(route, json=payload)
    assert result.is_success, result.text
    inventory = client.get("/api/v1/tools/summary")
    assert inventory.is_success, inventory.text
    saved = {
        tool["name"]: [
            rule["action"] for rule in tool["access_rules"] if rule["is_enabled"]
        ]
        for tool in inventory.json()
        if tool["source_id"] == str(server.id)
    }
    assert saved == {name: ["require_approval"] for name in names}


def test_read_only_preset_checks_current_hints_before_saving(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Only explicit reads can run, even if hints changed after preview."""
    from preloop.models.crud import crud_tool_configuration

    tools = copy.deepcopy(BILLING_TOOLS)
    tools[0]["annotations"] = {"readOnlyHint": False}
    tools[2]["annotations"] = {"readOnlyHint": True}
    server = _server(db_session, test_user, tools=tools, model=False)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    rules = [{"tool": tool["name"], "action": "require_approval"} for tool in tools]
    rules[2]["action"] = "allow"
    payload = {
        "read_only_preset": True,
        "rules": rules,
        "expected_rules": {rule["tool"]: None for rule in rules},
    }
    for candidate in rules[:2]:
        candidate["action"] = "allow"
        result = client.post(route, json=payload)
        assert result.status_code == 400
        assert "read-only" in result.json()["detail"]
        assert not crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
        candidate["action"] = "require_approval"

    result = client.post(route, json=payload)
    assert result.is_success, result.text
    assert {r["tool"]: r["action"] for r in result.json()["results"]} == {
        "create_refund": "require_approval",
        "delete_customer": "require_approval",
        "list_invoices": "allow",
    }


@pytest.mark.parametrize(
    "change", ["added", "disabled", "disconnected", "deny", "lost_hint", "stale_rule"]
)
def test_reviewed_read_preset_rechecks_discovery(
    client: TestClient, db_session: Session, test_user: Any, change: str
) -> None:
    """A changed server must not turn a reviewed preset into a partial edit."""
    from preloop.models.crud import (
        crud_mcp_server,
        crud_mcp_tool,
        crud_tool_configuration,
    )
    from preloop.models.schemas.tool_configuration import ToolConfigurationUpdate

    tools = copy.deepcopy(BILLING_TOOLS[:2])
    tools[1]["annotations"] = {"readOnlyHint": change == "lost_hint"}
    server = _server(db_session, test_user, tools=tools, model=False)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    name = tools[0]["name"]
    # Earlier clients can still save a selected subset without the preset.
    action = "deny" if change == "deny" else "allow"
    selected = {"rules": [{"tool": name, "action": action}]}
    assert client.post(route, json=selected).is_success
    [config] = crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
    [rule] = config.access_rules
    payload: dict[str, Any] = {
        "read_only_preset": True,
        "rules": [{"tool": t["name"], "action": "require_approval"} for t in tools],
        "expected_rules": {
            name: {"id": str(rule.id), "action": action},
            tools[1]["name"]: None,
        },
    }
    if change == "added":
        crud_mcp_tool.create(
            db_session,
            obj_in={
                **BILLING_TOOLS[2],
                "mcp_server_id": server.id,
                "discovered_at": "2026-01-02T00:00:00Z",
            },
        )
    elif change == "disabled":
        crud_tool_configuration.update(
            db_session,
            db_obj=config,
            config_in=ToolConfigurationUpdate(is_enabled=False),
        )
    elif change == "disconnected":
        crud_mcp_server.update(db_session, db_obj=server, obj_in={"auth_type": "oauth"})
    elif change == "lost_hint":
        payload["rules"][1]["action"] = "allow"
        tool = crud_mcp_tool.get_by_server_and_name(
            db_session, server.id, tools[1]["name"]
        )
        assert tool is not None
        crud_mcp_tool.update(db_session, db_obj=tool, obj_in={"annotations": {}})
    elif change == "stale_rule":
        payload["expected_rules"][name]["action"] = "require_approval"

    result = client.post(route, json=payload)
    assert result.status_code == 400
    [unchanged] = crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
    assert [r.action for r in unchanged.access_rules] == [action]
    if change == "disabled":
        # The corrected inventory excludes the disabled tool.
        payload["rules"].pop(0)
        del payload["expected_rules"][name]
        assert client.post(route, json=payload).is_success


def test_reviewed_read_preset_preserves_workflow_only_configuration(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A workflow added after review is a conflict even without an access rule."""
    from preloop.models.crud import crud_approval_workflow, crud_tool_configuration
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate

    tools = [{**BILLING_TOOLS[2], "annotations": {"readOnlyHint": True}}]
    server = _server(db_session, test_user, tools=tools, model=False)
    name = tools[0]["name"]
    account_id = str(test_user.account_id)
    workflow = crud_approval_workflow.get_default(db_session, account_id)
    assert workflow is not None
    crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(
            account_id=account_id,
            tool_source="mcp",
            mcp_server_id=str(server.id),
            tool_name=name,
            upstream_name=name,
            approval_workflow_id=workflow.id,
        ),
    )
    result = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={
            "rules": [{"tool": name, "action": "allow"}],
            "expected_rules": {name: None},
            "read_only_preset": True,
        },
    )
    assert result.status_code == 400
    [config] = crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
    assert config.approval_workflow_id == workflow.id
    assert not config.access_rules


def test_hint_check_without_reviewed_rules_keeps_selected_tools(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """The optional hint check alone retains the older selected-tool contract."""
    server = _server(db_session, test_user, model=False)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    selected = [{"tool": BILLING_TOOLS[0]["name"], "action": "require_approval"}]
    result = client.post(route, json={"rules": selected, "read_only_preset": True})
    assert result.is_success, result.text
    assert [row["tool"] for row in result.json()["results"]] == [selected[0]["tool"]]


def test_bulk_edit_checks_reviewed_rules_and_changes_their_action_atomically(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """The selected every-call rules change in place after a consistent preview."""
    from preloop.models.crud import crud_tool_configuration

    server = _server(db_session, test_user)
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    names = ["create_refund", "delete_customer"]
    rules = [{"tool": name, "action": "require_approval"} for name in names]
    assert client.post(route, json={"rules": rules}).is_success

    def snapshot() -> dict[str, list[tuple[str, str]]]:
        """Read the rule identities and actions for each configured tool."""
        db_session.expire_all()
        configs = crud_tool_configuration.get_by_mcp_server(db_session, str(server.id))
        return {
            c.tool_name: [(str(r.id), r.action) for r in c.access_rules]
            for c in configs
        }

    before = snapshot()
    expected = {
        name: {"id": rows[0][0], "action": rows[0][1]} for name, rows in before.items()
    }
    requested = [{"tool": name, "action": "deny"} for name in names]
    changed = {**expected, names[1]: {**expected[names[1]], "action": "allow"}}
    assert (
        client.post(
            route, json={"rules": requested, "expected_rules": changed}
        ).status_code
        == 400
    )
    assert snapshot() == before
    result = client.post(route, json={"rules": requested, "expected_rules": expected})
    assert result.is_success, result.text
    assert [r["status"] for r in result.json()["results"]] == ["updated", "updated"]
    assert snapshot() == {name: [(rows[0][0], "deny")] for name, rows in before.items()}

    # An existing conditional rule cannot be silently replaced or shadowed.
    conditional = {"tool": names[0], "action": "allow", "expression": "args.amount > 0"}
    assert client.post(route, json={"rules": [conditional]}).is_success
    complex_before = snapshot()
    rejected = client.post(
        route,
        json={
            "rules": requested,
            "expected_rules": {
                name: {**v, "action": "deny"} for name, v in expected.items()
            },
        },
    )
    assert rejected.status_code == 400
    assert snapshot() == complex_before


@pytest.mark.parametrize("host", ["mcp.cloudflare.com", "api.example.com"])
def test_execute_presets_save_and_decide_on_the_named_route(
    client: TestClient, db_session: Session, test_user: Any, host: str
) -> None:
    """Preview and save a whole preset, including its explicit allow fallback."""
    schema = {
        "type": "object",
        "required": ["code"],
        "properties": {"code": {"type": "string"}, "truncate": {"type": "boolean"}},
    }
    server = _server(
        db_session,
        test_user,
        url=f"https://{host}/mcp",
        tools=[
            {
                "name": "execute",
                "description": "Execute JavaScript",
                "input_schema": schema,
            },
            {
                "name": "search",
                "description": "Search for API methods",
                "input_schema": schema,
            },
        ],
        model=False,
    )
    server.tool_prefix = "demo"
    db_session.commit()
    with patch(ASK, side_effect=AssertionError("unexpected model call")):
        data = _suggest(client, server)
    assert len(data["code_presets"]) == 3
    for template, expected in zip(
        data["code_presets"],
        [
            ["allow", "require_approval", "require_approval", "require_approval"],
            ["require_approval"] * 4,
            ["allow", "require_approval", "deny", "require_approval"],
        ],
        strict=True,
    ):
        assert template["tool"] == "demo_execute"
        assert [c["matches"][0]["action"] for c in template["checks"]] == expected
    rules = data["code_presets"][2]["rules"]
    assert all(
        r["enable_fetch_inspection"] == (host == "api.example.com") for r in rules
    )
    saved = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save", json={"rules": rules}
    )
    assert saved.status_code == 200, saved.text
    for code, action in [
        ('fetch("/zones")', "allow"),
        ('fetch("/zones", {method:"DELETE"})', "deny"),
        ("fetch(destination, options)", "require_approval"),
    ]:
        outcome = evaluate_policy(
            db_session,
            tool_name="demo_execute",
            tool_args={"code": code},
            account_id=test_user.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            upstream_name="execute",
            record=False,
        )
        assert outcome.action == action


def test_mixed_server_offers_presets_in_place_of_drafted_code_conditions(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    schema = {
        "type": "object",
        "required": ["code"],
        "properties": {"code": {"type": "string"}},
    }
    server = _server(
        db_session,
        test_user,
        tools=[
            *BILLING_TOOLS,
            {"name": "execute", "description": "Run code", "input_schema": schema},
        ],
    )
    answer = """
rules:
  - tool: execute
    expression: 'args.code == "example"'
    action: require_approval
examples:
  - tool: execute
    label: Example
    args: {code: example}
    expected: require_approval
  - tool: execute
    label: Another source
    args: {code: another}
    expected: allow
"""
    with patch(ASK, return_value=answer):
        result = _suggest(client, server)
    assert len(result["code_presets"]) == 3
    assert not result["rules"]
    assert not result["dropped"]
    assert not result["checks"]


@pytest.mark.parametrize("strict", [False, True])
def test_sql_presets(
    client: TestClient, db_session: Session, test_user: Any, strict: bool
) -> None:
    """Save both presets on a prefixed server and evaluate the actual route."""
    schema = {
        "type": "object",
        "required": ["query"],
        "properties": {"query": {"type": "string"}},
    }
    server = _server(
        db_session,
        test_user,
        model=False,
        tools=[
            {"name": name, "description": name, "input_schema": schema}
            for name in ("execute_sql", "search")
        ],
    )
    server.tool_prefix = "demo"
    db_session.commit()
    with patch(ASK, side_effect=AssertionError("unexpected model call")):
        presets = _suggest(client, server)["code_presets"]
    assert len(presets) == 2
    assert presets[0]["name"] == "Read-only queries run, anything else needs approval"
    preset = presets[int(strict)]
    assert preset["tool"] == "demo_execute_sql"
    custom = "require_approval" if strict else "allow"
    assert [c["matches"][0]["action"] for c in preset["checks"]] == [
        "allow",
        custom,
        "require_approval",
        "require_approval",
    ]
    saved = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={"rules": preset["rules"]},
    )
    assert saved.status_code == 200, saved.text
    for sql, action in [
        ("TABLE inventory", "allow"),
        ("SELECT report()", custom),
        ("DELETE FROM inventory", "require_approval"),
        ("???", "require_approval"),
    ]:
        decision = evaluate_policy(
            db_session,
            tool_name="demo_execute_sql",
            tool_args={"query": sql},
            account_id=test_user.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            upstream_name="execute_sql",
            record=False,
            extra_bindings={"sql": {"writes": False, "read_only": True}},
        )
        assert decision.action == action
        if action == "require_approval":
            assert decision.rule_context["sql_profile"] == {"argument": "query"}


def test_read_write_generation_matches_inventory(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """An example-free allow from the model must not grant writes."""
    tools = {
        "support_create_view": {"readOnlyHint": False},
        "support_update_view": {},
        "support_delete_view": {"readOnlyHint": True, "destructiveHint": True},
        "rewards_start_finder_search": {"readOnlyHint": False},
        "rewards_get_campaign": {},
        "support_list_issues": {"readOnlyHint": True},
        "support_lookup": {"destructiveHint": True},
        "support_operation": {},
    }
    server = _server(
        db_session,
        test_user,
        tools=[
            dict(name=name, description="", input_schema={}, annotations=hints)
            for name, hints in tools.items()
        ],
    )
    from preloop.models.crud.tool_configuration import (
        get_or_create_tool_configuration_sync,
    )

    get_or_create_tool_configuration_sync(
        db_session,
        values={
            "account_id": test_user.account_id,
            "tool_source": "mcp",
            "mcp_server_id": server.id,
            "tool_name": "support_create_view",
            "upstream_name": "support_create_view",
            "is_enabled": False,
        },
    )
    prompt = "Allow read-only tools and require approval for writes"
    answer = 'rules: [{tool: support_create_view, action: allow, expression: "true"}]'
    with (
        patch(
            "preloop.services.policy_generation.PolicyGenerationService._complete",
            return_value=answer,
        ),
        patch(ASK, return_value=answer),
    ):
        response = client.post(
            "/api/v1/policies/generate",
            json={"prompt": prompt, "scope_mcp_server_name": server.name},
        )
        suggestions = _suggest(client, server, instruction=prompt)
    assert response.status_code == 200, response.text
    reads = {"support_list_issues"}
    expected = {
        name: "allow" if name in reads else "require_approval" for name in tools
    }
    assert {
        c["tool"]: c["rules"][0]["action"] for c in response.json()["changes"]
    } == expected
    matches = response.json()["tool_matches"]
    assert {m["tool"]: m["action"] for m in matches} == expected
    assert {m["tool"] for m in matches if not m["enabled"]} == {"support_create_view"}
    assert {rule["tool"]: rule["action"] for rule in suggestions["rules"]} == expected
    coverage = _suggest(client, server, instruction="Require approval for all writes")
    assert set(coverage["excluded_tools"]) == reads | {"rewards_get_campaign"}
    assert coverage["uncertain_tools"] == ["support_operation"]


def test_revision_checks_model_selection_and_explicit_allows(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Reject an incorrect read selection, and warn on an intentional write grant."""
    server = _server(db_session, test_user)
    answer = 'rules: [{tool: create_refund, action: allow, expression: "true"}]'
    with patch(ASK, return_value=answer):
        result = _suggest(
            client, server, instruction="Please allow tools that do not change data"
        )
    assert not result["rules"]
    assert "create_refund" in result["message"]
    explicit = _suggest(client, server, instruction="Allow writes")
    assert {rule["tool"] for rule in explicit["rules"]} == {
        "create_refund",
        "delete_customer",
    }
    assert all(rule["write_warning"] for rule in explicit["rules"])
    assert "create_refund" not in (explicit["reads_line"] or "")


def test_read_write_split_uses_only_active_inspectors(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Preview and save class rules on a server with several execution formats."""
    from preloop.models.crud.tool_configuration import (
        get_or_create_tool_configuration_sync,
    )

    def tool(name: str, argument: str) -> dict[str, Any]:
        return {
            "name": name,
            "description": name,
            "input_schema": {
                "type": "object",
                "required": [argument],
                "properties": {argument: {"type": "string"}},
            },
        }

    server = _server(
        db_session,
        test_user,
        url="https://mcp.cloudflare.com/mcp",
        model=False,
        tools=[
            tool("execute", "code"),
            tool("run_code", "script"),
            {**tool("run_script", "source"), "annotations": {"readOnlyHint": True}},
            tool("execute_sql", "query"),
            {**tool("list_invoices", "filter"), "annotations": {"readOnlyHint": True}},
        ],
    )
    server.tool_prefix = "demo"
    get_or_create_tool_configuration_sync(
        db_session,
        values={
            "account_id": test_user.account_id,
            "tool_source": "mcp",
            "mcp_server_id": server.id,
            "tool_name": "demo_run_code",
            "upstream_name": "run_code",
            "custom_config": {"code_inspection": "fetch"},
        },
    )
    db_session.commit()
    with patch(ASK, side_effect=AssertionError("unexpected model call")):
        reads = _suggest(client, server, instruction="Allow reads.")
        assert [rule["tool"] for rule in reads["rules"]] == ["demo_list_invoices"]
        data = _suggest(
            client, server, instruction="Allow reads, require approval for writes."
        )

    rules = data["rules"]
    assert not data["dropped"]
    assert "Keep both rules" in data["origin_line"]
    assert all(r["ticked"] and not r["enable_fetch_inspection"] for r in rules)
    assert len({r["id"] for r in rules}) == len(rules) == 8
    for name in ("demo_execute", "demo_run_code", "demo_execute_sql"):
        pair = [r for r in rules if r["tool"] == name]
        assert [r["action"] for r in pair] == ["require_approval", "allow"]
        assert all(name in r["sentence"] for r in pair)
        checks = [c["matches"][0] for c in data["checks"] if c["tool"] == name]
        assert [m["rule"] for m in checks] == [pair[i]["id"] for i in (1, 0, 0, 0)]
    # The console saves only these fields of each selected suggestion.
    selected = [
        {k: r[k] for k in ("tool", "expression", "action", "description")}
        for r in rules
    ]
    saved = client.post(
        f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save",
        json={"rules": selected},
    )
    assert saved.status_code == 200, saved.text
    for name, args, expected in [
        ("execute", {"code": 'cloudflare.request({path:"/zones"})'}, "allow"),
        ("execute", {"code": "fetch(url, options)"}, "require_approval"),
        ("run_code", {"script": 'fetch("/demo")'}, "allow"),
        ("run_code", {"script": 'fetch("/demo",{method:"POST"})'}, "require_approval"),
        ("run_script", {"source": 'fetch("/demo")'}, "require_approval"),
        ("execute_sql", {"query": "SELECT count(*) FROM orders"}, "allow"),
        ("execute_sql", {"query": "SELECT custom_report()"}, "require_approval"),
        ("list_invoices", {"filter": "all"}, "allow"),
    ]:
        decision = evaluate_policy(
            db_session,
            tool_name=f"demo_{name}",
            tool_args=args,
            account_id=test_user.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            upstream_name=name,
            record=False,
        )
        assert decision.action == expected, name


@pytest.mark.parametrize("bulk", [False, True])
def test_reviewed_script_preset_replaces_only_confirmed_blanket(
    client: TestClient, db_session: Session, test_user: Any, bulk: bool
) -> None:
    """Apply the reviewed choices once and exercise the real policy evaluator."""
    hints = {"docs": False, "search": False, "whoami": True, "execute": None}
    server = _server(
        db_session,
        test_user,
        model=False,
        tools=[
            {
                "name": name,
                "description": name,
                "annotations": {"readOnlyHint": hint}
                if hint is not None
                else {"destructiveHint": True},
                "input_schema": {
                    "type": "object",
                    "required": ["code"],
                    "properties": {"code": {"type": "string"}},
                }
                if name == "execute"
                else {"type": "object", "properties": {}},
            }
            for name, hint in hints.items()
        ],
    )
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    ask = {"tool": "execute", "action": "require_approval"}
    assert client.post(route, json={"rules": [ask]}).is_success
    tools = client.get("/api/v1/tools/summary").json()
    blanket = next(t for t in tools if t["name"] == "execute")["access_rules"][0]
    expected = {"id": blanket["id"], "action": blanket["action"]}
    preset = _suggest(client, server, code_tool="execute")["code_presets"][0]
    payload: dict[str, Any] = {"rules": preset["rules"]}
    if bulk:
        payload["read_only_preset"] = True
        payload["expected_rules"] = {**dict.fromkeys(hints), "execute": expected}
        payload["rules"].extend(
            {"tool": tool, "action": "allow"} for tool in ("docs", "search", "whoami")
        )
        review = payload["preset_review"] = {
            "docs": {"hint": False, "choice": "allow"},
            "search": {"hint": False, "choice": "allow"},
            "whoami": {"hint": True, "choice": "default"},
            "execute": {"hint": None, "choice": "inspect"},
        }
        for stale in (None, True):
            review["docs"]["hint"] = stale
            rejected = client.post(route, json=payload)
            assert rejected.status_code == 400
            assert "read-only hints changed" in rejected.json()["detail"]
        review["docs"]["hint"] = False
        review["docs"]["choice"] = "default"
        assert client.post(route, json=payload).status_code == 400
        review["docs"]["choice"] = "allow"
        malformed = copy.deepcopy(payload)
        malformed["rules"][0]["expression"] = "code.read_only"
        assert client.post(route, json=malformed).status_code == 400
        missing = copy.deepcopy(payload)
        del missing["preset_review"]["search"]
        assert client.post(route, json=missing).status_code == 400
    rejected = client.post(route, json=payload)
    assert rejected.status_code == 409, rejected.text
    removal = rejected.json()["detail"]["remove_every_call"]
    assert removal == {"execute": [expected]}
    payload["remove_every_call"] = {"execute": [{**expected, "action": "allow"}]}
    assert client.post(route, json=payload).status_code == 409
    payload["remove_every_call"] = removal
    saved = client.post(route, json=payload)
    assert saved.is_success, saved.text
    assert preset["name"] == "Inspect scripts on this tool"
    for tool, args, action in [
        ("execute", {"code": 'fetch("/items")'}, "allow"),
        ("execute", {"code": 'fetch("/items", {method:"DELETE"})'}, "require_approval"),
        ("execute", {"code": "fetch(destination, options)"}, "require_approval"),
        ("execute", {"code": 'fetch("/items")' + " " * 8192}, "allow"),
        ("execute", {"code": 'fetch("/items")' + " " * 262144}, "require_approval"),
        *((name, {}, "allow") for name in ("docs", "search", "whoami") if bulk),
    ]:
        outcome = evaluate_policy(
            db_session,
            tool_name=tool,
            tool_args=args,
            account_id=test_user.account_id,
            tool_source="mcp",
            mcp_server_id=server.id,
            upstream_name=tool,
            record=False,
        )
        assert outcome.action == action

    if bulk:
        # Review again and change a lookup without replacing the executor.
        inventory = client.get("/api/v1/tools/summary").json()
        prior = {t["name"]: t["access_rules"] for t in inventory if t["name"] in hints}
        reviewed = {
            name: [{"id": row["id"], "action": row["action"]} for row in rows]
            for name, rows in prior.items()
        }
        pair = reviewed["execute"]
        del payload["remove_every_call"]
        payload["expected_rules"] = {
            name: rows if name == "execute" else rows[0]
            for name, rows in reviewed.items()
        }
        for step in payload["rules"]:
            if step["tool"] == "execute":
                step["enable_fetch_inspection"] = False
            if step["tool"] == "search":
                step["action"] = "require_approval"
        payload["preset_review"]["search"]["choice"] = "default"
        for stale_pair in (list(reversed(pair)), [pair[0], pair[0]]):
            payload["expected_rules"]["execute"] = stale_pair
            assert client.post(route, json=payload).status_code == 400
        payload["expected_rules"]["execute"] = pair
        repeated = client.post(route, json=payload)
        assert repeated.is_success, repeated.text
        rows = client.get("/api/v1/tools/summary").json()
        after = {t["name"]: t["access_rules"] for t in rows}
        assert after["execute"] == prior["execute"]
        assert after["search"][0]["action"] == "require_approval"


def test_script_ask_preset_cannot_hide_behind_an_allow(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """An explicit ask for every script must replace a preceding allow."""
    server = _server(
        db_session,
        test_user,
        model=False,
        tools=[
            {
                "name": "execute",
                "description": "Run a script",
                "input_schema": {
                    "type": "object",
                    "required": ["code"],
                    "properties": {"code": {"type": "string"}},
                },
            }
        ],
    )
    route = f"/api/v1/mcp-servers/{server.id}/rule-suggestions/save"
    assert client.post(
        route, json={"rules": [{"tool": "execute", "action": "allow"}]}
    ).is_success
    ask = _suggest(client, server, code_tool="execute")["code_presets"][1]
    result = client.post(route, json={"rules": ask["rules"]})
    assert result.status_code == 409
    removal = result.json()["detail"]["remove_every_call"]
    assert client.post(
        route, json={"rules": ask["rules"], "remove_every_call": removal}
    ).is_success
    outcome = evaluate_policy(
        db_session,
        tool_name="execute",
        tool_args={"code": 'fetch("/items")'},
        account_id=test_user.account_id,
        tool_source="mcp",
        mcp_server_id=server.id,
        upstream_name="execute",
        record=False,
    )
    assert outcome.action == "require_approval"

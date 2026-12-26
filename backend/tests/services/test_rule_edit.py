"""The rule author makes minimal edits and never drops unrelated rules.

Every test starts from the three Stripe starter rules as shipped (refunds
need approval, live-mode writes need approval, reads run) and drives the
service with a fake model that answers the way real models were seen to
answer, including the wrong ways.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest
import yaml
from pytest_mock import MockerFixture

from preloop.services.mcp_catalog import get_catalog_server
from preloop.services.policy.schema import PolicyDocument, ToolCondition
from preloop.services.policy_generation import (
    PolicyGenerationError,
    PolicyGenerationService,
    PolicyNotExpressibleError,
)
from preloop.services.rule_edit import (
    EditScope,
    RuleEditError,
    check_unrelated_kept,
    edit_scope,
)
from tests.services.test_policy_references import stripe_inventory

STRIPE = get_catalog_server("stripe")
assert STRIPE is not None
REFUNDS = STRIPE.hint("refunds").condition()  # type: ignore[union-attr]
LIVE = STRIPE.hint("live_writes").condition()  # type: ignore[union-attr]
CANCEL = STRIPE.hint("subscription cancellation").condition()  # type: ignore[union-attr]
OVER_50 = (
    f"{REFUNDS} && (!has(args.parameters) || !has(args.parameters.amount) "
    "|| args.parameters.amount > 5000)"
)

FIFTY = "refunds over 50 dollars need approval, smaller ones are fine"


def starter_policy() -> PolicyDocument:
    """The account after adding Stripe with the three starter rules ticked."""
    return PolicyDocument(
        **yaml.safe_load(
            f"""
version: "1.0"
metadata:
  name: current
approval_workflows:
  - name: Default Approval Route
    timeout_seconds: 300
    is_default: true
tools:
  - name: stripe_api_write
    source: stripe
    conditions:
      - expression: '{REFUNDS}'
        action: require_approval
        description: Refunds need approval
      - expression: '{LIVE}'
        action: require_approval
        description: Any live-mode write needs approval
  - name: stripe_api_read
    source: stripe
    conditions:
      - expression: 'true'
        action: allow
        description: Reads run without approval
  - name: Bash
    source: agent
    conditions:
      - expression: "args.command.contains('api.stripe.com')"
        action: deny
"""
        )
    )


def answer(
    rules: List[Dict[str, Any]], expected: Optional[Dict[str, str]] = None
) -> str:
    """A scoped answer from the fake model."""
    body: Dict[str, Any] = {"rules": rules}
    if expected:
        body["expected"] = expected
    return yaml.safe_dump(body, sort_keys=False)


def rule(
    expression: str, action: str = "require_approval", **extra: Any
) -> Dict[str, Any]:
    return {
        "tool": "stripe_api_write",
        "expression": expression,
        "action": action,
        **extra,
    }


def generate(
    prompt: str, answers: List[str], current: Optional[PolicyDocument] = None
) -> tuple[Dict[str, Any], MagicMock]:
    service = PolicyGenerationService(MagicMock(), str(uuid.uuid4()))
    service._inventory = stripe_inventory()
    with (
        patch.object(service, "_resolve_model", return_value=MagicMock()),
        patch.object(
            service, "_current_policy", return_value=current or starter_policy()
        ),
        patch.object(service, "_complete", side_effect=answers) as complete,
    ):
        result = service.generate_from_prompt(prompt)
    return result, complete


def conditions(result: Dict[str, Any], tool: str) -> List[tuple[str, str]]:
    document = PolicyDocument(**yaml.safe_load(result["yaml"]))
    [entry] = [t for t in document.tools or [] if t.name == tool]
    return [(c.expression, str(c.action)) for c in entry.conditions or []]


def outcomes(result: Dict[str, Any]) -> Dict[str, str]:
    return {c["label"]: c["outcome"] for c in result["checks"]}


GOOD_FIFTY = answer(
    [rule(OVER_50, description="Refunds over 50.00 need approval")],
    {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
)


# ---------------------------------------------------------------------------
# Which rules a request concerns
# ---------------------------------------------------------------------------


class TestScope:
    def test_refund_request_concerns_only_the_refund_rule(self) -> None:
        scope = edit_scope(FIFTY, starter_policy(), stripe_inventory())
        assert scope is not None
        assert scope.tools == [("stripe", "stripe_api_write")]
        assert scope.concerned == {("stripe", "stripe_api_write"): [0]}
        assert [h.intent for h in scope.hints] == ["refunds"]

    def test_broad_request_concerns_every_rule_of_the_server(self) -> None:
        scope = edit_scope(
            "let agents read anything from Stripe but ask me before they "
            "change anything",
            starter_policy(),
            stripe_inventory(),
        )
        assert scope is not None and scope.broad
        assert scope.concerned[("stripe", "stripe_api_write")] == [0, 1]
        assert scope.concerned[("stripe", "stripe_api_read")] == [0]
        # Native tools are never handed to the model.
        assert all(source == "stripe" for source, _ in scope.tools)

    def test_request_without_a_known_server_uses_the_document_author(self) -> None:
        assert edit_scope("block rm -rf", starter_policy(), stripe_inventory()) is None

    def test_model_sees_only_the_concerned_rule_as_editable(self) -> None:
        _, complete = generate(FIFTY, [GOOD_FIFTY])
        system = complete.call_args.args[1][0]["content"]
        concerned = system.split("--- RULES THIS REQUEST CONCERNS ---")[1].split(
            "--- END RULES THIS REQUEST CONCERNS ---"
        )[0]
        assert "Refunds need approval" in concerned
        assert "livemode" not in concerned
        assert "a $5.00 refund" in system


# ---------------------------------------------------------------------------
# Failure shapes seen with real models
# ---------------------------------------------------------------------------


class TestFiftyDollarSentence:
    @pytest.mark.parametrize(
        ("operator", "boundary"), [("<", "allow"), ("<=", "require_approval")]
    )
    def test_given_amount_below_threshold_can_exclude_full_refunds(
        self, operator: str, boundary: str
    ) -> None:
        expression = (
            f"{REFUNDS} && (has(args.parameters) && has(args.parameters.amount) "
            f"&& args.parameters.amount {operator} 5000)"
        )
        limit = "under" if operator == "<" else "of at most"
        result, complete = generate(
            f"refunds {limit} 50 dollars need approval", [answer([rule(expression)])]
        )
        assert complete.call_count == 1
        by_example = outcomes(result)
        assert by_example["refund with no amount (full refund)"] == "allow"
        assert by_example["a $5.00 refund"] == "require_approval"
        assert by_example["a $50.00 refund"] == boundary
        assert by_example["an $80.00 refund"] == "allow"

    def test_missing_amount_waits_even_when_the_model_omits_the_example(self) -> None:
        unsafe = answer([rule(f"{REFUNDS} && args.parameters.amount > 5000")])
        guarded = answer([rule(OVER_50)])
        result, complete = generate(FIFTY, [unsafe, guarded])
        assert complete.call_count == 2
        assert "full refund" in complete.call_args.args[1][-1]["content"]
        assert outcomes(result)["refund with no amount (full refund)"] == (
            "require_approval"
        )
        assert outcomes(result)["a $50.00 refund"] == "allow"

    def test_correct_answer_narrows_the_existing_rule(self) -> None:
        result, _ = generate(FIFTY, [GOOD_FIFTY])
        assert conditions(result, "stripe_api_write") == [
            (OVER_50, "require_approval"),
            (LIVE, "require_approval"),
        ]
        [change] = result["changes"]
        assert change["sentences"][0] == (
            "Changes: refunds up to 50.00 no longer need approval."
        )
        assert result["unchanged_elsewhere"] is True
        assert result["already"] is None
        assert outcomes(result) == {
            "a $5.00 refund": "allow",
            "a $50.00 refund": "allow",
            "an $80.00 refund": "require_approval",
            "refund with no amount (full refund)": "require_approval",
            "a live-mode write": "require_approval",
            "a $5.00 live-mode refund": "require_approval",
            "a $100.00 payout": "allow",
            "a subscription cancellation": "allow",
            "a read": "allow",
        }

    def test_checks_list_the_calls_the_request_is_about_first(self) -> None:
        """A refund rule is shown refunds before the calls it leaves alone."""
        result, _ = generate(FIFTY, [GOOD_FIFTY])
        labels = [check["label"] for check in result["checks"]]
        refunds = [label for label in labels if "refund" in label]
        assert labels[: len(refunds)] == refunds
        assert labels.index("a read") > labels.index("an $80.00 refund")

    def test_live_mode_rule_survives_an_answer_that_leaves_it_out(self) -> None:
        """8 of 8 real runs dropped it; the model is never asked for it now."""
        result, _ = generate(FIFTY, [GOOD_FIFTY])
        assert (LIVE, "require_approval") in conditions(result, "stripe_api_write")
        assert conditions(result, "stripe_api_read") == [("true", "allow")]
        assert conditions(result, "Bash") == [
            ("args.command.contains('api.stripe.com')", "deny")
        ]

    def test_keeping_the_old_rule_and_adding_an_over_50_rule_is_retried(
        self,
    ) -> None:
        """3 of 5 real runs did this: small refunds still waited."""
        both = answer(
            [rule(REFUNDS), rule(OVER_50)],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        result, complete = generate(FIFTY, [both, GOOD_FIFTY])
        assert complete.call_count == 2
        feedback = complete.call_args.args[1][-1]["content"]
        assert '"a $5.00 refund" would require_approval, not allow' in feedback
        assert outcomes(result)["a $5.00 refund"] == "allow"

    def test_keeping_the_old_rule_twice_is_never_shown(self) -> None:
        both = answer(
            [rule(REFUNDS), rule(OVER_50)],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        with pytest.raises(PolicyGenerationError, match="did not hold up"):
            generate(FIFTY, [both, both])

    def test_rewriting_the_live_mode_rule_is_repaired(self) -> None:
        rewritten = answer(
            [rule(OVER_50), rule(LIVE, "allow")],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        result, _ = generate(FIFTY, [rewritten])
        assert conditions(result, "stripe_api_write") == [
            (OVER_50, "require_approval"),
            (LIVE, "require_approval"),
        ]
        assert len(result["repairs"]) == 1
        assert "livemode" in result["repairs"][0]

    def test_repeating_an_unrelated_rule_does_not_duplicate_it(self) -> None:
        repeated = answer(
            [rule(OVER_50), rule(LIVE)],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        result, _ = generate(FIFTY, [repeated])
        assert (
            conditions(result, "stripe_api_write").count((LIVE, "require_approval"))
            == 1
        )
        assert result["repairs"] == []

    def test_allow_rule_for_small_refunds_keeps_the_meaning(self) -> None:
        explicit = answer(
            [rule(OVER_50), rule(REFUNDS, "allow")],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        result, _ = generate(FIFTY, [explicit])
        assert outcomes(result)["an $80.00 refund"] == "require_approval"
        assert outcomes(result)["a $5.00 refund"] == "allow"

    def test_too_broad_rule_that_changes_an_unrelated_call_is_rejected(
        self,
    ) -> None:
        broad = answer([rule("true", "deny")], {"a $5.00 refund": "deny"})
        with pytest.raises(PolicyGenerationError, match="a live-mode write"):
            generate("refunds need to be blocked", [broad, broad])


class TestSequence:
    """The acceptance sequence, on one account, with a correct fake model."""

    def test_widening_back_to_all_refunds_says_so(self) -> None:
        first, _ = generate(FIFTY, [GOOD_FIFTY])
        current = PolicyDocument(**yaml.safe_load(first["yaml"]))
        result, _ = generate(
            "any refunds on stripe should require human approval",
            [answer([rule(REFUNDS)], {"a $5.00 refund": "require_approval"})],
            current,
        )
        [change] = result["changes"]
        assert change["sentences"][0] == (
            "Changes: refunds up to 50.00 now need approval too; the rule "
            "covers every amount."
        )
        assert (LIVE, "require_approval") in conditions(result, "stripe_api_write")
        assert outcomes(result)["a $5.00 refund"] == "require_approval"

    def test_asking_for_a_rule_that_exists_offers_nothing_to_save(self) -> None:
        result, _ = generate(
            "any refunds on stripe should require human approval",
            [answer([rule(REFUNDS)])],
        )
        assert result["changes"] == []
        assert result["already"] == [
            "When any agent calls stripe stripe_api_write for a refund: ask for "
            "approval using Default Approval Route."
        ]

    def test_blocking_cancellations_goes_before_the_live_mode_approval(
        self,
    ) -> None:
        result, _ = generate(
            "nobody may cancel subscriptions",
            [answer([rule(CANCEL, "deny", description="No cancellations")])],
        )
        assert conditions(result, "stripe_api_write")[0] == (CANCEL, "deny")
        assert result["changes"][0]["sentences"] == [
            "When any agent calls stripe stripe_api_write for a subscription "
            "cancellation: block the call."
        ]
        assert outcomes(result)["a live-mode write"] == "require_approval"

    def test_broad_request_says_which_rules_it_replaces(self) -> None:
        result, _ = generate(
            "let agents read anything from Stripe but ask me before they "
            "change anything",
            [
                answer(
                    [
                        rule("true"),
                        {
                            "tool": "stripe_api_read",
                            "expression": "true",
                            "action": "allow",
                        },
                    ],
                    {
                        "a $5.00 refund": "require_approval",
                        "an $80.00 refund": "require_approval",
                        "a live-mode write": "require_approval",
                        "a read": "allow",
                    },
                )
            ],
        )
        [write] = [c for c in result["changes"] if c["tool"] == "stripe_api_write"]
        replaced = [s for s in write["sentences"] if s.startswith("Replaces: ")]
        assert len(replaced) == 2
        assert "for a refund" in replaced[0]
        assert "for a live-mode write" in replaced[1]
        # The read rule did not change, so it is not listed.
        assert [c["tool"] for c in result["changes"]] == ["stripe_api_write"]
        assert conditions(result, "Bash")

    def test_broad_request_does_not_lift_a_block(self) -> None:
        current = starter_policy()
        current.tools[0].conditions.insert(  # type: ignore[index, union-attr]
            0, ToolCondition(expression=CANCEL, action="deny")
        )
        result, complete = generate(
            "let agents read anything from Stripe but ask me before they "
            "change anything",
            [answer([rule("true")], {"a live-mode write": "require_approval"})],
            current,
        )
        system = complete.call_args.args[1][0]["content"]
        concerned = system.split("--- RULES THIS REQUEST CONCERNS ---")[1].split(
            "--- END"
        )[0]
        assert "DeleteSubscriptions" not in concerned
        assert conditions(result, "stripe_api_write") == [
            (CANCEL, "deny"),
            ("true", "require_approval"),
        ]

    def test_request_a_rule_cannot_check(self) -> None:
        with pytest.raises(PolicyNotExpressibleError):
            generate(
                "only allow stripe refunds on tuesdays",
                ["UNSUPPORTED: the weekday"],
            )


class TestDifferenceCheck:
    def test_a_dropped_unrelated_rule_is_caught(self) -> None:
        current = starter_policy()
        scope = edit_scope(FIFTY, current, stripe_inventory())
        assert scope is not None
        broken = current.model_copy(deep=True)
        write = broken.tools[0]  # type: ignore[index]
        write.conditions = [
            ToolCondition(expression=OVER_50, action="require_approval")
        ]
        with pytest.raises(RuleEditError, match="livemode"):
            check_unrelated_kept(current, broken, scope)

    def test_a_changed_out_of_scope_tool_is_caught(self) -> None:
        current = starter_policy()
        scope = EditScope(server=None, tools=[("stripe", "stripe_api_write")])
        broken = current.model_copy(deep=True)
        broken.tools[2].conditions = None  # type: ignore[index]
        with pytest.raises(RuleEditError, match="Bash"):
            check_unrelated_kept(current, broken, scope)

    def test_settings_outside_tools_must_not_change(self) -> None:
        current = starter_policy()
        scope = EditScope(server=None)
        broken = current.model_copy(deep=True)
        broken.approval_workflows = None
        with pytest.raises(RuleEditError, match="outside tool rules"):
            check_unrelated_kept(current, broken, scope)


# ---------------------------------------------------------------------------
# Plain words outside the edit itself
# ---------------------------------------------------------------------------


class TestWords:
    def test_native_tool_rule_reads_as_a_sentence(self) -> None:
        from preloop.services.policy_references import describe_rule

        sentence = describe_rule(
            server_label="agent",
            tool_name="Bash",
            condition=ToolCondition(
                expression="args.command.contains('api.stripe.com')", action="deny"
            ),
            workflow=None,
        )
        assert sentence == (
            "When an agent runs a shell command that contains api.stripe.com: block it."
        )
        assert "args." not in sentence

    def test_native_condition_without_words_points_to_the_exact_rule(self) -> None:
        from preloop.services.policy_references import describe_rule

        sentence = describe_rule(
            server_label="builtin",
            tool_name="Read",
            condition=ToolCondition(
                expression="args.file_path.size() > 3 || args.x == 1",
                action="require_approval",
            ),
            workflow="Default Approval Route",
        )
        assert sentence == (
            "When an agent reads a file that matches the condition under Exact "
            "rule: ask for approval using Default Approval Route."
        )

    def test_approval_ask_states_the_amount_in_both_units(self) -> None:
        from preloop.services.approval_summary import fallback_approval_summary

        ask = fallback_approval_summary(
            "stripe_api_write",
            {
                "stripe_api_operation_id": "PostRefunds",
                "parameters": {"amount": 8000, "payment_intent": "pi_example"},
            },
        )
        # The operation is named in words, not as an operation id.
        assert ask == (
            "Allow a refund on Stripe: amount 80.00 (sent as 8000 cents), "
            "payment_intent=pi_example?"
        )

    def test_action_phrase_reads_equals_hints_after_named_operations(
        self,
    ) -> None:
        from preloop.services.mcp_catalog import action_phrase

        assert action_phrase(
            "stripe_api_write",
            {"stripe_api_operation_id": "PostCustomers", "livemode": True},
        ) == ("livemode", "a live-mode write", "Stripe")
        # A live refund is named by its operation, not by the mode.
        assert action_phrase(
            "stripe_api_write",
            {"stripe_api_operation_id": "PostRefunds", "livemode": True},
        ) == ("stripe_api_operation_id", "a refund", "Stripe")
        assert (
            action_phrase(
                "stripe_api_write",
                {"stripe_api_operation_id": "PostCustomers", "livemode": 1},
            )
            is None
        )

    def test_approval_ask_without_a_known_operation_keeps_the_tool_name(
        self,
    ) -> None:
        from preloop.services.approval_summary import fallback_approval_summary

        ask = fallback_approval_summary(
            "stripe_api_write",
            {
                "stripe_api_operation_id": "PostCustomers",
                "parameters": {"amount": 8000},
            },
        )
        assert ask.startswith(
            "Allow stripe_api_write with amount 80.00 (sent as 8000 cents)"
        )
        assert "stripe_api_operation_id=PostCustomers" in ask

    def test_amounts_on_a_prefixed_tool(self) -> None:
        from preloop.services.mcp_catalog import amount_phrases

        assert amount_phrases(
            "pay_stripe_api_write", {"parameters": {"amount": 500}}
        ) == [("parameters.amount", "amount 5.00 (sent as 500 cents)")]
        assert amount_phrases("stripe_api_write", {"parameters": {}}) == []
        assert amount_phrases("other_tool", {"parameters": {"amount": 1}}) == []


class TestExport:
    def test_a_rule_without_a_condition_survives_export(
        self, mocker: MockerFixture
    ) -> None:
        """Saving a whole document used to delete "Reads run without approval"."""
        from preloop.services.policy import export_current_policy
        from tests.services.test_policy_export_tolerates_stored_rows import (
            _patch_store,
            _tool_config,
        )

        _patch_store(mocker)
        config = _tool_config(tool_name="stripe_api_read", justification_mode=None)
        config.access_rules[0].condition_expression = None
        config.access_rules[0].action = "allow"
        config.access_rules[0].description = "Reads run without approval"
        mocker.patch(
            "preloop.models.crud.crud_tool_configuration.get_multi_by_account",
            return_value=[config],
        )
        policy = export_current_policy(MagicMock(), str(uuid.uuid4()))
        [tool] = policy.tools or []
        [condition] = tool.conditions or []
        assert (condition.expression, str(condition.action)) == ("true", "allow")
        assert condition.approval_behavior is None


# ---------------------------------------------------------------------------
# Review findings on #2675
# ---------------------------------------------------------------------------


BROAD = "let agents read anything from Stripe but ask me before they change anything"


class TestReviewFindings:
    def test_broad_replacement_never_gets_ahead_of_a_block(self) -> None:
        """A block that is not the first rule still wins after a broad edit."""
        current = starter_policy()
        current.tools[0].conditions.append(  # type: ignore[index, union-attr]
            ToolCondition(expression=CANCEL, action="deny")
        )
        result, _ = generate(
            BROAD,
            [answer([rule("true")], {"a live-mode write": "require_approval"})],
            current,
        )
        assert conditions(result, "stripe_api_write") == [
            (CANCEL, "deny"),
            ("true", "require_approval"),
        ]

    def test_difference_check_rejects_a_rule_ahead_of_a_kept_block(self) -> None:
        current = starter_policy()
        current.tools[0].conditions.append(  # type: ignore[index, union-attr]
            ToolCondition(expression=CANCEL, action="deny")
        )
        scope = edit_scope(BROAD, current, stripe_inventory())
        assert scope is not None
        broken = current.model_copy(deep=True)
        broken.tools[0].conditions = [  # type: ignore[index]
            ToolCondition(expression="true", action="allow"),
            ToolCondition(expression=CANCEL, action="deny"),
        ]
        with pytest.raises(RuleEditError, match="ahead of the stricter rule"):
            check_unrelated_kept(current, broken, scope)

    def test_allow_for_small_refunds_never_skips_the_live_mode_approval(
        self,
    ) -> None:
        """A 5.00 live-mode refund still waits: the allow goes after LIVE."""
        explicit = answer(
            [rule(OVER_50), rule(REFUNDS, "allow")],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        result, _ = generate(FIFTY, [explicit])
        assert conditions(result, "stripe_api_write") == [
            (LIVE, "require_approval"),
            (OVER_50, "require_approval"),
            (REFUNDS, "allow"),
        ]
        assert outcomes(result)["a $5.00 live-mode refund"] == "require_approval"

    def test_difference_check_rejects_a_rule_ahead_of_a_stricter_kept_rule(
        self,
    ) -> None:
        current = starter_policy()
        scope = edit_scope(FIFTY, current, stripe_inventory())
        assert scope is not None
        broken = current.model_copy(deep=True)
        broken.tools[0].conditions = [  # type: ignore[index]
            ToolCondition(expression=OVER_50, action="require_approval"),
            ToolCondition(expression=REFUNDS, action="allow"),
            ToolCondition(expression=LIVE, action="require_approval"),
        ]
        with pytest.raises(RuleEditError, match="stricter rule"):
            check_unrelated_kept(current, broken, scope)

    @pytest.mark.parametrize(
        "prompt",
        [
            "block any shell command that calls api.stripe.com",
            "redact PII in model requests about stripe customers",
            "deny unknown tools by default on stripe",
        ],
    )
    def test_requests_not_about_mcp_calls_use_the_document_author(
        self, prompt: str
    ) -> None:
        assert edit_scope(prompt, starter_policy(), stripe_inventory()) is None

    def test_a_host_name_is_not_the_server_name(self) -> None:
        assert (
            edit_scope(
                "anything going to api.stripe.com needs a look",
                starter_policy(),
                stripe_inventory(),
            )
            is None
        )

    def test_new_tool_entry_keeps_the_servers_real_name(self) -> None:
        inventory = stripe_inventory()
        server = inventory.servers.pop("stripe")
        server.name = "Stripe"
        inventory.servers["Stripe"] = server
        service = PolicyGenerationService(MagicMock(), str(uuid.uuid4()))
        service._inventory = inventory
        current = PolicyDocument(
            **yaml.safe_load('version: "1.0"\nmetadata:\n  name: empty\n')
        )
        with (
            patch.object(service, "_resolve_model", return_value=MagicMock()),
            patch.object(service, "_current_policy", return_value=current),
            patch.object(
                service, "_complete", return_value=answer([rule(CANCEL, "deny")])
            ),
        ):
            result = service.generate_from_prompt("nobody may cancel subscriptions")
        [tool] = PolicyDocument(**yaml.safe_load(result["yaml"])).tools or []
        assert tool.source == "Stripe"

    def test_rules_for_a_real_tool_outside_the_scope_are_sent_back(self) -> None:
        stray = answer(
            [
                rule(OVER_50),
                {"tool": "stripe_api_read", "expression": "true", "action": "deny"},
            ],
            {"a $5.00 refund": "allow", "an $80.00 refund": "require_approval"},
        )
        result, complete = generate(FIFTY, [stray, GOOD_FIFTY])
        assert complete.call_count == 2
        assert "stripe_api_read" in complete.call_args.args[1][-1]["content"]
        assert conditions(result, "stripe_api_read") == [("true", "allow")]
        with pytest.raises(PolicyGenerationError, match="Only change the tools"):
            generate(FIFTY, [stray, stray])

    def test_expected_outcomes_for_unrelated_calls_are_ignored(self) -> None:
        """Declaring the changed outcome does not let a too-broad rule pass."""
        broad = answer(
            [rule("true", "deny")],
            {"a $5.00 refund": "deny", "a live-mode write": "deny", "a read": "allow"},
        )
        with pytest.raises(PolicyGenerationError, match="a live-mode write"):
            generate("refunds need to be blocked", [broad, broad])


class TestUnsupportedActions:
    @pytest.mark.parametrize("action", ["notify", "redact"])
    def test_an_unsupported_action_is_sent_back_not_a_server_error(
        self, action: str
    ) -> None:
        odd = answer([rule(CANCEL, action)])
        result, complete = generate(
            "nobody may cancel subscriptions",
            [odd, answer([rule(CANCEL, "deny")])],
        )
        assert complete.call_count == 2
        assert (
            "must be allow, require_approval or deny"
            in (complete.call_args.args[1][-1]["content"])
        )
        assert conditions(result, "stripe_api_write")[0] == (CANCEL, "deny")
        with pytest.raises(PolicyGenerationError, match="must be allow"):
            generate("nobody may cancel subscriptions", [odd, odd])


@pytest.mark.parametrize(
    "host,name,argument,setting,test,read,unknown",
    [
        (
            "mcp.cloudflare.com",
            "execute",
            "code",
            None,
            "code.read_only",
            'cloudflare.request({method:"GET",path:"/zones"})',
            'cloudflare.request({method:options.method,path:"/zones"})',
        ),
        (
            "generic.example",
            "run_code",
            "script",
            "fetch",
            "code.read_only",
            'fetch("/zones")',
            'fetch("/zones", {method:"POST"})',
        ),
        (
            "sql.example",
            "execute_sql",
            "query",
            None,
            "sql.strict_read_only",
            "SELECT count(*) FROM orders",
            "SELECT custom_report()",
        ),
    ],
)
def test_candidate_replay_uses_route_inspection(
    host: str,
    name: str,
    argument: str,
    setting: str | None,
    test: str,
    read: str,
    unknown: str,
) -> None:
    """The preview inspects the route behind a prefix and ignores fake bindings."""
    from preloop.services.mcp_catalog import CatalogExample, CatalogServer
    from preloop.services.policy_references import (
        InventoryServer,
        InventoryTool,
        ToolInventory,
    )
    from preloop.services.rule_edit import _decide, run_examples

    exposed = f"edge_{name}"
    catalog = CatalogServer(
        id="demo",
        name="Demo",
        url=f"https://{host}/mcp",
        description="Demo",
        docs_url="https://example.com",
        examples=[
            CatalogExample(label="read", tool=name, args={argument: read}),
            CatalogExample(
                label="uncertain",
                tool=name,
                args={
                    argument: unknown,
                    "_bindings": {
                        test.split(".")[0]: {
                            "read_only": True,
                            "strict_read_only": True,
                        }
                    },
                },
            ),
        ],
    )
    tool = InventoryTool(
        exposed,
        name,
        "",
        {
            "type": "object",
            "properties": {argument: {"type": "string"}},
            "required": [argument],
        },
        inspection_setting=setting,
    )
    server = InventoryServer("Demo", catalog.url, "edge", catalog, {exposed: tool})
    inventory = ToolInventory(servers={"Demo": server})
    key = ("demo", exposed)
    current = PolicyDocument.model_validate({"metadata": {"name": "Demo"}})
    candidate = PolicyDocument.model_validate(
        {
            "metadata": {"name": "Demo"},
            "tools": [
                {
                    "name": exposed,
                    "source": "Demo",
                    "conditions": [
                        {"expression": f"!({test})", "action": "require_approval"},
                        {"expression": test, "action": "allow"},
                    ],
                }
            ],
        }
    )
    args = catalog.examples[0].args
    assert _decide(candidate, key, args) == "require_approval"
    assert _decide(candidate, key, args, inventory) == "allow"
    scope = EditScope(server=server, tools=[key], broad=True)
    checks = run_examples(
        current, candidate, scope, {"read": "allow", "uncertain": "require_approval"}
    )
    assert [c.after for c in checks] == ["allow", "require_approval"]
    assert all(c.ok for c in checks)
    if setting:
        tool.inspection_setting = None
        assert _decide(candidate, key, args, inventory) == "require_approval"
        assert candidate.tools
        candidate.tools[0].custom_config = {"code_inspection": "fetch"}
        assert _decide(candidate, key, args, inventory) == "allow"

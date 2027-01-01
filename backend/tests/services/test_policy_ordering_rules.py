"""Ordering rules on values that cannot be read as the kind the rule needs."""

import time
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from preloop.services import policy_evaluator
from preloop.services.approval_rule_context import SOURCE_RULE_EVALUATION_ERROR
from preloop.services.policy_evaluator import (
    PolicyDecision,
    _evaluate_loaded_access_rules,
    _evaluate_rule_candidates,
    _evaluate_rule_condition,
    _mask_quotes,
    evaluate_cel_expression,
    evaluate_condition_against_bindings,
    evaluate_simple_expression,
    is_simple_expression,
)

UNREADABLE = ["1,000,000", "$1000000", "abc", "", "nan", [1000000], {"value": 1}, True]
OPERATORS = [">", ">=", "<", "<="]
REASON = "The amount could not be read as a number"


def _rule(expression: str, *, action: str, kind: str = "simple") -> Any:
    rule = MagicMock()
    rule.id = uuid4()
    rule.action = action
    rule.condition_expression = expression
    rule.condition_type = kind
    rule.priority = 0
    rule.approval_workflow_id = None
    rule.approval_behavior = None
    rule.description = None
    rule.is_enabled = True
    return rule


def _decide(rule: Any, args: dict[str, Any], *, scoped: bool) -> PolicyDecision:
    shared: dict[str, Any] = dict(
        rules=[rule],
        tool_name="pay",
        tool_args=args,
        context={},
        account_id=uuid4(),
        user_id=None,
        execution_id=None,
        record=False,
    )
    if scoped:
        decision = _evaluate_rule_candidates(**shared)
        assert decision is not None
        return decision
    config = MagicMock(id=uuid4(), approval_workflow_id=None)
    return _evaluate_loaded_access_rules(tool_config=config, **shared)


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("action", ["deny", "require_approval", "allow"])
@pytest.mark.parametrize("value", UNREADABLE)
def test_unreadable_amount_asks_a_person(value: Any, action: str, scoped: bool) -> None:
    decision = _decide(
        _rule("args.amount > 300", action=action), {"amount": value}, scoped=scoped
    )

    assert decision.action == "require_approval"
    assert decision.rule_context is not None
    assert decision.rule_context["source"] == SOURCE_RULE_EVALUATION_ERROR
    assert decision.rule_context["explanation"].startswith(f"{REASON}.")
    assert REASON in (decision.rule_description or "")


@pytest.mark.parametrize("operator", OPERATORS)
@pytest.mark.parametrize("value", UNREADABLE)
@pytest.mark.parametrize("evaluate", [evaluate_simple_expression])
def test_every_ordering_operator_reports_it(
    value: Any, operator: str, evaluate: Any
) -> None:
    with pytest.raises(ValueError, match=REASON):
        evaluate(f"args.amount {operator} 300", {"amount": value})


@pytest.mark.parametrize("value", [v for v in UNREADABLE] + ["1000000", float("nan")])
@pytest.mark.parametrize(
    "expression",
    [
        "args.amount > 300",
        "!(args.amount > 300)",
        "!(args.amount <= 300)",
        "args.amount > 300 && args.currency == 'EUR'",
        "args.currency == 'EUR' && args.amount > 300",
        "args.amount > 300 || args.currency == 'USD'",
        "args.currency == 'USD' || !(args.amount <= 300)",
        "args.amount > 300 ? true : false",
    ],
)
def test_cel_reports_it_through_not_and_or(expression: str, value: Any) -> None:
    args = {"amount": value, "currency": "EUR"}
    with pytest.raises(ValueError):
        evaluate_cel_expression(expression, args)
    decision = _decide(_rule(expression, action="deny", kind="cel"), args, scoped=False)
    assert decision.action == "require_approval"
    assert decision.rule_context is not None
    assert "amount" in decision.rule_context["explanation"]
    assert "number" in decision.rule_context["explanation"]


def test_cel_bindings_report_it_too() -> None:
    for value in (True, float("nan"), "high"):
        with pytest.raises(ValueError):
            evaluate_condition_against_bindings(
                "!(injection.score <= 0.7)", "cel", {"injection": {"score": value}}
            )


@pytest.mark.parametrize(
    "payment",
    [[{"amount": 1000}], '{"amount": 1000}', 1000, {"amount": "1,000"}],
)
def test_nested_amount_that_cannot_be_reached(payment: Any) -> None:
    with pytest.raises(ValueError, match="could not be read as a number"):
        evaluate_simple_expression("args.payment.amount > 300", {"payment": payment})


@pytest.mark.parametrize("operator", OPERATORS)
@pytest.mark.parametrize(
    "args", [{}, {"amount": None}, {"payment": None}, {"payment": {}}]
)
def test_missing_amount_still_does_not_match(args: Any, operator: str) -> None:
    """A rule cannot say anything about an argument the agent left out."""
    assert not evaluate_simple_expression(f"args.amount {operator} 300", args)
    assert not evaluate_simple_expression(f"args.payment.amount {operator} 300", args)


def test_readable_values_compare_as_before() -> None:
    above: list[Any] = [301, 300.5, "301", " 1e6 ", 10**400]
    for value in above:
        assert evaluate_simple_expression("args.amount > 300", {"amount": value})
    assert not evaluate_simple_expression("args.amount > 300", {"amount": "10"})
    # Text is still ordered against text, for example ISO dates.
    assert evaluate_simple_expression("args.day >= '2026-02-01'", {"day": "2026-03-01"})
    with pytest.raises(ValueError, match="The day could not be compared"):
        evaluate_simple_expression("args.day >= '2026-02-01'", {"day": 20260301})


@pytest.mark.parametrize("value", UNREADABLE)
def test_equality_never_raises(value: Any) -> None:
    assert not evaluate_simple_expression("args.amount == 300", {"amount": value})
    assert evaluate_simple_expression("args.amount != 300", {"amount": value})


@pytest.mark.parametrize("joiner", ["and", "&&", "AND"])
def test_simple_and(joiner: str) -> None:
    expression = f"args.amount > 300 {joiner} currency == 'USD'"
    assert evaluate_simple_expression(expression, {"amount": 500, "currency": "USD"})
    assert not evaluate_simple_expression(expression, {"amount": 5, "currency": "USD"})
    # The other half already decides.
    assert not evaluate_simple_expression(
        expression, {"amount": "1,000", "currency": "EUR"}
    )
    with pytest.raises(ValueError, match=REASON):
        evaluate_simple_expression(expression, {"amount": "1,000", "currency": "USD"})


@pytest.mark.parametrize("joiner", ["or", "||"])
def test_simple_or(joiner: str) -> None:
    expression = f"args.amount > 300 {joiner} args.currency == 'USD'"
    assert evaluate_simple_expression(expression, {"amount": 5, "currency": "USD"})
    assert evaluate_simple_expression(
        expression, {"amount": "1,000", "currency": "USD"}
    )
    with pytest.raises(ValueError, match=REASON):
        evaluate_simple_expression(expression, {"amount": "1,000", "currency": "EUR"})


def test_simple_joined_parts_must_each_be_a_condition() -> None:
    for expression in (
        "args.amount > 300 and not args.force == true",
        "args.amount > 300 and confirmed",
        "args.a == 1 or (args.b == 2 and args.c == 3)",
        "args.amount > 300 and",
    ):
        assert not is_simple_expression(expression)
        with pytest.raises(ValueError):
            evaluate_simple_expression(expression, {"amount": 500, "a": 1})
    assert is_simple_expression("pii.found == true and injection.score > 0.7")


def test_words_inside_a_value_do_not_split_it() -> None:
    args = {"genre": "rock and roll", "note": "a == 1 && b"}
    assert evaluate_simple_expression("args.genre == 'rock and roll'", args)
    assert evaluate_simple_expression("args.genre == rock and roll", args)
    assert evaluate_simple_expression("args.genre.contains('k and r')", args)
    assert evaluate_simple_expression("args.note == 'a == 1 && b'", args)


def test_joined_rule_reads_bindings_and_arguments() -> None:
    context = {policy_evaluator.EXTRA_BINDINGS_KEY: {"pii": {"found": True}}}
    for expression in (
        "args.amount > 300 and pii.found == true",
        "pii.found == true and amount > 300",
    ):
        assert _evaluate_rule_condition(expression, "simple", {"amount": 500}, context)
        assert not _evaluate_rule_condition(
            expression, "simple", {"amount": 5}, context
        )


def test_private_arguments_stay_out_of_the_reason() -> None:
    decision = _evaluate_loaded_access_rules(
        rules=[_rule("args.amount > 300", action="deny")],
        tool_config=MagicMock(id=uuid4(), approval_workflow_id=None),
        tool_name="pay",
        tool_args={"amount": "token"},
        context={"_condition_arguments": {"amount": "secret-amount"}},
        account_id=uuid4(),
        user_id=None,
        execution_id=None,
        record=False,
    )
    assert "secret-amount" not in str(decision.rule_context)
    assert "secret-amount" not in (decision.rule_description or "")


@pytest.mark.parametrize("scoped", [False, True])
def test_the_request_goes_to_the_route_of_the_rule(scoped: bool) -> None:
    rule = _rule("args.amount > 300", action="require_approval")
    rule.approval_workflow_id = uuid4()

    decision = _decide(rule, {"amount": "1,000"}, scoped=scoped)

    assert decision.approval_workflow_id == rule.approval_workflow_id


@pytest.mark.parametrize(
    ("expression", "masked"),
    [
        ("a == 'x or y' or b == \"z\"", "a == ________ or b == ___"),
        (r"a == 'it\'s' and b == 2", "a == _______ and b == 2"),
        ('a == O\'Brien or a == "x or y"', "a == O'Brien or a == ________"),
        ("a == 'open or a == 2", "a == 'open or a == 2"),
        ("a == 'open\\", "a == 'open\\"),
        ("", ""),
    ],
)
def test_quoted_text_is_masked_in_place(expression: str, masked: str) -> None:
    assert _mask_quotes(expression) == masked


@pytest.mark.parametrize("quote", ["'", '"'])
def test_an_unclosed_quote_is_read_once(quote: str) -> None:
    expression = quote + f"\\{quote}" * 20_000
    started = time.perf_counter()
    unchanged = _mask_quotes(expression) == expression
    quick = time.perf_counter() - started < 2
    # Compared first: a failure must not print the long text.
    assert unchanged and quick

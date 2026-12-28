"""A run refused by the allowance says so, not that a provider refused it."""

import pytest
from preloop.agents.failure_analysis import analyze_agent_failure
from preloop.models.crud.flow_conversation import TURN_FAILURES
from preloop.services.flow_execution_limits import (
    FailureStreak,
    FirstFailureCause,
    repeated_failure_message,
)
from preloop.services.flow_failure_category import (
    FAILURE_CATEGORY_BUDGET_EXCEEDED,
    allowance_refusal,
    derive_failure_category,
)
from preloop.services.run_limits import LIMIT_HOSTED, cause_key

REFUSAL = (
    "The monthly allowance for built-in models cannot cover this request: "
    "$9.98 of $10.00 is used this month. The request needs up to $0.05; $0.02 "
    "is available. It renews on 1 January 2027 (UTC). To continue now, add "
    "credit: https://preloop.example/console/settings/plan#credit or use your "
    "own model: https://preloop.example/console/spend/allowance#own-model"
)


@pytest.mark.parametrize(
    "log",
    [
        f"ERROR: unexpected status 402 Payment Required: {REFUSAL}",
        '{"type":"error","error":{"message":"%s","status":402}}' % REFUSAL,
        f"attempt 1 of 3 failed (status: 402): {REFUSAL}\nretries exhausted",
    ],
)
def test_the_run_keeps_the_whole_refusal(log: str) -> None:
    found = analyze_agent_failure(log)
    assert found.message == REFUSAL
    assert not found.transient
    assert LIMIT_HOSTED
    assert derive_failure_category(error_message=found.message) == (
        FAILURE_CATEGORY_BUDGET_EXCEEDED
    )


def test_a_repeated_refusal_is_not_called_an_upstream_failure() -> None:
    streak = FailureStreak(
        error_class="upstream_quota_exhausted",
        status_code=402,
        request_fingerprint="f",
        count=2,
        threshold=2,
    )
    cause = FirstFailureCause(
        status_code=402,
        error_class="upstream_quota_exhausted",
        provider="openai",
        detail=REFUSAL,
        request_id=None,
    )
    assert repeated_failure_message(streak, cause) == REFUSAL


@pytest.mark.parametrize(
    "text",
    [
        None,
        "Insufficient Balance (HTTP 402)",
        'PATTERN = r"for built-in models cannot cover this request"',
        "The docs say an allowance for built-in models cannot cover this request.",
    ],
)
def test_other_text_is_not_a_refusal(text: str | None) -> None:
    assert allowance_refusal(text) is None
    assert cause_key(None, text) != LIMIT_HOSTED


def test_the_conversation_names_both_ways() -> None:
    told = TURN_FAILURES["allowance"].lower()
    assert "add credit" in told and "your own model" in told

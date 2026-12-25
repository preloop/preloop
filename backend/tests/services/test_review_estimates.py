"""Model-specific estimates before a reviewer is enabled."""

from types import SimpleNamespace

import pytest

from preloop.schemas.ai_model_pricing import AIModelPrice, AIModelPricingResponse
from preloop.services.review_checks import _quoted_estimate


def test_estimate_tiers() -> None:
    """Compare complete attempts only and use nearest ranks on this model."""
    quote = AIModelPricingResponse(
        ai_model_id="chosen",
        source="override",
        price=AIModelPrice(
            input_per_1m=1, output_per_1m=2, cached_input_per_1m=0, request_price=1
        ),
    )
    attempts = [
        SimpleNamespace(
            requests=i,
            inputs=i,
            outputs=i,
            prompt=2000000,
            cached=1000000,
            completion=500000,
            status="SUCCEEDED",
            models=1,
            model_id="chosen",
            incomplete=False,
        )
        for i in range(1, 21)
    ]
    result = _quoted_estimate(attempts, quote)
    assert result["tier"] == "own_model"
    assert (result["low"], result["high"], result["per_review"]) == (4, 20, 12.5)
    attempts[0].model_id = "other"
    result = _quoted_estimate(attempts[:5], quote)
    assert result["tier"] == "own_repriced"
    assert "another model" in result["basis"]
    # The one review on another model counts no cached input: its share
    # says nothing about this one.
    assert result["per_review"] == pytest.approx(5.2)
    attempts[0].inputs = 0
    result = _quoted_estimate(attempts[:5], quote)
    assert result["tier"] == "reference" and result["reference_version"]
    assert result["sizes"]["typical"] == result["per_review"]
    assert result["low"] > 0 and result["high"] > result["low"]
    assert result["samples"] == 4
    assert result["reference_version"] == "2026-12.1"
    assert result["sizes"] == dict(small=16.797994, typical=26.612924, large=46.942797)
    quote.price = AIModelPrice(request_price=0)
    assert _quoted_estimate([], quote)["per_review"] == 0
    quote.price = AIModelPrice(input_per_1m=1)
    assert _quoted_estimate([], quote)["tier"] == "unavailable"
    assert _quoted_estimate([], quote)["per_review"] is None


def _quote(cached: float | None = 0.5) -> AIModelPricingResponse:
    """Price a synthetic model whose cached input costs a tenth of its input."""
    return AIModelPricingResponse(
        ai_model_id="chosen",
        source="override",
        price=AIModelPrice(
            input_per_1m=5, output_per_1m=25, cached_input_per_1m=cached
        ),
    )


def _attempts(model: str, count: int = 5) -> list[SimpleNamespace]:
    """Build complete reviews that read nine tenths of their input from cache."""
    return [
        SimpleNamespace(
            requests=1,
            inputs=1,
            outputs=1,
            prompt=1_000_000,
            cached=900_000,
            completion=0,
            status="SUCCEEDED",
            models=1,
            model_id=model,
            incomplete=False,
        )
        for _ in range(count)
    ]


def test_reference_counts_no_cached_input_without_history() -> None:
    """An account new to a model is not promised a cache hit rate."""
    result = _quoted_estimate([], _quote())
    assert result["tier"] == "reference" and result["cached_share"] is None
    typical = (1_559_450 * 5 + 26_737 * 25) / 1e6
    assert result["per_review"] == pytest.approx(typical)
    assert "with no input cached" in result["basis"]
    assert "96%" not in result["basis"]


@pytest.mark.parametrize("share", [0.0, 0.4, 1.0])
def test_reference_uses_the_observed_cache_share(share: float) -> None:
    """The range follows what this account saw on the model, zero included."""
    result = _quoted_estimate([], _quote(), None, share)
    prompt = 1_559_450
    expected = (prompt * (1 - share) * 5 + prompt * share * 0.5 + 26_737 * 25) / 1e6
    assert result["cached_share"] == share
    assert result["per_review"] == pytest.approx(expected, abs=1e-4)
    assert f"with {share:.0%} of input cached" in result["basis"]


def test_reviews_on_another_model_do_not_lend_their_cache_share() -> None:
    """Repriced reviews take this model's share; its own reviews keep theirs."""
    other = _attempts("other")
    blind = _quoted_estimate(other, _quote())
    assert blind["tier"] == "own_repriced"
    assert blind["per_review"] == pytest.approx(5)
    assert "with no input cached" in blind["basis"]
    seen = _quoted_estimate(other, _quote(), None, 0.5)
    assert seen["per_review"] == pytest.approx(2.75)
    assert "with 50% of input cached" in seen["basis"]
    own = _quoted_estimate(_attempts("chosen"), _quote(), None, 0.1)
    assert own["tier"] == "own_model"
    assert own["per_review"] == pytest.approx(0.95)
    assert own["cached_share"] is None

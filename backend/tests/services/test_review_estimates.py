"""Model-specific estimates before a reviewer is enabled."""

from types import SimpleNamespace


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
    assert result["per_review"] == 5
    attempts[0].inputs = 0
    result = _quoted_estimate(attempts[:5], quote)
    assert result["tier"] == "reference" and result["reference_version"]
    assert result["sizes"]["typical"] == result["per_review"]
    assert result["low"] > 0 and result["high"] > result["low"]
    assert result["samples"] == 4
    assert result["reference_version"] == "2026-12.1"
    assert result["sizes"] == dict(small=16.070122, typical=25.1175, large=43.209197)
    quote.price = AIModelPrice(request_price=0)
    assert _quoted_estimate([], quote)["per_review"] == 0
    quote.price = AIModelPrice(input_per_1m=1)
    assert _quoted_estimate([], quote)["tier"] == "unavailable"
    assert _quoted_estimate([], quote)["per_review"] is None

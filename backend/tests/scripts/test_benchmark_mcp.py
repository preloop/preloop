"""Protect fixture answers, deferred schema reuse and full-history accounting."""

from unittest.mock import Mock

import pytest

from scripts.perf.benchmark_mcp import Replay, measure


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "task", "turns", "calls"),
    [
        ("native", "lookup", 2, 1),
        ("native", "filter", 2, 1),
        ("deferred", "join", 18, 15),
        ("discovery", "batch", 8, 3),
    ],
)
async def test_replay(mode: str, task: str, turns: int, calls: int) -> None:
    result = await measure(mode, task, 1, len)
    assert result["accuracy"] == 1
    assert result["failures"] == 0
    assert result["upstream"] == calls
    assert result["turns"] == turns
    assert result["model_tokens"] is result["model_cost_usd"] is None


def test_replay_charges_history_again_on_each_turn() -> None:
    replay = Replay(Mock(), "native", "lookup")
    replay.history = [("request", "response"), ("second", "result")]
    # Three catalog/prompt pairs, the first two requests appear three and two
    # times, their results twice and once, and one final answer.
    assert replay.tokens(lambda _: 1, "answer") == (1, 15)

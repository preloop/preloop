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


def test_receipt_reconciliation() -> None:
    from scripts.perf.mcp_code_fixture import check_receipts

    row = Mock(
        id="run",
        state="completed",
        usage={"calls": 1},
        children=[
            {
                "id": "child",
                "sequence": 1,
                "tool_name": "get_issue",
                "server_id": "fixture",
                "tool_id": "t:issue",
                "state": "completed",
                "audit_id": "child",
            }
        ],
    )
    envelope = {"execution_id": "run", "state": "completed", "usage": {"calls": 1}}
    check_receipts(row, envelope, ["get_issue"])
    with pytest.raises(ValueError, match="Child receipt"):
        check_receipts(row, envelope, ["linked_prs"])
    with pytest.raises(ValueError, match="Execution receipt"):
        check_receipts(row, envelope, [])


@pytest.mark.asyncio
async def test_targeted_search_keeps_source(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from preloop.services import mcp_code_gateway
    from scripts.perf.benchmark_mcp import search_delta

    monkeypatch.setattr(mcp_code_gateway, "available", lambda: True)
    await search_delta(len)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["task"] for row in rows] == ["lookup", "join", "filter"]
    assert all(row["targeted_minus_browse"] < 0 for row in rows)

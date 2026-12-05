"""Server-assigned ``seq`` and the bounded replay buffer."""

from typing import Iterator
from unittest.mock import patch

import pytest

from preloop.services import session_progress_log as log


@pytest.fixture(autouse=True)
def _clear() -> Iterator[None]:
    log.clear()
    yield
    log.clear()


def test_seq_is_per_session_and_gap_free() -> None:
    assert [log.record("a", {"kind": "x"})["seq"] for _ in range(3)] == [1, 2, 3]
    assert log.record("b", {"kind": "x"})["seq"] == 1
    assert log.latest_seq("a") == 3
    assert log.latest_seq("missing") == 0


def test_replay_after_seq_and_reset_when_dropped() -> None:
    with patch.object(log, "MAX_EVENTS_PER_SESSION", 3):
        log.clear()
        for _ in range(5):
            log.record("s", {"kind": "x"})
    replay = log.events_after("s", 3)
    assert [event["seq"] for event in replay.events] == [4, 5]
    assert replay.reset is False
    dropped = log.events_after("s", 1)
    assert dropped.reset is True
    assert log.events_after("unknown", 0).reset is False
    assert log.events_after("unknown", 4).reset is True


def test_expired_events_are_not_replayed() -> None:
    with patch.object(log.time, "monotonic", return_value=0.0):
        log.record("s", {"kind": "x"})
    with patch.object(log.time, "monotonic", return_value=log.EVENT_TTL + 1):
        replay = log.events_after("s", 0)
    assert replay.events == [] and replay.reset is True


def test_publish_emits_stamped_event_on_session_progress_topic() -> None:
    with patch("preloop.services.account_realtime.emit_account_event") as emit:
        stamped = log.publish("acct", "s", {"kind": "prompt_queued"})
    event = emit.call_args.args[0]
    assert event["topic"] == "session_progress"
    assert event["payload"] == stamped
    assert stamped["seq"] == 1 and stamped["runtime_session_id"] == "s"


def test_large_diffs_stop_retaining_past_the_session_byte_budget() -> None:
    diff = "+" * (64 * 1024)
    for _ in range(100):
        log.record("s-big", {"kind": "file_edit", "path": "a.txt", "diff": diff})
    replay = log.events_after("s-big", 0)
    retained = sum(len(event["diff"]) for event in replay.events)
    assert retained <= log.MAX_BYTES_PER_SESSION
    assert replay.latest_seq == 100
    # The oldest events were dropped, so resuming from the start resets.
    assert replay.reset is True
    assert replay.events[-1]["seq"] == 100


def test_total_budget_drops_least_recent_sessions() -> None:
    diff = "+" * (64 * 1024)
    with patch.object(log, "MAX_TOTAL_BYTES", 4 * 64 * 1024):
        for session in ("s-1", "s-2", "s-3", "s-4", "s-5", "s-6"):
            log.record(session, {"kind": "file_edit", "path": "a", "diff": diff})
        assert log.latest_seq("s-1") == 0
        assert log.latest_seq("s-6") == 1
        assert log._total_bytes <= 4 * 64 * 1024 + 1024

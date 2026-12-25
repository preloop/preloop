"""The queue behind session summaries, its time limit and its plain words."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from preloop.services import runtime_session_summary as summary_job
from preloop.services.session_summary_queue import SessionSummaryQueue


def test_workers_run_jobs_and_survive_a_failing_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Submitting never waits for the job, and one crash stops nothing."""
    monkeypatch.setenv("TESTING", "false")
    queue = SessionSummaryQueue(workers=1)
    release, done = threading.Event(), threading.Event()

    def slow() -> None:
        release.wait(5)
        raise RuntimeError("synthetic")

    assert queue.submit(slow)
    assert queue.submit(done.set)
    assert not done.is_set()
    release.set()
    assert done.wait(5)


def test_a_full_queue_drops_the_attempt() -> None:
    """The gateway request is never held back by a full queue."""
    queue = SessionSummaryQueue(max_pending=1)
    assert queue.submit(lambda: None)
    assert not queue.submit(lambda: None)
    assert queue.dropped == 1
    assert queue.drain() == 1


def test_call_within_limits_the_wait_and_passes_errors_on() -> None:
    """The limit covers the whole call, whatever the client does."""
    assert summary_job.call_within(lambda: "text", 5) == "text"
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        summary_job.call_within(lambda: time.sleep(2), 0.1)
    assert time.monotonic() - started < 1.5

    def broken() -> None:
        raise ValueError("synthetic")

    with pytest.raises(ValueError, match="synthetic"):
        summary_job.call_within(broken, 5)


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("provider_error:502", "bad gateway from the model host"),
        ("provider_error:418", "the model host answered with status 418"),
        ("provider_error:RuntimeError", "the call to the model failed"),
        ("plan_refused:403", "Preloop refused the call, status 403"),
        ("timeout", "no answer in time"),
        (None, "the call to the model failed"),
    ],
)
def test_reasons_read_in_plain_words(reason: str | None, words: str) -> None:
    """No code and no upstream text reaches the reader."""
    assert summary_job.reason_text(reason) == words


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({"enabled": True}, None),
        ({"auto_disabled": False}, "turned off in the account settings"),
        (
            {"last_failure_reason": "no_default_model"},
            "5 summary attempts in a row failed "
            "(the account has no model that can write summaries)",
        ),
        (
            {"consecutive_failures": 1},
            "the last summary attempt failed (no answer in time)",
        ),
    ],
)
def test_the_off_line_says_who_or_what_turned_summaries_off(
    fields: dict[str, Any], text: str | None
) -> None:
    """A model that was never asked is not said to have been silent."""
    setting = SimpleNamespace(
        **{
            "enabled": False,
            "auto_disabled": True,
            "consecutive_failures": 5,
            "last_failure_reason": "timeout",
            **fields,
        }
    )
    assert summary_job.off_reason_text(setting) == text  # type: ignore[arg-type]

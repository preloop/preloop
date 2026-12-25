"""Run session summary attempts off the gateway's request threads.

A summary is a second model call. Made while recording the agent's own call,
it put the summary model's latency, or its outage, in front of the agent's
response. The gateway now only decides that a summary is due and hands a
small job to this queue; worker threads make the call with sessions of their
own.

The queue is bounded. When it is full, jobs are dropped and logged: the
session gets its next chance at the next cadence point.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from typing import Callable, Optional

logger = logging.getLogger(__name__)

#: One attempt spends nearly all its time waiting for a model, and is bounded.
#: Several workers keep one slow model from holding up every other account.
WORKERS = 4
#: A job holds a few trimmed excerpts, at most some tens of kilobytes.
MAX_PENDING = 256

SummaryJob = Callable[[], None]


def _workers_enabled() -> bool:
    """Whether worker threads may start. Tests call :meth:`drain` instead."""
    return os.getenv("TESTING") != "true"


class SessionSummaryQueue:
    """A bounded queue of summary jobs and the threads that run them."""

    def __init__(self, *, max_pending: int = MAX_PENDING, workers: int = WORKERS):
        """Create an empty queue. Threads start with the first job.

        Args:
            max_pending: Jobs held before new ones are dropped.
            workers: Largest number of worker threads.
        """
        self._queue: queue.Queue[SummaryJob] = queue.Queue(maxsize=max_pending)
        self._max_workers = workers
        self._workers: list[threading.Thread] = []
        self._lock = threading.Lock()
        self.dropped = 0

    @property
    def pending(self) -> int:
        """Jobs waiting for a worker."""
        return self._queue.qsize()

    def submit(self, job: SummaryJob) -> bool:
        """Queue one job without blocking.

        Args:
            job: Callable that makes one attempt.

        Returns:
            False when the queue was full and the job was dropped.
        """
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self.dropped += 1
            logger.warning(
                "Session summary queue full; dropped an attempt (dropped=%s)",
                self.dropped,
            )
            return False
        if _workers_enabled():
            self._ensure_workers()
        return True

    def drain(self) -> int:
        """Run every waiting job on the calling thread.

        Returns:
            How many jobs ran.
        """
        count = 0
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                return count
            self._run_one(job)
            count += 1

    def _ensure_workers(self) -> None:
        with self._lock:
            self._workers = [worker for worker in self._workers if worker.is_alive()]
            if len(self._workers) >= self._max_workers:
                return
            worker = threading.Thread(
                target=self._run,
                name=f"session-summary-{len(self._workers)}",
                daemon=True,
            )
            self._workers.append(worker)
            worker.start()

    def _run(self) -> None:
        while True:
            self._run_one(self._queue.get())

    def _run_one(self, job: SummaryJob) -> None:
        try:
            job()
        except Exception as exc:  # noqa: BLE001 - a worker outlives its jobs
            # The type only: a message can quote session content.
            logger.warning("Session summary attempt failed: %s", type(exc).__name__)
        finally:
            self._queue.task_done()


_instance: Optional[SessionSummaryQueue] = None
_instance_lock = threading.Lock()


def get_session_summary_queue() -> SessionSummaryQueue:
    """Return the process-wide summary queue."""
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = SessionSummaryQueue()
        return _instance


def reset_session_summary_queue() -> None:
    """Forget the process-wide queue. For tests."""
    global _instance
    with _instance_lock:
        _instance = None

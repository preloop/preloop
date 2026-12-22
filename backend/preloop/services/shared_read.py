"""Share one running read between requests that need the same rows."""

from collections.abc import Callable, Hashable
from concurrent.futures import Future
from threading import Lock
from typing import Generic, TypeVar

T = TypeVar("T")


class InFlight(Generic[T]):
    """Join a read that is already running instead of repeating it.

    A result is handed only to callers that arrived while it was being read,
    and is dropped as soon as it is complete, so nothing is served later than
    a request would have read it. The caller authorizes first and puts every
    input that decides the rows, including what it may see, in the key.

    Only the caller that runs the read uses its database session. The others
    wait on a thread, so call this from a worker thread, not the event loop.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._running: dict[Hashable, Future[T]] = {}

    def read(self, key: Hashable, load: Callable[[], T]) -> T:
        """Return the running read's result, or run ``load`` for everyone.

        Args:
            key: Identifies the rows and everything they were authorized by.
            load: Reads the rows. Treat the result as shared and immutable.

        Returns:
            The rows. An error of the running read is raised to each waiter.
        """
        with self._lock:
            running = self._running.get(key)
            if running is None:
                mine: Future[T] = Future()
                self._running[key] = mine
        if running is not None:
            return running.result()
        try:
            result = load()
        except BaseException as exc:
            self._finish(key)
            mine.set_exception(exc)
            raise
        self._finish(key)
        mine.set_result(result)
        return result

    def _finish(self, key: Hashable) -> None:
        with self._lock:
            del self._running[key]

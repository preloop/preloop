"""When a runtime wrote a log line, and which line it is.

The live stream and a later read of the same container return the same lines.
The runtime's own timestamp is the only thing both of them carry, so it gives
each line its time and its identity. The text cannot: an agent may print the
same words twice.

Storage keeps microseconds and orders the lines of one microsecond by id, so
the id starts with what the time leaves out: the last three digits of the
nanoseconds, then the count of lines with that very stamp.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from uuid import UUID, uuid5

_STAMP = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))(?: (.*))?\Z",
    re.DOTALL,
)

#: An id starts with 32 ordered bits: 10 for nanoseconds, 22 for the count.
_SAME_BITS = 22
_HASH_BITS = 96


class LogLine(str):
    """A log line that knows its time and its place in the runtime's log."""

    at: datetime | None
    key: str | None
    place: int | None

    def __new__(
        cls,
        value: str,
        at: datetime | None = None,
        key: str | None = None,
        place: int | None = None,
    ) -> LogLine:
        """Attach a time and an identity to ``value``."""
        line = super().__new__(cls, value)
        line.at, line.key, line.place = at, key, place
        return line


class StampedLines:
    """Split the runtime's timestamp from the lines of one read, in order."""

    def __init__(self) -> None:
        self._stamp = ""
        self._same = 0

    def read(self, raw: str) -> LogLine:
        """Return the line without its stamp, or unchanged when it has none."""
        match = _STAMP.match(raw.rstrip("\r\n"))
        if match is None:
            return LogLine(raw)
        stamp, value = match.groups()
        self._same = self._same + 1 if stamp == self._stamp else 0
        self._stamp = stamp
        fraction = re.search(r"\.(\d+)", stamp)
        nanoseconds = int(fraction[1].ljust(9, "0")[6:9]) if fraction else 0
        return LogLine(
            value or "",
            datetime.fromisoformat(stamp),
            f"{stamp}/{self._same}",
            nanoseconds << _SAME_BITS | min(self._same, (1 << _SAME_BITS) - 1),
        )


async def read_tail(
    fetch: Callable[[int], Awaitable[Sequence[str]]], tail: int
) -> list[LogLine]:
    """Read the last lines, each with the identity a full read gives it.

    Lines of one stamp are told apart by their count. A read that starts among
    them would count from the wrong line, so it goes back to where they begin.

    Args:
        fetch: Reads that many of the newest raw lines, oldest first.
        tail: How many lines to return at most.

    Returns:
        The newest lines, oldest first.
    """
    if tail <= 0:
        return []
    wanted = tail + 1
    while True:
        raw = await fetch(wanted)
        stamps = [
            match and match[1]
            for match in (_STAMP.match(line.rstrip("\r\n")) for line in raw)
        ]
        first = next(filter(None, stamps[-tail:]), None)
        if (
            len(raw) < wanted
            or first is None
            or any(stamp and stamp != first for stamp in stamps[:-tail])
        ):
            stamped = StampedLines()
            return [stamped.read(line) for line in raw][-tail:]
        wanted *= 2


def map_line(line: str, change: Callable[[str], str]) -> str:
    """Change the text of a line and keep its time and identity."""
    if isinstance(line, LogLine):
        return LogLine(change(line), line.at, line.key, line.place)
    return change(line)


def line_time(line: str) -> dict[str, str]:
    """The ``timestamp`` field of a log entry, or nothing when it is unknown."""
    at = getattr(line, "at", None)
    return {"timestamp": at.isoformat()} if isinstance(at, datetime) else {}


def log_line_id(execution_id: str | UUID, line: str) -> str | None:
    """The id one line has in the live feed, in a container read and in storage."""
    key = getattr(line, "key", None)
    if not isinstance(key, str):
        return None
    digest = uuid5(UUID(str(execution_id)), f"line:{key}")
    place = getattr(line, "place", None)
    if place is None:
        return str(digest)
    rest = digest.int & ((1 << _HASH_BITS) - 1)
    return str(UUID(int=place << _HASH_BITS | rest))

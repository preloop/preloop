"""When a runtime wrote a log line, and which line it is.

The live stream and a later read of the same container return the same lines.
The runtime's own timestamp is the only thing both of them carry, so it gives
each line its time and its identity. The text cannot: an agent may print the
same words twice.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from uuid import UUID, uuid5

_STAMP = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))(?: (.*))?\Z",
    re.DOTALL,
)


class LogLine(str):
    """A log line that knows its time and its place in the runtime's log."""

    at: datetime | None
    key: str | None

    def __new__(
        cls, value: str, at: datetime | None = None, key: str | None = None
    ) -> LogLine:
        """Attach a time and an identity to ``value``."""
        line = super().__new__(cls, value)
        line.at, line.key = at, key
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
        return LogLine(
            value or "", datetime.fromisoformat(stamp), f"{stamp}/{self._same}"
        )


def map_line(line: str, change: Callable[[str], str]) -> str:
    """Change the text of a line and keep its time and identity."""
    if isinstance(line, LogLine):
        return LogLine(change(line), line.at, line.key)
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
    return str(uuid5(UUID(str(execution_id)), f"line:{key}"))

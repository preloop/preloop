"""Half-open time intervals shared by cost reads and frozen delivery reports."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Window:
    """UTC start (inclusive) and end (exclusive)."""

    start: datetime
    end: datetime

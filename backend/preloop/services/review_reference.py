"""Versioned review sizes for accounts with little comparable usage."""

from typing import NamedTuple


class ReviewSize(NamedTuple):
    """Metered units of one review, with cached reads included in prompt.

    ``cached`` in ``REFERENCE`` records what the measured reviews read from
    cache. It is not a forecast: another model or provider may cache nothing.
    """

    prompt: int
    cached: int
    completion: int
    requests: int


REFERENCE = (
    "2026-12.1",
    {
        "small": ReviewSize(768_718, 727_872, 14_638, 16),
        "typical": ReviewSize(1_559_450, 1_495_424, 26_737, 25),
        "large": ReviewSize(3_841_407, 3_733_600, 50_695, 43),
    },
)

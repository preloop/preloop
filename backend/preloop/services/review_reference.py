"""Versioned review sizes for accounts with little comparable usage."""

from typing import NamedTuple


class ReviewSize(NamedTuple):
    """Metered units of one review, with cached reads included in prompt."""

    prompt: int
    cached: int
    completion: int
    requests: int


REFERENCE = (
    "2026-12",
    {
        "small": ReviewSize(1_000_000, 950_000, 6000, 20),
        "typical": ReviewSize(3_500_000, 3_325_000, 15000, 50),
        "large": ReviewSize(10_000_000, 9_500_000, 40000, 120),
    },
)

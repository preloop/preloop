"""The hidden first line of a pull request review that Preloop posted.

Kept apart from the publisher so that code reading reviews back from the code
host can recognise an incomplete review without importing the publisher.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_INCOMPLETE = " outcome=incomplete"
_INCOMPLETE_RE = re.compile(
    r"<!-- preloop-platform-review v1 [^<>]* outcome=incomplete -->"
)


def review_marker(
    execution_id: Any, head_sha: str, nonce: str, *, incomplete: bool = False
) -> str:
    """Build the hidden line that lets a retry recognise its own review.

    Args:
        execution_id: Execution the review belongs to.
        head_sha: Reviewed commit.
        nonce: Random value of the publication row.
        incomplete: The run ended incomplete; the review is not a review.

    Returns:
        One HTML comment.
    """
    return (
        f"<!-- preloop-platform-review v1 execution={execution_id} "
        f"head={head_sha} nonce={nonce}{_INCOMPLETE if incomplete else ''} -->"
    )


def is_incomplete_platform_review(review: Any) -> bool:
    """Whether a GitHub review is one Preloop posted as incomplete.

    Such a review never counts as a delivered review and starts no repair.
    Only a bot author is believed, so a person quoting the marker is heard.

    Args:
        review: A review object as GitHub returns it.

    Returns:
        True for a bot review whose first line is the incomplete marker.
    """
    if not isinstance(review, Mapping):
        return False
    author, body = review.get("user"), review.get("body")
    return (
        isinstance(author, Mapping)
        and author.get("type") == "Bot"
        and isinstance(body, str)
        and _INCOMPLETE_RE.match(body) is not None
    )

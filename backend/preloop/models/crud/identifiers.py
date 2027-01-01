"""Identifiers as callers type them."""

from typing import Any
from uuid import UUID


def parse_id(value: Any) -> UUID | None:
    """Return the id, or None for text that cannot name a record.

    PostgreSQL raises on a malformed UUID and the transaction is lost. A lookup
    that parses first answers "not found" instead.

    Args:
        value: An id from a path or a query, or a UUID.

    Returns:
        The parsed id, or None.
    """
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError:
        return None

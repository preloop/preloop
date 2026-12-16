"""Dotted JSON path lookup shared by webhook dedupe, signing and inputs."""

from typing import Any


def resolve_json_path(payload: Any, path: str) -> Any:
    """Resolve a dotted JSON path like ``attachments.0.title_link``.

    Args:
        payload: Parsed JSON value to walk.
        path: Dot-separated segments; numeric segments index into lists,
            other segments index into dicts.

    Returns:
        The value at ``path``, or None when any step is missing, null or the
        shape does not match.
    """
    current: Any = payload
    for part in path.split("."):
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
        if current is None:
            return None
    return current

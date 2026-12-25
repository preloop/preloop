"""Closed, bounded language for dry runs. Source is data, never Python or JS."""

import json
from typing import Any

from fastmcp.exceptions import ToolError

MAX_CHANGES = 200
MAX_PAGES = 20
OVERFLOW = "More than 200 changes. Split this request."
NARROW = "Too many reads. Narrow the request."
INVALID = 'Use api.call("operation_id", {…}) or api.each() for the selected changes.'


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate keys so the displayed call has only one meaning."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _bounded(value: Any, depth: int = 0) -> None:
    """Limit nesting and sizes before validation, hashing or expansion."""
    if depth > 12 or (isinstance(value, (str, list, dict)) and len(value) > 1024):
        raise ValueError
    if isinstance(value, dict):
        for item in value.values():
            _bounded(item, depth + 1)
    if isinstance(value, list):
        for item in value:
            _bounded(item, depth + 1)


def parse(source: str, selected: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Interpret a sequence of typed calls with no ambient bindings.

    Args:
        source: Literal calls with JSON arguments and optional semicolons.
        selected: The server's bounded expansion of the original human request.

    Returns:
        Ordered operation descriptors. No read result is executable.

    Raises:
        ToolError: A construct, limit or attempted expansion is unsupported.
    """
    try:
        if len(source.encode()) > 16384:
            raise ValueError
        decoder = json.JSONDecoder(object_pairs_hook=_object)
        calls: list[dict[str, Any]] = []
        script = source.strip()
        while script:
            if script.startswith("api.each()") and selected is not None:
                calls.extend(selected)
                script = script[len("api.each()") :]
            elif script.startswith("api.call("):
                script = script[len("api.call(") :].lstrip()
                op, end = decoder.raw_decode(script)
                script = script[end:].lstrip()
                if (
                    not isinstance(op, str)
                    or not op.isidentifier()
                    or not script.startswith(",")
                ):
                    raise ValueError
                script = script[1:].lstrip()
                args, end = decoder.raw_decode(script)
                script = script[end:].lstrip()
                if (
                    not script.startswith(")")
                    or not isinstance(args, dict)
                    or args.keys() - {"path", "query", "body"}
                ):
                    raise ValueError
                _bounded(args)
                json.dumps(args, allow_nan=False).encode()
                calls.append({"operation_id": op, **args})
                script = script[1:]
            else:
                raise ValueError
            if len(calls) > MAX_CHANGES + MAX_PAGES:
                raise ToolError(OVERFLOW)
            script = script.lstrip().removeprefix(";").lstrip()
        return calls
    except (ValueError, RecursionError, OverflowError):
        raise ToolError(INVALID) from None

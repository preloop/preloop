"""Argument names an approver would not see, which an agent may not use.

Preloop stamps its own fields next to the arguments of a call (who relayed it,
from which repository, which prompt it answers). Every client leaves these
names out of the arguments it draws. An agent chooses its own argument names,
so an agent that used one would hide a value from the person who approves the
call while the tool still received it.

An agent-sent argument with a reserved name is therefore refused. It is not
renamed: most calls run outside Preloop, with the input the agent wrote, so a
renamed copy would show the approver something the tool never gets.

:data:`RESERVED_ARGUMENTS` is the only list. The console reads the copy that
``scripts/generate_reserved_arguments.py`` writes from it.

Two names of one object that are the same name in another encoding are refused
for the same reason. Swift compares dictionary keys by canonical equivalence, so
the iOS app keeps one of the two values and shows nothing of the other. That is
what NFC folds and no more: case, compatibility forms and characters without
width stay two names there, and Kotlin and JavaScript keep every pair apart.
"""

import unicodedata
from collections.abc import Mapping
from typing import Any, Optional

from preloop.utils.visible_text import visible_text

#: Names the clients leave out, exactly as written here.
RESERVED_ARGUMENTS: tuple[str, ...] = (
    "_preloop_source",
    "_preloop_origin",
    "_preloop_repository",
    "_preloop_tool_origin",
    "_preloop_external_grant",
    "_preloop_anthropic_auth_token",
    "_preloop_meta",
    "_preloop_upload_evidence",
    "_preloop_native_delivery_warning",
    "_preloop_native_park",
    "_preloop_session_grant",
    "_preloop_native_result_candidates_v1",
    "_preloop_sealed_args",
    "_preloop_policy_held_args",
    "_preloop_reference",
    "_permission_prompt_fingerprint",
    "_permission_prompt_consumed",
    "_claude_tool_use_id",
)

#: Refused as a whole, so a field added later is reserved from the start.
RESERVED_PREFIX = "_preloop_"

_MAX_NAMES = 5
_MAX_NAME_CHARS = 60


class ReservedArgumentError(ValueError):
    """An agent sent an argument that an approver would not see."""


def is_reserved_argument(name: Any) -> bool:
    """Tell whether an agent may not use this argument name.

    Args:
        name: A top-level argument name.

    Returns:
        True for a listed name and for any name with Preloop's prefix.
    """
    return isinstance(name, str) and (
        name in RESERVED_ARGUMENTS or name.startswith(RESERVED_PREFIX)
    )


def reserved_argument_error(arguments: Any) -> Optional[str]:
    """Say why a call is refused, or None when it uses no reserved name.

    Only top-level names count: clients draw everything nested.

    Args:
        arguments: Tool arguments as the agent sent them.

    Returns:
        A message for the agent, which names the arguments to leave out.
    """
    if not isinstance(arguments, Mapping):
        return None
    names = [name for name in arguments if is_reserved_argument(name)]
    if not names:
        return None
    shown = [visible_text(name)[:_MAX_NAME_CHARS] for name in names[:_MAX_NAMES]]
    if len(names) > len(shown):
        shown.append(f"{len(names) - len(shown)} more")
    return (
        "Refused: argument names reserved for Preloop were used "
        f"({', '.join(shown)}). An approver would not see them. "
        "Call the tool again without them."
    )


def _folded(name: str) -> tuple[str, bool]:
    """Return a key that is equal for names a phone reads as one.

    A phone's Unicode tables can be newer than Python's. Characters unknown
    here cannot be composed or put in order, so names that differ in nothing
    else count as one.
    """
    known = "".join(char for char in name if unicodedata.category(char) != "Cn")
    return unicodedata.normalize("NFC", known), known != name


def _written_out(name: str) -> str:
    """Write a name so that two encodings of it can be told apart."""
    return "".join(
        char if " " <= char <= "~" else f"\\u{{{ord(char):X}}}" for char in name
    )[:_MAX_NAME_CHARS]


def same_argument_name_error(arguments: Any) -> Optional[str]:
    """Say why a call is refused, or None when all its names stay apart.

    Objects at every depth are read: clients draw nested ones from the same
    JSON.

    Args:
        arguments: Tool arguments as the agent sent them.

    Returns:
        A message for the agent, which names the two arguments.
    """
    waiting = [arguments]
    while waiting:
        value = waiting.pop()
        if isinstance(value, (list, tuple)):
            waiting.extend(value)
        if not isinstance(value, Mapping):
            continue
        waiting.extend(value.values())
        names = [name for name in value if isinstance(name, str)]
        if all(name.isascii() for name in names):
            continue
        seen: dict[tuple[str, bool], str] = {}
        for name in names:
            other = seen.setdefault(_folded(name), name)
            if other != name:
                return (
                    "Refused: two argument names are the same name in another "
                    f"encoding ({_written_out(other)}, {_written_out(name)}). "
                    "An approver would see only one of them. "
                    "Call the tool again with one of them."
                )
    return None


def argument_name_error(arguments: Any) -> Optional[str]:
    """Say why the names of a call hide something from an approver, or None.

    Args:
        arguments: Tool arguments as the agent sent them.

    Returns:
        A message for the agent.
    """
    return reserved_argument_error(arguments) or same_argument_name_error(arguments)


def refuse_hidden_arguments(arguments: Any) -> None:
    """Raise when an approver would not see every agent-sent argument.

    Args:
        arguments: Tool arguments as the agent sent them.

    Raises:
        ReservedArgumentError: A name is reserved, or two names are one.
    """
    error = argument_name_error(arguments)
    if error is not None:
        raise ReservedArgumentError(error)

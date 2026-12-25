"""Tell whether the text of an approval alert is the whole call.

The phone apps ask the same before an alert may approve: ``NotificationText``
on iOS and ``isShownIn`` on Android. Where the two differ this follows the
stricter one, so a yes here is a yes on both. A no is always safe: the alert
then says that it is a summary.
"""

import re
from collections.abc import Mapping
from typing import Any, Optional

from preloop.utils.redaction import REDACTED_STRING
from preloop.utils.reserved_arguments import RESERVED_ARGUMENTS
from preloop.utils.visible_text import visible_text

#: First line of an approval alert that does not show the whole call. The apps
#: compare it to write it only once, so it changes together with them.
SUMMARY_NOTE = "Summary only. Open for the full call."

# The phone cuts more than this, or pushes it out of sight.
_MAX_UTF16 = 300
_MAX_LINES = 6
# Never in the text itself: it is one of the characters written out.
_TAKEN = "\x00"
# The apps keep a value under such a name off the screen.
_SECRET_NAMES = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "authorization",
    "authheader",
    "privatekey",
    "credential",
)


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _value_text(name: str, value: Any) -> Optional[str]:
    """Write a value as both apps do.

    Args:
        name: Argument name.
        value: Argument value as stored.

    Returns:
        The text, or None when the apps would not find the value in an alert
        or would write it in different ways: a secret, an object or a list, or
        a number that has more than one spelling.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value) if abs(value) < 2**63 else None
    if isinstance(value, float):
        plain = 1e-4 <= abs(value) < 1e15 and not value.is_integer()
        return str(value) if plain else None
    if not isinstance(value, str) or REDACTED_STRING in value:
        return None
    letters = "".join(char for char in name.lower() if char.isalnum())
    if value and any(marker in letters for marker in _SECRET_NAMES):
        return None
    return visible_text(value)


def shows_whole_call(
    *,
    tool_name: str,
    arguments: Mapping[str, Any],
    title: str,
    subtitle: str,
    body: str,
) -> bool:
    """Tell whether an alert names the tool and holds every argument whole.

    Each argument is taken out of the text once found, the longest first, so
    one that is written inside the value of another does not count.

    Args:
        tool_name: The tool as the agent named it.
        arguments: Arguments of the call, with secrets already masked.
        title: Alert title as sent, hidden characters written out.
        subtitle: Second line as sent, or empty when the transport has none.
        body: Alert body as sent, hidden characters written out.

    Returns:
        True when nothing of the call is missing, shortened or changed.
    """
    text = "\n".join((title, subtitle, body))
    if (
        not tool_name.strip()
        or visible_text(tool_name) != tool_name
        or visible_text(text) != text
        or _utf16_length(text) > _MAX_UTF16
        or text.count("\n") >= _MAX_LINES
    ):
        return False
    written: list[tuple[str, str]] = []
    for name, value in arguments.items():
        if name in RESERVED_ARGUMENTS:
            continue
        value_text = _value_text(name, value)
        if value_text is None:
            return False
        written.append((visible_text(name), value_text))
    written.sort(key=lambda item: -_utf16_length("".join(item)))
    rest = body
    for name, value_text in written:
        value_pattern = re.escape(value_text)
        if value_text in ("true", "false"):
            # Python writes True where JSON has true.
            value_pattern = f"(?i:{value_pattern})"
        found = re.search(
            rf"(?<!\S){re.escape(name)}(?:=|: ){value_pattern}(?=[,?\s]|\Z)", rest
        )
        if found is None:
            return False
        rest = rest[: found.start()] + _TAKEN + rest[found.end() :]
    if tool_name.isascii():
        display = tool_name.replace("_", " ").title()
        for shown in (tool_name, display):
            if subtitle == shown or subtitle.startswith(f"{shown} · "):
                return True
    return re.search(rf"(?<!\S){re.escape(tool_name)}(?=[,?:\s]|\Z)", rest) is not None

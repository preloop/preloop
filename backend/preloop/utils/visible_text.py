"""Write out characters that hide text or turn it around.

An agent chooses the text of its call. A character that is drawn as nothing,
or that reverses what follows, makes a command read as another one. The phone
apps write such characters out on their own pages; a push in the background is
drawn by the system from the raw text, so the server does it for pushes.

The rules are those of the Android app (``VisibleText.kt``), which extend the
list of the iOS app (``ArgumentText.visible``). The console's list is written
from ``HIDDEN_RANGES`` by ``scripts/generate_hidden_characters.py``.
"""

import unicodedata
from typing import Any

HIDDEN_RANGES: tuple[tuple[int, int], ...] = (
    # Controls, except tab and line feed.
    (0x00, 0x08),
    (0x0B, 0x1F),
    (0x7F, 0x9F),
    # Turn the text around, or break the line.
    (0x061C, 0x061C),
    (0x200E, 0x200F),
    (0x2028, 0x202E),
    (0x2066, 0x2069),
    # No width.
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x200B, 0x200B),
    (0x2060, 0x2065),
    (0x206A, 0x206F),
    (0xFEFF, 0xFEFF),
    (0xFFF0, 0xFFFB),
    # Letters and a pattern that are drawn as nothing.
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x2800, 0x2800),
    (0x3164, 0x3164),
    (0xFFA0, 0xFFA0),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    # Tags and more variation selectors, which can carry a whole hidden text.
    (0xE0000, 0xE0FFF),
    # Half of a pair.
    (0xD800, 0xDFFF),
)

_JOINER = 0x200D
_JOINERS = (0x200C, _JOINER)


def _is_hidden(code: int) -> bool:
    return any(first <= code <= last for first, last in HIDDEN_RANGES)


def _is_variation_selector(code: int) -> bool:
    return 0xFE00 <= code <= 0xFE0F


def _is_joining_letter(code: int) -> bool:
    """Arabic to Sinhala, Myanmar, Khmer and Mongolian."""
    return (
        (
            0x0600 <= code <= 0x0DFF
            or 0x1000 <= code <= 0x109F
            or 0x1780 <= code <= 0x18AF
        )
        and not _is_hidden(code)
        and unicodedata.category(chr(code))
        in ("Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc")
    )


def _is_symbol(code: int) -> bool:
    return (
        code >= 0x2190
        and not _is_hidden(code)
        and unicodedata.category(chr(code)) in ("So", "Sk", "Sm")
    )


def _shapes_its_neighbours(points: list[int], index: int) -> bool:
    """Persian, Hindi and emoji need joiners. Anywhere else they do nothing."""
    if index == 0:
        return False
    before = points[index - 1]
    if _is_variation_selector(points[index]):
        return _is_symbol(before)
    if index + 1 >= len(points):
        return False
    after = points[index + 1]
    if _is_joining_letter(before) and _is_joining_letter(after):
        return True
    if _is_variation_selector(before):
        if index < 2:
            return False
        before = points[index - 2]
    return points[index] == _JOINER and _is_symbol(before) and _is_symbol(after)


def visible_text(text: str) -> str:
    r"""Return the text with every hidden or reversing character written out.

    ``U+202E`` becomes ``\u{202E}``. Line feeds, tabs and the joiners that
    Persian, Hindi and emoji are spelled with stay. Running it twice changes
    nothing more.

    Args:
        text: Text from an agent, a worker or a person.

    Returns:
        Text that reads as it is.
    """
    if text.isascii() and text.replace("\n", "").replace("\t", "").isprintable():
        return text
    points = [ord(char) for char in text.replace("\r\n", "\n")]
    return "".join(
        f"\\u{{{code:X}}}"
        if _is_hidden(code)
        or (
            (code in _JOINERS or _is_variation_selector(code))
            and not _shapes_its_neighbours(points, index)
        )
        else chr(code)
        for index, code in enumerate(points)
    )


_ALERT_FIELDS = ("title", "subtitle", "body")


def visible_alert(block: Any) -> Any:
    """Write out hidden characters in the title, subtitle and body of a dict.

    Other fields stay as they came: the apps send some of them back.

    Args:
        block: An alert, a push payload or its ``data``; any other value is
            returned unchanged.

    Returns:
        A copy with readable alert text.
    """
    if not isinstance(block, dict):
        return block
    return {
        key: visible_text(value)
        if key in _ALERT_FIELDS and isinstance(value, str)
        else value
        for key, value in block.items()
    }


def visible_push_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Write out hidden characters in every copy of a push's alert text.

    A payload holds its text in ``aps.alert`` and, for Android and older
    apps, again at the top level and in ``data``.

    Args:
        payload: An APNs payload.

    Returns:
        A copy with readable title, subtitle and body.
    """
    shown: dict[str, Any] = visible_alert(payload)
    if isinstance(shown.get("data"), dict):
        shown["data"] = visible_alert(shown["data"])
    aps = shown.get("aps")
    if isinstance(aps, dict):
        alert = aps.get("alert")
        shown["aps"] = {
            **aps,
            **(
                {"alert": visible_text(alert)}
                if isinstance(alert, str)
                else {"alert": visible_alert(alert)}
                if isinstance(alert, dict)
                else {}
            ),
        }
    return shown

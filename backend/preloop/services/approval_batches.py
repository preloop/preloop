"""Summarize already filtered chat arguments like the console approval cards."""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal, localcontext
from typing import Any

from preloop.utils.visible_text import visible_text

_FIELDS = ("amount", "amount_minor", "total", "price", "refund_amount")
_LIMIT = 30
_CHAT_LIMIT = 1000
_Unit = tuple[str, ...]
_Amount = tuple[str, _Unit, Decimal]


def _unit(row: dict[str, Any], inherited: _Unit) -> _Unit:
    """An explicit unknown unit must not fall back to the parent's currency."""
    labels = []
    for key in ("currency", "unit", "units"):
        if key in row:
            value = row[key]
            if (
                not isinstance(value, str)
                or not value.strip()
                or re.search(r"redacted|^\[|^\*+$", value, re.I)
            ):
                value = "(unit hidden)"
            labels.append(value)
    return tuple(labels) or inherited


def _number(value: Any) -> Decimal | None:
    """Read plain decimal strings or finite JSON numbers, excluding booleans."""
    if isinstance(value, str):
        if len(value) > 512 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
            return None
    elif type(value) not in (int, float) or abs(value) > 2**53 - 1:
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _line(items: list[Any], inherited: _Unit, budget: int) -> str:
    """Fit whole amount labels and count omissions before the provider preview."""
    groups: Counter[_Amount] = Counter()
    precision: dict[_Amount, int] = {}
    unreadable = partial = 0
    has_field = False
    for item in items:
        row = item if isinstance(item, dict) else {}
        unit = _unit(row, inherited)
        missing = 0
        found = False
        for key in _FIELDS:
            if key not in row:
                continue
            has_field = True
            amount = _number(row[key])
            if amount is None:
                missing += 1
                continue
            found = True
            group = (key, unit, amount)
            groups[group] += 1
            digits = len(format(amount, "f").partition(".")[2])
            precision[group] = max(precision.get(group, 0), digits)
        if found:
            partial += missing
        else:
            unreadable += 1
    if not has_field:
        return ""
    parts = [f"{len(items)} item" + ("s" if len(items) != 1 else "")]
    if unreadable:
        verb = "item has" if unreadable == 1 else "items have"
        parts.append(f"{unreadable} {verb} no readable amount")
    if partial:
        parts.append(f"{partial} unreadable amount" + ("s" if partial != 1 else ""))
    if not groups:
        return " · ".join(parts)

    ordered = sorted(groups, key=lambda group: group[2], reverse=True)
    field, unit, _ = ordered[0]
    same_field = all(key == field for key, _, _ in ordered)
    comparable = same_field and all(u == unit for _, u, _ in ordered)

    def label(group: _Amount) -> str:
        key, suffix, value = group
        number = f"{value:.{precision[group]}f}"
        return " ".join(filter(None, ("" if same_field else key, number, *suffix)))

    if same_field and field != "amount":
        parts.append(field)
    if (
        comparable
        and unit
        and "(unit hidden)" not in unit
        and not unreadable
        and not partial
    ):
        with localcontext() as context:
            # At most 512 integer and 512 fractional digits, plus carries.
            context.prec = 1024 + len(str(len(items)))
            total = sum(group[2] * count for group, count in groups.items())
        parts.append(f"Total {total:.{max(precision.values())}f} {' '.join(unit)}")
    if unreadable or partial:
        parts.append("Visible amounts")
    parts.append(("Highest " if comparable else "Highest number ") + label(ordered[0]))
    for count in range(min(_LIMIT, len(ordered)), 0, -1):
        shown = ordered[:count]
        extra = []
        omitted = len(ordered) - count
        if omitted:
            extra.append(
                ("Lowest " if comparable else "Lowest number ") + label(ordered[-1])
            )
            if count > 1:
                shown[-1] = ordered[-1]
            noun = "amount" if omitted == 1 else "amounts"
            extra.append(f"{omitted} distinct {noun} not listed")
        for group in shown:
            prefix = f"{groups[group]} × " if groups[group] > 1 else ""
            extra.append(prefix + label(group))
        line = visible_text(" · ".join(parts + extra))
        if len(line.encode("utf-16-le", errors="replace")) <= 2 * budget:
            return line
    noun = "amount" if len(groups) == 1 else "amounts"
    return f"{parts[0]} · {len(groups)} distinct {noun} not listed. Open in Preloop."


def chat_batch_summary(arguments: dict[str, Any]) -> str:
    """Describe only batches that survived the channel's content filter.

    Args:
        arguments: Redacted, content-filtered arguments allowed on this card.

    Returns:
        A bounded summary with one line per amount-bearing list.
    """
    lines: list[str] = []
    overflow = "More batch amounts not shown. Open in Preloop."
    remaining = _CHAT_LIMIT - len(overflow) - 1
    pending: list[tuple[Any, str, _Unit]] = [(arguments, "", ())]
    while pending:
        value, path, inherited = pending.pop()
        if isinstance(value, dict):
            unit = _unit(value, inherited)
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    pending.append((child, f"{path}.{key}" if path else key, unit))
        elif isinstance(value, list):
            summary = _line(value, inherited, remaining - len(path) - 3)
            if summary:
                line = f"{visible_text(path)} · {summary}"
                line = " ".join(line.split())
                size = len(line.encode("utf-16-le", errors="replace")) // 2 + 1
                if size > remaining:
                    lines.append(overflow)
                    break
                lines.append(line)
                remaining -= size
            for index, item in enumerate(value):
                if isinstance(item, (dict, list)):
                    pending.append((item, f"{path}[{index}]", inherited))
    return "\n".join(lines)

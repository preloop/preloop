"""Resolver for named webhook inputs (``{{inputs.<name>}}``, #1415)."""

from __future__ import annotations

from typing import Any, Mapping

from preloop.models.crud import crud_flow

from .base import PromptResolver, ResolverContext

#: Longest string, in bytes, a mapped input may substitute inline.
INLINE_INPUT_MAX_BYTES = 256


def resolve_json_path(payload: Any, path: str) -> Any:
    """Resolve a dotted path; numeric segments index lists, misses are None."""
    from preloop.services.flow_trigger_service import FlowTriggerService

    return FlowTriggerService._resolve_json_path(payload, path)


def is_inline_input(value: Any) -> bool:
    """Whether a mapped input value may be substituted into the template.

    Args:
        value: The resolved input value.

    Returns:
        True for a number, a boolean, or a string of at most 256 bytes with
        no whitespace, control character, ``<`` or ``>``. Everything else
        (prose, multi-line text, objects, lists) belongs in the data block.
    """
    if isinstance(value, (bool, int, float)):
        return True
    if not isinstance(value, str):
        return False
    if len(value.encode("utf-8")) > INLINE_INPUT_MAX_BYTES:
        return False
    return not any(
        char.isspace() or char in "<>" or ord(char) < 32 or ord(char) == 127
        for char in value
    )


class InputsResolver(PromptResolver):
    """Placeholders for the flow's ``webhook_config.inputs`` mapping.

    ``{{inputs.<name>}}`` reads the mapped path from the raw trigger payload
    and falls back to the mapping's default when the path is missing, null or
    an empty string. A missing value with a null default is an empty string.
    A name that is not in the mapping stays unresolved.
    """

    @property
    def prefix(self) -> str:
        """Return the placeholder prefix this resolver handles."""
        return "inputs"

    async def resolve(self, path: str, context: ResolverContext) -> Any:
        """Resolve one named input.

        Args:
            path: The input name.
            context: Resolver context; ``flow_id`` selects the mapping.

        Returns:
            The mapped value, its default, an empty string, or None when the
            name is not in the flow's mapping.
        """
        flow = crud_flow.get(context.db, id=context.flow_id)
        config = getattr(flow, "webhook_config", None) if flow is not None else None
        mapping = config.get("inputs") if isinstance(config, Mapping) else None
        entry = mapping.get(path) if isinstance(mapping, Mapping) else None
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str):
            return None
        payload = (context.trigger_event_data or {}).get("payload")
        value = resolve_json_path(payload, entry["path"])
        if value is None or value == "":
            value = entry.get("default")
        return "" if value is None else value

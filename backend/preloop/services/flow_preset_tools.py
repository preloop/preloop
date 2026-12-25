"""Track the tool list on drafts derived from a preset."""

from typing import Any, cast

from preloop.models import models, schemas
from preloop.services.mcp_config_service import DEFAULT_TOOL_SERVER
from preloop.utils.hashing import compute_content_hash


def _matches_classic_mapping(tools: list[dict[str, Any]], source: object) -> bool:
    """Recognize only a lossless mapPresetTools projection of the entire list."""
    if not isinstance(source, list) or len(tools) != len(source):
        return False

    for submitted, original in zip(tools, source, strict=True):
        # The wizard discards extra keys and picks one of two competing names.
        # Neither is sufficient evidence that the descriptor stayed the same.
        if not isinstance(original, dict):
            return False
        if original.keys() - {"server_name"} not in ({"name"}, {"tool_name"}):
            return False
        server = original.get("server_name", DEFAULT_TOOL_SERVER)
        name = original.get("tool_name", original.get("name"))
        if not all(
            isinstance(value, str) and value.strip() for value in (server, name)
        ):
            return False
        if submitted != {"server_name": server, "tool_name": name}:
            return False
    return True


def initialize_preset_tools(flow_in: schemas.FlowCreate, preset: models.Flow) -> None:
    """Keep the original hash even when the first save removes tools."""
    source: object = preset.allowed_mcp_tools or []
    flow_in.source_tools_hash = compute_content_hash(source)
    # Omission has the same schema default as an explicit clear.
    flow_in.tools_customized = (
        "allowed_mcp_tools" in flow_in.model_fields_set
        and compute_content_hash(flow_in.allowed_mcp_tools) != flow_in.source_tools_hash
        and not _matches_classic_mapping(flow_in.allowed_mcp_tools, source)
    )


def _matches_saved_mapping(
    tools: list[dict[str, Any]], baseline: str, preset: models.Flow | None
) -> bool:
    """Use a projection only when the original descriptors match the saved hash."""
    if preset is not None and preset.is_preset:
        source: object = preset.allowed_mcp_tools or []
        if compute_content_hash(source) == baseline:
            return _matches_classic_mapping(tools, source)

    # The preset may have advanced. Shipped presets use name-only builtins
    # alongside explicit external pairs. Verify both the complete old hash
    # and the forward mapping before accepting this possible representation.
    candidate = [
        {"name": tool.get("tool_name")}
        if tool.get("server_name") == DEFAULT_TOOL_SERVER
        else tool
        for tool in tools
    ]
    return compute_content_hash(candidate) == baseline and _matches_classic_mapping(
        tools, candidate
    )


def track_preset_tool_update(
    flow_in: schemas.FlowUpdate, flow: models.Flow, preset: models.Flow | None
) -> None:
    """Protect edits against the saved baseline, even if the preset has moved."""
    fields = flow_in.model_fields_set
    baseline = cast(str | None, flow.source_tools_hash)
    # A full client payload cannot replace the baseline or undo an earlier edit.
    if "source_tools_hash" in fields:
        flow_in.source_tools_hash = baseline
    if "tools_customized" in fields:
        flow_in.tools_customized = bool(flow.tools_customized)
    if "allowed_mcp_tools" not in fields:
        return

    tools = flow_in.allowed_mcp_tools or []
    submitted_hash = compute_content_hash(tools)
    if submitted_hash == baseline:
        return
    if flow.tools_customized and submitted_hash == compute_content_hash(
        flow.allowed_mcp_tools or []
    ):
        return
    if baseline and _matches_saved_mapping(tools, baseline, preset):
        return

    flow_in.tools_customized = True
    flow_in.preset_update_available = False

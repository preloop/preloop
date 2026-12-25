"""Tracked tools on a preset draft and subsequent saves."""

from copy import deepcopy
from typing import Any

import pytest

from preloop.models import models, schemas
from preloop.services.flow_preset_tools import (
    initialize_preset_tools,
    track_preset_tool_update,
)
from preloop.utils.hashing import compute_content_hash

_BUILTIN = {"server_name": "preloop-mcp", "tool_name": "example"}
_EXTERNAL = {"server_name": "other", "tool_name": "example"}
_SOURCE = [{"name": "example"}, _EXTERNAL]
_CLASSIC = [_BUILTIN, _EXTERNAL]


@pytest.mark.parametrize(
    ("source", "submitted", "customized"),
    [
        ([], [], False),
        ([{"name": "example"}], [_BUILTIN], False),
        ([{"name": "example"}], [_EXTERNAL], True),
        ([{"name": "example"}], [dict(_BUILTIN, tool_name="different")], True),
        (_SOURCE, _SOURCE, False),
        (_SOURCE, _CLASSIC, False),
        ([{"tool_name": "example"}], [_BUILTIN], False),
        ([{"server_name": "other", "name": "example"}], [_EXTERNAL], False),
        (_SOURCE, [], True),
        (_SOURCE, [_BUILTIN], True),
        ([], [_EXTERNAL], True),
        (_SOURCE, [_BUILTIN, _BUILTIN], True),
        (_SOURCE, [_EXTERNAL, _BUILTIN], True),
        ([_BUILTIN, _BUILTIN], [_BUILTIN], True),
        ([_EXTERNAL], [{"name": "example"}], True),
        ([{"name": "another", "tool_name": "example"}], [_BUILTIN], True),
        ([{"name": "example", "server_name": ""}], [_BUILTIN], True),
        ([{"name": "example", "server_id": "a"}], [_BUILTIN], True),
        ([_BUILTIN], [dict(_BUILTIN, server_id="a")], True),
        ([dict(_BUILTIN, extra=True)], [dict(_BUILTIN, extra=1)], True),
        ([dict(_BUILTIN, extra=True)], [dict(_BUILTIN, extra=True)], False),
    ],
    ids=[
        "empty",
        "reviewer",
        "wrong-owner",
        "rename",
        "exact",
        "classic",
        "tool-only",
        "explicit-owner",
        "clear",
        "remove",
        "add",
        "different-server",
        "reorder",
        "duplicate",
        "missing-server",
        "conflict",
        "empty-server",
        "lost-id",
        "added-id",
        "metadata-type",
        "exact-metadata",
    ],
)
def test_tracked_tools_on_create_and_edit(
    source: list[dict[str, Any]], submitted: list[dict[str, Any]], customized: bool
) -> None:
    """Only a full copy or its lossless wizard mapping stays subscribed."""
    preset = models.Flow(is_preset=True, is_enabled=False, allowed_mcp_tools=source)
    original = deepcopy(submitted)
    draft = schemas.FlowCreate(
        trigger_event_source=None,
        name="Draft",
        prompt_template="Example",
        agent_config={},
        is_enabled=False,
        allowed_mcp_tools=submitted,
        tools_customized=not customized,
        source_tools_hash="from client",
    )
    initialize_preset_tools(draft, preset)
    assert draft.allowed_mcp_tools == original
    assert draft.source_tools_hash == compute_content_hash(source)
    assert draft.tools_customized is customized

    flow = models.Flow(
        is_enabled=False,
        allowed_mcp_tools=source,
        source_tools_hash=draft.source_tools_hash,
        tools_customized=False,
    )
    edit = schemas.FlowUpdate.model_validate({"allowed_mcp_tools": submitted})
    track_preset_tool_update(edit, flow, preset)
    changes = edit.model_dump(exclude_unset=True)
    assert changes["allowed_mcp_tools"] == original
    assert changes.get("tools_customized", False) is customized
    assert ("preset_update_available" in changes) is customized


def test_omission_is_distinct_from_clearing() -> None:
    """Keep the create default and leave omitted update fields alone."""
    preset = models.Flow(is_preset=True, is_enabled=False, allowed_mcp_tools=_SOURCE)
    draft = schemas.FlowCreate(
        trigger_event_source=None,
        name="Draft",
        prompt_template="Example",
        agent_config={},
        is_enabled=False,
    )
    initialize_preset_tools(draft, preset)
    assert draft.allowed_mcp_tools == []
    assert draft.tools_customized is False
    assert draft.source_tools_hash == compute_content_hash(_SOURCE)

    flow = models.Flow(**draft.model_dump())
    omitted = schemas.FlowUpdate.model_validate({})
    track_preset_tool_update(omitted, flow, preset)
    assert omitted.model_dump(exclude_unset=True) == {}
    cleared: list[dict[str, Any]] | None
    for cleared in ([], None):
        edit = schemas.FlowUpdate.model_validate({"allowed_mcp_tools": cleared})
        track_preset_tool_update(edit, flow, preset)
        assert edit.tools_customized is True
        assert edit.allowed_mcp_tools == cleared


def test_resending_mapped_selection_keeps_original_baseline() -> None:
    """An identical Classic edit preserves eligibility and a pending notice."""
    preset = models.Flow(is_preset=True, is_enabled=False, allowed_mcp_tools=_SOURCE)
    flow = models.Flow(
        is_enabled=False,
        allowed_mcp_tools=_CLASSIC,
        tools_customized=False,
        source_tools_hash=compute_content_hash(_SOURCE),
        preset_update_available=True,
    )
    edit = schemas.FlowUpdate.model_validate({"allowed_mcp_tools": _CLASSIC})
    track_preset_tool_update(edit, flow, preset)
    assert edit.model_dump(exclude_unset=True) == {"allowed_mcp_tools": _CLASSIC}

    # The current preset may have changed since the copy was last synced.
    preset = models.Flow(
        is_preset=True, is_enabled=False, allowed_mcp_tools=[{"name": "example"}]
    )
    track_preset_tool_update(edit, flow, preset)
    assert edit.model_dump(exclude_unset=True) == {"allowed_mcp_tools": _CLASSIC}
    changed = schemas.FlowUpdate.model_validate({"allowed_mcp_tools": [_BUILTIN]})
    track_preset_tool_update(changed, flow, preset)
    assert changed.tools_customized is True
    assert "source_tools_hash" not in changed.model_fields_set


def test_edit_cannot_reset_stored_tracking() -> None:
    """A saved customization survives client flags and a return to the source."""
    preset = models.Flow(is_preset=True, is_enabled=False, allowed_mcp_tools=_SOURCE)
    flow = models.Flow(
        is_enabled=False,
        allowed_mcp_tools=[],
        tools_customized=True,
        source_tools_hash=compute_content_hash(_SOURCE),
    )
    edit = schemas.FlowUpdate(
        trigger_event_source=None,
        allowed_mcp_tools=_SOURCE,
        source_tools_hash="from client",
        tools_customized=False,
    )
    track_preset_tool_update(edit, flow, preset)
    changes = edit.model_dump(exclude_unset=True)
    assert changes.get("tools_customized", True) is True
    assert (
        changes.get("source_tools_hash", flow.source_tools_hash)
        == flow.source_tools_hash
    )

    unchanged = schemas.FlowUpdate.model_validate({"allowed_mcp_tools": []})
    track_preset_tool_update(unchanged, flow, preset)
    assert unchanged.model_dump(exclude_unset=True) == {"allowed_mcp_tools": []}


def test_missing_baseline_cannot_prove_equivalence() -> None:
    """Matching the current preset alone is insufficient on an old copy."""
    preset = models.Flow(is_preset=True, is_enabled=False, allowed_mcp_tools=_SOURCE)
    flow = models.Flow(
        is_enabled=False,
        allowed_mcp_tools=_CLASSIC,
        tools_customized=False,
        source_tools_hash=None,
    )
    edit = schemas.FlowUpdate.model_validate({"allowed_mcp_tools": _CLASSIC})
    track_preset_tool_update(edit, flow, preset)
    assert edit.tools_customized is True

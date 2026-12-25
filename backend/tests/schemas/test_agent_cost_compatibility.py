"""Compatibility of nullable agent spend with the earlier numeric reader."""

import json

import pytest
from pydantic import BaseModel, ValidationError

from preloop.schemas.gateway_usage import (
    AccountManagedAgentListResponse,
    ManagedAgentDetailResponse,
    ManagedAgentSummary,
)
from preloop.schemas.resource_share import SharedResourceRead


class _LegacyAgent(BaseModel):
    """The earlier reader required a source and defaulted missing spend to zero."""

    session_source_id: str
    estimated_cost: float = 0.0


class _LegacyList(BaseModel):
    """Keep the shared alternative so it cannot mask an invalid agent."""

    items: list[SharedResourceRead | _LegacyAgent]


@pytest.mark.parametrize(("withheld", "unpriced"), [(True, None), (False, 1)])
def test_omitting_unavailable_spend_creates_a_false_legacy_zero(
    withheld: bool, unpriced: int | None
) -> None:
    """Readers must accept explicit null and preserve the reason for it."""
    row = {
        "id": "agent-1",
        "display_name": "Example",
        "session_source_type": "runtime",
        "session_source_id": "source-1",
        "enrolled_via": "cli",
        "last_seen_at": "2026-01-01T00:00:00Z",
        "total_requests": 1,
        "token_usage": {"total_tokens": 160},
        "estimated_cost": None,
        "cost_withheld": withheld,
        "cost_unpriced_requests": unpriced,
    }
    wire = json.dumps({"items": [row]})
    listed = AccountManagedAgentListResponse.model_validate_json(wire, strict=True)
    detail = ManagedAgentDetailResponse.model_validate_json(
        json.dumps({"agent": row}), strict=True
    )
    assert listed.items == [detail.agent]
    assert detail.agent.estimated_cost is None
    assert detail.agent.cost_withheld is withheld
    assert detail.agent.cost_unpriced_requests == unpriced
    with pytest.raises(ValidationError) as exc:
        _LegacyList.model_validate_json(wire, strict=True)
    assert any(
        error["loc"] == ("items", 0, "_LegacyAgent", "estimated_cost")
        and error["type"] == "float_type"
        for error in exc.value.errors()
    )

    del row["estimated_cost"]
    omitted = json.dumps({"items": [row]})
    legacy = _LegacyList.model_validate_json(omitted, strict=True).items[0]
    current = AccountManagedAgentListResponse.model_validate_json(
        omitted, strict=True
    ).items[0]
    assert isinstance(legacy, _LegacyAgent) and legacy.estimated_cost == 0.0
    assert isinstance(current, ManagedAgentSummary) and current == detail.agent

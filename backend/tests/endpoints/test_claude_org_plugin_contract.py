"""The published plugin contract matches the server (issues #2863, #2864).

``tests/fixtures/claude_org_plugin/contract.json`` is what the plugin builds
against. These tests run its examples through the real routes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from preloop.schemas.claude_org_device import (
    BOOTSTRAP_REASONS,
    REPORTABLE_BOOTSTRAP_STATES,
    ClaudeOrgDeviceClaim,
    ClaudeOrgDeviceClaimResult,
    ClaudeOrgDeviceStatus,
)
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    ORG,
    account_admin,
    org,
)

CONTRACT = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures/claude_org_plugin/contract.json"
    ).read_text()
)


def test_claim_example_round_trips_through_the_route(
    client: TestClient,
    org: dict[str, Any],  # noqa: F811 (imported fixture)
) -> None:
    """protects=the published claim request is accepted and the response has
    exactly the published keys; fails_when=the route renames or adds a field
    the plugin parses; no_claim=the plugin's own parser (#2863)."""
    claim = CONTRACT["claim"]
    body = {**claim["request"], "org": org["id"], "claude_org_id": ORG}
    ClaudeOrgDeviceClaim.model_validate(body)
    response = client.post(
        claim["path"], json=body, headers={"Authorization": f"Bearer {org['key']}"}
    )
    assert response.status_code == 200, response.text
    assert set(response.json()) == set(claim["response_200"])
    ClaudeOrgDeviceClaimResult.model_validate(claim["response_200"])
    status = CONTRACT["status"]
    sent = client.post(
        status["path"],
        json=status["request"],
        headers={"Authorization": f"Bearer {response.json()['token']}"},
    )
    assert sent.status_code == 200, sent.text
    assert sent.json() == status["response_200"]


def test_status_enums_match_the_server() -> None:
    """protects=the published states and reasons are the server's lists;
    fails_when=either side adds a value the other does not know;
    no_claim=none beyond protects."""
    status = CONTRACT["status"]
    assert tuple(status["states"]) == REPORTABLE_BOOTSTRAP_STATES
    assert set(status["reasons"]) == BOOTSTRAP_REASONS
    ClaudeOrgDeviceStatus.model_validate(status["request"])

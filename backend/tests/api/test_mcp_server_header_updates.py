"""Header decisions for legacy and reviewed server updates, before persistence."""

from inspect import unwrap
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from preloop.api.endpoints import mcp_servers, upstream_connections
from preloop.models import models
from preloop.models.schemas.mcp_server import MCPServerUpdate, ReviewedMCPServerUpdate

REVISION = UUID(int=1)
FORM: dict[str, object] = {
    "name": "Renamed",
    "url": "https://example.com/mcp",
    "transport": "http-streaming",
    "connection_mode": "per_member",
    "auth_type": "oauth",
    "auth_config": {},
    "tool_prefix": None,
}
HEADER = {"agent_key_header": "Authorization"}
CHANGED = {**FORM, **HEADER}
CURRENT = {**CHANGED, "expected_grant_revision": str(REVISION)}


@pytest.mark.parametrize(
    ("payload", "reviewed", "expected"),
    [
        pytest.param(CHANGED, False, 409, id="default-from-older-detail"),
        pytest.param(
            {**CHANGED, "expected_grant_revision": None}, False, 409, id="null-revision"
        ),
        pytest.param(
            {**FORM, "agent_key_header": "X-Previous"}, False, 409, id="old-custom"
        ),
        pytest.param(FORM, False, None, id="omitted-header"),
        pytest.param({**FORM, "agent_key_header": "X-Current"}, False, None, id="same"),
        pytest.param(HEADER, False, None, id="targeted"),
        pytest.param({**HEADER, "auth_type": "oauth"}, False, None, id="no-mode"),
        pytest.param(
            {**HEADER, "connection_mode": "per_member"}, False, None, id="no-auth-type"
        ),
        pytest.param(
            {**CHANGED, "expected_connection_review": "1" * 64},
            False,
            409,
            id="caller-review-alone",
        ),
        pytest.param(
            {**HEADER, "expected_grant_revision": str(UUID(int=2))},
            False,
            409,
            id="stale-targeted",
        ),
        pytest.param(CURRENT, False, None, id="current-legacy"),
        pytest.param(CURRENT, True, None, id="current-reviewed"),
        pytest.param(
            {**CHANGED, "expected_grant_revision": str(UUID(int=2))},
            True,
            409,
            id="stale-reviewed",
        ),
        pytest.param(
            {**CURRENT, "expected_connection_review": "0" * 64},
            True,
            409,
            id="stale-caller-review",
        ),
        pytest.param(
            {**CURRENT, "expected_connection_review": "1" * 64},
            True,
            None,
            id="fresh-caller-review",
        ),
        pytest.param(CHANGED, False, 403, id="admin-before-conflict"),
    ],
)
def test_header_update_decision(
    payload: dict[str, object], reviewed: bool, expected: int | None
) -> None:
    """Reject stale form echoes while preserving targeted and reviewed edits."""
    server = models.MCPServer(
        id=UUID(int=3),
        name="Original",
        url=FORM["url"],
        transport=FORM["transport"],
        connection_mode="per_member",
        auth_type="oauth",
        agent_key_header="X-Current",
        grant_revision=REVISION,
    )
    schema = ReviewedMCPServerUpdate if reviewed else MCPServerUpdate
    body = schema.model_validate(payload)
    stop = HTTPException(418, "Stop before updating")
    with (
        patch.object(mcp_servers, "_lock_server_for_edit", return_value=server),
        patch.object(mcp_servers, "filter_viewable", return_value=[server]),
        patch.object(
            upstream_connections.tool_sets, "can_manage", return_value=expected != 403
        ),
        patch.object(
            upstream_connections,
            "preview_mode_change",
            return_value={"review": "1" * 64},
        ),
        patch.object(mcp_servers.crud_mcp_server, "update", side_effect=stop) as update,
        pytest.raises(HTTPException) as error,
    ):
        unwrap(mcp_servers.update_mcp_server)(
            server_id=server.id,
            server_update=body,
            current_user=models.User(),
            db=Mock(spec_set=[]),
        )

    if expected is not None:
        update.assert_not_called()
        assert error.value.status_code == expected
        if expected == 409 and payload.get("expected_grant_revision") is None:
            assert error.value.detail == (
                "Your edits were not saved. Keep this form open for comparison. "
                "When ready, open the latest Classic console in another tab to "
                "review the header and affected callers."
            )
        else:
            assert "latest Classic console" not in error.value.detail
    else:
        assert error.value is stop
        update.assert_called_once()
        assert update.call_args.kwargs["obj_in"] == {
            k: v for k, v in payload.items() if not k.startswith("expected_")
        }
        assert update.call_args.kwargs["allow_connection_reset"] == (
            not reviewed or "expected_connection_review" in payload
        )


def test_header_nullability() -> None:
    """Neither the header nor a mandatory reviewed revision accepts null."""
    with pytest.raises(ValidationError):
        MCPServerUpdate.model_validate({"agent_key_header": None})
    with pytest.raises(ValidationError):
        ReviewedMCPServerUpdate.model_validate(
            {**CHANGED, "expected_grant_revision": None}
        )

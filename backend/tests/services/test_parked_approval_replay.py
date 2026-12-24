"""Integration coverage for approved MCP calls across a Flow park."""

import json
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.db.session import SyncApprovalSession
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
from preloop.services import approval_park, dynamic_fastmcp
from preloop.services.approval_attribution import attribution_from_user_context
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.initialize_mcp import initialize_mcp_with_tools


def _caller(
    db: Session, user: models.User, flow: models.Flow, execution_id: UUID
) -> UserContext:
    """Build the MCP caller from the runtime key minted for this execution."""
    _, key_id = create_flow_runtime_token(db, flow=flow, execution_id=execution_id)
    assert key_id
    auth = MagicMock(spec=AuthenticatedUser)
    auth.access_token = MagicMock(
        user=user, api_key=crud.crud_api_key.get(db, id=key_id)
    )
    with (
        patch.object(dynamic_fastmcp, "get_db", return_value=iter([db])),
        patch.object(db, "close"),
    ):
        caller = dynamic_fastmcp.create_user_context_from_scope({"user": auth})
    assert caller is not None
    return caller


async def _resume(
    db: Session, test_user: models.User
) -> tuple[models.Flow, models.ApprovalRequest, UserContext]:
    """Park a Flow on a pending MCP call and approve it after runtime release."""
    account_id = str(test_user.account_id)
    flow = crud.crud_flow.create(
        db,
        account_id=test_user.account_id,
        flow_in=FlowCreate(
            name="Document review",
            prompt_template="Read the document",
            agent_type="codex",
            agent_config={"sandbox_type": "exec"},
            trigger_event_source="github",
            trigger_event_types=["issue_opened"],
            allowed_mcp_tools=[{"tool_name": "docs_read"}],
            account_id=test_user.account_id,
        ),
    )
    runs = crud.crud_flow_execution
    original = runs.create(
        db, obj_in=FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
    )
    source = _caller(db, test_user, flow, original.id)
    attribution = attribution_from_user_context(source)
    workflow = crud.crud_approval_workflow.create(
        db, account_id=account_id, obj_in={"name": "Review", "approval_type": "slack"}
    )
    config = crud.crud_tool_configuration.create(
        db,
        config_in=ToolConfigurationCreate(
            account_id=account_id, tool_source="mcp", tool_name="docs_read"
        ),
    )
    request = crud.crud_approval_request.create(
        db,
        obj_in={
            "account_id": account_id,
            "approval_workflow_id": workflow.id,
            "tool_configuration_id": config.id,
            "tool_name": config.tool_name,
            "tool_args": {"item": 1},
            "execution_id": attribution.execution_id,
            "api_key_id": attribution.api_key_id,
            "rule_context": {"mcp_execution": "poll"},
        },
    )
    assert runs.request_park(
        db, execution_id=original.id, approval_request_id=request.id
    )
    assert runs.confirm_park(db, execution_id=original.id, compute_seconds=1)
    crud.crud_api_key.deactivate(db, key_id=attribution.api_key_id)
    crud.crud_approval_request.update(db, db_obj=request, obj_in={"status": "approved"})
    with (
        patch(
            "preloop.models.db.session.get_session_factory",
            return_value=lambda: nullcontext(db),
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
            return_value=True,
        ),
        patch("preloop.services.flow_execution_dispatcher.dispatch_execute"),
        patch(
            "preloop.services.model_routing.prepare_execution_routing",
            side_effect=lambda db, flow, details, **kwargs: details,
        ),
    ):
        (resumed,) = await approval_park.resume_parked_executions(request.id)
    assert resumed == str(original.resume_execution_id)
    caller = _caller(db, test_user, flow, UUID(resumed))
    assert caller.flow_execution_id != request.execution_id
    assert caller.api_key_id != source.api_key_id

    return flow, request, caller


@pytest.mark.asyncio
async def test_parked_approval_replay(
    db_session: Session, test_user: models.User
) -> None:
    """Only the linked caller can execute the approved call or read its result."""
    db = db_session
    flow, request, caller = await _resume(db, test_user)
    account_id = str(test_user.account_id)
    # Copying the resume payload into a different run grants no access.
    resumed = crud.crud_flow_execution.get(db, id=caller.flow_execution_id)
    assert resumed is not None
    other = crud.crud_flow_execution.create(
        db,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id,
            status="RUNNING",
            trigger_event_details=resumed.trigger_event_details,
        ),
    )
    unrelated = _caller(db, test_user, flow, other.id)

    server = initialize_mcp_with_tools()
    tool = await server.get_tool("get_approval_status")
    told: list[tuple[str, bool, str]] = []

    async def announce(
        _service: Any, row: models.ApprovalRequest, kind: str, extra: Any, **kw: Any
    ) -> None:
        """Keep what an open page would hear."""
        assert (kind, kw) == ("updated", {"webhook": False})
        told.append((row.status, row.awaiting_poll, extra["call_state"]))

    async def poll(context: UserContext) -> dict[str, Any]:
        """Poll the registered tool under the given credential."""
        with patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=context,
        ):
            return json.loads(await tool.fn(request_id=str(request.id)))

    with (
        patch(
            "preloop.models.db.session.get_async_db_session",
            side_effect=lambda: nullcontext(SyncApprovalSession(db)),
        ),
        patch("preloop.services.approval_service.enqueue_approval_audit"),
        patch(
            "preloop.services.approval_service.ApprovalService"
            "._broadcast_approval_update",
            announce,
        ),
        patch.object(
            server, "call_registered_tool_without_policy", return_value="document"
        ) as replay,
    ):
        denied = {
            "error": f"Approval request '{request.id}' not found or access denied"
        }
        assert await poll(unrelated) == denied
        other_account = crud.crud_account.create(
            db, obj_in={"organization_name": "Other organization"}
        )
        with patch.object(caller, "account_id", str(other_account.id)):
            assert await poll(caller) == denied
        for field in (
            "flow_id",
            "user_id",
            "runtime_principal_id",
            "runtime_principal_type",
            "managed_agent_id",
        ):
            with patch.object(caller, field, str(uuid4())):
                assert await poll(caller) == denied, field
        with patch.object(caller, "allowed_flow_tools", []):
            assert await poll(caller) == denied
        replay.assert_not_awaited()
        assert told == []
        assert request.awaiting_poll is True

        response = await poll(caller)
        assert response.get("tool_result") == {"text": "document"}, response
        assert (await poll(caller))["tool_result"] == {"text": "document"}
        # The run is told once, when it starts and when it ends.
        assert told == [
            ("approved", False, "running"),
            ("approved", False, "executed"),
        ]
        assert await poll(unrelated) == denied
        replay.assert_awaited_once_with(
            f"account_{account_id.replace('-', '_')}_docs_read",
            {"item": 1},
            account_id=account_id,
        )

        # Inconsistent lineage or a different park cannot authorize the cache.
        original = crud.crud_flow_execution.get(db, id=request.execution_id)
        assert original is not None
        for field, value in (
            ("root_execution_id", uuid4()),
            ("park_kind", "children"),
            ("park_request_id", uuid4()),
        ):
            previous = getattr(original, field)
            crud.crud_flow_execution.update(db, db_obj=original, obj_in={field: value})
            assert await poll(caller) == denied, field
            crud.crud_flow_execution.update(
                db, db_obj=original, obj_in={field: previous}
            )
        crud.crud_approval_request.update(
            db, db_obj=request, obj_in={"api_key_id": None}
        )
        assert await poll(caller) == denied

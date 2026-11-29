"""report_outcome over the real MCP endpoint, and its service rules (AC 12)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_workflow
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.services import outcome_matching as matching
from preloop.tools.builtin_defs import REPORT_OUTCOME_TOOL
from tests import outcomes_support as support
from tests.api.test_artifact_deposit import _session, _token
from tests.api import test_deposit_artifact_mcp as deposit_mcp

TOOL = "report_outcome"
#: The MCP harness of the deposit tests: every get_db joins the test session.
shared_db = deposit_mcp.shared_db
_mcp = deposit_mcp._mcp


@pytest.fixture(autouse=True)
def _fresh_cache() -> Any:
    matching.invalidate_definitions()
    yield
    matching.invalidate_definitions()


def _enable(db: Session, account_id: Any) -> None:
    db.add(
        models.ToolConfiguration(
            account_id=account_id,
            tool_name=TOOL,
            tool_source="builtin",
            is_enabled=True,
        )
    )
    db.flush()


def _reported(
    db: Session, account_id: Any, reported_type: str = "ticket_resolved"
) -> Any:
    return support.definition(
        db,
        account_id,
        name=f"Tickets {reported_type}",
        unit_label="tickets resolved",
        matcher_type="reported",
        tool_name=None,
        reported_type=reported_type,
        dedupe_key="reference",
    )


def test_catalog_entry_is_default_off_with_the_spec_schema() -> None:
    """Protects the tool contract an agent relies on (rejects a schema that
    accepts extra keys or an uppercase type)."""
    schema = REPORT_OUTCOME_TOOL["schema"]
    assert REPORT_OUTCOME_TOOL["default_enabled"] is False
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["type", "reference"]
    assert schema["properties"]["type"]["pattern"] == "^[a-z0-9_]{1,64}$"
    assert schema["properties"]["reference"]["maxLength"] == 255
    assert schema["properties"]["summary"]["maxLength"] == 500


@pytest.mark.asyncio
async def test_an_unknown_type_names_the_defined_types(
    app: Any,
    shared_db: Session,
    test_user: Any,
) -> None:
    """AC 12: an unknown type is an error starting ``unknown_outcome_type:``
    listing the enabled types (rejects silently storing an unmatched report)."""
    db = shared_db
    runtime = _session(db, test_user.account_id, "report-unknown")
    token = _token(db, test_user, runtime_session_id=runtime.id)
    _enable(db, test_user.account_id)
    _reported(db, test_user.account_id, "ticket_resolved")
    async with _mcp(app, token) as mcp:
        result = await mcp.call_tool(TOOL, {"type": "nope", "reference": "TCK-1"})
    assert result.is_error
    text = result.content[0].text
    assert text.startswith("unknown_outcome_type:")
    assert "ticket_resolved" in text
    assert (
        db.query(models.OutcomeEvent).filter_by(account_id=test_user.account_id).all()
        == []
    )


@pytest.mark.asyncio
async def test_a_known_type_is_self_reported_and_linked_to_its_call(
    app: Any,
    shared_db: Session,
    test_user: Any,
) -> None:
    """AC 12: without an approved request the event is self-reported; the
    event ends up keyed to this call's activity row, and a repeat reference
    is flagged duplicate (rejects an orphan ``correlation:`` key and a
    silent double report)."""
    db = shared_db
    runtime = _session(db, test_user.account_id, "report-known")
    token = _token(db, test_user, runtime_session_id=runtime.id)
    _enable(db, test_user.account_id)
    row = _reported(db, test_user.account_id)
    async with _mcp(app, token) as mcp:
        first = await mcp.call_tool(
            TOOL,
            {"type": "ticket_resolved", "reference": " TCK-7 ", "summary": "Refund"},
        )
        second = await mcp.call_tool(
            TOOL, {"type": "ticket_resolved", "reference": "TCK-7"}
        )
    assert not first.is_error, first.content
    assert first.structured_content["self_reported"] is True
    assert first.structured_content["duplicate"] is False
    assert first.structured_content["definition"] == row.name
    assert second.structured_content["duplicate"] is True
    db.expire_all()
    found = support.events(db, row.id)
    assert len(found) == 2
    event = next(
        e for e in found if str(e.id) == first.structured_content["outcome_event_id"]
    )
    assert event.object_key == "TCK-7"
    assert event.summary == "Refund"
    assert event.self_reported is True
    assert event.runtime_session_id == runtime.id
    assert event.activity_id is not None
    assert event.source_ref == f"activity:{event.activity_id}"
    call = db.get(models.RuntimeSessionActivity, event.activity_id)
    assert call.tool_name == TOOL


def test_without_a_session_the_tool_reports_no_session() -> None:
    """AC 12 ordering: no session-bound caller is refused before any write
    (rejects an event with no session to attribute or purge it with)."""
    import asyncio
    from unittest.mock import patch

    from preloop.services.initialize_mcp import initialize_mcp_with_tools

    mcp = initialize_mcp_with_tools()
    tool = asyncio.run(mcp.get_tool(TOOL))
    with patch(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        return_value=None,
    ):
        result = asyncio.run(tool.fn(type="ticket_resolved", reference="TCK-1"))
    assert result.is_error
    assert result.content[0].text == "no_session"


def _approved(db: Session, account_id: Any, correlation_id: str) -> Any:
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(name=f"Outcome {uuid4().hex[:6]}"),
        account_id=str(account_id),
    )
    config = models.ToolConfiguration(
        tool_name=TOOL,
        tool_source="builtin",
        account_id=account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    request = models.ApprovalRequest(
        account_id=account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        tool_name=TOOL,
        tool_args={},
        status="approved",
        correlation_id=correlation_id,
        requested_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1),
        approval_token=f"token-{uuid4().hex}",
    )
    db.add(request)
    db.flush()
    return request


def test_an_approved_request_makes_the_report_verified(db_session: Session) -> None:
    """AC 12: an approved request with the call's correlation id stores
    ``self_reported = false`` and the request id; another call's approval
    does not count (rejects trusting ``require_approval``'s bare success)."""
    acct = support.account(db_session)
    runtime = support.session(db_session, acct.id)
    _reported(db_session, acct.id)
    request = _approved(db_session, acct.id, "corr-approved")
    verified = matching.report_outcome(
        db_session,
        user_context=support.context(runtime),
        outcome_type="ticket_resolved",
        reference="TCK-1",
        correlation_id="corr-approved",
    )
    unverified = matching.report_outcome(
        db_session,
        user_context=support.context(runtime),
        outcome_type="ticket_resolved",
        reference="TCK-2",
        correlation_id="corr-other",
    )
    assert verified.structured["self_reported"] is False
    assert unverified.structured["self_reported"] is True
    event = db_session.get(models.OutcomeEvent, verified.structured["outcome_event_id"])
    assert event.approval_request_id == request.id
    assert event.self_reported is False


def test_a_disabled_reported_definition_is_an_unknown_type(
    db_session: Session,
) -> None:
    """Protects the enabled-only rule for reports (rejects counting a type
    the account switched off)."""
    acct = support.account(db_session)
    runtime = support.session(db_session, acct.id)
    row = _reported(db_session, acct.id)
    row.is_enabled = False
    db_session.flush()
    result = matching.report_outcome(
        db_session,
        user_context=support.context(runtime),
        outcome_type="ticket_resolved",
        reference="TCK-1",
        correlation_id="corr-x",
    )
    assert result.is_error and result.text == "unknown_outcome_type:"

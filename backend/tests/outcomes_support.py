"""Builders shared by the outcome tests: accounts, sessions, calls, runs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import crud_outcome_definition
from preloop.models.schemas.flow import FlowCreate
from preloop.services import outcome_matching

NOW = datetime(2026, 11, 20, 12, 30, tzinfo=UTC)


def account(db: Session) -> Any:
    """A fresh account."""
    return crud.crud_account.create(
        db, obj_in={"organization_name": f"Example {uuid.uuid4().hex[:6]}"}
    )


def session(db: Session, account_id: Any, name: str = "Example agent") -> Any:
    """A runtime session whose principal is ``name``."""
    source = f"agent-{uuid.uuid4().hex[:8]}"
    row = models.RuntimeSession(
        account_id=account_id,
        session_source_type="claude_code",
        session_source_id=source,
        runtime_principal_type="claude_code",
        runtime_principal_id=source,
        runtime_principal_name=name,
        started_at=NOW.replace(tzinfo=None) - timedelta(days=40),
    )
    db.add(row)
    db.flush()
    return row


def activity(
    db: Session,
    runtime_session: Any,
    *,
    tool_name: str = "send_email",
    server_name: str = "mail",
    status: str = "succeeded",
    at: Optional[datetime] = None,
    metadata: Optional[dict[str, Any]] = None,
    flow_execution_id: Any = None,
    summary: Optional[str] = None,
) -> models.RuntimeSessionActivity:
    """One tool-call activity row."""
    row = models.RuntimeSessionActivity(
        account_id=runtime_session.account_id,
        runtime_session_id=runtime_session.id,
        flow_execution_id=flow_execution_id,
        activity_type="tool_call",
        tool_name=tool_name,
        server_name=server_name,
        status=status,
        summary=summary,
        metadata_=metadata or {"correlation_id": str(uuid.uuid4())},
        timestamp=at or NOW,
    )
    db.add(row)
    db.flush()
    return row


def context(runtime_session: Any, **extra: Any) -> SimpleNamespace:
    """The caller of a call made in ``runtime_session``."""
    values = {
        "account_id": runtime_session.account_id,
        "runtime_session_id": runtime_session.id,
        "runtime_principal_name": runtime_session.runtime_principal_name,
        "flow_execution_id": None,
        "managed_agent_id": None,
    }
    values.update(extra)
    return SimpleNamespace(**values)


def definition(db: Session, account_id: Any, **values: Any) -> Any:
    """An enabled ``tool_call`` definition of ``send_email`` unless overridden."""
    base: dict[str, Any] = {
        "name": f"Emails {uuid.uuid4().hex[:6]}",
        "unit_label": "emails sent",
        "matcher_type": "tool_call",
        "tool_name": "send_email",
        "dedupe_key": "call",
    }
    base.update(values)
    row = crud_outcome_definition.create(db, account_id=account_id, values=base)
    outcome_matching.invalidate_definitions()
    return row


def flow(db: Session, account_id: Any, name: str = "Example flow") -> Any:
    """A flow of the account."""
    return crud.crud_flow.create(
        db,
        account_id=account_id,
        flow_in=FlowCreate(
            name=f"{name} {uuid.uuid4().hex[:6]}",
            account_id=account_id,
            agent_type="codex",
            agent_config={},
            prompt_template="Do the work",
            trigger_event_source="schedule",
            trigger_event_types=["schedule"],
        ),
    )


def execution(
    db: Session,
    flow_row: Any,
    *,
    status: str = "SUCCEEDED",
    result: Optional[dict[str, Any]] = None,
    project_id: Any = None,
    end_time: Optional[datetime] = None,
) -> models.FlowExecution:
    """A finished run of ``flow_row``."""
    row = models.FlowExecution(
        flow_id=flow_row.id,
        status=status,
        result=result,
        trigger_event_details={"project_id": str(project_id)} if project_id else None,
        start_time=(end_time or NOW).replace(tzinfo=None) - timedelta(minutes=5),
        end_time=(end_time or NOW).replace(tzinfo=None),
    )
    db.add(row)
    db.flush()
    return row


def events(db: Session, definition_id: Any) -> list[models.OutcomeEvent]:
    """Every event of one definition."""
    return (
        db.query(models.OutcomeEvent)
        .filter(models.OutcomeEvent.definition_id == definition_id)
        .all()
    )

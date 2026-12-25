"""Rows of an approval park chain, linked the way the platform links them."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate

START = datetime(2026, 9, 1, 8, 0)


def make_flow(db: Session, account_id: Any, **values: Any) -> models.Flow:
    """Create one enabled flow of the account."""
    return crud_flow.create(
        db=db,
        flow_in=FlowCreate(
            **{
                "name": f"reviewer-{uuid.uuid4().hex[:8]}",
                "prompt_template": "review",
                "trigger_event_source": "github",
                "trigger_event_types": ["pull_request_opened"],
                "agent_type": "codex",
                "agent_config": {},
                "allowed_mcp_servers": [],
                "allowed_mcp_tools": [],
                "is_enabled": True,
                "account_id": account_id,
                **values,
            }
        ),
        account_id=account_id,
    )


def make_chain(
    db: Session,
    flow: models.Flow,
    length: int,
    *,
    details: Optional[dict[str, Any]] = None,
) -> list[models.FlowExecution]:
    """Create ``length`` runs, each parked and resumed by the next one.

    Every run but the last is ``RESUMING`` and points at its continuation. The
    last run is ``RUNNING``.

    Args:
        db: Database session.
        flow: Flow every run belongs to.
        length: Number of runs in the chain.
        details: Trigger details shared by the runs.

    Returns:
        The runs, oldest first.
    """
    rows: list[models.FlowExecution] = []
    for index in range(length):
        row = crud_flow_execution.create(
            db,
            obj_in=FlowExecutionCreate(
                flow_id=flow.id,
                status="RUNNING",
                trigger_event_details=dict(details or {}),
            ),
        )
        row.start_time = START + timedelta(hours=index)
        rows.append(row)
    db.flush()
    for parked, resumed in zip(rows, rows[1:], strict=False):
        parked.status = "RESUMING"
        parked.parked_at = datetime.now(UTC)
        parked.park_kind = "human"
        parked.resume_execution_id = resumed.id
    db.commit()
    return rows


def statuses(db: Session, rows: list[models.FlowExecution]) -> list[str]:
    """Stored statuses of the rows, read again from the database."""
    for row in rows:
        db.refresh(row)
    return [str(row.status) for row in rows]


def session_factory(db: Session) -> Callable[[], Any]:
    """A ``get_session_factory`` replacement that hands out ``db``."""
    return lambda: lambda: nullcontext(db)

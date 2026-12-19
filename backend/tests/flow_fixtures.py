"""Persist ordinary flow runs for tests that resolve execution identities."""

from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate


def running_execution(db: Session, flow: models.Flow) -> models.FlowExecution:
    """Create a running execution without dispatching the flow."""
    execution = FlowExecutionCreate.model_validate(
        {"flow_id": flow.id, "status": "RUNNING"}
    )
    return crud_flow_execution.create(db, execution)


def flow_run(
    db: Session, account_id: UUID, name: str = "Test Flow"
) -> tuple[models.Flow, models.FlowExecution]:
    """Create a flow and its execution in the caller's transaction."""
    flow = crud_flow.create(
        db,
        account_id=account_id,
        flow_in=FlowCreate(
            name=name,
            trigger_event_source="test",
            prompt_template="Example",
            agent_config={},
        ),
        commit=False,
    )
    return flow, running_execution(db, flow)

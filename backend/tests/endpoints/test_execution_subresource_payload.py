"""Small execution reads must not transfer saved workspace archives."""

import inspect
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows
from preloop.models import models, schemas
from preloop.models.crud import crud_flow, crud_flow_execution, crud_flow_execution_log


SavedExecution = tuple[UUID, models.User, bytes]


@pytest.fixture
def saved_execution(db_session: Session, test_user: models.User) -> SavedExecution:
    """Keep the active owner and discard cached rows before measuring reads."""
    assert test_user.is_active
    flow = crud_flow.create(
        db_session,
        account_id=test_user.account_id,
        flow_in=schemas.FlowCreate(
            name="Example",
            trigger_event_source=None,
            prompt_template="Test",
            agent_type="claude_code",
            agent_config={},
        ),
        commit=False,
    )
    execution = crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate.model_validate(
            {
                "flow_id": flow.id,
                "status": "SUCCEEDED",
                "result": {"review": "synthetic result"},
                "batch_id": uuid4(),
                "estimated_cost": 0.42,
            }
        ),
    )
    archive = os.urandom(1024 * 1024)
    crud_flow_execution.update(db_session, execution, {"workspace_snapshot": archive})
    for index in range(3):
        crud_flow_execution_log.create(
            db_session,
            obj_in={
                "execution_id": execution.id,
                "log_type": "agent_log_line",
                "message": f"line-{index}",
                "timestamp": datetime(2026, 1, 1, tzinfo=UTC)
                + timedelta(seconds=index),
            },
            commit=False,
        )
    db_session.expunge_all()
    assert isinstance(execution.id, UUID)
    return execution.id, test_user, archive


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True])
async def test_logs_do_not_load_workspace(
    db_session: Session, saved_execution: SavedExecution, running: bool
) -> None:
    execution_id, owner, _ = saved_execution
    if running:
        execution = crud_flow_execution.get(
            db_session, execution_id, account_id=str(owner.account_id)
        )
        assert execution is not None
        crud_flow_execution.update(
            db_session,
            execution,
            {
                "status": "RUNNING",
                "agent_session_reference": f"runner:{uuid4()}:{execution_id}",
            },
        )
        db_session.expunge_all()
    statements: list[str] = []

    def capture(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _params: Any,
        _context: Any,
        _many: bool,
    ) -> None:
        statements.append(statement)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        result = await inspect.unwrap(flows.get_flow_execution_logs)(
            db=db_session,
            execution_id=execution_id,
            current_user=SimpleNamespace(
                account_id=account_id, id=uuid4(), is_active=True
            ),
            tail=2,
        )
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert [row["payload"]["message"] for row in result["logs"]] == ["line-1", "line-2"]
    assert result["source"] == "database"
    assert len(statements) == 2
    assert all("workspace_snapshot" not in sql for sql in statements)


def test_scoped_read_refuses_lazy_archive_and_preserves_download(
    db_session: Session, saved_execution: SavedExecution
) -> None:
    execution_id, owner, archive = saved_execution
    execution = crud_flow_execution.get_without_workspace(
        db_session, id=execution_id, account_id=owner.account_id
    )
    assert execution is not None
    assert "workspace_snapshot" not in execution.__dict__
    with pytest.raises(InvalidRequestError):
        _ = execution.workspace_snapshot
    assert (
        crud_flow_execution.get_without_workspace(
            db_session, id=execution_id, account_id=uuid4()
        )
        is None
    )
    assert (
        crud_flow_execution.get_without_workspace(
            db_session, id=uuid4(), account_id=owner.account_id
        )
        is None
    )
    response = inspect.unwrap(flows.get_flow_execution_workspace)(
        db=db_session,
        execution_id=execution_id,
        current_user=owner,
    )
    assert response.body == archive


@pytest.mark.asyncio
async def test_logs_hide_other_accounts(
    db_session: Session, saved_execution: SavedExecution, test_viewer_user: models.User
) -> None:
    execution_id, owner, _ = saved_execution
    assert test_viewer_user.account_id != owner.account_id
    with pytest.raises(HTTPException) as error:
        await inspect.unwrap(flows.get_flow_execution_logs)(
            db=db_session,
            execution_id=execution_id,
            current_user=test_viewer_user,
            tail=2,
        )
    assert error.value.status_code == 404


@pytest.mark.parametrize(
    "name",
    [
        "get_flow_execution_metrics",
        "read_flow_execution",
        "read_execution_tree",
        "read_batch_executions",
        "get_flow_execution_result",
        "get_execution_tool_evidence",
        "get_flow_execution_host_sessions",
        "get_flow_execution_gateway_events",
        "get_flow_execution_gateway_event",
        "get_flow_execution_evidence_status",
        "get_flow_execution_evidence",
        "get_flow_execution_evidence_members",
    ],
)
def test_subresources_do_not_reload_workspace(
    db_session: Session, saved_execution: SavedExecution, name: str
) -> None:
    execution_id, owner, _ = saved_execution
    arguments: dict[str, Any] = {"execution_id": execution_id}
    if name == "read_batch_executions":
        execution = crud_flow_execution.get_without_workspace(
            db_session, execution_id, account_id=owner.account_id
        )
        assert execution is not None
        arguments = {"batch_id": execution.batch_id}
        db_session.expunge_all()
    if name == "get_flow_execution_gateway_event":
        arguments["event_id"] = crud_flow_execution_log.get_by_execution_id(
            db_session, execution_id, limit=1
        )[0].id
    if name == "get_execution_tool_evidence":
        arguments.update(skip=0, limit=10)
    statements: list[str] = []

    def capture(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _params: Any,
        _context: Any,
        _many: bool,
    ) -> None:
        statements.append(statement)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        try:
            response = inspect.unwrap(getattr(flows, name))(
                db=db_session,
                current_user=SimpleNamespace(
                    account_id=account_id, id=uuid4(), is_active=True
                ),
                **arguments,
            )
            if name == "read_flow_execution":
                serialized = flows.schemas.FlowExecutionResponse.model_validate(
                    response
                )
                assert serialized.id == execution_id
                assert serialized.estimated_cost == 0.42
                assert serialized.result == {"review": "synthetic result"}
            if name == "get_flow_execution_gateway_event":
                assert response["payload"]["message"] == "line-0"
        except HTTPException as error:
            # This execution has no evidence pack; preserve its missing outcome.
            assert name in (
                "get_flow_execution_evidence",
                "get_flow_execution_evidence_members",
            )
            assert error.status_code == 404
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert statements
    assert all("workspace_snapshot" not in sql for sql in statements)


@pytest.mark.parametrize(
    "name", ["read_flow_execution", "read_execution_tree", "read_batch_executions"]
)
def test_detail_tree_and_batch_response_parity(
    db_session: Session,
    saved_execution: SavedExecution,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scoped reads serialize exactly like the original full-row queries."""
    execution_id, owner, archive = saved_execution
    execution = crud_flow_execution.get(
        db_session, execution_id, account_id=str(owner.account_id)
    )
    assert execution is not None
    batch_id = execution.batch_id
    assert isinstance(batch_id, UUID)
    arguments = (
        {"batch_id": batch_id}
        if name == "read_batch_executions"
        else {"execution_id": execution_id}
    )
    endpoint = inspect.unwrap(getattr(flows, name))
    full_batch = crud_flow_execution.get_by_batch

    def serialize() -> dict[str, Any]:
        result = endpoint(
            db=db_session,
            current_user=SimpleNamespace(
                account_id=account_id, id=uuid4(), is_active=True
            ),
            **arguments,
        )
        if name == "read_flow_execution":
            result = flows.schemas.FlowExecutionResponse.model_validate(result)
        body = result.model_dump(mode="json")
        assert isinstance(body, dict)
        return body

    def legacy_batch(*args: Any, **kwargs: Any) -> Any:
        kwargs.pop("without_workspace", None)
        return full_batch(*args, **kwargs)

    db_session.expunge_all()
    with monkeypatch.context() as control:
        control.setattr(
            crud_flow_execution, "get_without_workspace", crud_flow_execution.get
        )
        control.setattr(crud_flow_execution, "get_by_batch", legacy_batch)
        expected = serialize()
    db_session.expunge_all()
    assert serialize() == expected
    if name == "read_batch_executions":
        # The new option does not change the default helper contract.
        assert (
            full_batch(db_session, batch_id=batch_id, account_id=str(owner.account_id))[
                0
            ].workspace_snapshot
            == archive
        )

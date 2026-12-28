"""Integration checks for the account-scoped session read."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_runtime_session
from preloop.services.session_summary_read import read_control_summary


def test_control_summary_keeps_query_shape_and_tenant_scope(
    db_session: Session, test_user: models.User
) -> None:
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other organization"}
    )
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=account.id,
        session_source_type="model_gateway",
        session_source_id=str(uuid4()),
        session_reference="Session without usage",
        last_activity_at=datetime.now(UTC),
    )
    session_id = str(session.id)
    account_id = str(account.id)

    def direct_read() -> dict[str, Any]:
        row: dict[str, Any] | None = crud_runtime_session.get_account_session_summary(
            db_session, account_id=account_id, runtime_session_id=session_id
        )
        assert row is not None
        return row

    direct_read()  # Warm the per-bind schema probes before comparing statements.
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        row = direct_read()
        expected = statements.copy()
        statements.clear()
        summary = read_control_summary(
            db_session, account=account, runtime_session_id=session_id
        )
    finally:
        event.remove(connection, "before_cursor_execute", record)

    assert expected and statements == expected
    assert summary.id == row["id"] == session_id
    assert (
        summary.session_reference == row["session_reference"] == "Session without usage"
    )
    assert summary.total_requests == row["total_requests"] == 0
    assert summary.estimated_cost == row["estimated_cost"]

    with pytest.raises(HTTPException) as foreign:
        read_control_summary(db_session, account=other, runtime_session_id=session_id)
    assert foreign.value.status_code == 404

    crud_runtime_session.delete(db_session, id=session_id)
    with pytest.raises(HTTPException) as deleted:
        read_control_summary(db_session, account=account, runtime_session_id=session_id)
    assert deleted.value.status_code == 404
    assert deleted.value.detail == foreign.value.detail

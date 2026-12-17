"""Runtime maintenance follows the stored execution across worker transactions."""

from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_flow_execution,
    crud_runtime_session,
)
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_runtime_token import create_flow_runtime_token
from tests.flow_fixtures import flow_run, running_execution


@pytest.fixture
def accounts(db_engine: Engine) -> Iterator[tuple[UUID, UUID]]:
    """Create disposable accounts for workers that commit across sessions."""
    ids = uuid4(), uuid4()
    try:
        with Session(db_engine) as db:
            for identity in ids:
                crud_account.create(
                    db, obj_in={"id": identity, "organization_name": "Example"}
                )
        yield ids
    finally:
        with Session(db_engine) as cleanup:
            for identity in ids:
                crud_account.purge(cleanup, account_id=str(identity))


@pytest.mark.parametrize(
    "target", ["missing", "sibling", "foreign", "removed", "matching"]
)
def test_worker_maintenance_commits_only_for_its_run(
    db_engine: Engine, accounts: tuple[UUID, UUID], target: str
) -> None:
    """Check committed state in a fresh transaction without a human reader."""
    account_id, other_id = accounts
    with Session(db_engine) as db:
        flow, run = flow_run(db, account_id)
        parent = flow
        if target in {"sibling", "foreign"}:
            parent, run = flow_run(
                db, other_id if target == "foreign" else account_id, "Other flow"
            )
        execution_id = uuid4() if target == "missing" else run.id
        original_attempt = uuid4()
        crud_flow_execution.record_runtime_attempt(
            db,
            account_id=str(parent.account_id),
            flow_id=parent.id,
            execution_id=run.id,
            attempt_id=original_attempt,
            launch_name="original",
        )

        worker = FlowExecutionOrchestrator(db, flow.id, {}, AsyncMock())
        worker.flow = flow
        snapshot = models.FlowExecution(
            id=execution_id, flow_id=flow.id, status="RUNNING"
        )
        if target == "removed":
            snapshot = run
            assert snapshot.flow_id == flow.id
            with Session(db_engine) as writer:
                assert crud_flow_execution.delete(writer, id=execution_id)
            assert snapshot.flow_id == flow.id
        with (
            patch.object(worker, "execution_log", snapshot),
            patch("preloop.plugins.base.get_plugin_manager") as plugins,
            patch("preloop.services.flow_orchestrator.emit_account_event") as emit,
            patch(
                "preloop.services.session_events.notify_first_session_recorded"
            ) as first,
            patch.object(
                crud_api_key, "create_runtime_key", side_effect=AssertionError
            ) as issue,
        ):
            assert worker._create_temporary_api_token() == (None, None)
        issue.assert_not_called()
        audit = plugins.return_value.get_service.return_value.log_runtime_session_event
        with Session(db_engine) as reader:
            stored = crud_runtime_session.get_by_source(
                reader,
                account_id=account_id,
                session_source_type="flow_execution",
                session_source_id=str(execution_id),
                for_execution=True,
            )
            current = crud_flow_execution.get(reader, id=execution_id)
            if target == "matching":
                assert stored and worker.runtime_session
                assert stored.id == worker.runtime_session.id
                assert (
                    current and current.runtime_attempt_id == worker._runtime_attempt_id
                )
                assert current.runtime_launch_name is None
                first.assert_called_once()
                audit.assert_called_once()
                assert emit.call_count == 2
            else:
                assert stored is None and worker.runtime_session is None
                if target in {"missing", "removed"}:
                    assert current is None
                else:
                    assert current and current.runtime_attempt_id == original_attempt
                    assert current.runtime_launch_name == "original"
                first.assert_not_called()
                audit.assert_not_called()
                emit.assert_not_called()


@pytest.mark.parametrize("wrong_account", [False, True])
def test_worker_updates_require_the_current_flow(
    db_session: Session, test_user: models.User, wrong_account: bool
) -> None:
    """An existing session and launch still require their own stored parent."""
    db = db_session
    flow, run = flow_run(db, test_user.account_id)
    other, _ = flow_run(db, test_user.account_id, "Other flow")
    session = crud_runtime_session.upsert_by_source(
        db,
        account_id=flow.account_id,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
        session_reference="original",
        started_at=datetime.now(UTC),
    )
    db.commit()
    account_id = uuid4() if wrong_account else test_user.account_id
    flow_id = flow.id if wrong_account else other.id
    with pytest.raises(ValueError, match="Runtime source unavailable"):
        crud_runtime_session.upsert_by_source(
            db,
            account_id=account_id,
            session_source_type="flow_execution",
            session_source_id=str(run.id),
            session_reference="replacement",
            for_execution=True,
            execution_flow_id=flow_id,
        )
    with pytest.raises(ValueError, match="Runtime source unavailable"):
        crud_flow_execution.record_runtime_attempt(
            db,
            account_id=account_id,
            flow_id=flow_id,
            execution_id=run.id,
            attempt_id=uuid4(),
            launch_name="replacement",
        )
    db.refresh(session)
    db.refresh(run)
    assert session.session_reference == "original"
    assert run.runtime_attempt_id is None and run.runtime_launch_name is None


def test_worker_source_and_principal_share_one_execution(
    db_session: Session, test_user: models.User
) -> None:
    """Keep worker source identities canonical even within one flow."""
    flow, run = flow_run(db_session, test_user.account_id)
    other = running_execution(db_session, flow)
    for source, principal in (
        (str(run.id), str(other.id)),
        (f"{run.id}:extra", str(run.id)),
    ):
        with pytest.raises(ValueError, match="Runtime source unavailable"):
            crud_runtime_session.upsert_by_source(
                db_session,
                account_id=test_user.account_id,
                session_source_type="flow_execution",
                session_source_id=source,
                runtime_principal_type="flow_execution",
                runtime_principal_id=principal,
                started_at=datetime.now(UTC),
                for_execution=True,
                execution_flow_id=flow.id,
            )


def test_session_credential_uses_current_attempt(
    db_session: Session, test_user: models.User
) -> None:
    """Exercise an active member up to the key writer, including a handoff."""
    db = db_session
    flow, run = flow_run(db, test_user.account_id)
    other = running_execution(db, flow)
    sibling, _ = flow_run(db, test_user.account_id, "Other flow")
    worker = FlowExecutionOrchestrator(db, flow.id, {}, AsyncMock())
    worker.flow = flow
    with (
        patch.object(worker, "execution_log", run),
        patch("preloop.plugins.base.get_plugin_manager"),
        patch("preloop.services.flow_orchestrator.emit_account_event"),
        patch("preloop.services.session_events.notify_first_session_recorded"),
        patch.object(
            crud_api_key, "create_runtime_key", side_effect=RuntimeError
        ) as issue,
    ):
        assert worker._create_temporary_api_token() == (None, None)
        issue.assert_called_once()
        assert issue.call_args.kwargs["user_id"] == test_user.id
        assert worker.runtime_session
        session_id = worker.runtime_session.id
        data = issue.call_args.kwargs["context_data"]
        assert data["runtime_session_id"] == str(session_id)
        assert data["runtime_attempt_id"] == str(run.runtime_attempt_id)
        assert data["flow_execution_id"] == str(run.id)
        issue.reset_mock()
        for parent, execution_id, attempt in (
            (sibling, run.id, worker._runtime_attempt_id),
            (flow, other.id, None),
            (flow, run.id, uuid4()),
        ):
            assert create_flow_runtime_token(
                db,
                flow=parent,
                execution_id=UUID(str(execution_id)),
                attempt_id=attempt,
                runtime_session_id=session_id,
            ) == (None, None)
        issue.assert_not_called()

"""Completion queue checks using migrated tables and inert destinations."""

import threading
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.event_webhooks import emitters, outbox, worker
from preloop.services.event_webhooks.events import (
    EVENT_FLOW_EXECUTION_FINISHED,
    EVENT_SESSION_ENDED,
)
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_runtime_token import end_flow_execution_runtime_session

ACCOUNT, FLOW, RUN, OTHER_FLOW, OTHER_RUN, ENDPOINT, EVENT = (
    UUID(int=i) for i in range(1, 8)
)
NOW = datetime(2030, 1, 1)


@pytest.fixture
def db(db_session: Session) -> Session:
    """Create related rows on the real schema within the fixture transaction."""
    for account_id in (ACCOUNT, UUID(int=42)):
        crud.CRUDBase(models.Account).create(
            db_session,
            obj_in=dict(id=account_id, organization_name="Example"),
            commit=False,
        )
    for flow_id, run_id in ((FLOW, RUN), (OTHER_FLOW, OTHER_RUN)):
        crud.CRUDBase(models.Flow).create(
            db_session,
            obj_in=dict(
                id=flow_id,
                account_id=ACCOUNT,
                name="Example",
                prompt_template="",
                agent_config={},
            ),
            commit=False,
        )
        crud.CRUDBase(models.FlowExecution).create(
            db_session,
            obj_in=dict(id=run_id, flow_id=flow_id, status="SUCCEEDED"),
            commit=False,
        )
    crud.CRUDBase(models.WebhookEndpoint).create(
        db_session,
        obj_in=dict(
            id=ENDPOINT,
            account_id=ACCOUNT,
            url="https://example.com",
            secret_encrypted="inert",
        ),
        commit=False,
    )
    return db_session


def _upgrade(db: Session) -> None:
    """Change one native marker with queued work still pending."""
    flow = crud.CRUDBase(models.Flow).get(db, id=FLOW)
    assert flow is not None
    crud.CRUDBase(models.Flow).update(
        db, db_obj=flow, obj_in={"builtin_agent": True}, commit=False
    )


def _delivery(
    db: Session,
    *,
    run: UUID = RUN,
    flow: UUID = FLOW,
    event: UUID = EVENT,
    ci: bool = False,
) -> models.WebhookDelivery:
    """Return a synthetic queued snapshot for an earlier terminal status."""
    endpoint_id = ENDPOINT
    if ci:
        # Machine attribution is immutable after creation.
        endpoint_id = UUID(int=8)
        crud.CRUDBase(models.WebhookEndpoint).create(
            db,
            obj_in=dict(
                id=endpoint_id,
                account_id=ACCOUNT,
                url="https://example.com",
                secret_encrypted="inert",
                ci_subscription_binding={},
            ),
            commit=False,
        )
    return crud.CRUDBase(models.WebhookDelivery).create(
        db,
        obj_in=dict(
            account_id=ACCOUNT,
            endpoint_id=endpoint_id,
            event_id=event,
            subject_id=run,
            event_type=EVENT_FLOW_EXECUTION_FINISHED,
            occurred_at=NOW,
            next_attempt_at=NOW,
            payload={
                "account_id": str(ACCOUNT),
                "type": EVENT_FLOW_EXECUTION_FINISHED,
                "data": {
                    "execution_id": str(run),
                    "flow_id": str(flow),
                    "status": "FAILED",
                },
            },
        ),
        commit=False,
    )


def test_both_producers_check_before_projection(db: Session) -> None:
    """Keep terminal and stop state while withholding the queued copy."""
    orch: Any = object.__new__(FlowExecutionOrchestrator)
    orch.db = db
    orch.execution_log = crud.CRUDBase(models.FlowExecution).get(db, id=RUN)
    orch.flow = crud.CRUDBase(models.Flow).get(db, id=FLOW)
    with (
        patch.object(emitters, "emit_cra_reportable_vulnerabilities"),
        patch.object(
            emitters, "flow_execution_finished_data", return_value={}
        ) as build,
        patch.object(
            outbox, "enqueue_event", return_value=outbox.EnqueueResult()
        ) as queue,
    ):
        orch._emit_execution_finished_webhook("SUCCEEDED", None)
        assert queue.call_args.kwargs["natural_key"] == (
            f"{EVENT_FLOW_EXECUTION_FINISHED}:{RUN}:SUCCEEDED"
        )
        _upgrade(db)
        orch._emit_execution_finished_webhook("SUCCEEDED", None)
        for run in (RUN, OTHER_RUN):
            execution = crud.CRUDBase(models.FlowExecution).get(db, id=run)
            assert execution is not None
            crud.CRUDBase(models.FlowExecution).update(
                db, db_obj=execution, obj_in={"status": "RUNNING"}, commit=False
            )
            assert crud.crud_flow_execution.mark_stopped(
                db, execution_id=run, error_message="stopped", commit=False
            )
            assert execution.status == "STOPPED"
        assert build.call_count == queue.call_count == 2
        assert queue.call_args.kwargs["natural_key"] == (
            f"{EVENT_FLOW_EXECUTION_FINISHED}:{OTHER_RUN}:STOPPED"
        )


@pytest.mark.parametrize("attempts", [0, 2])
@pytest.mark.parametrize("ci", [False, True])
def test_claim_rechecks_stored_body_before_preparation(
    db: Session, attempts: int, ci: bool
) -> None:
    """Previously queued rows cannot reach signing, CI or attempt accounting."""
    delivery = _delivery(db, ci=ci)
    delivery.attempt_count = attempts
    endpoint = crud.CRUDBase(models.WebhookEndpoint).get(db, id=delivery.endpoint_id)
    assert endpoint is not None
    original = delivery.payload
    _upgrade(db)
    with patch.object(worker, "prepare_claimed") as prepare:
        assert worker.claim_batch(db, now=NOW) == []
        prepare.assert_not_called()
    assert delivery.status == "dead"
    assert delivery.claimed_at is None
    assert delivery.payload == original
    assert delivery.attempt_count == attempts
    assert endpoint.consecutive_failures == 0
    assert endpoint.last_delivery_at is None


@pytest.mark.parametrize(
    "source", ["subject", "execution", "flow", "deleted", "account"]
)
def test_check_all_stored_links_before_replay_or_refresh(
    db: Session, source: str
) -> None:
    """A missing or inconsistent link cannot hide another private association."""
    delivery = _delivery(db, run=OTHER_RUN, flow=OTHER_FLOW)
    _upgrade(db)
    data = delivery.payload["data"].copy()
    if source == "subject":
        delivery.subject_id = RUN
    elif source == "execution":
        data["execution_id"] = str(RUN)
    elif source == "flow":
        data["flow_id"] = str(FLOW)
    elif source == "deleted":
        crud.CRUDBase(models.FlowExecution).delete(db, id=RUN)
        delivery.subject_id = RUN
        data.update(execution_id=str(RUN), flow_id=str(FLOW))
    else:
        flow = crud.CRUDBase(models.Flow).get(db, id=OTHER_FLOW)
        assert flow is not None
        crud.CRUDBase(models.Flow).update(
            db, db_obj=flow, obj_in={"account_id": UUID(int=42)}, commit=False
        )
    delivery.payload = {**delivery.payload, "data": data}
    db.flush()
    db.expire_all()
    with patch.object(outbox, "_insert_deliveries", return_value=[]) as insert:
        assert outbox.replay_event(db, account_id=ACCOUNT, event_id=EVENT) == []
        assert not insert.called or not insert.call_args.args[1]
    with patch.object(worker, "prepare_claimed") as prepare:
        assert worker.claim_batch(db, now=NOW) == []
        prepare.assert_not_called()


@pytest.mark.parametrize("mode", ["prior", "missing", "ci", "refresh", "pending"])
def test_ordinary_completion_retains_delivery_contract(db: Session, mode: str) -> None:
    """Keep history, capture deferral, restricted rematerialization and refresh."""
    _upgrade(db)
    delivery = _delivery(db, run=OTHER_RUN, flow=OTHER_FLOW, ci=mode == "ci")
    original = delivery.payload
    endpoint = crud.CRUDBase(models.WebhookEndpoint).get(db, id=delivery.endpoint_id)
    assert endpoint is not None
    if mode == "missing":
        crud.CRUDBase(models.FlowExecution).delete(db, id=OTHER_RUN)
    if mode in {"refresh", "ci", "pending"}:
        delivery.payload = {
            **original,
            "data": {**original["data"], "status": "SUCCEEDED"},
        }
        original = delivery.payload
    if mode == "pending":
        execution = crud.CRUDBase(models.FlowExecution).get(db, id=OTHER_RUN)
        assert execution is not None
        crud.CRUDBase(models.FlowExecution).update(
            db,
            db_obj=execution,
            obj_in={"startup_receipt": {"_completion": {"capture_state": "pending"}}},
            commit=False,
        )
    with patch.object(worker, "prepare_claimed", return_value=Mock()) as prepare:
        items = worker.claim_batch(db, now=NOW)
        if mode == "pending":
            assert (
                not items
                and delivery.claimed_at is None
                and delivery.attempt_count == 0
            )
            prepare.assert_not_called()
            return
        assert len(items) == 1
        prepare.assert_called_once()
    if mode == "refresh":
        assert delivery.payload["data"]["flow_name"] == "Example"
    else:
        assert delivery.payload == original
    with patch.object(outbox, "_insert_deliveries", return_value=[]) as insert:
        outbox.replay_event(db, account_id=ACCOUNT, event_id=EVENT)
        rows = insert.call_args.args[1]
        if mode == "ci":
            assert rows == []
        else:
            assert len(rows) == 1
            assert rows[0]["event_id"] == EVENT and rows[0]["generation"] == 1


def test_unrelated_event_needs_no_lookup() -> None:
    """Do not apply completion rules to other historical events."""
    db = Mock()
    assert crud.crud_flow_execution.prepare_completion_delivery(
        db,
        delivery=models.WebhookDelivery(event_type="webhook.test"),
        endpoint=models.WebhookEndpoint(),
        now=NOW,
    )
    assert not db.mock_calls


def _session(db: Session, run_id: UUID) -> models.RuntimeSession:
    """Create just an open session with an execution source."""
    return crud.CRUDBase(models.RuntimeSession).create(
        db,
        obj_in=dict(
            account_id=ACCOUNT,
            session_source_type="flow_execution",
            session_source_id=str(run_id),
            started_at=NOW,
        ),
        commit=False,
    )


def test_session_completion_keeps_internal_end_state(db: Session) -> None:
    """Both sessions close, only the ordinary one enqueues a completion."""
    _upgrade(db)
    with patch.object(outbox, "enqueue_event") as queue:
        for run in (RUN, OTHER_RUN):
            session = _session(db, run)
            assert end_flow_execution_runtime_session(
                db,
                account_id=ACCOUNT,
                execution_id=run,
                ended_at=NOW,
            )
            assert session.ended_at == session.last_activity_at == NOW
        queue.assert_called_once()
        assert queue.call_args.kwargs["subject_id"] == session.id
        assert (
            queue.call_args.kwargs["natural_key"]
            == f"{EVENT_SESSION_ENDED}:{session.id}"
        )


def test_retirement_requires_the_execution_account(db: Session) -> None:
    """A local source string alone cannot establish execution ownership."""
    _upgrade(db)
    session = _session(db, RUN)
    foreign = UUID(int=42)
    crud.CRUDBase(models.RuntimeSession).update(
        db, db_obj=session, obj_in={"account_id": foreign}, commit=False
    )
    with (
        patch.object(outbox, "enqueue_event", side_effect=AssertionError),
        patch.object(
            crud.crud_runtime_session, "upsert_by_source", side_effect=AssertionError
        ),
        patch.object(
            crud.crud_agent_control_command,
            "create_command",
            side_effect=AssertionError,
        ),
    ):
        for account in (foreign, ACCOUNT):
            assert not end_flow_execution_runtime_session(
                db, account_id=account, execution_id=RUN, ended_at=NOW
            )
        assert session.ended_at is None


@pytest.mark.parametrize(
    "link", ["session", "source", "principal", "history", "ordinary"]
)
def test_session_retry_and_replay_check_snapshot_and_current_links(
    db: Session, link: str
) -> None:
    """The source or principal can outlive the session row."""
    _upgrade(db)
    session = _session(db, RUN if link == "session" else OTHER_RUN)
    delivery = _delivery(db)
    delivery.event_type = EVENT_SESSION_ENDED
    delivery.subject_id = session.id
    delivery.attempt_count = 1
    data = emitters.session_ended_data(session, reason="execution_finished")
    if link in {"principal", "source", "history"}:
        crud.CRUDBase(models.RuntimeSession).delete(db, id=session.id)
    if link == "principal":
        data.update(
            runtime_principal_type="flow_execution", runtime_principal_id=f"{RUN}-1"
        )
    if link == "source":
        data["session_source_id"] = f"{RUN}:idle-1"
    if link == "session":
        data["session_source_id"] = str(OTHER_RUN)
    delivery.payload = {
        "type": EVENT_SESSION_ENDED,
        "account_id": str(ACCOUNT),
        "data": data,
    }
    allowed = link in {"history", "ordinary"}
    with patch.object(outbox, "_insert_deliveries", return_value=[]) as insert:
        outbox.replay_event(db, account_id=ACCOUNT, event_id=EVENT)
        assert bool(insert.called and insert.call_args.args[1]) == allowed
    with patch.object(worker, "prepare_claimed", return_value=Mock()) as prepare:
        assert bool(worker.claim_batch(db, now=NOW)) == allowed
        assert prepare.called == allowed
    assert delivery.attempt_count == 1
    assert delivery.payload["data"] == data


def test_lookup_failure_skips_notice_and_keeps_state(db: Session) -> None:
    """A visibility query failure cannot undo the internal session close."""
    session = _session(db, RUN)
    with (
        patch(
            "preloop.models.crud.realtime_visibility.runtime_links",
            side_effect=SQLAlchemyError(),
        ),
        patch.object(outbox, "enqueue_event") as queue,
    ):
        assert end_flow_execution_runtime_session(
            db,
            account_id=ACCOUNT,
            execution_id=RUN,
            ended_at=NOW,
        )
        queue.assert_not_called()
    assert session.ended_at == NOW

    _delivery(db)
    with (
        patch(
            "preloop.models.crud.realtime_visibility.execution_scope",
            side_effect=SQLAlchemyError(),
        ),
        patch.object(worker, "prepare_claimed") as prepare,
        pytest.raises(SQLAlchemyError),
    ):
        worker.claim_batch(db, now=NOW)
    prepare.assert_not_called()
    with (
        patch(
            "preloop.models.crud.realtime_visibility.execution_scope",
            side_effect=SQLAlchemyError(),
        ),
        patch.object(outbox, "_insert_deliveries", return_value=[]) as insert,
        pytest.raises(SQLAlchemyError),
    ):
        outbox.replay_event(db, account_id=ACCOUNT, event_id=EVENT)
    insert.assert_not_called()


@pytest.mark.parametrize("paused", [True, False])
def test_retry_rechecks_and_known_denial_survives_subject_retention(
    db: Session,
    paused: bool,
) -> None:
    """A prior claim cannot grant later attempts access after an upgrade."""
    delivery = _delivery(db)
    endpoint = crud.CRUDBase(models.WebhookEndpoint).get(db, id=delivery.endpoint_id)
    assert endpoint is not None
    with patch.object(worker, "prepare_claimed", return_value=Mock()):
        assert len(worker.claim_batch(db, now=NOW)) == 1
    outbox.record_attempt(
        db, delivery=delivery, endpoint=endpoint, success=False, now=NOW
    )
    _upgrade(db)
    endpoint.active = not paused
    with patch.object(worker, "prepare_claimed") as prepare:
        assert not worker.claim_batch(db, now=delivery.next_attempt_at)
        prepare.assert_not_called()
    assert delivery.attempt_count == endpoint.consecutive_failures == 1
    crud.CRUDBase(models.FlowExecution).delete(db, id=RUN)
    crud.CRUDBase(models.Flow).delete(db, id=FLOW)
    with patch.object(outbox, "_insert_deliveries", return_value=[]) as insert:
        assert not outbox.replay_event(db, account_id=ACCOUNT, event_id=EVENT)
        assert not insert.called or not insert.call_args.args[1]


def test_standalone_preparation(db: Session) -> None:
    """Direct preparation also checks the stored body and current scope."""
    _upgrade(db)
    delivery = _delivery(db)
    endpoint = crud.CRUDBase(models.WebhookEndpoint).get(db, id=delivery.endpoint_id)
    assert endpoint is not None
    assert not crud.crud_flow_execution.prepare_completion_delivery(
        db, delivery=delivery, endpoint=endpoint, now=NOW
    )
    assert delivery.status == "dead"


def test_withheld_session_does_not_displace_unrelated_history(db: Session) -> None:
    """Keep the original refusal after all live links have been retired."""
    _upgrade(db)
    session = _session(db, RUN)
    withheld = _delivery(db)
    withheld.event_type = EVENT_SESSION_ENDED
    withheld.subject_id = session.id
    withheld.payload = {
        "type": EVENT_SESSION_ENDED,
        "account_id": str(ACCOUNT),
        "data": emitters.session_ended_data(session, reason="execution_finished"),
    }
    with patch.object(worker, "prepare_claimed", side_effect=AssertionError):
        assert not worker.claim_batch(db, now=NOW)
    assert withheld.status == "dead"
    unrelated = _delivery(db, run=OTHER_RUN, flow=OTHER_FLOW, event=UUID(int=60))
    for model, ids in (
        (models.RuntimeSession, [session.id]),
        (models.FlowExecution, [RUN, OTHER_RUN]),
        (models.Flow, [FLOW]),
    ):
        crud.CRUDBase(model).delete_where_in(db, column="id", values=ids)
    with patch.object(outbox, "_insert_deliveries", return_value=[]) as insert:
        assert not outbox.replay_event(db, account_id=ACCOUNT, event_id=EVENT)
        assert not insert.called or not insert.call_args.args[1]
        insert.reset_mock()
        outbox.replay_event(db, account_id=ACCOUNT, event_id=unrelated.event_id)
        insert.assert_called_once()
        rows = insert.call_args.args[1]
        assert [row["event_id"] for row in rows] == [unrelated.event_id]


@pytest.mark.asyncio
async def test_stopped_launch_queues_off_loop() -> None:
    """The transaction finishes before the orchestrator reuses its session."""
    orch: Any = object.__new__(FlowExecutionOrchestrator)
    orch.db = Mock()
    orch.execution_log = SimpleNamespace(
        id=RUN, status="STOPPED", agent_session_reference="example"
    )
    threads: list[int] = []

    def queue(status: str, category: str | None) -> None:
        assert status == "STOPPED" and category is None
        threads.append(threading.get_ident())

    with (
        patch.object(crud.crud_flow_execution, "settle_result_capture"),
        patch.object(orch, "_emit_execution_finished_webhook", queue),
        patch.object(orch, "_publish_update", AsyncMock()),
        patch.object(orch, "_sync_runtime_session"),
        patch.object(orch, "_update_commit_status", AsyncMock()),
    ):
        await orch._finish_stopped_launch()
    assert len(threads) == 1 and threads[0] != threading.get_ident()


def test_recovery_end_is_scoped_and_independent_of_resource_visibility(
    db: Session,
) -> None:
    """Only close the existing canonical session, once, without a public read."""
    session = _session(db, OTHER_RUN)
    with (
        patch.object(crud.crud_runtime_session, "get_by_source", return_value=None),
        patch.object(outbox, "enqueue_event") as queue,
    ):
        for account, run in ((UUID(int=42), OTHER_RUN), (ACCOUNT, RUN)):
            assert not end_flow_execution_runtime_session(
                db, account_id=account, execution_id=run, ended_at=NOW
            )
        assert session.ended_at is None
        queue.assert_not_called()
        assert end_flow_execution_runtime_session(
            db, account_id=ACCOUNT, execution_id=OTHER_RUN, ended_at=NOW
        )
        assert not end_flow_execution_runtime_session(
            db, account_id=ACCOUNT, execution_id=OTHER_RUN, ended_at=NOW.replace(day=2)
        )
        queue.assert_called_once()
    assert session.ended_at == session.last_activity_at == NOW


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["ordinary", "private", "claim", "body", "inactive", "pruned"]
)
async def test_waiting_completion(
    db_session: Session, test_user: models.User, change: str
) -> None:
    """Recheck a prepared body on the migrated schema after the worker waits."""
    from uuid import uuid4

    db = db_session
    account = test_user.account_id
    flow = crud.CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            account_id=account, name="Example", prompt_template="", agent_config={}
        ),
        commit=False,
    )
    run = crud.CRUDBase(models.FlowExecution).create(
        db, obj_in=dict(flow_id=flow.id, status="SUCCEEDED"), commit=False
    )
    endpoint = crud.CRUDBase(models.WebhookEndpoint).create(
        db,
        obj_in=dict(
            account_id=account, url="https://example.com", secret_encrypted="inert"
        ),
        commit=False,
    )
    deliveries = crud.CRUDBase(models.WebhookDelivery)
    delivery = deliveries.create(
        db,
        obj_in=dict(
            account_id=account,
            endpoint_id=endpoint.id,
            event_id=uuid4(),
            subject_id=run.id,
            event_type=EVENT_FLOW_EXECUTION_FINISHED,
            occurred_at=NOW,
            next_attempt_at=NOW,
            claimed_at=NOW,
            payload={
                "account_id": str(account),
                "type": EVENT_FLOW_EXECUTION_FINISHED,
                "data": {"execution_id": str(run.id), "flow_id": str(flow.id)},
            },
        ),
        commit=False,
    )
    with patch.object(worker, "decrypt_value", return_value="inert"):
        prepared = worker.prepare_claimed(delivery, endpoint)
        assert prepared is not None
        if change == "private":
            crud.CRUDBase(models.Flow).update(
                db, db_obj=flow, obj_in={"builtin_agent": True}
            )
        elif change == "claim":
            deliveries.update(db, db_obj=delivery, obj_in={"claimed_at": None})
        elif change == "body":
            deliveries.update(
                db,
                db_obj=delivery,
                obj_in={"payload": {**delivery.payload, "revision": 2}},
            )
        elif change == "inactive":
            crud.CRUDBase(models.WebhookEndpoint).update(
                db, db_obj=endpoint, obj_in={"active": False}
            )
        elif change == "pruned":
            crud.CRUDBase(models.FlowExecution).delete(db, id=run.id)
        snapshot = delivery.payload
        allowed = change in {"ordinary", "pruned"}
        with (
            patch.object(db, "close"),
            patch.object(worker, "claim_batch", return_value=[prepared]),
            patch.object(worker, "send_external_notifications"),
            patch.object(worker, "apply_outcomes"),
            patch.object(
                worker,
                "post_delivery",
                return_value=worker.AttemptOutcome(delivery.id, True),
            ) as post,
        ):
            assert await worker.run_once(lambda: db) == int(allowed)
            assert post.await_count == int(allowed)
        assert delivery.attempt_count == 0
        assert delivery.payload == snapshot
        assert (delivery.status == "dead") is (change == "private")

"""Inert completion producers, outbox claims and historical replays."""

from datetime import datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from preloop.models import crud, models
from preloop.services.event_webhooks import emitters, events, outbox, worker
from preloop.services.flow_runtime_token import end_flow_execution_runtime_session
from tests.services.test_private_execution_events import _run

NOW = datetime(2026, 1, 1)
FINISHED = events.EVENT_FLOW_EXECUTION_FINISHED


@pytest.mark.parametrize("builtin", [True, False, None])
@pytest.mark.parametrize("stop", [False, True])
def test_terminal_writers(builtin: bool | None, stop: bool) -> None:
    """Both terminal writers use the same flow and status deduplication key."""
    run = _run(builtin)
    db, execution, flow = run.db, run.execution_log, run.flow
    db.query.return_value.filter.return_value.update.return_value = 1
    rows = db.query.return_value.populate_existing.return_value
    rows.filter.return_value.one.return_value = execution
    db.query.return_value.filter.return_value.one.return_value = flow
    with (
        patch.object(
            outbox, "enqueue_event", return_value=outbox.EnqueueResult()
        ) as queue,
        patch.object(emitters, "emit_cra_reportable_vulnerabilities") as candidates,
        patch.object(run, "_record_post_result_failure") as failure,
    ):
        if stop:
            assert crud.crud_flow_execution.mark_stopped(
                db, execution_id=execution.id, error_message="stopped"
            )
        else:
            run._emit_execution_finished_webhook("STOPPED", None)
    db.commit.assert_called_once()
    failure.assert_not_called()
    assert candidates.called is (not stop)
    if builtin is not False:
        queue.assert_not_called()
    else:
        queue.assert_called_once()
        fields = queue.call_args.kwargs
        assert fields["natural_key"] == f"{FINISHED}:{execution.id}:STOPPED"
        assert fields["subject_id"] == execution.id
        assert fields["data"]["flow_id"] == str(flow.id)
        assert fields["account_id"] == flow.account_id


def test_wrong_flow_cannot_authorize_completion() -> None:
    """A different ordinary flow cannot authorize the execution."""
    run = _run(False)
    run.execution_log.flow_id = uuid4()
    with patch.object(outbox, "enqueue_event") as queue:
        run._emit_execution_finished_webhook("SUCCEEDED", None)
    queue.assert_not_called()


def _queued(
    ordinary: bool = False, kind: str = FINISHED
) -> tuple[MagicMock, models.WebhookDelivery, models.WebhookEndpoint]:
    """Make a stored v1 envelope with a previous attempt and a claimed retry."""
    run = _run(not ordinary)
    db, execution, flow = run.db, run.execution_log, run.flow
    execution.status = "SUCCEEDED"
    db.query.return_value.join.return_value.filter.return_value.first.return_value = (
        execution,
        flow,
    )
    db.execute.return_value.one_or_none.return_value = (
        (flow.account_id, flow.id) if ordinary else None
    )
    db.scalar.return_value = None
    endpoint = models.WebhookEndpoint(
        id=uuid4(), account_id=flow.account_id, active=True
    )
    data = {
        "flow_id": str(flow.id),
        "execution_id": str(execution.id),
        "status": "FAILED",
    }
    event_id = uuid4()
    delivery = models.WebhookDelivery(
        id=uuid4(),
        account_id=flow.account_id,
        event_id=event_id,
        endpoint_id=endpoint.id,
        subject_id=execution.id,
        event_type=kind,
        payload=events.build_envelope(
            event_type=kind, event_id=event_id, account_id=flow.account_id, data=data
        ),
        status="pending",
        claimed_at=NOW,
        generation=1,
        attempt_count=2,
    )
    db.get.return_value = endpoint
    return db, delivery, endpoint


@pytest.mark.parametrize(
    "case",
    [
        "retry",
        "same_status",
        "missing",
        "no_subject",
        "conflict",
        "foreign",
        "wrong_endpoint",
        "wrong_type",
        "restricted",
        "malformed",
    ],
)
def test_claim_never_prepares_a_stale_private_body(case: str) -> None:
    """An old outbox row cannot bypass scope via an early return."""
    db, delivery, endpoint = _queued(
        ordinary=case
        in {"conflict", "foreign", "wrong_endpoint", "wrong_type", "malformed"},
    )
    if case == "same_status":
        delivery.payload["data"]["status"] = "SUCCEEDED"
    elif case == "missing":
        lookup = db.query.return_value.join.return_value.filter.return_value
        lookup.first.return_value = None
    elif case == "no_subject":
        delivery.subject_id = None
    elif case == "conflict":
        delivery.payload["data"]["execution_id"] = str(uuid4())
    elif case == "foreign":
        delivery.payload["account_id"] = str(uuid4())
    elif case == "wrong_endpoint":
        endpoint.account_id = uuid4()
    elif case == "wrong_type":
        delivery.event_type = events.EVENT_TEST
    elif case == "restricted":
        endpoint.ci_principal_id = uuid4()
    elif case == "malformed":
        delivery.payload["data"]["flow_id"] = "invalid"
    original = dict(delivery.payload)
    with (
        patch.object(outbox, "claim_due_deliveries", return_value=[delivery]),
        patch.object(worker, "prepare_claimed") as render,
    ):
        assert worker.claim_batch(db, now=NOW) == []
    render.assert_not_called()
    assert delivery.status == "dead" and delivery.claimed_at is None
    assert delivery.attempt_count == 2 and delivery.payload == original
    assert endpoint.last_error is None


@pytest.mark.parametrize(
    "case", ["refresh", "retry", "restricted", "other", "expired", "pending"]
)
def test_ordinary_claims_keep_their_delivery_contract(case: str) -> None:
    """Keep earlier outcomes, restricted rematerialization and capture deferral."""
    db, delivery, endpoint = _queued(
        ordinary=True, kind=events.EVENT_TEST if case == "other" else FINISHED
    )
    body = delivery.payload
    if case in {"refresh", "restricted"}:
        body["data"]["status"] = "SUCCEEDED"
    if case == "restricted":
        endpoint.ci_principal_id = uuid4()
    if case == "expired":
        lookup = db.query.return_value.join.return_value.filter.return_value
        lookup.first.return_value = None
        db.execute.return_value.one_or_none.return_value = None
        db.scalar.return_value = True
    if case == "pending":
        lookup = db.query.return_value.join.return_value.filter.return_value
        execution, _ = lookup.first.return_value
        execution.status = "RUNNING"
    allowed = crud.crud_flow_execution.prepare_completion_delivery(
        db, delivery=delivery, endpoint=endpoint, now=NOW
    )
    assert allowed is (case != "pending")
    if case == "refresh":
        assert delivery.payload["data"]["flow_name"] == "Example"
    else:
        assert delivery.payload is body
    if case == "pending":
        assert delivery.claimed_at is None
        assert delivery.next_attempt_at > NOW
    if case == "other":
        db.execute.assert_not_called()
    assert delivery.status == "pending" and delivery.attempt_count == 2


@pytest.mark.parametrize("ordinary", [True, False])
def test_replay_checks_latest_generation_before_copying(ordinary: bool) -> None:
    """Never requeue a reserved envelope for an older worker."""
    db, delivery, _ = _queued(ordinary)
    db.execute.return_value.scalars.return_value.all.return_value = [delivery, delivery]
    with (
        patch.object(crud.crud_ci_subscription, "replay_allowed", return_value=True),
        patch.object(outbox, "_insert_deliveries", return_value=[]) as insert,
    ):
        outbox.replay_event(
            db, account_id=delivery.account_id, event_id=delivery.event_id
        )
    rows = insert.call_args.args[1] if insert.called else []
    assert len(rows) == int(ordinary)
    if ordinary:
        assert rows[0]["generation"] == 2
        assert rows[0]["payload"] is delivery.payload
        assert rows[0]["event_id"] == delivery.event_id
    assert delivery.generation == 1 and delivery.attempt_count == 2


@pytest.mark.parametrize("ordinary", [True, False])
def test_execution_session_close_and_stored_copy(ordinary: bool) -> None:
    """Session cleanup still commits when its subscriber copy is withheld."""
    db, delivery, endpoint = _queued(ordinary, events.EVENT_SESSION_ENDED)
    session = models.RuntimeSession(
        id=uuid4(),
        account_id=delivery.account_id,
        session_source_type="flow_execution",
        session_source_id=str(delivery.subject_id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(delivery.subject_id),
    )
    delivery.subject_id = session.id
    delivery.payload["data"] = emitters.session_ended_data(
        session, reason="execution_finished"
    )
    db.execute.return_value.mappings.return_value.one_or_none.return_value = {
        "session_source_type": session.session_source_type,
        "session_source_id": session.session_source_id,
    }
    with (
        patch(
            "preloop.services.flow_runtime_token.crud_runtime_session.get_by_source",
            return_value=session,
        ),
        patch.object(outbox, "enqueue_event") as queue,
    ):
        assert end_flow_execution_runtime_session(
            db, account_id=session.account_id, execution_id=session.session_source_id
        )
    db.commit.assert_called_once()
    assert session.ended_at is not None
    assert queue.called is ordinary
    if ordinary:
        assert queue.call_args.kwargs["natural_key"] == f"session.ended:{session.id}"
    assert (
        crud.crud_flow_execution.prepare_completion_delivery(
            db, delivery=delivery, endpoint=endpoint, now=NOW
        )
        is ordinary
    )


@pytest.mark.parametrize(
    "case,allowed",
    [
        ("source", False),
        ("principal", False),
        ("binding", False),
        ("conflict", False),
        ("hidden", False),
        ("unknown", False),
        ("foreign", False),
        ("historical", True),
        ("unrelated", True),
    ],
)
def test_session_retry_and_replay(case: str, allowed: bool) -> None:
    """Check the stored session id and typed references even after pruning."""
    db, delivery, endpoint = _queued(True, events.EVENT_SESSION_ENDED)
    execution = delivery.subject_id
    delivery.subject_id = uuid4()
    data = {
        "runtime_session_id": str(delivery.subject_id),
        "reason": "execution_finished",
    }
    delivery.payload["data"] = data
    links = db.execute.return_value.mappings.return_value.one_or_none
    links.return_value = None
    db.scalar.return_value = case == "hidden"
    scope = db.execute.return_value.one_or_none
    if case in {"source", "historical", "foreign", "conflict"}:
        data.update(
            session_source_type="flow_execution", session_source_id=f"{execution}:turn"
        )
    if case == "principal":
        data.update(
            runtime_principal_type="flow_execution", runtime_principal_id=str(execution)
        )
    if case in {"source", "principal", "binding"}:
        scope.return_value = None
    if case == "binding":
        links.return_value = {"execution_id": execution}
    if case == "foreign":
        scope.return_value = (uuid4(), uuid4())
    if case == "conflict":
        links.return_value = {"execution_id": uuid4()}
    if case in {"unrelated", "hidden"}:
        data.update(
            reason="idle", session_source_type="api_key", session_source_id=str(uuid4())
        )
    db.execute.return_value.scalars.return_value.all.return_value = [delivery]
    with (
        patch.object(crud.crud_ci_subscription, "replay_allowed", return_value=True),
        patch.object(outbox, "_insert_deliveries", return_value=[]) as insert,
    ):
        outbox.replay_event(
            db, account_id=delivery.account_id, event_id=delivery.event_id
        )
    assert bool(insert.called and insert.call_args.args[1]) is allowed
    assert (
        crud.crud_flow_execution.prepare_completion_delivery(
            db, delivery=delivery, endpoint=endpoint, now=NOW
        )
        is allowed
    )
    assert delivery.attempt_count == 2


def test_routing_failure_preserves_retirement() -> None:
    """A read failure cannot create a fallback notification or undo the close."""
    db, delivery, _ = _queued(True)
    session = models.RuntimeSession(
        id=uuid4(),
        account_id=delivery.account_id,
        session_source_type="flow_execution",
        session_source_id=str(delivery.subject_id),
    )
    db.execute.side_effect = SQLAlchemyError("unavailable")
    with (
        patch(
            "preloop.services.flow_runtime_token.crud_runtime_session.get_by_source",
            return_value=session,
        ),
        patch.object(outbox, "enqueue_event") as queue,
    ):
        assert end_flow_execution_runtime_session(
            db, account_id=session.account_id, execution_id=session.session_source_id
        )
    db.commit.assert_called_once()
    db.rollback.assert_not_called()
    queue.assert_not_called()


def test_machine_target_cannot_replay_a_completion() -> None:
    """The same restricted endpoint rule still runs before a replay."""
    db, delivery, _ = _queued(True)
    db.execute.return_value.scalars.return_value.all.return_value = [delivery]
    with (
        patch.object(crud.crud_ci_subscription, "replay_allowed", return_value=False),
        patch.object(outbox, "_insert_deliveries", return_value=[]) as insert,
    ):
        outbox.replay_event(
            db, account_id=delivery.account_id, event_id=delivery.event_id
        )
    assert not insert.called or not insert.call_args.args[1]
    db.execute.return_value.one_or_none.assert_not_called()


def test_restricted_callback_rechecks_ordinary_flow_and_principal() -> None:
    """The last CI lookup keeps its binding and requires an ordinary parent."""
    from sqlalchemy import and_

    run = _run(False)
    db, execution, flow = run.db, run.execution_log, run.flow
    binding = {
        "version": 1,
        "account_id": flow.account_id,
        "flow_id": flow.id,
        "principal_id": uuid4(),
        "key_id": uuid4(),
        "project_id": uuid4(),
        "tracker_id": uuid4(),
        "repository_identifier": "example",
        "repository_slug": "example/project",
        "tracker_type": "github",
        "tracker_url": None,
    }
    endpoint = models.WebhookEndpoint(
        account_id=flow.account_id,
        ci_principal_id=binding["principal_id"],
        ci_subscription_binding=binding,
        active=True,
        event_types=[FINISHED],
        source="account",
    )
    execution.status = "SUCCEEDED"
    execution.ci_principal_id = endpoint.ci_principal_id
    execution.ci_review_binding = {
        **binding,
        "pr_number": 1,
        "provider_pr_id": "1",
        "base_branch": "main",
        "head_sha": "a" * 40,
    }
    query = db.query.return_value.join.return_value.populate_existing.return_value
    query.filter.return_value.first.return_value = execution
    with patch.object(crud.crud_ci_principal, "authorize_principal") as authorize:
        result = crud.crud_ci_subscription.callback_payload(
            db,
            endpoint=endpoint,
            account_id=flow.account_id,
            event_type=FINISHED,
            subject_id=execution.id,
        )
    authorize.assert_called_once()
    assert result is not None and result["execution_id"] == str(execution.id)
    conditions = str(and_(*query.filter.call_args.args))
    assert "flow.account_id =" in conditions
    assert "flow.builtin_agent IS false" in conditions
    assert "flow_execution.ci_principal_id =" in conditions


@pytest.mark.parametrize("endpoint_state", ["active", "paused", "circuit"])
@pytest.mark.parametrize("private", [False, True])
def test_withheld_copy_stays_withheld_after_pruning(
    endpoint_state: str, private: bool
) -> None:
    """Losing an indirect link must never turn a denial into a replay grant."""
    db, delivery, endpoint = _queued(True, events.EVENT_SESSION_ENDED)
    delivery.subject_id = uuid4()
    delivery.payload["data"] = {
        "runtime_session_id": str(delivery.subject_id),
        "session_source_type": "api_key",
        "session_source_id": str(uuid4()),
        "reason": "idle",
    }
    endpoint.active = endpoint_state != "paused"
    if endpoint_state == "circuit":
        endpoint.circuit_opened_at = NOW
    # The row exists, but an indirect reference can hide it.
    links = db.execute.return_value.mappings.return_value.one_or_none
    links.return_value = None if private else {"session_source_type": "api_key"}
    db.scalar.return_value = True
    with (
        patch.object(outbox, "claim_due_deliveries", return_value=[delivery]),
        patch.object(worker, "prepare_claimed") as render,
    ):
        worker.claim_batch(db, now=NOW)
    assert render.called is (not private and endpoint_state == "active")
    assert delivery.attempt_count == 2
    if private:
        assert delivery.status == "dead"
        assert delivery.claimed_at is None
    else:
        # Ordinary transport failures may still be replayed after retention.
        delivery.status = "dead"
        delivery.last_error = "receiver unavailable"
    endpoint.active = True
    endpoint.circuit_opened_at = None
    db.scalar.return_value = False
    links.return_value = None
    db.execute.return_value.scalars.return_value.all.return_value = [delivery]
    with (
        patch.object(crud.crud_ci_subscription, "replay_allowed", return_value=True),
        patch.object(outbox, "_insert_deliveries", return_value=[]) as insert,
    ):
        outbox.replay_event(
            db, account_id=delivery.account_id, event_id=delivery.event_id
        )
    assert bool(insert.called and insert.call_args.args[1]) is (not private)

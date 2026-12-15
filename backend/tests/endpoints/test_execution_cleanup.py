"""Owner execution cleanup against the real PostgreSQL schema."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models

PATH = "/api/v1/flows/executions/{}/cleanup"


def _execution(
    db_session: Session, test_user: models.User, *, bound: bool
) -> models.FlowExecution:
    db = db_session
    account = db.get(models.Account, test_user.account_id)
    account.primary_user_id = test_user.id
    test_user._auth_session_digest = "login"
    flow = models.Flow(
        name="example", account_id=account.id, prompt_template="test", agent_config={}
    )
    db.add(flow)
    db.flush()
    run = models.FlowExecution(
        flow_id=flow.id,
        ci_review_binding={"version": 2, "source": "tracker_event"} if bound else None,
        status="SUCCEEDED",
        end_time=datetime.now(UTC).replace(tzinfo=None),
        resolved_input_prompt="private payload",
        result={"output": "private payload"},
        workspace_snapshot=b"private payload",
    )
    db.add(run)
    db.flush()
    db.add(
        models.FlowExecutionLog(
            execution_id=run.id, log_type="log", message="private payload"
        )
    )
    db.commit()
    return run


@pytest.fixture
def execution(db_session: Session, test_user: models.User) -> models.FlowExecution:
    return _execution(db_session, test_user, bound=False)


@pytest.fixture
def review(db_session: Session, test_user: models.User) -> models.FlowExecution:
    db = db_session
    run = _execution(db_session, test_user, bound=True)
    db.add(
        models.PlatformReviewPublication(
            account_id=test_user.account_id,
            execution_id=run.id,
            state="posted",
            review_state="posted",
            nonce="test",
            repository="example/project",
            pull_request="1",
            head_sha="1" * 40,
        )
    )
    db.commit()
    return run


@pytest.mark.parametrize(
    "status", ["SUCCEEDED", "FAILED", "ABORTED", "SKIPPED", "CANCELED"]
)
def test_plain_execution(
    client: TestClient,
    db_session: Session,
    execution: models.FlowExecution,
    status: str,
) -> None:
    execution.status = status
    db_session.commit()
    url = PATH.format(execution.id)
    preview = client.post(url, json={}).json()
    assert preview["publication"] is None and not preview["applied"]
    assert execution.result
    response = client.post(url, json={"confirmation": preview["confirmation"]})
    assert response.status_code == 200, response.text
    assert response.json()["applied"] and response.json()["receipt_id"]
    db_session.refresh(execution)
    assert execution.result is None and execution.status == status


def test_unfinished_and_unclaimed(
    client: TestClient,
    db_session: Session,
    execution: models.FlowExecution,
    test_user: models.User,
) -> None:
    url = PATH.format(execution.id)
    execution.status = "RUNNING"
    db_session.commit()
    assert client.post(url, json={}).status_code == 409
    execution.status = "SUCCEEDED"
    db_session.commit()
    token = client.post(url, json={}).json()["confirmation"]
    bound = _execution(db_session, test_user, bound=True)
    url = PATH.format(bound.id)
    assert client.post(url, json={}).status_code == 409
    assert client.post(url, json={"confirmation": token}).status_code == 409
    assert bound.result


def test_cleanup(
    client: TestClient, db_session: Session, review: models.FlowExecution
) -> None:
    url = PATH.format(review.id)
    response = client.post(url, json={})
    assert response.status_code == 200, response.text
    assert "private payload" not in response.text
    assert response.json()["counts"]["logs"] == 1
    assert review.result
    body = {"confirmation": response.json()["confirmation"]}
    applied = client.post(url, json=body)
    assert applied.status_code == 200, applied.text
    assert "private payload" not in applied.text
    db_session.refresh(review)
    assert review.result is None and review.workspace_snapshot is None
    assert review.resolved_input_prompt is None
    assert (
        not db_session.query(models.FlowExecutionLog)
        .filter_by(execution_id=review.id)
        .count()
    )
    assert (
        db_session.query(models.PlatformReviewPublication)
        .filter_by(execution_id=review.id)
        .one()
        .state
        == "posted"
    )
    assert client.post(url, json=body).status_code == 409


def test_new_log_and_hold(
    client: TestClient, db_session: Session, review: models.FlowExecution
) -> None:
    url = PATH.format(review.id)
    token = client.post(url, json={}).json()["confirmation"]
    db_session.add(
        models.FlowExecutionLog(execution_id=review.id, log_type="log", message="late")
    )
    db_session.commit()
    assert client.post(url, json={"confirmation": token}).status_code == 412
    review.legal_hold = True
    db_session.commit()
    assert client.post(url, json={"confirmation": token}).status_code == 409
    assert review.result


def test_denied(
    client: TestClient,
    db_session: Session,
    review: models.FlowExecution,
    test_user: models.User,
) -> None:
    url = PATH.format(review.id)
    assert client.post(PATH.format(uuid4()), json={}).status_code == 404
    test_user._auth_api_key = object()
    assert client.post(url, json={}).status_code == 403
    del test_user._auth_api_key
    db_session.get(models.Account, test_user.account_id).primary_user_id = None
    db_session.commit()
    assert client.post(url, json={}).status_code == 403


def test_scoped_cleanup(
    client: TestClient,
    db_session: Session,
    review: models.FlowExecution,
    test_user: models.User,
) -> None:
    db = db_session
    aid = test_user.account_id
    url = PATH.format(review.id)
    stamp = datetime.now(UTC)
    runtime = models.RuntimeSession(
        account_id=aid,
        session_source_type="flow_execution",
        session_source_id=str(review.id),
        started_at=stamp,
        ended_at=stamp,
        summary="private payload",
    )
    db.add(runtime)
    db.flush()
    activity = models.RuntimeSessionActivity(
        account_id=aid,
        runtime_session_id=runtime.id,
        flow_execution_id=review.id,
        activity_type="tool_call",
        summary="private payload",
        metadata_={"command": "private payload"},
        timestamp=stamp,
    )
    usage = models.ApiUsage(
        account_id=aid,
        runtime_session_id=runtime.id,
        flow_execution_id=review.id,
        endpoint="/example",
        method="POST",
        status_code=200,
        duration=1,
        meta_data={"funding": "platform", "request": "private payload"},
    )
    other = models.ApiUsage(
        account_id=aid,
        endpoint="/example",
        method="POST",
        status_code=200,
        duration=1,
        meta_data={"request": "untouched"},
    )
    definition = models.OutcomeDefinition(
        account_id=aid,
        name="example",
        unit_label="calls",
        matcher_type="tool_call",
        dedupe_key="call",
    )
    db.add_all([usage, activity, other, definition])
    db.flush()
    db.add(
        models.GatewayUsageSearchDocument(
            api_usage_id=usage.id,
            content_hash="a" * 64,
            searchable_text="private payload",
        )
    )
    db.add(
        models.SessionSearchDocument(
            account_id=aid,
            runtime_session_id=runtime.id,
            source_kind="activity",
            source_id=str(activity.id),
            occurred_at=stamp,
            content="private payload",
            content_hash="a" * 64,
        )
    )
    event = models.OutcomeEvent(
        account_id=aid,
        definition_id=definition.id,
        source_ref=f"activity:{activity.id}",
        object_key="example",
        subject="example",
        occurred_at=stamp,
        activity_id=activity.id,
        runtime_session_id=runtime.id,
        summary=activity.summary,
    )
    db.add(event)
    pack = models.FlowArtifact(
        account_id=aid,
        flow_id=review.flow_id,
        execution_id=review.id,
        thread_id="example",
        kind="evidence",
        expires_at=stamp,
        manifest={},
        manifest_sha256="b" * 64,
        ciphertext=b"private payload",
        legal_hold=True,
    )
    db.add(pack)
    db.commit()
    assert client.post(url, json={}).status_code == 409
    pack.legal_hold = False
    pack.lease_until = stamp + timedelta(days=1)
    db.commit()
    assert client.post(url, json={}).status_code == 409
    assert pack.ciphertext and review.result
    pack.lease_until = None
    db.commit()
    preview = client.post(url, json={}).json()
    assert preview["counts"]["outcomes"] == 1
    assert "supervisor session outcomes (summary and question)" in preview["retained"]
    assert "agent control commands (body and envelope)" in preview["retained"]
    assert "session replay and optimization payloads" in preview["retained"]
    token = preview["confirmation"]
    response = client.post(url, json={"confirmation": token})
    assert response.status_code == 200, response.text
    db.expire_all()
    assert event.summary is None
    assert runtime.summary is None
    assert activity.metadata_ is None
    assert usage.meta_data == {"funding": "platform"}
    assert other.meta_data == {"request": "untouched"}
    assert pack.ciphertext is None
    assert (
        db.query(models.GatewayUsageSearchDocument)
        .filter_by(api_usage_id=usage.id)
        .count()
        == 0
    )
    assert (
        db.query(models.SessionSearchDocument)
        .filter_by(runtime_session_id=runtime.id)
        .count()
        == 0
    )
    audit = db.get(models.AuditLog, response.json()["receipt_id"])
    assert audit.details["retained"] == preview["retained"]
    assert audit.action == "execution_content_cleaned" and "private payload" not in str(
        audit.details
    )


def test_pending_and_expired(
    client: TestClient, db_session: Session, review: models.FlowExecution
) -> None:
    url = PATH.format(review.id)
    pub = (
        db_session.query(models.PlatformReviewPublication)
        .filter_by(execution_id=review.id)
        .one()
    )
    pub.state = "publishing"
    db_session.commit()
    assert client.post(url, json={}).status_code == 409
    pub.state = "posted"
    db_session.commit()
    assert (
        client.post(url, json={"confirmation": "1000000000." + "0" * 64}).status_code
        == 412
    )
    assert client.post(url, json={"apply": True}).status_code == 422
    assert review.result


def test_audit_failure_rolls_back(
    client: TestClient,
    db_session: Session,
    review: models.FlowExecution,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.models.crud import crud_audit_log
    from typing import Any

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("receipt failure")

    url = PATH.format(review.id)
    token = client.post(url, json={}).json()["confirmation"]
    monkeypatch.setattr(crud_audit_log, "log_action", fail)
    with pytest.raises(RuntimeError, match="receipt failure"):
        client.post(url, json={"confirmation": token})
    db_session.refresh(review)
    assert review.result
    assert (
        db_session.query(models.FlowExecutionLog)
        .filter_by(execution_id=review.id)
        .count()
        == 1
    )


def test_shared_session_blocks_confirmation(
    client: TestClient,
    db_session: Session,
    review: models.FlowExecution,
    test_user: models.User,
) -> None:
    db = db_session
    stamp = datetime.now(UTC)
    runtime = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="flow_execution",
        session_source_id=str(review.id),
        started_at=stamp,
        ended_at=stamp,
        summary="keep",
    )
    other = models.FlowExecution(flow_id=review.flow_id, status="SUCCEEDED")
    db.add_all([runtime, other])
    db.commit()
    url = PATH.format(review.id)
    token = client.post(url, json={}).json()["confirmation"]
    activity = models.RuntimeSessionActivity(
        account_id=test_user.account_id,
        runtime_session_id=runtime.id,
        flow_execution_id=other.id,
        activity_type="tool_call",
        summary="untouched",
        timestamp=stamp,
    )
    db.add(activity)
    db.commit()
    assert client.post(url, json={"confirmation": token}).status_code == 409
    db.expire_all()
    assert (
        review.result and runtime.summary == "keep" and activity.summary == "untouched"
    )

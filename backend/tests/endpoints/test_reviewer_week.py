"""Weekly reviewer assessment through the authenticated API and local SQL ledger."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import reviewer_week as facts
from preloop.services.reviewer_week import record_trigger_match
from tests.endpoints.test_project_discovery import project

END = datetime(2025, 2, 10, tzinfo=UTC)
AT = END - timedelta(days=1)
HEAD = "a" * 40
REPO = "example/app"


def reviewer(db: Session, user: models.User) -> models.Flow:
    flow = models.Flow(
        account_id=user.account_id,
        name="Review",
        prompt_template="",
        agent_type="codex",
        agent_config={},
    )
    db.add(flow)
    db.flush()
    return flow


def event(p: models.Project, n: int, sha: str = HEAD) -> dict[str, Any]:
    return {
        "source": "github",
        "project_id": str(p.id),
        "tracker_id": str(p.organization.tracker_id),
        "delivery_id": f"event-{n}",
        "type": "pull_request_opened",
        "payload": {
            "repository": {"full_name": REPO},
            "pull_request": {"number": n, "head": {"sha": sha}},
        },
    }


def attempt(
    db: Session,
    flow: models.Flow,
    p: models.Project,
    n: int,
    at: datetime,
    **kwargs: Any,
) -> models.FlowExecution:
    row = models.FlowExecution(
        flow_id=flow.id,
        trigger_event_details=event(p, n),
        created_at=at.replace(tzinfo=None),
        status=kwargs.pop("status", "SUCCEEDED"),
        **kwargs,
    )
    db.add(row)
    db.flush()
    return row


def test_weekly_evidence(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_tracker: models.Tracker,
) -> None:
    """Match exact heads, including misses, duplicate arrivals and multiple attempts."""
    db = db_session
    p, flow = project(db, test_tracker, "Example/App"), reviewer(db, test_user)
    flow.agent_config = {"weekly_assessment_project_id": str(p.id)}
    account = test_user.account_id
    receipt_time = AT + timedelta(minutes=11)
    db.add(
        models.ForgeWebhookDelivery(
            tracker_id=test_tracker.id, delivery_id="event-1", received_at=AT
        )
    )
    db.flush()
    for n in (1, 1, 2, 3):
        asyncio.run(record_trigger_match(db, flow, str(p.id), event(p, n)))
    for row in db.query(models.Event).filter_by(
        event_type=facts.MATCH_EVENT, account_id=account
    ):
        row.timestamp = AT + timedelta(minutes=2)
    first = attempt(
        db,
        flow,
        p,
        1,
        AT + timedelta(minutes=3),
        status="FAILED",
        webhook_delivery_key="delivery:event-1",
        launch_requested_at=AT + timedelta(minutes=5),
        end_time=AT + timedelta(minutes=7),
    )
    second = attempt(
        db,
        flow,
        p,
        1,
        AT + timedelta(minutes=8),
        retry_of_execution_id=first.id,
        startup_receipt={
            "_completion": {
                "capture_state": "captured",
                "result_captured_at": (AT + timedelta(minutes=9)).isoformat(),
            }
        },
        end_time=AT + timedelta(minutes=10),
    )
    waiting = attempt(
        db,
        flow,
        p,
        3,
        AT,
        end_time=END + timedelta(minutes=1),
        startup_receipt={
            "_completion": {
                "capture_state": "captured",
                "result_captured_at": END.isoformat(),
            }
        },
    )
    previous_run = attempt(
        db,
        flow,
        p,
        4,
        AT - timedelta(days=7),
        webhook_delivery_key="delivery:prior",
        end_time=AT,
    )
    test_run = attempt(db, flow, p, 2, AT, webhook_delivery_key="delivery:test")
    test_run.trigger_event_details = {**event(p, 2), "test_mode": True}
    for run, repo, number, sha, at in [
        (test_run, REPO, "2", HEAD, AT),
        (second, REPO, "1", HEAD, receipt_time),
        (second, REPO, "1", HEAD, receipt_time + timedelta(seconds=3)),
        (first, REPO, "9", HEAD, AT),
        (first, REPO, "1", "b" * 40, AT),
        (first, "other/app", "1", HEAD, AT),
        (waiting, REPO, "3", None, AT),
        (previous_run, REPO, "4", HEAD, AT),
        (waiting, REPO, "3", HEAD, END),
    ]:
        db.add(
            models.ReviewPublicationReceipt(
                account_id=account,
                execution_id=run.id,
                provider="github",
                repository=repo,
                pull_request=number,
                review_action="comment",
                head_sha=sha,
                created_at=at.replace(tzinfo=None),
            )
        )
    for run, usd, ts in [
        (test_run, 100, AT),
        (first, 0.0, AT),
        (second, 0.25, AT),
        (second, None, AT),
        (second, 100, END),
    ]:
        db.add(
            models.ApiUsage(
                account_id=account,
                flow_execution_id=run.id,
                action_type="model_gateway",
                endpoint="/example",
                method="POST",
                duration=0,
                status_code=200,
                timestamp=ts.replace(tzinfo=None),
                estimated_cost=usd,
                created_at=ts.replace(tzinfo=None),
                updated_at=ts.replace(tzinfo=None),
                currency="USD",
                cost_source="provider" if usd is not None else None,
            )
        )
    for path, n in [("Example/App", 5), ("Example/App", 7), ("example/app-extra", 8)]:
        db.add(
            models.IssueCostPullRequest(
                account_id=account,
                head_sha=None if n == 7 else HEAD,
                opened_at=AT,
                created_at=AT,
                updated_at=AT,
                pr_key=f"https://github.com/{path}/pull/{n}",
            )
        )
    db.flush()
    url = f"/api/v1/projects/{p.id}/reviewer-week"
    params = {"as_of": END.isoformat(), "reviewer_flow_id": str(flow.id)}
    response = client.get(url, params=params)
    assert response.status_code == 200, response.text
    report = response.json()
    assert client.get(url, params=params).json() == report
    week = report["current"]
    heads = {h["number"]: h for h in week["heads"]}
    assert set(heads) == {1, 2, 3, 5}
    assert week["unresolved_pr_numbers"] == ["7"]
    assert (week["eligible_heads"], week["unknown_heads"]) == (3, 1)
    assert (week["missed_heads"], week["pending_heads"], week["delivered_heads"]) == (
        1,
        1,
        1,
    )
    assert heads[1]["trigger_matches"] == 2
    assert heads[1]["latency_seconds"] == 660
    assert heads[1]["attempts"][0]["queue_seconds"] == 120
    assert heads[1]["attempts"][1]["retry_of"] == str(first.id)
    assert heads[1]["attempts"][1]["capture"] == "captured"
    assert heads[2]["attempts"] == []
    assert heads[3]["attempts"][0]["capture"] == "unknown"
    assert week["cost"] == {
        "priced_usd": 0.25,
        "provider_reported_usd": 0.25,
        "priced_requests": 2,
        "requests": 3,
        "executions_with_prices": 2,
        "attributed_executions": 3,
    }
    assert report["recommendation"]["number"] == 2
    assert report["eligible_delivery_rate_change"] == pytest.approx(1 / 3)
    assert report["previous"]["pending_heads"] == 1
    assert report["previous"]["cost"]["priced_usd"] is None
    assert report["previous"]["to"] == week["from"]


def test_empty_scope_and_bounds(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_tracker: models.Tracker,
) -> None:
    p = project(db_session, test_tracker, REPO)
    flow = reviewer(db_session, test_user)
    url = f"/api/v1/projects/{p.id}/reviewer-week"
    params = {"as_of": END.isoformat(), "reviewer_flow_id": str(flow.id)}
    report = client.get(url, params=params).json()
    assert report["recommendation"]["action"] == "no_change"
    assert report["current"]["eligibility_coverage"] == "unknown"
    assert report["eligible_delivery_rate_change"] is None
    assert client.get(url, params={**params, "as_of": "2025-02-10"}).status_code == 422
    assert (
        client.get(url, params={**params, "reviewer_flow_id": str(uuid4())}).status_code
        == 404
    )
    db_session.add(
        models.TrackerScopeRule(
            tracker_id=test_tracker.id,
            scope_type="PROJECT",
            rule_type="EXCLUDE",
            identifier=p.identifier,
        )
    )
    db_session.flush()
    assert client.get(url, params=params).status_code == 404


def test_receipts_at_window_boundaries_and_read_limits(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_tracker: models.Tracker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A repeated head can have an older delivery; a status by itself confirms none."""
    p = project(db_session, test_tracker, REPO)
    flow = reviewer(db_session, test_user)
    old = AT - timedelta(days=8)
    beyond_history = END - timedelta(days=50)
    # More matching events than the input limit, all outside both lookbacks.
    db_session.execute(
        insert(models.Event),
        [
            {
                "account_id": test_user.account_id,
                "event_type": facts.MATCH_EVENT,
                "timestamp": beyond_history,
                "event_data": {
                    "flow_id": str(flow.id),
                    "project_id": str(p.id),
                    "repository": REPO,
                    "number": "1",
                    "head": HEAD,
                },
            }
            for _ in range(facts.FACT_LIMIT + 1)
        ],
    )
    attempt(db_session, flow, p, 1, beyond_history, end_time=beyond_history)
    for number, state in [(1, "posted"), (2, "status_only"), (3, "publishing")]:
        run = attempt(
            db_session,
            flow,
            p,
            number,
            old,
            end_time=old + timedelta(hours=1),
            webhook_delivery_key=f"delivery:old-{number}",
        )
        db_session.add(
            models.PlatformReviewPublication(
                account_id=test_user.account_id,
                execution_id=run.id,
                repository=REPO,
                pull_request=str(number),
                head_sha=HEAD,
                nonce=str(uuid4()),
                state=state,
                review_state="posted" if state == "posted" else None,
                posted_at=old + timedelta(hours=1) if state != "publishing" else None,
                created_at=old,
                updated_at=old + timedelta(hours=1),
            )
        )
        attempt(
            db_session,
            flow,
            p,
            number,
            AT,
            end_time=AT + timedelta(hours=1),
            retry_of_execution_id=run.id,
            result={"review_published": True},
        )
    db_session.flush()
    url = f"/api/v1/projects/{p.id}/reviewer-week"
    params = {"reviewer_flow_id": str(flow.id), "as_of": END.isoformat()}
    report = client.get(url, params=params).json()
    heads = report["current"]["heads"]
    assert [h["state"] for h in heads] == ["delivered", "unconfirmed", "pending"]
    assert heads[0]["delivery_time_source"] == "platform_posted_at"
    assert heads[0]["latency_seconds"] is None
    assert all(len(h["attempts"]) == 2 for h in heads)
    assert report["current"]["cost"]["attributed_executions"] == 3
    monkeypatch.setattr(facts, "FACT_LIMIT", 2)
    assert client.get(url, params=params).status_code == 422
    monkeypatch.setattr(
        "preloop.plugins.account_hooks.filter_viewable", lambda *args: []
    )
    assert client.get(url, params=params).status_code == 404


@pytest.mark.asyncio
async def test_matched_but_coalesced_webhook(
    db_session: Session,
    test_user: models.User,
    test_tracker: models.Tracker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The matcher records an opted-in head even when deduplication skips dispatch."""
    from preloop.services.flow_trigger_service import FlowTriggerService

    p = project(db_session, test_tracker, REPO)
    flow = reviewer(db_session, test_user)
    flow.is_enabled = True
    flow.trigger_event_source = str(test_tracker.id)
    flow.trigger_event_types = ["pull_request_opened"]
    flow.trigger_project_ids = [str(p.id)]
    db_session.flush()
    service = FlowTriggerService(db_session)
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.get_nats_client", AsyncMock()
    )
    monkeypatch.setattr(
        service, "_find_running_execution_for_commit", Mock(return_value=True)
    )
    dispatch = AsyncMock()
    monkeypatch.setattr(service, "_start_flow_execution", dispatch)
    delivery = {**event(p, 6), "account_id": str(test_user.account_id)}
    await service.process_event(delivery)
    flow.agent_config = {"weekly_assessment_project_id": str(p.id)}
    db_session.flush()
    await service.process_event(delivery)
    dispatch.assert_not_awaited()
    row = (
        db_session.query(models.Event)
        .filter_by(
            account_id=test_user.account_id,
            event_type=facts.MATCH_EVENT,
        )
        .one()
    )
    assert row.event_data["head"] == HEAD
    assert row.event_data["number"] == "6"

    # A posting flow's new head can match, then coalesce before provider admission.
    flow.git_clone_config = {
        "publication_mode": "read_only",
        "platform_review": {"enabled": True},
    }
    db_session.flush()
    active = attempt(db_session, flow, p, 6, AT, status="RUNNING")
    monkeypatch.setattr(
        service, "_find_running_execution_for_commit", Mock(return_value=None)
    )
    monkeypatch.setattr(
        service, "_find_active_execution_for_tracker_object", Mock(return_value=active)
    )
    await service.process_event(
        {**event(p, 6, "b" * 40), "account_id": str(test_user.account_id)}
    )
    dispatch.assert_not_awaited()
    from preloop.services.reviewer_week import assessment

    result = assessment(
        db_session,
        project=p,
        account=test_user.account_id,
        reviewer=flow.id,
        as_of=datetime.now(UTC),
    )
    gated = next(h for h in result["current"]["heads"] if h["head_sha"] == "b" * 40)
    assert (gated["trigger_matches"], gated["eligibility"], gated["state"]) == (
        1,
        "unknown",
        "unknown",
    )


def test_evidence_survives_dispatch_rollback(db_engine: Engine) -> None:
    """An independent reader sees the match, while the dispatch probe rolls back."""
    from preloop.models.crud import crud_account

    with Session(db_engine) as setup:
        account_id = crud_account.create(
            setup, obj_in={"organization_name": "Example"}
        ).id
    try:
        with Session(db_engine) as dispatch:
            dispatch.add(
                models.Event(account_id=account_id, event_type="dispatch_probe")
            )
            dispatch.flush()
            facts.record_match(
                dispatch,
                account=account_id,
                tracker_id=None,
                delivery_id=None,
                data={"flow_id": str(uuid4()), "number": "1", "head": HEAD},
            )
            dispatch.rollback()
        with Session(db_engine) as reader:
            names = reader.scalars(
                select(models.Event.event_type).where(
                    models.Event.account_id == account_id
                )
            ).all()
            assert names == [facts.MATCH_EVENT]
    finally:
        with Session(db_engine) as cleanup:
            cleanup.execute(
                delete(models.Event).where(models.Event.account_id == account_id)
            )
            cleanup.execute(
                delete(models.Account).where(models.Account.id == account_id)
            )
            cleanup.commit()

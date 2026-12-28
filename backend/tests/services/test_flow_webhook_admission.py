"""Durable concurrency and note delivery for flow webhook updates."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_agent_control_command, crud_flow_execution
from preloop.services import operator_notes
from preloop.services.flow_trigger_service import FlowTriggerService
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService


def _event(project_id: str, run_id: int) -> dict:
    return {
        "source": "webhook",
        "type": "ci_failure",
        "_native_ci": True,
        "payload": {"project_id": project_id, "run_id": run_id, "attempt": 2},
    }


@pytest.mark.asyncio
async def test_second_project_failure_is_delivered_once_on_the_operator_note_path(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forward before the first session exists, replay once, and isolate repos."""
    flow = models.Flow(
        name="CI triage",
        prompt_template="Triage the CI event",
        account_id=test_user.account_id,
        agent_type="codex",
        agent_config={},
        trigger_event_source="webhook",
        trigger_event_types=["webhook"],
        webhook_config={
            "ci": {"daily_execution_limit": 2},
            "concurrency": {"mode": "forward_as_note", "key": "project"},
        },
        is_enabled=True,
    )
    db_session.add(flow)
    db_session.flush()
    service = FlowTriggerService(db_session)
    dispatch = AsyncMock()
    monkeypatch.setattr(service, "_start_flow_execution", dispatch)
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.get_nats_client", AsyncMock()
    )
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.prepare_execution_routing",
        lambda db, flow, details, **kwargs: details,
    )
    monkeypatch.setattr(
        "preloop.services.runner_service.validate_runner_capabilities",
        lambda *args: None,
    )
    project = str(uuid4())

    async def trigger(event: dict) -> dict:
        return await service.trigger_flow(
            flow.id, trigger_event_data=event, webhook_revision=flow.config_revision
        )

    initial = await trigger(_event(project, 1))
    first_id = initial["id"]
    replay = await trigger(_event(project, 1))
    assert replay["id"] == first_id and "note_id" not in replay
    first = crud_flow_execution.get(db_session, id=first_id)
    first.status = "WAITING_FOR_HUMAN"
    db_session.flush()
    forwarded = await trigger(_event(project, 2))
    assert forwarded["id"] == first_id
    note_id = forwarded["note_id"]
    assert (await trigger(_event(project, 2)))["note_id"] == note_id
    assert dispatch.await_count == 1

    session = models.RuntimeSession(
        id=uuid4(),
        account_id=flow.account_id,
        session_source_type="flow_execution",
        session_source_id=first_id,
        started_at=datetime.now(UTC),
    )
    db_session.add(session)
    db_session.flush()
    other = await trigger(_event(str(uuid4()), 3))
    assert other["id"] != first_id
    assert dispatch.await_count == 2

    context = {
        "flow_execution_id": first_id,
        "runtime_principal": {"type": "flow_execution", "id": other["id"]},
    }
    gateway = OpenAIGatewayService(
        db_session,
        cast(
            ModelGatewayAuthContext,
            SimpleNamespace(
                account_id=flow.account_id,
                api_key=SimpleNamespace(context_data=context),
            ),
        ),
    )
    monkeypatch.setattr(gateway, "_resolve_managed_agent_id", lambda: None)
    monkeypatch.setattr(gateway, "_resolve_runtime_session", lambda: str(session.id))

    def inject() -> list[dict[str, Any]]:
        messages = [{"role": "user", "content": "Diagnose this failure"}]
        gateway._deliver_operator_notes(
            payload={"messages": messages},
            messages=messages,
            protocol=operator_notes.PROTOCOL_OPENAI_CHAT,
        )
        return messages

    assert len(inject()) == 1
    context["runtime_principal"]["id"] = first_id
    delivered = inject()
    assert len(delivered) == 2
    assert note_id in delivered[-1]["content"]
    assert '"run_id":2' in delivered[-1]["content"]
    gateway._settle_operator_notes(200)
    # The next request repeats it in place. There is no second delivery.
    assert inject() == delivered
    assert not gateway._carried_notes
    assert (await trigger(_event(str(uuid4()), 5)))["status"] == "daily_execution_limit"
    assert (
        db_session.query(models.FlowExecution).filter_by(flow_id=flow.id).count() == 2
    )

    flow.webhook_config = {"ci": {}, "concurrency": {"mode": "skip", "key": "project"}}
    db_session.commit()
    assert await trigger(_event(project, 6)) == {
        "id": first_id,
        "status": "WAITING_FOR_HUMAN",
        "coalesced": True,
    }
    assert (
        crud_agent_control_command.count_notes(db_session, account_id=flow.account_id)
        == 1
    )


def test_tracker_object_scope_retains_distinct_pull_requests() -> None:
    """PR scope and project scope coalesce distinct sets of events."""
    from unittest.mock import MagicMock

    from preloop.models.schemas.flow import WebhookConcurrencyConfig
    from preloop.services.flow_webhook_admission import concurrency_key

    service = FlowTriggerService(MagicMock())
    event = {
        "source": "github",
        "type": "pull_request_updated",
        "payload": {
            "repository": {"full_name": "example/project"},
            "pull_request": {"number": 7},
        },
    }
    sibling = {**event, "payload": {**event["payload"], "pull_request": {"number": 8}}}
    pr_scope = WebhookConcurrencyConfig(key="tracker_object")
    repo_scope = WebhookConcurrencyConfig(key="project")
    assert concurrency_key(service, event, pr_scope)
    assert concurrency_key(service, event, pr_scope) != concurrency_key(
        service, sibling, pr_scope
    )
    assert concurrency_key(service, event, repo_scope) == concurrency_key(
        service, sibling, repo_scope
    )


def test_explicit_supersede_preserves_existing_pr_policy() -> None:
    """An explicit mode overrides the legacy flag while preserving its default."""
    from types import SimpleNamespace

    from preloop.services.flow_trigger_service import flow_supersedes_on_update

    config = {"supersede_on_update": True}
    assert flow_supersedes_on_update(SimpleNamespace(webhook_config=config))
    config["concurrency"] = {"mode": "forward_as_note"}
    assert not flow_supersedes_on_update(SimpleNamespace(webhook_config=config))
    config["supersede_on_update"] = False
    config["concurrency"] = {"mode": "supersede"}
    assert flow_supersedes_on_update(SimpleNamespace(webhook_config=config))


@pytest.mark.asyncio
async def test_schedule_can_start_with_stored_webhook_concurrency(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing trigger source does not require deleting the webhook settings."""
    flow = models.Flow(
        name="Scheduled flow",
        prompt_template="Review CI",
        account_id=test_user.account_id,
        agent_type="codex",
        agent_config={},
        trigger_event_source="schedule",
        trigger_event_types=[],
        schedule_config={"cron": "0 9 * * *"},
        webhook_config={"concurrency": {"mode": "forward_as_note", "key": "project"}},
        is_enabled=True,
    )
    db_session.add(flow)
    db_session.flush()
    dispatch = AsyncMock()
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.dispatch_execute", dispatch
    )
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.get_nats_client", AsyncMock()
    )
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.prepare_execution_routing",
        lambda db, flow, details, **kwargs: details,
    )
    result = await FlowTriggerService(db_session).run_scheduled_tick(flow.id)
    assert result == "triggered"
    dispatch.assert_awaited_once()
    assert (
        db_session.query(models.FlowExecution).filter_by(flow_id=flow.id).count() == 1
    )


def test_daily_admission_boundary_is_utc_in_a_non_utc_db_session(
    db_session: Session, test_user: models.User
) -> None:
    """The database stores naive UTC timestamps even under a session timezone."""
    db_session.execute(text("SET LOCAL TIME ZONE 'America/Los_Angeles'"))
    flow = models.Flow(
        name="CI triage",
        prompt_template="Triage CI",
        account_id=test_user.account_id,
        agent_type="codex",
        agent_config={},
        is_enabled=True,
    )
    db_session.add(flow)
    db_session.flush()
    for run_id, start in enumerate(
        (datetime(2026, 12, 6, 23, 59), datetime(2026, 12, 7, 0, 1))
    ):
        db_session.add(
            models.FlowExecution(
                flow_id=flow.id,
                status="SUCCEEDED",
                start_time=start,
                webhook_delivery_key=f"delivery:native-ci:example-project:{run_id}:1",
            )
        )
    db_session.flush()
    assert (
        crud_flow_execution.count_native_ci_starts(
            db_session, flow_id=flow.id, since=datetime(2026, 12, 7, tzinfo=UTC)
        )
        == 1
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["re_admitted", "github_event", "daily_execution_limit"]
)
async def test_terminal_ci_target_readmits_unacknowledged_failure(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    """A terminal private run leaves a durable receipt and at most one new run."""
    from preloop.services import ci_flow_webhook, flow_webhook_admission

    project = uuid4()
    flow = models.Flow(
        name="CI triage",
        prompt_template="Triage the CI event",
        account_id=test_user.account_id,
        agent_type="codex",
        agent_config={},
        trigger_event_source="webhook",
        trigger_event_types=["webhook"],
        trigger_project_ids=[str(project)],
        webhook_config={
            "ci": {
                "daily_execution_limit": 1 if outcome == "daily_execution_limit" else 3
            }
        },
        is_enabled=True,
    )
    db_session.add(flow)
    db_session.flush()
    dispatch = AsyncMock()
    monkeypatch.setattr(FlowTriggerService, "_start_flow_execution", dispatch)
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.get_nats_client", AsyncMock()
    )
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.prepare_execution_routing",
        lambda db, flow, details, **kwargs: details,
    )
    monkeypatch.setattr(
        "preloop.services.runner_service.validate_runner_capabilities",
        lambda *args: None,
    )

    def failure(run_id: int) -> dict[str, Any]:
        return {
            "provider": "github",
            "project_id": str(project),
            "run_id": run_id,
            "forge_project_id": 11,
            "attempt": 2,
            "branch": "main",
            "event": "push",
        }

    async def verify(*args: Any) -> dict[str, Any]:
        if outcome == "github_event":
            raise ci_flow_webhook.CIWebhookFilterError(outcome)
        return failure(22)

    monkeypatch.setattr(ci_flow_webhook, "admit_delivery", verify)

    async def trigger(run_id: int) -> dict[str, Any]:
        return await FlowTriggerService(db_session).trigger_flow(
            flow.id,
            trigger_event_data={
                **_event(str(project), run_id),
                "payload": failure(run_id),
            },
            webhook_revision=flow.config_revision,
        )

    initial = await trigger(21)
    first = crud_flow_execution.get(db_session, id=initial["id"])
    assert first is not None
    first.status = "RUNNING"
    db_session.commit()
    forwarded = await trigger(22)
    assert forwarded["id"] == initial["id"]
    await flow_webhook_admission.readmit_forwarded_ci_events(db_session)
    assert dispatch.await_count == 1

    first.status = "SUCCEEDED"
    db_session.commit()
    await flow_webhook_admission.readmit_forwarded_ci_events(db_session)
    await flow_webhook_admission.readmit_forwarded_ci_events(db_session)
    receipts = flow_webhook_admission.forwarded_ci_events(
        db_session, execution_id=first.id, account_id=flow.account_id
    )
    assert len(receipts) == 1 and receipts[0]["note_id"] == forwarded["note_id"]
    assert receipts[0]["state"] == (
        "re_admitted" if outcome == "re_admitted" else "skipped"
    )
    if outcome == "re_admitted":
        followup = receipts[0]["execution_id"]
        assert str(followup) != initial["id"]
        assert (await trigger(22))["id"] == str(followup)
        assert dispatch.await_count == 2
    else:
        assert receipts[0]["reason"] == outcome
        assert dispatch.await_count == 1

"""Durable concurrency and note delivery for flow webhook updates."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_agent_control_command
from preloop.services import operator_notes
from preloop.services.flow_trigger_service import FlowTriggerService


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

    def claim(execution_id: str) -> list:
        return operator_notes.claim_pending_notes(
            db_session,
            account_id=str(flow.account_id),
            managed_agent_id=None,
            runtime_session_id=str(session.id),
            flow_execution_id=execution_id,
            channel=operator_notes.CHANNEL_GATEWAY,
        )

    assert not claim(other["id"])
    delivered = claim(first_id)
    assert [row.command_id for row in delivered] == [note_id]
    assert '"run_id":2' in operator_notes.render_notes_block(delivered)
    assert not claim(first_id)
    assert (await trigger(_event(str(uuid4()), 5)))["status"] == "daily_execution_limit"
    assert (
        db_session.query(models.FlowExecution).filter_by(flow_id=flow.id).count() == 2
    )

    flow.webhook_config = {"ci": {}, "concurrency": {"mode": "skip", "key": "project"}}
    db_session.commit()
    assert await trigger(_event(project, 6)) == {
        "id": first_id,
        "status": "PENDING",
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

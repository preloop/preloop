"""Tests for AgentControlExecutor persistent flow dispatch."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.agents.agent_control import (
    AgentControlExecutor,
    parse_control_session_reference,
)
from preloop.agents.base import AgentStatus
from preloop.agents.errors import AgentStartError
from preloop.models.crud.agent_control_command import COMMAND_RESULT_ENVELOPE_KEY
from preloop.services.agent_control_dispatch import AgentControlDispatchError


def _account_id():
    return uuid4()


def _agent(**overrides: Any) -> SimpleNamespace:
    values = {
        "id": uuid4(),
        "others_may_start_sessions": "allow",
        "account_id": _account_id(),
        "display_name": "Review node",
        "lifecycle_state": "active",
        "agent_kind": "openclaw",
        "session_source_type": "openclaw",
        "session_source_id": "openclaw-example",
        "runtime_session_id": uuid4(),
        "control_last_heartbeat_at": datetime.now(UTC),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _executor(*, agent_id: Any = None, account_id: Any = None, **config: Any):
    account_id = account_id or _account_id()
    target = agent_id or uuid4()
    merged = {
        "execution_path": "persistent",
        "target_agent_id": str(target),
        **config,
    }
    execution_id = uuid4()
    return AgentControlExecutor(
        "codex",
        merged,
        db=MagicMock(),
        account_id=account_id,
        flow=SimpleNamespace(
            timeout_seconds=1800,
            name="Persistent review",
            account_id=account_id,
        ),
        execution=SimpleNamespace(id=execution_id, account_id=account_id),
    )


def _command_record(*, status: str, **overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "status": status,
        "expires_at": datetime.now(UTC) + timedelta(hours=1),
        "created_at": datetime.now(UTC),
        "delivered_at": None,
        "acked_at": None,
        "updated_at": datetime.now(UTC),
        "last_error": None,
        "envelope": {"payload": {"text": "review this"}},
        "account_id": uuid4(),
        "managed_agent_id": uuid4(),
        "command_id": "cmd-example-1",
        "runtime_session_id": uuid4(),
        "kind": "command",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def connected_patches(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "preloop.agents.agent_control.agent_has_control_config",
        lambda *args, **kwargs: True,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.control_heartbeat_is_fresh",
        lambda *args, **kwargs: True,
    )
    history = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(
        "preloop.agents.agent_control.create_command_history_session",
        lambda *args, **kwargs: history,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_runtime_session_activity."
        "log_agent_control_message",
        MagicMock(),
    )
    bind = MagicMock()
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.bind_agent_control_command",
        bind,
    )
    return SimpleNamespace(history=history, bind=bind)


@pytest.mark.asyncio
async def test_start_dispatches_and_binds(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent()
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    captured: dict[str, Any] = {}

    async def fake_dispatch(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        kwargs["bind_command"]("cmd-example-1", None)
        return SimpleNamespace(
            command_id="cmd-example-1",
            local_delivery=True,
            subject=None,
        )

    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message",
        fake_dispatch,
    )

    prompt = "Review https://github.com/example/repo/pull/1"
    reference = await executor.start(
        {
            "prompt": prompt,
            "execution_id": str(executor.execution.id),
            "flow_id": str(uuid4()),
            "flow_name": "Persistent review",
            "account_id": agent.account_id,
            "timeout_seconds": 1800,
            "trigger_event_data": {
                "source": "github",
                "payload": {
                    "repository": {"full_name": "example/repo"},
                    "ref": "refs/heads/feature",
                },
            },
        }
    )

    assert reference == f"control:{agent.id}:cmd-example-1"
    assert captured["text"] == prompt
    assert captured["start_new_session"] is True
    assert captured["input_mode"] == "text"
    assert captured["session_mode"] == "new"
    assert captured["source"] == "flow_execution"
    metadata = captured["metadata"]
    assert metadata["source"] == "flow_execution"
    assert metadata["repository"] == "example/repo"
    assert metadata["ref"] == "refs/heads/feature"
    assert metadata["timeout_seconds"] == 1800
    connected_patches.bind.assert_called_once()
    bind_kwargs = connected_patches.bind.call_args.kwargs
    assert bind_kwargs["command_id"] == "cmd-example-1"
    assert bind_kwargs["session_reference"] == reference
    assert bind_kwargs["commit"] is False
    assert bind_kwargs["history_session_id"] == connected_patches.history.id


@pytest.mark.asyncio
async def test_start_missing_target_fails_fast() -> None:
    executor = _executor()
    executor.config.pop("target_agent_id")
    with pytest.raises(AgentStartError, match="missing") as excinfo:
        await executor.start({"prompt": "do work", "account_id": executor.account_id})
    assert excinfo.value.category == "runner_error"


@pytest.mark.asyncio
async def test_start_inactive_agent_fails(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent(lifecycle_state="suspended")
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    with pytest.raises(AgentStartError, match="is not active") as excinfo:
        await executor.start({"prompt": "do work", "account_id": agent.account_id})
    assert excinfo.value.category == "runner_error"


@pytest.mark.asyncio
async def test_start_unsupported_kind_fails(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent(agent_kind="codex", session_source_type="codex")
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    with pytest.raises(AgentStartError, match="not connected") as excinfo:
        await executor.start({"prompt": "do work", "account_id": agent.account_id})
    assert excinfo.value.category == "runner_error"


@pytest.mark.asyncio
async def test_start_without_control_config_fails(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent()
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.agent_has_control_config",
        lambda *args, **kwargs: False,
    )
    with pytest.raises(AgentStartError, match="not connected") as excinfo:
        await executor.start({"prompt": "do work", "account_id": agent.account_id})
    assert excinfo.value.category == "runner_error"


@pytest.mark.asyncio
async def test_start_stale_heartbeat_fails(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent(control_last_heartbeat_at=datetime.now(UTC) - timedelta(minutes=10))
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.control_heartbeat_is_fresh",
        lambda *args, **kwargs: False,
    )
    with pytest.raises(AgentStartError, match="not connected") as excinfo:
        await executor.start({"prompt": "do work", "account_id": agent.account_id})
    assert excinfo.value.category == "runner_error"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["pi", "deepseek"])
async def test_start_harness_kinds_reject_new_session(
    monkeypatch: pytest.MonkeyPatch, connected_patches, kind: str
) -> None:
    agent = _agent(agent_kind=kind, session_source_type=kind)
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    with pytest.raises(AgentStartError, match="active sessions only") as excinfo:
        await executor.start({"prompt": "do work", "account_id": agent.account_id})
    assert excinfo.value.category == "runner_error"


def _status_executor(monkeypatch: pytest.MonkeyPatch, record: SimpleNamespace):
    executor = _executor(agent_id=record.managed_agent_id, account_id=record.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_agent_control_command.get_by_command_id",
        lambda *args, **kwargs: record,
    )
    return executor, f"control:{record.managed_agent_id}:{record.command_id}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "envelope", "expected"),
    [
        ("pending", {}, AgentStatus.RUNNING),
        ("delivered", {}, AgentStatus.RUNNING),
        ("acked", {}, AgentStatus.RUNNING),
        (
            "acked",
            {
                COMMAND_RESULT_ENVELOPE_KEY: {
                    "status": "completed",
                    "reply_text": "looks good",
                }
            },
            AgentStatus.SUCCEEDED,
        ),
        (
            "acked",
            {COMMAND_RESULT_ENVELOPE_KEY: {"status": "failed", "error": "boom"}},
            AgentStatus.FAILED,
        ),
        ("failed", {}, AgentStatus.FAILED),
        ("expired", {}, AgentStatus.FAILED),
    ],
)
async def test_get_status_mapping(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    envelope: dict[str, Any],
    expected: AgentStatus,
) -> None:
    record = _command_record(status=status, envelope=envelope or {"payload": {}})
    executor, reference = _status_executor(monkeypatch, record)
    assert await executor.get_status(reference) == expected


@pytest.mark.asyncio
async def test_get_status_pending_past_expiry_is_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(
        status="pending",
        expires_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    executor, reference = _status_executor(monkeypatch, record)
    assert await executor.get_status(reference) == AgentStatus.FAILED


@pytest.mark.asyncio
async def test_get_result_uses_reply_text(monkeypatch: pytest.MonkeyPatch) -> None:
    record = _command_record(
        status="acked",
        envelope={
            COMMAND_RESULT_ENVELOPE_KEY: {
                "status": "completed",
                "reply_text": "Review posted on example.com",
            }
        },
    )
    executor, reference = _status_executor(monkeypatch, record)
    result = await executor.get_result(reference)
    assert result.status == AgentStatus.SUCCEEDED
    assert result.output_summary == "Review posted on example.com"


@pytest.mark.asyncio
async def test_get_result_carries_sidecar_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(
        status="acked",
        envelope={
            COMMAND_RESULT_ENVELOPE_KEY: {
                "status": "completed",
                "reply_text": "done",
                "usage": {
                    "input_tokens": 12,
                    "output_tokens": 8,
                    "total_tokens": 20,
                    "total_cost_usd": 0.0042,
                },
            }
        },
    )
    executor, reference = _status_executor(monkeypatch, record)
    result = await executor.get_result(reference)
    assert result.status == AgentStatus.SUCCEEDED
    assert result.usage == {
        "input_tokens": 12,
        "output_tokens": 8,
        "total_tokens": 20,
        "estimated_cost": 0.0042,
    }


@pytest.mark.asyncio
async def test_stop_sends_interrupt_and_marks_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(status="delivered")
    executor, reference = _status_executor(monkeypatch, record)
    agent = _agent(id=record.managed_agent_id, account_id=record.account_id)
    dispatched: dict[str, Any] = {}

    async def fake_dispatch(*args: Any, **kwargs: Any) -> SimpleNamespace:
        dispatched.update(kwargs)
        return SimpleNamespace(command_id="cmd-stop", local_delivery=True, subject=None)

    mark = MagicMock(return_value=record)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message",
        fake_dispatch,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_agent_control_command.mark_terminal_result",
        mark,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.get",
        lambda *args, **kwargs: SimpleNamespace(
            trigger_event_details={
                "_agent_control": {
                    "managed_agent_id": str(record.managed_agent_id),
                    "command_id": record.command_id,
                    "history_session_id": None,
                }
            }
        ),
    )

    await executor.stop(reference)

    assert dispatched["interrupt"] is True
    assert dispatched["start_new_session"] is False
    assert dispatched["target_session_id"] is None
    assert dispatched["session_mode"] == "existing"
    assert dispatched["metadata"]["target_command_id"] == record.command_id
    assert dispatched["require_delivery"] is True
    mark.assert_called_once()
    assert mark.call_args.kwargs["failed"] is True
    assert mark.call_args.kwargs["error"] == "stopped"


@pytest.mark.asyncio
async def test_stop_does_not_mark_when_interrupt_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(status="delivered")
    executor, reference = _status_executor(monkeypatch, record)
    agent = _agent(id=record.managed_agent_id, account_id=record.account_id)
    mark = MagicMock(return_value=record)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )

    async def fail_dispatch(*args: Any, **kwargs: Any) -> None:
        raise AgentControlDispatchError(
            "Managed agent command channel is unavailable",
            status_code=503,
        )

    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message",
        fail_dispatch,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_agent_control_command.mark_terminal_result",
        mark,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.get",
        lambda *args, **kwargs: SimpleNamespace(
            trigger_event_details={
                "_agent_control": {
                    "managed_agent_id": str(record.managed_agent_id),
                    "command_id": record.command_id,
                    "history_session_id": "tracking-uuid-not-a-plugin-id",
                }
            }
        ),
    )

    await executor.stop(reference)

    mark.assert_not_called()
    assert await executor.is_stopped(reference) is False


@pytest.mark.asyncio
async def test_stop_uses_session_reference_when_bind_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(status="delivered")
    executor, reference = _status_executor(monkeypatch, record)
    agent = _agent(id=record.managed_agent_id, account_id=record.account_id)
    dispatched: dict[str, Any] = {}

    async def fake_dispatch(*args: Any, **kwargs: Any) -> SimpleNamespace:
        dispatched.update(kwargs)
        return SimpleNamespace(command_id="cmd-stop", local_delivery=True, subject=None)

    mark = MagicMock(return_value=record)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message",
        fake_dispatch,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_agent_control_command.mark_terminal_result",
        mark,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.get",
        lambda *args, **kwargs: SimpleNamespace(trigger_event_details={}),
    )

    await executor.stop(reference)

    assert dispatched["interrupt"] is True
    mark.assert_called_once()


@pytest.mark.asyncio
async def test_start_rolls_back_before_delivery_when_binding_fails(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent()
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    deliver = AsyncMock()
    publish = AsyncMock()
    monkeypatch.setattr(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        deliver,
    )
    monkeypatch.setattr("preloop.api.endpoints.agent_control._publish_command", publish)
    create = MagicMock()
    monkeypatch.setattr(
        "preloop.services.agent_control_dispatch.crud_agent_control_command.create_command",
        create,
    )
    connected_patches.bind.return_value = None
    with pytest.raises(AgentStartError, match="Could not bind"):
        await executor.start({"prompt": "Review changes"})
    assert create.call_args.kwargs["commit"] is False
    executor.db.rollback.assert_called_once()
    deliver.assert_not_awaited()
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_interrupted_delivery_keeps_one_durable_command(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
) -> None:
    """The successor can use the persisted reference even if delivery is cancelled."""
    from preloop.models import crud
    from preloop.models.models.flow_execution import AGENT_CONTROL_BINDING_KEY
    from preloop.models.schemas.flow_execution import FlowExecutionCreate
    from tests.models.crud.test_flow_execution_agent_control import (
        _make_account,
        _make_flow,
    )

    account = _make_account(db_session)
    flow = _make_flow(db_session, account.id)
    agent = crud.crud_managed_agent.upsert_external_agent(
        db_session,
        account_id=account.id,
        session_source_type="codex",
        session_source_id=str(uuid4()),
        agent_kind="codex",
        display_name="Example",
    )
    agent.others_may_start_sessions = "allow"
    agent.control_last_heartbeat_at = datetime.now(UTC)
    execution = crud.crud_flow_execution.create(
        db_session, obj_in=FlowExecutionCreate(flow_id=flow.id, status="STARTING")
    )
    db_session.commit()
    monkeypatch.setattr(
        "preloop.agents.agent_control.agent_has_control_config", lambda *a, **kw: True
    )
    executor = AgentControlExecutor(
        "codex",
        {"execution_path": "persistent", "target_agent_id": str(agent.id)},
        db=db_session,
        account_id=account.id,
        flow=flow,
        execution=execution,
    )
    attempted: list[str] = []

    async def interrupt(**kwargs: Any) -> None:
        attempted.append(kwargs["envelope"].message_id)
        raise asyncio.CancelledError

    monkeypatch.setattr(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        interrupt,
    )
    with pytest.raises(asyncio.CancelledError):
        await executor.start({"prompt": "Review changes"})
    db_session.rollback()
    stored = crud.crud_flow_execution.get(db_session, id=execution.id, refresh=True)
    reference = f"control:{agent.id}:{attempted[0]}"
    assert stored.agent_session_reference == reference
    assert (
        stored.trigger_event_details[AGENT_CONTROL_BINDING_KEY]["command_id"]
        == attempted[0]
    )
    assert executor._load_command(reference).status == "pending"
    with pytest.raises(AgentStartError, match="already dispatched"):
        await executor.start({"prompt": "Review changes"})
    assert len(attempted) == 1


@pytest.mark.asyncio
async def test_start_dispatch_error_includes_cause(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    agent = _agent()
    executor = _executor(agent_id=agent.id, account_id=agent.account_id)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )

    async def fail_dispatch(*args: Any, **kwargs: Any) -> None:
        raise AgentControlDispatchError(
            "Managed agent command channel is unavailable",
            status_code=503,
        )

    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message",
        fail_dispatch,
    )
    with pytest.raises(AgentStartError, match="unavailable") as excinfo:
        await executor.start({"prompt": "do work", "account_id": agent.account_id})
    assert "not connected" in str(excinfo.value)
    assert excinfo.value.category == "runner_error"


@pytest.mark.asyncio
async def test_get_result_pending_expiry_explains_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(
        status="pending",
        expires_at=datetime.now(UTC) - timedelta(seconds=5),
        last_error=None,
    )
    executor, reference = _status_executor(monkeypatch, record)
    result = await executor.get_result(reference)
    assert result.status == AgentStatus.FAILED
    assert result.error_message == "Agent Control command expired before delivery"


def test_parse_control_session_reference() -> None:
    managed = uuid4()
    assert parse_control_session_reference(f"control:{managed}:cmd-1") == (
        str(managed),
        "cmd-1",
    )
    with pytest.raises(ValueError):
        parse_control_session_reference("runner:queued:local:x")


@pytest.mark.asyncio
async def test_stream_sends_every_line_once_when_the_result_arrives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The result is listed above the activity that came before it."""
    record = _command_record(status="acked", acked_at=datetime.now(UTC))
    executor, reference = _status_executor(monkeypatch, record)
    first, last = (
        SimpleNamespace(
            id=uuid4(),
            timestamp=datetime.now(UTC),
            summary=summary,
            activity_type="tool_call",
            metadata_={"command_id": record.command_id},
        )
        for summary in ("read the file", "read the file")
    )
    activity = [first]
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_runtime_session_activity."
        "list_for_runtime_session",
        lambda *args, **kwargs: list(reversed(activity)),
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.get",
        lambda *args, **kwargs: None,
    )
    states = iter([AgentStatus.RUNNING, AgentStatus.SUCCEEDED])

    async def status(_: str) -> AgentStatus:
        activity[:] = [first, last]
        record.envelope[COMMAND_RESULT_ENVELOPE_KEY] = {
            "status": "completed",
            "reply_text": "ok",
        }
        return next(states)

    monkeypatch.setattr(executor, "get_status", status)
    monkeypatch.setattr("preloop.agents.agent_control.asyncio.sleep", AsyncMock())
    lines = [line async for line in executor.stream_logs(reference)]
    assert sum("read the file" in line for line in lines) == 2
    assert sum("result: completed: ok" in line for line in lines) == 1
    assert len({line.key for line in lines}) == len(lines)


@pytest.mark.asyncio
async def test_get_logs_include_lifecycle_and_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _command_record(
        status="acked",
        delivered_at=datetime.now(UTC),
        acked_at=datetime.now(UTC),
        envelope={
            COMMAND_RESULT_ENVELOPE_KEY: {"status": "completed", "reply_text": "ok"}
        },
    )
    executor, reference = _status_executor(monkeypatch, record)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_runtime_session_activity."
        "list_for_runtime_session",
        lambda *args, **kwargs: [
            SimpleNamespace(
                id=uuid4(),
                timestamp=datetime.now(UTC),
                summary="unrelated operator note",
                activity_type="agent_control_message",
                metadata_={"command_id": "cmd-other"},
            ),
            SimpleNamespace(
                id=uuid4(),
                timestamp=datetime.now(UTC),
                summary="wrote review comment",
                activity_type="tool_call",
                metadata_={"command_id": record.command_id},
            ),
        ],
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.get",
        lambda *args, **kwargs: None,
    )
    lines = await executor.get_logs(reference)
    assert any("queued" in line for line in lines)
    assert any("delivered" in line for line in lines)
    assert any("acked" in line for line in lines)
    assert any("result:" in line for line in lines)
    assert any("wrote review comment" in line for line in lines)
    assert not any("unrelated operator note" in line for line in lines)
    assert all(line.startswith("[agent_control]") for line in lines)


@pytest.mark.asyncio
async def test_get_result_preserves_full_reply_text_beyond_console_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persistent execution results should not be truncated to the 4096-char console limit."""
    long_reply = "A" * 20_000
    record = _command_record(
        status="acked",
        delivered_at=datetime.now(UTC),
        acked_at=datetime.now(UTC),
        envelope={
            COMMAND_RESULT_ENVELOPE_KEY: {
                "status": "completed",
                "reply_text": long_reply,
            }
        },
    )
    executor, reference = _status_executor(monkeypatch, record)
    result = await executor.get_result(reference)
    assert result.status == AgentStatus.SUCCEEDED
    assert result.output_summary == long_reply
    assert len(result.output_summary) == 20_000


def test_sanitize_agent_control_result_payload_preserves_large_outputs() -> None:
    import json

    from preloop.api.endpoints.agent_control import (
        _MAX_AGENT_CONTROL_PAYLOAD_CHARS,
        _MAX_AGENT_CONTROL_RESULT_CHARS,
        _sanitize_agent_control_payload,
        _sanitize_agent_control_result_payload,
    )

    payload = {
        "reply_text": "X" * 20_000,
        "result": {"structured": "data", "count": 42},
        "api_key": "sk-secret-key-12345",
    }
    # Console payload must be truncated to 4096 and omit structured result
    console_copy = _sanitize_agent_control_payload(payload)
    assert len(console_copy["reply_text"]) == _MAX_AGENT_CONTROL_PAYLOAD_CHARS + len(
        "...[truncated]"
    )
    assert console_copy["result"] == {"_omitted": "structured_result", "type": "dict"}
    assert console_copy["api_key"] != "sk-secret-key-12345"

    # Command result payload preserves full 20k characters and structured data
    result_copy = _sanitize_agent_control_result_payload(payload)
    assert len(result_copy["reply_text"]) == 20_000
    assert result_copy["reply_text"] == "X" * 20_000
    assert result_copy["result"] == {"structured": "data", "count": 42}
    assert result_copy["api_key"] != "sk-secret-key-12345"

    # Beyond 1 MiB, the reply is truncated so the serialized envelope fits,
    # with slack only for the truncation marker.
    marker = "...[truncated]"
    huge_payload = {"reply_text": "Y" * (_MAX_AGENT_CONTROL_RESULT_CHARS + 500)}
    huge_copy = _sanitize_agent_control_result_payload(huge_payload)
    assert isinstance(huge_copy["reply_text"], str)
    assert huge_copy["reply_text"].startswith("Y")
    assert huge_copy["reply_text"].endswith(marker)
    assert len(huge_copy["reply_text"]) > _MAX_AGENT_CONTROL_RESULT_CHARS - 64
    assert "result" not in huge_copy
    huge_serialized = len(json.dumps(huge_copy))
    assert huge_serialized - len(marker) <= _MAX_AGENT_CONTROL_RESULT_CHARS

    # A reply a few characters under the cap is trimmed, not discarded,
    # when key and quote overhead pushes the envelope over budget.
    near_cap = {"reply_text": "A" * (_MAX_AGENT_CONTROL_RESULT_CHARS - 5)}
    near_copy = _sanitize_agent_control_result_payload(near_cap)
    assert isinstance(near_copy["reply_text"], str)
    assert near_copy["reply_text"].startswith("A" * 100)
    assert near_copy["reply_text"].endswith(marker)
    assert len(json.dumps(near_copy)) - len(marker) <= _MAX_AGENT_CONTROL_RESULT_CHARS

    # An agent-supplied key longer than the budget cannot ride through.
    huge_key = "K" * (_MAX_AGENT_CONTROL_RESULT_CHARS + 100)
    keyed = _sanitize_agent_control_result_payload({huge_key: "done" + marker})
    assert keyed == {"_omitted": "result_too_large"}
    assert len(json.dumps(keyed)) <= _MAX_AGENT_CONTROL_RESULT_CHARS

    # A structured result past the budget is omitted; other strings are
    # shortened until the serialized envelope fits.
    oversized = {
        "reply_text": "kept",
        "log": "L" * (_MAX_AGENT_CONTROL_RESULT_CHARS + 100),
        "result": {"blob": "Z" * (_MAX_AGENT_CONTROL_RESULT_CHARS + 100)},
    }
    bounded = _sanitize_agent_control_result_payload(oversized)
    assert bounded["reply_text"] == "kept"
    assert bounded["result"] == {"_omitted": "result_too_large"}
    assert isinstance(bounded["log"], str)
    assert bounded["log"].endswith(marker)
    assert len(json.dumps(bounded)) <= _MAX_AGENT_CONTROL_RESULT_CHARS

    supplied = {
        "reply_text": "ok",
        "payload": {
            "_omitted": "result_too_large",
            "blob": "Q" * (_MAX_AGENT_CONTROL_RESULT_CHARS + 100),
        },
    }
    guarded = _sanitize_agent_control_result_payload(supplied)
    assert guarded["reply_text"] == "ok"
    assert guarded["payload"] == {"_omitted": "result_too_large", "type": "dict"}


@pytest.mark.asyncio
async def test_employee_gateway_is_scoped_and_history_is_redacted(
    monkeypatch: pytest.MonkeyPatch,
    connected_patches,
) -> None:
    from unittest.mock import AsyncMock

    agent = _agent(agent_kind="nanobot")
    executor = _executor(
        agent_id=agent.id,
        account_id=agent.account_id,
        limits={"max_turns": 5, "max_total_tokens": 32000, "max_usd": 1},
    )

    async def deliver(*args: Any, **kwargs: Any) -> SimpleNamespace:
        kwargs["bind_command"]("employee-command", None)
        return SimpleNamespace(
            command_id="employee-command", local_delivery=True, subject=None
        )

    dispatch = AsyncMock(side_effect=deliver)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message", dispatch
    )
    context = {
        "prompt": "Synthetic task",
        "execution_id": str(executor.execution.id),
        "trigger_event_data": {
            "employee": {"managed_agent_id": str(agent.id), "task_key": "task-example"}
        },
        "model_gateway_enabled": True,
        "model_gateway_token": "synthetic-scoped-token",
        "model_gateway_url": "https://example.com/openai/v1",
        "model_gateway_model_alias": "deepseek/example",
    }
    await executor.start(context)
    metadata = dispatch.await_args.kwargs["metadata"]
    assert metadata["gateway"]["api_key"] == "synthetic-scoped-token"
    assert metadata["run_limits"]["max_turns"] == 5
    assert metadata["run_limits"]["max_history_chars"] <= 64000
    from preloop.agents.agent_control import crud_runtime_session_activity

    history = crud_runtime_session_activity.log_agent_control_message.call_args.kwargs[
        "metadata"
    ]
    assert "synthetic-scoped-token" not in str(history)
    dispatch.reset_mock()
    with pytest.raises(AgentStartError, match="execution-scoped"):
        await executor.start(context | {"model_gateway_token": None})
    dispatch.assert_not_awaited()
    context["trigger_event_data"]["employee"]["managed_agent_id"] = str(uuid4())
    with pytest.raises(AgentStartError, match="another agent"):
        await executor.start(context)
    dispatch.assert_not_awaited()


def test_missing_target_does_not_repeat_owned_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owned = MagicMock(return_value=None)
    shared = MagicMock(return_value=None)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_for_account", owned
    )
    monkeypatch.setattr(
        "preloop.models.crud.resource_share.crud_resource_share.visible_resource",
        shared,
    )
    executor = _executor()
    with pytest.raises(AgentStartError, match="not found"):
        executor._resolve_target({"account_id": executor.account_id})
    owned.assert_called_once()
    shared.assert_called_once()


def _start_context(executor: AgentControlExecutor, agent: Any, **extra: Any):
    return {
        "prompt": "Nightly maintenance",
        "execution_id": str(executor.execution.id),
        "flow_id": str(uuid4()),
        "flow_name": "Nightly",
        "account_id": agent.account_id,
        **extra,
    }


async def _dispatch_metadata(
    monkeypatch: pytest.MonkeyPatch,
    *,
    config: dict[str, Any],
    context: dict[str, Any],
    agent_kind: str = "claude_code",
) -> dict[str, Any]:
    agent = _agent(agent_kind=agent_kind, session_source_type=agent_kind)
    executor = _executor(agent_id=agent.id, account_id=agent.account_id, **config)
    captured: dict[str, Any] = {}

    async def fake_dispatch(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            command_id="cmd-example-2", local_delivery=True, subject=None
        )

    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_managed_agent.get_visible_target",
        lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.dispatch_operator_message", fake_dispatch
    )
    await executor.start(_start_context(executor, agent, **context))
    return captured["metadata"]


@pytest.mark.asyncio
async def test_start_sends_authorized_directory_workspace(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    metadata = await _dispatch_metadata(
        monkeypatch,
        config={"workspace": {"kind": "authorized_directory", "id": "dir_example"}},
        context={
            "git_clone_config": {
                "enabled": True,
                "repository_url": "https://github.com/example/repo.git",
            }
        },
    )
    assert metadata["workspace"] == {
        "mode": "authorized_directory",
        "kind": "authorized_directory",
        "id": "dir_example",
        "allow_dirty": False,
    }
    assert "cwd" not in metadata


@pytest.mark.asyncio
async def test_start_refuses_workspace_on_non_claude_target(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    with pytest.raises(AgentStartError, match="only on Claude Code"):
        await _dispatch_metadata(
            monkeypatch,
            config={"workspace": {"kind": "authorized_directory", "id": "dir_a"}},
            context={},
            agent_kind="codex",
        )


@pytest.mark.asyncio
async def test_start_without_workspace_keeps_clone_less(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    metadata = await _dispatch_metadata(monkeypatch, config={}, context={})
    assert metadata["workspace"] == {"mode": "clone_less"}
    assert "model" not in metadata


@pytest.mark.asyncio
async def test_start_rejects_malformed_workspace(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    with pytest.raises(AgentStartError, match="workspace"):
        await _dispatch_metadata(
            monkeypatch,
            config={"workspace": {"kind": "path", "path": "relative/dir"}},
            context={},
        )


@pytest.mark.asyncio
async def test_start_sends_claude_gateway_alias_as_model(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    metadata = await _dispatch_metadata(
        monkeypatch,
        config={},
        context={
            "model_gateway_enabled": True,
            "model_gateway_model_alias": "opus-nightly",
            "model_identifier": "opus-nightly",
            "model_provider_name": "anthropic",
        },
    )
    assert metadata["model"] == "opus-nightly"


@pytest.mark.asyncio
async def test_start_skips_non_claude_model(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    metadata = await _dispatch_metadata(
        monkeypatch,
        config={},
        context={
            "model_identifier": "gpt-5.4",
            "model_provider_name": "openai",
        },
    )
    assert "model" not in metadata


def test_persistent_model_name_prefers_direct_claude_identifier() -> None:
    from preloop.agents.agent_control import persistent_model_name

    assert (
        persistent_model_name(
            {
                "model_identifier": "us.anthropic.claude-opus-5-5",
                "model_provider_name": "bedrock",
            }
        )
        == "us.anthropic.claude-opus-5-5"
    )
    assert persistent_model_name({"model_identifier": "  "}) is None
    assert (
        persistent_model_name(
            {
                "model_gateway_enabled": False,
                "model_gateway_model_alias": "ignored",
                "model_identifier": "claude-opus-5-5",
            }
        )
        == "claude-opus-5-5"
    )


def test_persistent_model_name_reads_claude_code_row_shape() -> None:
    """Issue #1703: Claude Code <alias> rows must still send the gateway alias."""
    from preloop.agents.agent_control import (
        persistent_model_name,
        settle_control_usage,
    )

    assert (
        persistent_model_name(
            {
                "model_gateway_enabled": False,
                "model_identifier": "claude-opus-5-5",
                "model_name": "Claude Code anthropic/claude-opus-5-5",
                "model_provider_name": "anthropic",
            }
        )
        == "anthropic/claude-opus-5-5"
    )
    assert (
        persistent_model_name(
            {
                "model_gateway_enabled": True,
                "model_gateway_model_alias": "anthropic/claude-opus-5-5",
                "model_identifier": "anthropic/claude-opus-5-5",
                "model_name": "Claude Code anthropic/claude-opus-5-5",
                "model_provider_name": "preloop",
            }
        )
        == "anthropic/claude-opus-5-5"
    )
    tokens, cost = settle_control_usage(
        {"api_requests": 0},
        {
            "total_tokens": 40,
            "input_tokens": 30,
            "output_tokens": 10,
            "estimated_cost": 0.01,
        },
        total_tokens=0,
        estimated_cost=None,
    )
    assert tokens == 40
    assert cost == 0.01


@pytest.mark.asyncio
async def test_start_sends_claude_code_display_name_alias(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    metadata = await _dispatch_metadata(
        monkeypatch,
        config={},
        context={
            "model_gateway_enabled": False,
            "model_identifier": "claude-opus-5-5",
            "model_name": "Claude Code anthropic/claude-opus-5-5",
            "model_provider_name": "anthropic",
        },
    )
    assert metadata["model"] == "anthropic/claude-opus-5-5"


@pytest.mark.asyncio
async def test_start_run_limits_carry_flow_timeout(
    monkeypatch: pytest.MonkeyPatch, connected_patches
) -> None:
    metadata = await _dispatch_metadata(
        monkeypatch,
        config={"limits": {"max_turns": 40}},
        context={"timeout_seconds": 1800},
    )
    assert metadata["timeout_seconds"] == 1800
    assert metadata["run_limits"]["max_duration_seconds"] == 1800


@pytest.mark.asyncio
async def test_get_logs_include_terminal_error_and_empty_tail(monkeypatch) -> None:
    record = _command_record(
        status="failed",
        envelope={
            COMMAND_RESULT_ENVELOPE_KEY: {
                "status": "failed",
                "error": "Invalid configuration",
            }
        },
    )
    executor, reference = _status_executor(monkeypatch, record)
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_runtime_session_activity.list_for_runtime_session",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(
        "preloop.agents.agent_control.crud_flow_execution.get",
        lambda *args, **kwargs: None,
    )
    lines = await executor.get_logs(reference)
    assert any("Invalid configuration" in line for line in lines)
    assert await executor.get_logs(reference, tail=0) == []

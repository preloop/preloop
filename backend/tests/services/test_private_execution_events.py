"""Private hosted conversations keep storage and the authorized panel reader."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response

from preloop.api.endpoints import agent_panel
from preloop.models import models
from preloop.services import flow_orchestrator as orchestrator


def _run(builtin: bool | None) -> Any:
    """Only the stored flow distinguishes two otherwise identical runs."""
    flow = models.Flow(
        id=uuid4(), account_id=uuid4(), builtin_agent=builtin, name="Example"
    )
    run: Any = orchestrator.FlowExecutionOrchestrator(
        db=MagicMock(),
        flow_id=flow.id,
        trigger_event_data={"builtin_agent": False, "owner_user_id": str(uuid4())},
        nats_client=MagicMock(is_connected=True, publish=AsyncMock()),
    )
    run.flow = flow
    run.execution_log = models.FlowExecution(
        id=uuid4(), flow_id=flow.id, trigger_event_details={}
    )
    return run


@pytest.mark.parametrize("event", ["created", "updated", "ended"])
@pytest.mark.parametrize("builtin", [True, False, None])
def test_runtime_lifecycle(event: str, builtin: bool | None) -> None:
    """Keep the audit write and limit both live copies to ordinary flows."""
    run = _run(builtin)
    runtime = models.RuntimeSession(
        id=uuid4(),
        account_id=run.flow.account_id,
        session_source_type="flow_execution",
        session_source_id=str(run.execution_log.id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(run.execution_log.id),
        runtime_principal_name=run.flow.name,
        session_reference="example",
    )
    previous = None if event == "created" else models.RuntimeSession(id=runtime.id)
    ended = datetime.now(UTC) if event == "ended" else None
    with (
        patch.object(
            orchestrator.crud_runtime_session, "get_by_source", return_value=previous
        ),
        patch.object(
            orchestrator.crud_runtime_session, "upsert_by_source", return_value=runtime
        ),
        patch("preloop.plugins.base.get_plugin_manager") as plugins,
        patch.object(orchestrator, "emit_account_event") as emit,
    ):
        result = run._sync_runtime_session(session_reference="example", ended_at=ended)
    assert result is runtime
    audit = plugins.return_value.get_service.return_value.log_runtime_session_event
    audit.assert_called_once()
    assert audit.call_args.kwargs["event"] == event
    assert audit.call_args.kwargs["runtime_session_id"] == runtime.id
    if builtin is not False:
        emit.assert_not_called()
    else:
        messages = [call.args[0] for call in emit.call_args_list]
        assert [msg["topic"] for msg in messages] == ["runtime_sessions", "audit"]
        assert (
            messages[0]["type"]
            == messages[1]["payload"]["action"]
            == f"runtime_session_{event}"
        )
        assert all(msg["execution_id"] == str(run.execution_log.id) for msg in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "execution_started",
        "status_update",
        "agent_log_line",
        "execution_failed",
        "mcp_call",
    ],
)
async def test_private_events_never_reach_the_shared_subject(kind: str) -> None:
    """A stamped event can expose the turn even when its topic sounds harmless."""
    run = _run(True)
    with (
        patch(
            "preloop.services.db_executor.get_db_session", lambda: iter([MagicMock()])
        ),
        patch(
            "preloop.services.execution_realtime.stamp_execution_event_async",
            side_effect=lambda event, **kw: event,
        ),
        patch.object(orchestrator.crud_flow_execution_log, "append_logs") as store,
    ):
        await run._publish_update(kind, {"line": "example", "result": "example"})
        await run._publish_update(kind, {"line": "example"}, stored_log_id=str(uuid4()))
    run.nats_client.publish.assert_not_awaited()
    store.assert_called_once()
    [(execution, saved)] = store.call_args.args[1]
    assert execution == str(run.execution_log.id)
    assert saved["type"] == kind


@pytest.mark.asyncio
async def test_private_start_keeps_the_prompt_only_in_storage() -> None:
    """Use the status writer, including the caller's full set of fields."""
    run = _run(True)
    with (
        patch.object(run, "_guard_status_write", return_value="STARTING"),
        patch.object(run, "_keep_gateway_ceiling_outcome"),
        patch.object(
            orchestrator.crud_flow_execution, "update", return_value=run.execution_log
        ) as write,
        patch(
            "preloop.services.db_executor.get_db_session", lambda: iter([MagicMock()])
        ),
        patch.object(orchestrator.crud_flow_execution_log, "append_logs"),
        patch(
            "preloop.services.execution_realtime.stamp_execution_event_async",
            side_effect=lambda event, **kw: event,
        ),
    ):
        await run._update_execution_log(
            "STARTING", resolved_input_prompt="example turn"
        )
    assert write.call_args.kwargs["obj_in"].resolved_input_prompt == "example turn"
    run.nats_client.publish.assert_not_awaited()


@pytest.mark.parametrize(
    "case",
    [
        "owner",
        "teammate",
        "foreign",
        "rollout",
        "instance_off",
        "old_console",
        "account_off",
    ],
)
def test_owner_refresh(case: str) -> None:
    """Account disable retains history while access loss hides the thread."""
    owner, account, flow = uuid4(), uuid4(), uuid4()
    user = models.User(
        id=uuid4() if case == "teammate" else owner,
        account_id=uuid4() if case == "foreign" else account,
    )
    thread = models.FlowConversation(
        id=uuid4(),
        account_id=account,
        owner_user_id=owner,
        flow_id=flow,
        state="working",
        turns=1,
        max_turns=30,
        notice="Working",
    )
    message = SimpleNamespace(
        id=uuid4(),
        turn=1,
        input_source="typed",
        text="example turn",
        answer="example update",
        status="pending",
        created_at=None,
        agent_usage=None,
    )
    state: dict[str, object] = {
        "history_flow_id": None if case == "rollout" else flow,
        "reason": case,
        "available": case == "owner",
        "effective_tools": [],
    }
    response = Response()
    with (
        patch.object(agent_panel.agent, "human"),
        patch.object(agent_panel.agent, "eligibility", return_value=state),
        patch.object(
            agent_panel.flow_conversation,
            "get",
            side_effect=lambda db, key, acct: thread if acct == account else None,
        ),
        patch.object(
            agent_panel.flow_conversation, "messages", return_value=[message]
        ) as read,
        patch.object(agent_panel.agent_hold, "conversation_decisions", return_value=[]),
        patch.object(agent_panel, "_changes", return_value=[]),
        patch.object(agent_panel.contribution, "latest", return_value=None),
        patch.object(agent_panel.contribution, "saved", return_value=None),
    ):
        if case in {"owner", "account_off"}:
            result = agent_panel.conversation_events(
                thread.id, response, "", MagicMock(), user
            )
            assert result.messages[0].answer == message.answer
            assert result.can_propose is (case == "owner")
            assert response.headers["Cache-Control"] == "private, no-store"
        else:
            with pytest.raises(HTTPException) as error:
                agent_panel.conversation_events(
                    thread.id, response, "", MagicMock(), user
                )
            assert error.value.status_code == 404
            read.assert_not_called()


@pytest.mark.asyncio
async def test_mismatch_and_disconnection_do_not_fall_back() -> None:
    """A lost association or broker cannot open a less restricted channel."""
    run = _run(False)
    run.execution_log.flow_id = uuid4()
    with patch(
        "preloop.services.execution_realtime.stamp_execution_event_async"
    ) as stamp:
        await run._publish_update("status_update", {"status": "RUNNING"})
        run.execution_log.flow_id = run.flow.id
        run.nats_client.is_connected = False
        await run._publish_update("agent_log_line", {"line": "example"})
        stamp.assert_not_awaited()
    run.nats_client.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_log_replay_preserves_identity_while_disconnected() -> None:
    """A local write retains the deduplication key used by the log persister."""
    from preloop.models.crud.flow_execution_log import docker_log_id

    run = _run(True)
    run.nats_client.is_connected = False
    line = {"line": "example", "docker_container_id": "a" * 64, "docker_log_ordinal": 2}
    with (
        patch(
            "preloop.services.db_executor.get_db_session", lambda: iter([MagicMock()])
        ),
        patch.object(orchestrator.crud_flow_execution_log, "append_logs") as store,
    ):
        await run._publish_update("agent_log_line", line)
    [(execution, saved)] = store.call_args.args[1]
    assert saved["_persistence_id"] == docker_log_id(execution, "a" * 64, 2)
    run.nats_client.publish.assert_not_awaited()

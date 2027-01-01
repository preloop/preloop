"""Approval entry points use the same durable private-chat notification path."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import sessionmaker

from preloop.models import models
from preloop.models.crud import (
    crud_approval_request,
    crud_approval_workflow,
    crud_chat,
    crud_flow,
    crud_flow_execution,
)
from preloop.models.db.session import get_async_db_session
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services import chat_worker
from preloop.services.agent_permission_service import request_agent_permission
from preloop.services.approval_helper import require_approval
from preloop.services.approval_service import ApprovalService
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from tests.services import test_chat_backend as fixtures

fixture_db = fixtures.fixture_db
real_app = fixtures.real_app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "tool", "source", "async_workflow"),
    [
        ("mcp", "sample_tool", "mcp", False),
        ("native", "Monitor", "native", False),
        ("request_approval", "request_approval", "builtin", False),
        ("ask_user", "ask_user", "builtin", False),
        ("flow", "ask_user", "builtin", True),
        ("async", "sample_tool", "mcp", True),
    ],
    ids=["mcp", "native-hook", "request-approval", "ask-user", "flow", "async"],
)
async def test_entrypoint_queues_chat_before_push(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
    tool: str,
    source: str,
    async_workflow: bool,
) -> None:
    """Hold push open and check that the named approver already has a due job."""
    f = fixture_db
    f.db.add(
        models.NotificationPreferences(
            user_id=f.user.id,
            enable_mobile_push=True,
            mobile_device_tokens=[{"platform": "ios", "token": "test-device"}],
        )
    )
    f.db.commit()
    workflow = crud_approval_workflow.create(
        f.db,
        account_id=str(f.account.id),
        obj_in={
            "approval_type": "standard",
            "name": "Sample approval",
            "is_default": True,
            "approver_user_ids": [f.user.id],
            "async_approval_enabled": async_workflow,
            "blocking_wait_seconds": 1 if async_workflow else 100,
        },
    )
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    monkeypatch.setattr(
        "preloop.services.approval_summary.generate_approval_summary",
        AsyncMock(return_value=None),
    )
    execution_id = None
    if origin == "flow":
        flow = crud_flow.create(
            f.db,
            account_id=f.account.id,
            flow_in=FlowCreate(
                name="Sample flow", prompt_template="Ask", agent_config={}
            ),
        )
        execution = crud_flow_execution.create(
            f.db, FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
        )
        f.db.commit()
        execution_id = execution.id
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        lambda: SimpleNamespace(
            account_id=str(f.account.id),
            username=f.user.username,
            flow_execution_id=execution_id,
            runtime_principal_type="mcp_oauth",
            runtime_principal_name="Example client, signed in as Member A",
        ),
    )
    monkeypatch.setattr(
        "preloop.models.db.session.get_db_session",
        lambda: iter([sessionmaker(f.engine)()]),
    )

    pushing = asyncio.Event()
    release_push = asyncio.Event()
    queued: list[tuple[str, datetime]] = []

    async def hold_push(
        self: ApprovalService, request: object, workflow: object, **kwargs: object
    ) -> dict[str, bool]:
        rows = crud_chat.work.get_multi(f.db, account_id=str(f.account.id))
        queued.extend(
            (row.payload["slack_approval"], row.next_attempt_at) for row in rows
        )
        pushing.set()
        await release_push.wait()
        return {"success": False}

    monkeypatch.setattr(ApprovalService, "_send_push_notification", hold_push)
    monkeypatch.setattr(
        ApprovalService, "_send_email_notification", AsyncMock(return_value={})
    )
    args = (
        {"is_question": True, "question": "Which size?"} if tool == "ask_user" else {}
    )
    if origin == "native":
        call = request_agent_permission(
            base_url="https://preloop.example.com",
            account_id=str(f.account.id),
            user_id=f.user.id,
            managed_agent_id=None,
            runtime_session_id=None,
            managed_agent_name=None,
            source="claude_code",
            tool_name=tool,
            tool_input=args,
            agent_reasoning=None,
            client_decision="ask",
        )
    elif source == "builtin":
        builtin = await initialize_mcp_with_tools().get_tool(tool)
        if tool == "ask_user":
            call = builtin.fn(question="Which size?", options=["Small", "Large"])
        else:
            call = builtin.fn(
                operation="Review sample",
                context="Sample run",
                reasoning="Confirm size",
            )
    else:
        call = require_approval(
            tool_name=tool,
            tool_source=source,
            account_id=str(f.account.id),
            workflow_id=str(workflow.id),
            arguments=args,
        )
    task = asyncio.create_task(call)
    try:
        done, _ = await asyncio.wait(
            [task, waiter := asyncio.create_task(pushing.wait())],
            # Returns as soon as the push starts; the limit only covers a busy host.
            timeout=60,
            return_when=asyncio.FIRST_COMPLETED,
        )
        assert waiter in done, task.result() if task.done() else "Push did not start"
        assert len(queued) == 1
        rid, due = queued[0]
        assert due <= datetime.utcnow()
        approval = crud_approval_request.get(f.db, id=rid, account_id=str(f.account.id))
        assert approval.tool_name == tool
        if origin != "native":
            from preloop.services.slack_approvals import (
                approval_message,
                slack_requester,
            )

            label = "Example client, signed in as Member A"
            assert approval.managed_agent_name == label
            message, _ = approval_message(
                approval,
                approval.id,
                [],
                requester=slack_requester(f.db, approval, f.user),
            )
            assert label in message["text"] and label in str(message["blocks"])
        if execution_id:
            assert approval.execution_id == str(execution_id)
        if async_workflow:
            release_push.set()
            await asyncio.wait_for(task, timeout=5)
            f.db.refresh(approval)
            assert approval.status == "pending"
    finally:
        waiter.cancel()
        task.cancel()
        await asyncio.gather(waiter, task, return_exceptions=True)


@pytest.mark.asyncio
async def test_late_notification_still_enqueues_chat(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slow creation still queues chat and email once per person."""
    from tests.services.test_personal_chat_approvals import default_request

    f = fixture_db
    request = crud_approval_request.update(
        f.db,
        db_obj=default_request(f),
        obj_in={"requested_at": datetime.utcnow() - timedelta(seconds=40)},
    )
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    push = AsyncMock()
    email = AsyncMock()
    monkeypatch.setattr(ApprovalService, "_send_push_notification", push)
    monkeypatch.setattr(ApprovalService, "_send_email_notification", email)
    async with get_async_db_session() as db:
        service = ApprovalService(db, "https://preloop.example.com")
        for _ in range(2):
            result = await service.send_notifications(
                request, request.approval_workflow
            )
            assert result["chat"]["queued"] == 1
            assert not result.get("skipped")
    assert len(crud_chat.work.get_multi(f.db, account_id=str(f.account.id))) == 1
    push.assert_not_awaited()
    email.assert_awaited_once()

"""Integration coverage for permission-check capacity and error telemetry."""

import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from preloop.api import permission_check_monitor
from preloop.api.app import create_app
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_approval_request,
    crud_user,
)
from preloop.models.db import pool_diagnostics
from preloop.models.db import session as sessions
from preloop.services import approval_service, approval_summary
from preloop.services.approval_workflow_service import new_native_approval_workflow


@pytest.mark.asyncio
@sessions.async_db_pool_scope()
async def test_permission_check_has_a_reserve_when_both_general_pools_are_full(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authenticate and evaluate a real native request with both shared pools full."""
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "api")
    monkeypatch.setenv("DATABASE_POOL_SIZE", "3")
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "0")
    monkeypatch.setenv("DATABASE_PERMISSION_SYNC_POOL_SIZE", "2")
    monkeypatch.setenv("DATABASE_PERMISSION_ASYNC_POOL_SIZE", "2")
    monkeypatch.setenv("DATABASE_PERMISSION_POOL_TIMEOUT", "1")
    monkeypatch.setattr(settings, "preloop_url", "https://example.com")
    for name in (
        "_engine",
        "_session_factory",
        "_permission_sync_factory",
    ):
        monkeypatch.setattr(sessions, name, None)

    suffix = uuid4().hex
    with Session(db_engine, expire_on_commit=False) as db, db.begin():
        # New accounts record escalations without review by default. This
        # test holds one for a human, so its account enforces approvals.
        account = crud_account.create(
            db,
            obj_in={
                "is_active": True,
                "meta_data": {
                    "subject_governance": {
                        "account_defaults": {"native_tool_approvals": "enforce"}
                    }
                },
            },
            commit=False,
        )
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "email": f"{suffix}@example.com",
                "username": suffix,
                "full_name": "Jane Doe",
                "is_active": True,
                "hashed_password": "synthetic",
                "user_source": "local",
            },
            commit=False,
        )
        now = datetime.now(UTC)
        agent = models.ManagedAgent(
            account_id=account.id,
            agent_kind="codex",
            session_source_type="codex",
            session_source_id=suffix,
            display_name="Test agent",
            lifecycle_updated_at=now,
            last_seen_at=now,
        )
        db.add(agent)
        # A workflow exists, so the escalated call below is held centrally
        # rather than handed back to the host prompt.
        db.add(new_native_approval_workflow(str(account.id), user.id))
        db.flush()
        _, token = crud_api_key.create_runtime_key(
            db,
            name="test permission hook",
            account_id=account.id,
            user_id=user.id,
            context_data={"managed_agent_id": str(agent.id)},
            commit=False,
        )

    general_sync = sessions.get_engine()
    general_async = sessions.get_async_engine()
    counter = Mock()
    monkeypatch.setattr(permission_check_monitor, "_counter", counter)
    error_logger = Mock()
    saturation_logger = Mock()
    monkeypatch.setattr(permission_check_monitor, "logger", error_logger)
    monkeypatch.setattr(pool_diagnostics, "logger", saturation_logger)
    payload = {
        "source": "codex_cli",
        "tool_name": "exec_command",
        "tool_input": {"cmd": "pwd"},
        "evaluation_phase": "pre_tool_use",
    }
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with (
            AsyncClient(
                transport=ASGITransport(app=create_app()),
                base_url="http://example.com",
            ) as client,
            AsyncExitStack() as held,
        ):
            held.enter_context(general_sync.connect())
            await held.enter_async_context(general_async.connect())
            assert general_sync.pool.checkedout() == general_sync.pool.size() == 1
            assert general_async.pool.checkedout() == general_async.pool.size() == 1

            response = await client.post(
                permission_check_monitor.PATH, json=payload, headers=headers
            )
            assert response.status_code == 200, response.text
            assert response.json()["decision"] == "allow"
            assert (
                response.json()["reason"] == "No central native rule requires approval"
            )
            counter.add.assert_not_called()
            assert (
                general_sync.pool.checkedout() == general_async.pool.checkedout() == 1
            )

            with sessions.permission_check_db_scope():
                reserved_async = sessions.get_async_session_factory().kw["bind"]
            assert reserved_async.pool.checkedout() == 0

            summary_released_db = asyncio.Event()

            async def no_model_call(_db: Session, **_kwargs: object) -> None:
                """Inspect the transaction boundary without a model provider."""
                if reserved_async.pool.checkedout() == 0:
                    summary_released_db.set()

            waiting_for_delivery = asyncio.Event()
            allow_delivery = asyncio.Event()

            async def notify(
                _service: approval_service.ApprovalService,
                request: models.ApprovalRequest,
                _workflow: models.ApprovalWorkflow,
            ) -> dict[str, object]:
                """Simulate a slow delivery followed by a human decision."""
                assert reserved_async.pool.checkedout() == 0
                waiting_for_delivery.set()
                await allow_delivery.wait()
                with Session(db_engine) as db:
                    row = crud_approval_request.get(db, id=request.id)
                    assert row is not None
                    crud_approval_request.update(
                        db, db_obj=row, obj_in={"status": "approved"}
                    )
                return {}

            monkeypatch.setattr(
                approval_service, "get_task_publisher", AsyncMock(return_value=None)
            )
            monkeypatch.setattr(
                approval_service.ApprovalService, "send_notifications", notify
            )
            summary = AsyncMock(side_effect=no_model_call)
            monkeypatch.setattr(approval_summary, "generate_approval_summary", summary)
            approval = asyncio.create_task(
                client.post(
                    permission_check_monitor.PATH,
                    json={
                        **payload,
                        "evaluation_phase": "permission_request",
                        "client_decision": "ask",
                    },
                    headers=headers,
                )
            )
            try:
                await asyncio.wait_for(waiting_for_delivery.wait(), timeout=5)
                response = await client.post(
                    permission_check_monitor.PATH, json=payload, headers=headers
                )
                assert response.json()["decision"] == "allow"
                assert reserved_async.pool.checkedout() == 0
                allow_delivery.set()
                response = await asyncio.wait_for(approval, timeout=5)
                assert response.status_code == 200, response.text
                assert response.json()["decision"] == "allow"
                assert response.json()["request_id"]
                summary.assert_awaited_once()
                assert summary_released_db.is_set()
            finally:
                allow_delivery.set()
                if not approval.done():
                    approval.cancel()
                await asyncio.gather(approval, return_exceptions=True)

            for _ in range(2):
                await held.enter_async_context(reserved_async.connect())
            response = await client.post(
                permission_check_monitor.PATH, json=payload, headers=headers
            )
            assert response.status_code == 503
            assert response.headers["Retry-After"] == "1"
            counter.add.assert_called_once_with(1, {"http.response.status_code": 503})
            error_logger.warning.assert_called_once_with(
                "Permission check server error: status=%d", 503
            )
            saturation_logger.warning.assert_any_call(
                "DB pool reached capacity: engine=%s capacity=%d", "permission_async", 2
            )
    finally:
        if sessions._permission_sync_factory is not None:
            sessions._permission_sync_factory.kw["bind"].dispose()
        general_sync.dispose()
        with Session(db_engine) as db, db.begin():
            # The membership points at a person outside the account cascade.
            person_id = user.person_id
            persisted_account = db.get(models.Account, account.id)
            assert persisted_account is not None
            db.delete(persisted_account)
            db.flush()
            if person_id is not None:
                person = db.get(models.Person, person_id)
                if person is not None:
                    db.delete(person)

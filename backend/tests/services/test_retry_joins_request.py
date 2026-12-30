"""An identical retry takes back the request its caller left behind.

The real gate on a real database, with committed rows as a server has them.
No person, chat or upstream server is contacted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.db.session import get_async_db_session
from preloop.services.approval_attribution import CallerAttribution
from preloop.services.approval_helper import require_approval
from preloop.services.approval_service import ApprovalService

pytestmark = pytest.mark.asyncio

REFUND = {"order": "A-1", "amount": 12}


@pytest_asyncio.fixture
async def shop(
    approval_db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """An account with one held tool and two agents."""
    account_id, workflow_id, config_id = uuid4(), uuid4(), uuid4()
    agents = [uuid4(), uuid4()]
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(approval_db_engine) as db:
        db.add(models.Account(id=account_id, organization_name="Example"))
        db.flush()
        db.add(
            models.ApprovalWorkflow(
                id=workflow_id,
                account_id=account_id,
                name="Review",
                workflow_type="simple",
                async_approval_enabled=False,
            )
        )
        db.flush()
        db.add(
            models.ToolConfiguration(
                id=config_id,
                account_id=account_id,
                tool_name="create_refund",
                tool_source="mcp",
                approval_workflow_id=workflow_id,
                is_enabled=True,
            )
        )
        for agent_id in agents:
            db.add(
                models.ManagedAgent(
                    id=agent_id,
                    account_id=account_id,
                    agent_kind="custom",
                    session_source_type="custom",
                    session_source_id=f"example-{agent_id.hex[:8]}",
                    display_name="Example agent",
                    lifecycle_updated_at=now,
                    last_seen_at=now,
                )
            )
        db.commit()
    opened: asyncio.Queue[UUID] = asyncio.Queue()

    async def pending(_: ApprovalService, request: models.ApprovalRequest) -> None:
        opened.put_nowait(request.id)

    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", pending)
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
    try:
        yield {
            "account_id": account_id,
            "workflow_id": workflow_id,
            "agents": agents,
            "opened": opened,
        }
    finally:
        with Session(approval_db_engine) as db:
            db.delete(db.get(models.Account, account_id))
            db.commit()


def call(
    shop: dict[str, Any], agent: int = 0, **values: Any
) -> asyncio.Task[tuple[bool, str]]:
    """Make the held call as one of the agents."""
    fields: dict[str, Any] = {
        "tool_name": "create_refund",
        "tool_source": "mcp",
        "account_id": str(shop["account_id"]),
        "arguments": dict(REFUND),
        "workflow_id": str(shop["workflow_id"]),
        "caller_attribution": CallerAttribution(managed_agent_id=shop["agents"][agent]),
        **values,
    }
    return asyncio.create_task(require_approval(**fields))


async def hang_up(shop: dict[str, Any], **values: Any) -> UUID:
    """Make the call, and disconnect once its request is open."""
    waiting = call(shop, **values)
    request_id = await asyncio.wait_for(shop["opened"].get(), 10)
    await asyncio.sleep(0.2)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    return request_id


async def approve(request_id: UUID) -> models.ApprovalRequest:
    """Approve as a person on the console does."""
    async with get_async_db_session() as db:
        decided = await ApprovalService(db, "https://example.com").approve_request(
            request_id, channel="console"
        )
        assert decided is not None and decided.status == "approved"
        return decided


def rows(engine: Engine, shop: dict[str, Any]) -> list[models.ApprovalRequest]:
    """Every request of the account, oldest first."""
    with Session(engine) as db:
        found = db.scalars(
            select(models.ApprovalRequest)
            .where(models.ApprovalRequest.account_id == shop["account_id"])
            .order_by(models.ApprovalRequest.requested_at)
        ).all()
        db.expunge_all()
        return list(found)


async def test_a_left_call_runs_when_the_agent_asks_again(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """Approving after the caller has gone runs nothing until the retry."""
    first = await hang_up(shop)
    [left] = rows(approval_db_engine, shop)
    assert (left.rule_context or {})["caller_left_at"]
    assert left.awaiting_poll is True
    assert "disconnected" in (left.execution_notice or "")
    assert "asks again" in (left.execution_notice or "")

    decided = await approve(first)
    assert decided.awaiting_poll is True and decided.did_not_run is False

    approved, _ = await asyncio.wait_for(call(shop), 10)
    assert approved is True
    [row] = rows(approval_db_engine, shop)
    assert row.id == first
    assert row.awaiting_poll is False


async def test_a_second_retry_asks_a_person_again(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """One approval runs the call once, however often it is retried."""
    first = await hang_up(shop)
    await approve(first)
    results = [call(shop), call(shop)]
    done, still = await asyncio.wait(results, timeout=3)
    assert [task.result()[0] for task in done] == [True]
    assert len(still) == 1
    for task in still:
        task.cancel()
    await asyncio.gather(*still, return_exceptions=True)
    found = rows(approval_db_engine, shop)
    assert [row.status for row in found] == ["approved", "pending"]


async def test_a_retry_waits_on_the_open_request(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """A retry before the decision is the same request, answered once."""
    first = await hang_up(shop)
    retry = call(shop)
    await asyncio.sleep(0.5)
    [row] = rows(approval_db_engine, shop)
    assert row.id == first
    assert "caller_left_at" not in (row.rule_context or {})
    assert (row.rule_context or {})["asked_count"] == 2
    assert row.awaiting_poll is False
    await approve(first)
    approved, _ = await asyncio.wait_for(retry, 10)
    assert approved is True
    assert len(rows(approval_db_engine, shop)) == 1


async def test_a_denied_call_is_not_revived(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """A retry of a call that was denied is a new request."""
    first = await hang_up(shop)
    async with get_async_db_session() as db:
        await ApprovalService(db, "https://example.com").decline_request(first)
    second = await hang_up(shop)
    assert second != first


@pytest.mark.parametrize(
    "values",
    [
        {"agent": 1},
        {"arguments": {"order": "A-1", "amount": 13}},
        {"tool_name": "delete_customer"},
    ],
)
async def test_only_the_same_call_of_the_same_agent_joins(
    approval_db_engine: Engine, shop: dict[str, Any], values: dict[str, Any]
) -> None:
    """Another agent, other arguments or another tool ask on their own."""
    first = await hang_up(shop)
    await approve(first)
    second = await hang_up(shop, **values)
    assert second != first
    by_id = {row.id: row for row in rows(approval_db_engine, shop)}
    assert by_id[first].awaiting_poll is True
    assert by_id[second].status == "pending"


async def test_an_old_approval_is_not_used(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """An approval that nobody collected within the hour allows nothing."""
    first = await hang_up(shop)
    await approve(first)
    with Session(approval_db_engine) as db:
        row = db.get(models.ApprovalRequest, first)
        row.resolved_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
        db.commit()
    assert await hang_up(shop) != first


@pytest.mark.parametrize("approved", [False, True])
async def test_a_retry_joins_a_request_with_a_long_window(
    approval_db_engine: Engine, shop: dict[str, Any], approved: bool
) -> None:
    """A window may last 30 days, and its request is found until the end."""
    first = await hang_up(shop)
    if approved:
        await approve(first)
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(approval_db_engine) as db:
        row = db.get(models.ApprovalRequest, first)
        row.requested_at = now - timedelta(days=29, hours=23)
        row.expires_at = now + timedelta(hours=1)
        db.commit()
    retry = call(shop)
    if not approved:
        await asyncio.sleep(0.5)
        await approve(first)
    assert (await asyncio.wait_for(retry, 10))[0] is True
    assert len(rows(approval_db_engine, shop)) == 1


async def test_a_call_told_to_ask_again_is_joined_by_its_retry(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """A script that repeats the call instead of polling gets its request."""
    with Session(approval_db_engine) as db:
        db.get(models.ApprovalWorkflow, shop["workflow_id"]).blocking_wait_seconds = 1
        db.commit()
    approved, said = await asyncio.wait_for(call(shop), 10)
    assert approved is False
    payload = json.loads(said)
    first = payload["request_id"]
    assert 86000 < payload["timeout_seconds"] <= 86400
    assert "while the request is open" in payload["message"]
    assert "every 15 seconds" in payload["message"]
    assert "100 seconds" not in payload["message"]
    await approve(UUID(first))
    approved, _ = await asyncio.wait_for(call(shop), 10)
    assert approved is True
    assert [str(row.id) for row in rows(approval_db_engine, shop)] == [first]


async def test_two_waiting_calls_stay_two_requests(
    approval_db_engine: Engine, shop: dict[str, Any]
) -> None:
    """Identical calls made at the same time are not merged."""
    waiting = [call(shop), call(shop)]
    ids = {await asyncio.wait_for(shop["opened"].get(), 10) for _ in waiting}
    assert len(ids) == 2
    for task in waiting:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)


def test_a_caller_that_left_is_not_a_session_that_ended() -> None:
    """The call still runs when the agent asks again, so nothing has ended."""
    from preloop.models.crud.console_inbox import _asker

    left = "2027-01-01T00:00:00+00:00"
    row = models.ApprovalRequest(
        status="pending", rule_context={"caller_left_at": left}
    )
    assert _asker(row, False, {}) == {
        "state": "unknown",
        "session_id": None,
        "since": left,
    }
    row.rule_context = {"caller_stopped_at": left}
    assert _asker(row, False, {})["state"] == "ended"

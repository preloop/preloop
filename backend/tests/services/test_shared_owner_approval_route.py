"""An owner's approval requirement keeps the consumer's own approval route."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services import dynamic_fastmcp
from tests.corrected_calls import Shop, shop_fixture  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture
def owner_requires(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The server is shared, and its owner wants an approval for each call."""
    monkeypatch.setattr(
        dynamic_fastmcp, "_shared_tool_ceiling", lambda *_, **__: "require_approval"
    )
    with Session(shop.engine) as db:
        db.add(
            models.ApprovalWorkflow(
                id=uuid4(),
                account_id=shop.account_id,
                name="Account default",
                workflow_type="simple",
                is_default=True,
                async_approval_enabled=False,
                approver_user_ids=shop.people,
            )
        )
        db.commit()


def route(shop: Shop, request_id: Any) -> str:
    """Name of the route the request waits on."""
    with Session(shop.engine) as db:
        row = db.get(models.ApprovalRequest, request_id)
        assert row is not None
        return str(row.approval_workflow.name)


async def stop(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_the_rule_keeps_its_route(shop: Shop, owner_requires: None) -> None:
    """Finance decides what the consumer's rule sends to Finance."""
    shop.rule(
        "require_approval",
        "args.amount > 100",
        priority=1,
        approval_workflow_id=shop.strict_id,
    )
    waiting, request_id = await shop.held()
    assert route(shop, request_id) == "Finance"
    context = shop.row(request_id).rule_context
    assert context["expression"] == "args.amount > 100"
    await stop(waiting)


async def test_an_allowed_call_goes_to_the_account_default(
    shop: Shop, owner_requires: None
) -> None:
    """Without a rule of the consumer there is no other route to keep."""
    shop.rule("allow", "args.amount > 100", priority=1)
    waiting, request_id = await shop.held()
    assert route(shop, request_id) == "Account default"
    await stop(waiting)


async def test_a_correction_moves_to_the_rule_s_route(
    shop: Shop, owner_requires: None
) -> None:
    """A changed call is routed as a new one would be."""
    shop.rule(
        "require_approval",
        "args.amount > 500",
        priority=1,
        approval_workflow_id=shop.strict_id,
    )
    waiting, request_id = await shop.held()
    assert route(shop, request_id) == "Review"
    await shop.correct(request_id, amount=900)
    assert shop.row(request_id).status == "pending"
    assert route(shop, request_id) == "Finance"
    await stop(waiting)


async def test_an_owner_denial_still_wins(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        dynamic_fastmcp, "_shared_tool_ceiling", lambda *_, **__: "deny"
    )
    result = await asyncio.wait_for(shop.call(), 15)
    assert result.is_error and shop.sent == []

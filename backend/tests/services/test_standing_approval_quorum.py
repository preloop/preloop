"""A standing approval on a route with several approvers needs all of them."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_scope_grant
from tests.corrected_calls import Shop, shop_fixture  # noqa: F401
from tests.services.test_corrected_call_routes import (
    API,
    Console,
    console,  # noqa: F401
)

pytestmark = pytest.mark.asyncio


def grants(shop: Shop) -> list[models.ApprovalScopeGrant]:
    """The agent's standing approvals."""
    with Session(shop.engine) as db:
        rows = crud_approval_scope_grant.list_active_for_agent(
            db, account_id=shop.account_id, managed_agent_id=shop.agent_id
        )
        db.expunge_all()
        return rows


async def vote(
    console: Console,  # noqa: F811
    request_id: UUID,
    person: int,
    scope: str,
) -> Any:
    """Approve over HTTP as one of the people."""
    console.person = person
    answer = await console.approve(request_id, scope=scope)
    assert answer.status_code == 200, answer.text
    return answer.json()


@pytest.mark.parametrize(
    ("first", "last"), [("once", "always"), ("always", "once"), ("once", "once")]
)
async def test_one_voter_cannot_make_it_stand(
    shop: Shop,
    console: Console,  # noqa: F811
    first: str,
    last: str,
) -> None:
    """The call is approved, and the next one asks again."""
    shop.workflow(approvals_required=2)
    waiting, request_id = await shop.held()
    assert (await vote(console, request_id, 0, first))["status"] == "pending"
    decided = await vote(console, request_id, 1, last)
    assert decided["status"] == "approved"
    assert decided["approval_scope"] == "once"
    await asyncio.wait_for(waiting, 15)
    assert len(shop.sent) == 1
    assert grants(shop) == []

    again, second = await shop.held(order="A-2")
    assert second != request_id and len(shop.sent) == 1
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)


async def test_it_stands_when_everybody_chose_it(
    shop: Shop,
    console: Console,  # noqa: F811
) -> None:
    """Later calls need nobody, until the route asks for one more person."""
    shop.workflow(approvals_required=2)
    waiting, request_id = await shop.held()
    await vote(console, request_id, 0, "always")
    decided = await vote(console, request_id, 1, "always")
    assert decided["approval_scope"] == "always"
    await asyncio.wait_for(waiting, 15)
    assert [grant.scope for grant in grants(shop)] == ["always"]

    await asyncio.wait_for(shop.call(order="A-2"), 15)
    assert len(shop.sent) == 2

    shop.workflow(approvals_required=3)
    again, _ = await shop.held(order="A-3")
    assert len(shop.sent) == 2
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)


async def test_an_earlier_grant_of_one_person_is_not_enough(
    shop: Shop,
    console: Console,  # noqa: F811
) -> None:
    """It stands for one approver, not for two; a joint choice replaces it."""
    waiting, request_id = await shop.held()
    await vote(console, request_id, 0, "always")
    await asyncio.wait_for(waiting, 15)
    await asyncio.wait_for(shop.call(order="A-2"), 15)
    assert len(shop.sent) == 2

    shop.workflow(approvals_required=2)
    waiting, request_id = await shop.held(order="A-3")
    await vote(console, request_id, 0, "always")
    await vote(console, request_id, 1, "always")
    await asyncio.wait_for(waiting, 15)
    await asyncio.wait_for(shop.call(order="A-4"), 15)
    assert len(shop.sent) == 4
    assert len(grants(shop)) == 1


async def test_the_second_approver_reads_what_is_still_possible(
    shop: Shop,
    console: Console,  # noqa: F811
) -> None:
    """Clients hide the choices that the first vote ruled out."""
    shop.workflow(approvals_required=2)
    waiting, request_id = await shop.held()

    async def limit() -> Any:
        return (await console.client.get(f"{API}/{request_id}")).json()["scope_limit"]

    assert await limit() is None
    await vote(console, request_id, 0, "once")
    console.person = 1
    assert await limit() == "once"
    with Session(shop.engine) as db:
        row = db.scalar(
            select(models.ApprovalRequest).where(
                models.ApprovalRequest.id == request_id
            )
        )
        assert row is not None and row.status == "pending"
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


async def test_the_narrowest_choice_wins() -> None:
    """Always includes this session, so together they agree on the session."""
    from preloop.models.crud.approval_scope_grant import agreed_scope

    def votes(*scopes: str | None) -> list[dict[str, Any]]:
        return [
            {"decision": "approved", **({"scope": scope} if scope else {})}
            for scope in scopes
        ]

    assert agreed_scope(votes("session", "always")) == "session"
    assert agreed_scope(votes("always", "always")) == "always"
    assert agreed_scope(votes("always", None)) == "once"
    assert agreed_scope([{"decision": "declined", "scope": "always"}]) is None
    assert agreed_scope(None) is None

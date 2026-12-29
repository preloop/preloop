"""Correcting a held call over HTTP: the console, the CLI and the link page."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import approval_requests, public_approval
from preloop.models import models
from preloop.models.crud import crud_approval_request
from preloop.models.crud.approval_request import seeds_rule
from preloop.models.db.session import get_db_session
from preloop.services.approval_park import answer_from_request
from preloop.services.chain_replay import _approved_call
from preloop.services.event_webhooks.emitters import (
    approval_created_data,
    approval_decided_data,
)
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.corrected_calls import CALL, Shop, shop_fixture  # noqa: F401

pytestmark = pytest.mark.asyncio

API = "/api/v1/approval-requests"


class Console:
    """A signed-in approver."""

    def __init__(self, shop: Shop, client: httpx.AsyncClient) -> None:
        self.shop, self.client = shop, client
        self.person = 0

    async def form(self, request_id: UUID) -> httpx.Response:
        """Open the arguments as fields."""
        return await self.client.get(f"{API}/{request_id}/edit-form")

    async def approve(self, request_id: UUID, **body: Any) -> httpx.Response:
        """Press Approve."""
        return await self.client.post(
            f"{API}/{request_id}/approve", json={"approved": True, **body}
        )


@pytest_asyncio.fixture
async def console(shop: Shop) -> AsyncIterator[Console]:
    """The approval routes with the first approver signed in."""
    app = FastAPI()
    app.include_router(approval_requests.router, prefix="/api/v1")
    app.include_router(public_approval.router)

    def sessions() -> Iterator[Session]:
        with Session(shop.engine) as db:
            yield db

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://example.com"
    ) as client:
        signed_in = Console(shop, client)

        def person() -> models.User:
            with Session(shop.engine) as db:
                user = db.get(models.User, shop.people[signed_in.person])
                db.expunge(user)
                return user

        app.dependency_overrides[get_db_session] = sessions
        app.dependency_overrides[get_current_active_user] = person
        yield signed_in


async def test_the_form_has_types_values_and_version(
    shop: Shop, console: Console
) -> None:
    """The console draws its fields from this answer, which nothing caches."""
    _, request_id = await shop.held()
    answer = await console.form(request_id)
    assert answer.status_code == 200, answer.text
    form = answer.json()
    assert form["arguments"] == CALL and form["arguments_version"] == 0
    assert form["schema"]["properties"]["speed"]["enum"] == ["normal", "fast"]
    assert form["fixed"] == {} and form["changes"] == []
    assert answer.headers["cache-control"] == "no-store"


async def test_approve_with_changes(shop: Shop, console: Console) -> None:
    """The answer shows both values and older fields keep their meaning."""
    waiting, request_id = await shop.held()
    answer = await console.approve(
        request_id,
        arguments_version=0,
        edited_arguments={"amount": 80},
        removed_arguments=["account"],
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["status"] == "approved"
    assert body["tool_args"] == {"order": "A-1", "amount": 80}
    assert body["arguments_version"] == 1
    assert {c["name"]: c["before"] for c in body["argument_changes"]} == {
        "amount": 120,
        "account": "example",
    }
    assert body["argument_history"][0]["by_name"] == "Jane Doe"
    assert body["can_edit_arguments"] is False
    await asyncio.wait_for(waiting, 15)
    assert shop.sent == [("create_refund", {"order": "A-1", "amount": 80})]


@pytest.mark.parametrize(
    "body, status, code, argument",
    [
        ({"edited_arguments": {"amount": 80}}, 422, "invalid_edit", None),
        (
            {"arguments_version": 0, "edited_arguments": {"amount": "80"}},
            422,
            "invalid_edit",
            "amount",
        ),
        (
            {"arguments_version": 0, "edited_arguments": {"admin": True}},
            422,
            "invalid_edit",
            "admin",
        ),
        (
            {"arguments_version": 3, "edited_arguments": {"amount": 80}},
            409,
            "arguments_changed",
            None,
        ),
        (
            {
                "arguments_version": 0,
                "edited_arguments": {"amount": 80},
                "scope": "session",
            },
            400,
            None,
            None,
        ),
    ],
)
async def test_a_refusal_says_what_to_do_and_decides_nothing(
    shop: Shop,
    console: Console,
    body: dict[str, Any],
    status: int,
    code: str | None,
    argument: str | None,
) -> None:
    """A client needs the field and whether to keep the text for another try."""
    _, request_id = await shop.held()
    answer = await console.approve(request_id, **body)
    assert answer.status_code == status, answer.text
    assert answer.json().get("code") == code
    assert answer.json().get("argument") == argument
    assert isinstance(answer.json()["detail"], str)
    row = shop.row(request_id)
    assert row.status == "pending" and not row.argument_edits and not row.responses


async def test_the_form_is_closed_to_others_and_after_the_decision(
    shop: Shop, console: Console
) -> None:
    """The form shows unredacted values, so only who can decide may read it."""
    shop.workflow(approver_user_ids=[shop.people[0]])
    _, request_id = await shop.held()
    console.person = 1
    assert (await console.form(request_id)).status_code == 403
    answer = await console.approve(
        request_id, arguments_version=0, edited_arguments={"amount": 80}
    )
    assert answer.status_code == 403, answer.text
    assert shop.row(request_id).status == "pending"
    console.person = 0
    await console.client.post(f"{API}/{request_id}/decline", json={"approved": False})
    assert (await console.form(request_id)).status_code == 409


async def test_a_batch_approves_only_what_the_person_saw(
    shop: Shop, console: Console
) -> None:
    """One changed request does not cost the others their decision."""
    shop.workflow(approvals_required=2)
    _, changed = await shop.held()
    _, same = await shop.held(order="A-2")
    await shop.correct(changed, person=1, amount=80)
    body = {
        "ids": [str(changed), str(same)],
        "approved": True,
        "arguments_versions": {str(changed): 0, str(same): 0},
    }
    answer = await console.client.post(f"{API}/decide-batch", json=body)
    assert answer.status_code == 200, answer.text
    first, second = answer.json()["results"]
    assert first["ok"] is False and "John Roe changed the arguments" in first["error"]
    assert second["error"] is None or "changed" not in second["error"]
    assert len(shop.row(changed).responses) == 1
    assert len(shop.row(same).responses) == 1

    body["arguments_versions"] = {str(changed): 1}
    body["ids"] = [str(changed)]
    answer = await console.client.post(f"{API}/decide-batch", json=body)
    assert answer.json()["results"][0]["ok"] is True
    assert shop.row(changed).status == "approved"


async def test_the_link_page_names_the_change_without_the_old_value(
    shop: Shop, console: Console
) -> None:
    """Whoever holds the link approves the version on the page, and edits none."""
    shop.workflow(approvals_required=2)
    _, request_id = await shop.held()
    with Session(shop.engine) as db:
        token = crud_approval_request.get(db, id=request_id).approval_token
    await shop.correct(request_id, account="elsewhere")
    page = await console.client.get(
        f"/approval/{request_id}/data", params={"token": token}
    )
    assert page.status_code == 200, page.text
    assert page.json()["changed_arguments"] == ["account"]
    assert page.json()["arguments_version"] == 1
    assert '"before"' not in page.text and '"argument_changes"' not in page.text

    async def decide(**body: Any) -> httpx.Response:
        return await console.client.post(
            f"/approval/{request_id}/decide",
            params={"token": token},
            json={"action": "approve", **body},
        )

    stale = await decide(arguments_version=0)
    assert stale.status_code == 409, stale.text
    await decide(arguments_version=1, edited_arguments={"account": "third"})
    assert shop.row(request_id).tool_args["account"] == "elsewhere"
    assert shop.row(request_id).status == "approved"


async def test_history_keeps_both_versions(shop: Shop, console: Console) -> None:
    """The log, the timeline and the webhook say who changed what."""
    waiting, request_id = await shop.held()
    asked = approval_created_data(shop.row(request_id))
    assert "argument_edits" not in asked
    await console.approve(
        request_id, arguments_version=0, edited_arguments={"amount": 80}
    )
    await asyncio.wait_for(waiting, 15)
    row = shop.row(request_id)

    data = approval_decided_data(row)
    assert data["arguments_version"] == 1
    [change] = data["argument_edits"][0]["changes"]
    assert (change["name"], change["before"], change["after"]) == ("amount", 120, 80)

    def logged() -> list[models.AuditLog]:
        with Session(shop.engine) as db:
            rows = db.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.account_id == shop.account_id
                )
            ).all()
            db.expunge_all()
            return list(rows)

    # A background task writes the entry after the decision.
    edits: list[models.AuditLog] = []
    async with asyncio.timeout(15):
        while not edits:
            edits = [log for log in logged() if "argument_edit" in (log.details or {})]
            await asyncio.sleep(0.05)
    assert len(edits) == 1 and edits[0].user_id == shop.people[0]
    assert edits[0].details["argument_edit"]["changes"][0]["before"] == 120
    # The call is in the log once, as it ran.
    ran = [
        log.details["tool_args"]
        for log in logged()
        if log.action == "tool_call" and log.details.get("tool_args")
    ]
    assert [args["amount"] for args in ran] == [80]

    timeline = await console.client.get(f"{API}/{request_id}/history")
    assert "Arguments changed by Jane Doe: amount" in timeline.text

    # Nothing may turn this into a rule for every later call.
    assert seeds_rule(row) is False


async def test_a_resumed_run_learns_of_the_change(shop: Shop) -> None:
    """A task that starts again compares its own call and reads what ran."""
    waiting, request_id = await shop.held()
    await shop.correct(request_id, amount=80)
    await asyncio.wait_for(waiting, 15)
    with Session(shop.engine) as db:
        row = db.get(models.ApprovalRequest, request_id)
        call = _approved_call(row)
        assert call is not None and call.arguments["amount"] == 120
        assert "amount is now 80" in call.changed
        answer = answer_from_request(row)
    assert "amount is now 80" in answer["changed_call"]

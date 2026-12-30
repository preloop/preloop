"""The ``/agents/items`` routes and answer delivery, against Postgres.

The routes own their sessions (sync ones off the loop, and the async approval
service), so these tests commit real rows in a throwaway account and remove
it afterwards. Notifications and broadcasts are mocked; nothing external runs.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Iterator
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_items
from preloop.api.endpoints.agent_permission import PermissionIdentity
from preloop.models import models
from preloop.models.crud import crud_api_key, crud_user
from preloop.models.crud import human_items as crud_items
from preloop.models.models.agent_control_command import AgentControlCommand
from preloop.services import human_items as hi
from preloop.services.approval_service import ApprovalService
from tests.permission_helpers import grant_permission

pytestmark = pytest.mark.asyncio

BASE = "/api/v1/agents/items"
AUTH = {"Authorization": "Bearer runtime-test-token"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class World:
    """One committed account with a user, a credential and two workflows."""

    def __init__(self, engine: Engine, meta: dict[str, Any]) -> None:
        self.engine = engine
        suffix = uuid.uuid4().hex[:10]
        with Session(engine) as db:
            account = models.Account(
                organization_name=f"Items {suffix}", meta_data=dict(meta)
            )
            db.add(account)
            db.flush()
            self.account_id = account.id
            user = crud_user.create(
                db,
                obj_in={
                    "account_id": account.id,
                    "email": f"asker-{suffix}@example.com",
                    "username": f"asker-{suffix}",
                    "full_name": "Jane Doe",
                    "is_active": True,
                    "email_verified": True,
                    "hashed_password": "x",
                    "user_source": "local",
                },
            )
            approver = crud_user.create(
                db,
                obj_in={
                    "account_id": account.id,
                    "email": f"approver-{suffix}@example.com",
                    "username": f"approver-{suffix}",
                    "full_name": "John Doe",
                    "is_active": True,
                    "email_verified": True,
                    "hashed_password": "x",
                    "user_source": "local",
                },
            )
            db.flush()
            self.user_id = user.id
            self.approver_id = approver.id
            self.approver_email = approver.email
            # Workflow routing alone does not authorize the named approver.
            grant_permission(db, approver, "decide_approvals")
            key, _ = crud_api_key.create_runtime_key(
                db,
                name="Bridge",
                account_id=account.id,
                user_id=user.id,
                scopes=["mcp:read", "mcp:write"],
                commit=False,
            )
            self.api_key_id = key.id
            for name, required, default in (
                ("Single", 1, True),
                ("Quorum", 2, False),
            ):
                db.add(
                    models.ApprovalWorkflow(
                        account_id=account.id,
                        name=name,
                        approval_type="manual",
                        is_default=default,
                        approvals_required=required,
                        approver_user_ids=[approver.id],
                    )
                )
            db.commit()

    def identity(self) -> PermissionIdentity:
        return PermissionIdentity(
            account_id=str(self.account_id),
            user_id=self.user_id,
            api_key_id=self.api_key_id,
            managed_agent_id=None,
            runtime_session_id=None,
            managed_agent_name="Agent",
        )

    def set_meta(self, meta: dict[str, Any]) -> None:
        with Session(self.engine) as db:
            account = db.get(models.Account, self.account_id)
            assert account is not None
            account.meta_data = dict(meta)
            db.commit()

    def row(self, item_id: Any) -> models.ApprovalRequest:
        with Session(self.engine, expire_on_commit=False) as db:
            row = db.get(models.ApprovalRequest, uuid.UUID(str(item_id)))
            assert row is not None
            db.expunge(row)
            return row

    def answers(self, item_id: Any) -> list[AgentControlCommand]:
        with Session(self.engine, expire_on_commit=False) as db:
            rows = list(
                db.execute(
                    select(AgentControlCommand).where(
                        AgentControlCommand.command_id
                        == crud_items.answer_command_id(item_id)
                    )
                ).scalars()
            )
            for row in rows:
                db.expunge(row)
            return rows

    def cleanup(self) -> None:
        with Session(self.engine) as db:
            for model in (
                AgentControlCommand,
                models.ApprovalRequest,
                models.ApprovalWorkflow,
                models.ToolAccessRule,
                models.ToolConfiguration,
                models.ApiKey,
            ):
                db.query(model).filter(model.account_id == self.account_id).delete(
                    synchronize_session=False
                )
            db.query(models.User).filter(
                models.User.account_id == self.account_id
            ).delete(synchronize_session=False)
            db.query(models.Account).filter(
                models.Account.id == self.account_id
            ).delete(synchronize_session=False)
            db.commit()


@pytest.fixture
def mocked_side_effects() -> Iterator[None]:
    with (
        patch.object(ApprovalService, "send_notifications", AsyncMock()),
        patch.object(ApprovalService, "_broadcast_pending", AsyncMock()),
        patch.object(ApprovalService, "_broadcast_approval_update", AsyncMock()),
        patch(
            "preloop.services.approval_helper._deliver_question_in_band",
            AsyncMock(return_value=False),
        ),
    ):
        yield


@pytest_asyncio.fixture
async def world(
    approval_db_engine: Engine, mocked_side_effects: None
) -> AsyncIterator[World]:
    created = World(approval_db_engine, {"human_items_enabled": True})
    with patch.object(
        agent_items,
        "_resolve_permission_identity",
        side_effect=lambda _token: created.identity(),
    ):
        try:
            yield created
        finally:
            created.cleanup()


@pytest_asyncio.fixture
async def api(world: World) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(agent_items.router, prefix="/api/v1")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


async def _file(api: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    payload = {
        "question": "Which region?",
        "options": ["eu", "us"],
        "repository": {"remote": "github.com/example/app"},
        "dialog_shown": True,
        **body,
    }
    response = await api.post(BASE, json=payload, headers=AUTH)
    assert response.status_code == 201, response.text
    return response.json()


async def _console_answer(world: World, item_id: Any, answer: str) -> None:
    async with _Service() as service:
        await service.approve_request(
            uuid.UUID(str(item_id)),
            answer,
            user_id=world.approver_id,
            channel="console",
        )


class _Service:
    async def __aenter__(self) -> ApprovalService:
        from preloop.models.db.session import get_async_db_session

        self._cm = get_async_db_session()
        db = await self._cm.__aenter__()
        return ApprovalService(db, os.getenv("PRELOOP_URL", "http://localhost"))

    async def __aexit__(self, *exc: Any) -> None:
        await self._cm.__aexit__(*exc)


# ---------------------------------------------------------------------------
# Filing
# ---------------------------------------------------------------------------


async def test_file_returns_at_once_with_a_one_time_token(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, kind="act", urgency="now")
    assert filed["status"] == "pending"
    assert filed["terminal_answer_allowed"] is True
    row = world.row(filed["id"])
    assert row.tool_name == "ask_user"
    assert row.item_kind == "act" and row.urgency == "now"
    assert row.repo_key == "github.com/example/app"
    assert row.dialog_shown is True
    assert row.expires_at is None
    assert row.terminal_token_hash == hi.hash_item_token(filed["token"])
    assert filed["token"] not in str(row.tool_args)
    assert row.api_key_id == world.api_key_id


async def test_file_validation_error_is_422(api: httpx.AsyncClient) -> None:
    response = await api.post(
        BASE,
        json={"question": "q", "continuation": {"mode": "dispatch"}},
        headers=AUTH,
    )
    assert response.status_code == 422
    assert "dispatch" in response.text


@pytest.mark.parametrize(
    "method,path",
    [
        ("post", ""),
        ("get", ""),
        ("post", "/expire"),
        ("get", "/{id}"),
        ("post", "/{id}/terminal-answer"),
        ("post", "/{id}/ack"),
    ],
)
async def test_unflagged_account_is_refused_everywhere(
    api: httpx.AsyncClient, world: World, method: str, path: str
) -> None:
    world.set_meta({})
    url = BASE + path.replace("{id}", str(uuid.uuid4()))
    body = {"question": "q"} if path == "" else {"token": "t", "answer": "a"}
    kwargs: dict[str, Any] = {"headers": AUTH}
    if method == "post":
        kwargs["json"] = body
    response = await getattr(api, method)(url, **kwargs)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "human_items_disabled"


async def test_missing_bearer_is_401(api: httpx.AsyncClient) -> None:
    response = await api.get(BASE)
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Terminal answers
# ---------------------------------------------------------------------------


async def test_terminal_answer_decides_and_is_unverified(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    response = await api.post(
        f"{BASE}/{filed['id']}/terminal-answer",
        json={"token": filed["token"], "answer": "eu"},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["answer"] == "eu"
    assert body["answered_via"] == "terminal"
    assert body["unverified"] is True


@pytest.mark.parametrize(
    "token,status_code,code",
    [("wrong", 403, "invalid_item_token"), ("", 422, None)],
)
async def test_terminal_answer_token_wrong_or_missing(
    api: httpx.AsyncClient, token: str, status_code: int, code: str | None
) -> None:
    filed = await _file(api)
    response = await api.post(
        f"{BASE}/{filed['id']}/terminal-answer",
        json={"token": token, "answer": "eu"},
        headers=AUTH,
    )
    assert response.status_code == status_code, response.text
    if code:
        assert response.json()["detail"]["code"] == code


async def test_reused_token_gets_the_recorded_answer(api: httpx.AsyncClient) -> None:
    filed = await _file(api)
    url = f"{BASE}/{filed['id']}/terminal-answer"
    first = await api.post(
        url, json={"token": filed["token"], "answer": "eu"}, headers=AUTH
    )
    assert first.status_code == 200
    again = await api.post(
        url, json={"token": filed["token"], "answer": "us"}, headers=AUTH
    )
    assert again.status_code == 409
    assert again.json() == {
        "code": "already_answered",
        "status": "approved",
        "answer": "eu",
        "answered_via": "terminal",
        "answered_by": None,
    }


async def test_conflict_returns_the_winner(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    await _console_answer(world, filed["id"], "us")
    response = await api.post(
        f"{BASE}/{filed['id']}/terminal-answer",
        json={"token": filed["token"], "answer": "eu"},
        headers=AUTH,
    )
    assert response.status_code == 409
    body = response.json()
    assert body["answer"] == "us"
    assert body["answered_via"] == "console"
    assert body["answered_by"] == world.approver_email


async def test_two_simultaneous_answers_record_exactly_one(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    url = f"{BASE}/{filed['id']}/terminal-answer"
    responses = await asyncio.gather(
        api.post(url, json={"token": filed["token"], "answer": "eu"}, headers=AUTH),
        api.post(url, json={"token": filed["token"], "answer": "us"}, headers=AUTH),
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 409]
    winner = next(r for r in responses if r.status_code == 200).json()["answer"]
    assert world.row(filed["id"]).approver_comment == winner
    with Session(world.engine) as db:
        events = db.execute(
            select(models.ApprovalEvent).where(
                models.ApprovalEvent.approval_request_id == uuid.UUID(filed["id"]),
                models.ApprovalEvent.event_type == "vote_received",
            )
        ).all()
    assert len(events) == 1


async def test_quorum_workflow_refuses_terminal_answers(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, approval_workflow="Quorum")
    assert filed["terminal_answer_allowed"] is False
    response = await api.post(
        f"{BASE}/{filed['id']}/terminal-answer",
        json={"token": filed["token"], "answer": "eu"},
        headers=AUTH,
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "terminal_answer_not_allowed"
    assert world.row(filed["id"]).status == "pending"


async def test_quorum_is_not_bypassed_by_the_service_either(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, approval_workflow="Quorum")
    async with _Service() as service:
        won, _row = await service.record_terminal_answer(uuid.UUID(filed["id"]), "eu")
    assert won is False
    assert world.row(filed["id"]).status == "pending"


async def test_account_switch_refuses_terminal_answers(
    api: httpx.AsyncClient, world: World
) -> None:
    world.set_meta({"human_items_enabled": True, "human_items_terminal_answers": False})
    filed = await _file(api)
    assert filed["terminal_answer_allowed"] is False
    response = await api.post(
        f"{BASE}/{filed['id']}/terminal-answer",
        json={"token": filed["token"], "answer": "eu"},
        headers=AUTH,
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Reads and the waiting signal
# ---------------------------------------------------------------------------


async def test_token_read_stamps_at_most_every_15_seconds(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    url = f"{BASE}/{filed['id']}"
    headers = {**AUTH, agent_items.ITEM_TOKEN_HEADER: filed["token"]}
    start = _utcnow()
    clock = {"now": start}
    with patch.object(hi, "_utcnow", side_effect=lambda: clock["now"]):
        first = (await api.get(url, headers=headers)).json()
        assert first["effective_urgency"] == "now"
        stamped = world.row(filed["id"]).last_polled_at
        assert stamped == start

        clock["now"] = start + timedelta(seconds=10)
        await api.get(url, headers=headers)
        assert world.row(filed["id"]).last_polled_at == start

        clock["now"] = start + timedelta(seconds=16)
        await api.get(url, headers=headers)
        assert world.row(filed["id"]).last_polled_at == clock["now"]

        clock["now"] = start + timedelta(seconds=16 + 46)
        late = (await api.get(f"{BASE}/{filed['id']}", headers=AUTH)).json()
        assert late["effective_urgency"] == "today"


async def test_reads_without_the_token_never_stamp(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    assert (await api.get(f"{BASE}/{filed['id']}", headers=AUTH)).status_code == 200
    listed = await api.get(BASE, headers=AUTH)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [filed["id"]]
    assert world.row(filed["id"]).last_polled_at is None


async def test_wrong_token_read_is_refused(api: httpx.AsyncClient) -> None:
    filed = await _file(api)
    response = await api.get(
        f"{BASE}/{filed['id']}",
        headers={**AUTH, agent_items.ITEM_TOKEN_HEADER: "nope"},
    )
    assert response.status_code == 403


async def test_console_list_read_does_not_stamp(
    api: httpx.AsyncClient, world: World, db_session: Session
) -> None:
    from preloop.models.crud import crud_approval_request

    filed = await _file(api)
    with Session(world.engine) as db:
        rows = crud_approval_request.get_multi_by_account(
            db, account_id=str(world.account_id)
        )
        assert any(str(r.id) == filed["id"] for r in rows)
    assert world.row(filed["id"]).last_polled_at is None


async def test_server_wait_loop_stamps_like_a_token_read(world: World) -> None:
    from preloop.services import approval_helper

    filed_id = uuid.uuid4()
    with patch.object(crud_items, "stamp_polled") as stamp:
        await approval_helper._stamp_item_poll(filed_id)
    assert stamp.call_args.kwargs["request_id"] == filed_id


# ---------------------------------------------------------------------------
# Ack and delivery
# ---------------------------------------------------------------------------


async def test_ack_needs_an_answer_and_is_idempotent(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    url = f"{BASE}/{filed['id']}/ack"
    assert (await api.post(url, headers=AUTH)).status_code == 409
    await _console_answer(world, filed["id"], "us")
    first = (await api.post(url, headers=AUTH)).json()
    second = (await api.post(url, headers=AUTH)).json()
    assert first["picked_up_at"] is not None
    assert second["picked_up_at"] == first["picked_up_at"]
    assert (await api.get(BASE, headers=AUTH)).json()["items"] == []


def _pending_text(world: World, repo_key: str | None, now: datetime) -> str | None:
    with Session(world.engine) as db:
        return hi.pending_answers_text(
            db,
            account_id=world.account_id,
            user_id=world.user_id,
            repo_key=repo_key,
            now=now,
        )


async def test_resume_answer_replays_until_ack_then_stops(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(
        api,
        dialog_shown=False,
        continuation={"mode": "resume", "brief": "Then pin the region."},
    )
    await _console_answer(world, filed["id"], "eu")
    answer_rows = world.answers(filed["id"])
    assert len(answer_rows) == 1
    assert answer_rows[0].kind == "answer"
    assert answer_rows[0].repo_key == "github.com/example/app"
    expires_at = answer_rows[0].expires_at
    assert expires_at is not None and expires_at.tzinfo is not None
    lifetime = expires_at - datetime.now(timezone.utc)
    assert timedelta(days=13, hours=23) < lifetime <= timedelta(days=14)

    now = _utcnow()
    for _ in range(2):  # every session is offered it, again and again
        text = _pending_text(world, "github.com/example/app", now)
        assert text is not None
        assert f"answered in Preloop by {world.approver_email}" in text
        assert "Then pin the region." in text
        assert f"`preloop needs ack {filed['id']}`" in text
    assert _pending_text(world, "github.com/example/other", now) is None

    await api.post(f"{BASE}/{filed['id']}/ack", headers=AUTH)
    assert _pending_text(world, "github.com/example/app", now) is None


async def test_unacked_answer_stops_after_14_days_and_is_flagged(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, continuation={"mode": "resume", "brief": "b"})
    await _console_answer(world, filed["id"], "eu")
    later = _utcnow() + timedelta(days=14, minutes=1)
    assert _pending_text(world, "github.com/example/app", later) is None
    assert world.row(filed["id"]).delivery_stale_at is not None
    assert world.answers(filed["id"])[0].status == "expired"


async def test_record_item_is_not_delivered(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, continuation={"mode": "record"}, blocks="notes")
    await _console_answer(world, filed["id"], "eu")
    assert world.answers(filed["id"]) == []


async def test_terminal_answer_delivery_is_labelled_unverified(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    await api.post(
        f"{BASE}/{filed['id']}/terminal-answer",
        json={"token": filed["token"], "answer": "eu"},
        headers=AUTH,
    )
    text = _pending_text(world, "github.com/example/app", _utcnow())
    assert text is not None and "answered in terminal, unverified" in text
    assert "<operator-note" not in text


async def test_notes_pending_route_carries_answers_for_flagged_accounts(
    api: httpx.AsyncClient, world: World
) -> None:
    from types import SimpleNamespace

    from preloop.api.endpoints.operator_notes import _pending_item_answers
    from preloop.schemas.operator_notes import OperatorNotePendingRequest

    filed = await _file(api, continuation={"mode": "resume", "brief": "b"})
    await _console_answer(world, filed["id"], "eu")
    context = SimpleNamespace(
        api_key=SimpleNamespace(user_id=world.user_id, account_id=world.account_id)
    )
    payload = OperatorNotePendingRequest(
        repository={"remote": "github.com/example/app"}
    )
    with Session(world.engine) as db:
        text = _pending_item_answers(db, context, payload)
        assert text is not None and filed["id"] in text
    world.set_meta({})
    with Session(world.engine) as db:
        assert _pending_item_answers(db, context, payload) is None


# ---------------------------------------------------------------------------
# Expiry: defaulted, overdue, held and the correction path
# ---------------------------------------------------------------------------


async def test_expire_defaults_holds_and_leaves_overdue(
    api: httpx.AsyncClient, world: World
) -> None:
    due = (_utcnow() + timedelta(hours=25)).isoformat()
    defaulted = await _file(
        api, due=due, default_option="eu", apply_default_at_due=True
    )
    overdue = await _file(api, due=due)
    held = await _file(api, kind="provide", due=due)
    later = _utcnow() + timedelta(hours=26)
    with patch.object(hi, "_utcnow", return_value=later):
        response = await api.post(f"{BASE}/expire", headers=AUTH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "defaulted": [defaulted["id"]],
        "held": [held["id"]],
        "overdue": [overdue["id"]],
    }
    row = world.row(defaulted["id"])
    assert (row.status, row.answered_via, row.approver_comment) == (
        "approved",
        "default",
        "eu",
    )
    assert row.defaulted_at is not None
    assert world.row(overdue["id"]).status == "pending"
    held_row = world.row(held["id"])
    assert held_row.status == "pending" and held_row.held_at is not None

    text = _pending_text(world, "github.com/example/app", _utcnow())
    assert text is not None and "default applied on" in text


async def test_a_default_never_answers_a_quorum_or_form_item(
    api: httpx.AsyncClient, world: World
) -> None:
    """A default is one answer: no quorum bypass, and no filling a form."""
    due = (_utcnow() + timedelta(hours=25)).isoformat()
    quorum = await _file(
        api,
        due=due,
        default_option="eu",
        apply_default_at_due=True,
        approval_workflow="Quorum",
    )
    form = await _file(
        api,
        due=due,
        default_option="eu",
        apply_default_at_due=True,
        input_schema={"type": "object", "properties": {"region": {"type": "string"}}},
    )
    with patch.object(hi, "_utcnow", return_value=_utcnow() + timedelta(hours=26)):
        body = (await api.post(f"{BASE}/expire", headers=AUTH)).json()
    assert body["defaulted"] == []
    assert sorted(body["overdue"]) == sorted([quorum["id"], form["id"]])
    for item in (quorum, form):
        row = world.row(item["id"])
        assert row.status == "pending" and row.defaulted_at is None
    assert _pending_text(world, "github.com/example/app", _utcnow()) is None


async def test_apply_item_default_refuses_a_quorum_item_under_the_lock(
    api: httpx.AsyncClient, world: World
) -> None:
    """The locked write re-checks eligibility even if a caller skips the plan."""
    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_service import ApprovalService

    due = (_utcnow() + timedelta(hours=25)).isoformat()
    filed = await _file(
        api,
        due=due,
        default_option="eu",
        apply_default_at_due=True,
        approval_workflow="Quorum",
    )
    async with get_async_db_session() as db:
        result = await ApprovalService(db, "http://test").apply_item_default(
            uuid.UUID(filed["id"])
        )
    assert result is None
    assert world.row(filed["id"]).status == "pending"


async def test_auto_defaults_switched_off_leaves_the_item_overdue(
    api: httpx.AsyncClient, world: World
) -> None:
    due = (_utcnow() + timedelta(hours=25)).isoformat()
    world.set_meta({"human_items_enabled": True, "human_items_auto_defaults": False})
    filed = await _file(api, due=due, default_option="eu", apply_default_at_due=True)
    assert filed["warnings"] == [hi.AUTO_DEFAULTS_OFF_WARNING]
    with patch.object(hi, "_utcnow", return_value=_utcnow() + timedelta(hours=26)):
        body = (await api.post(f"{BASE}/expire", headers=AUTH)).json()
    assert body["overdue"] == [filed["id"]] and body["defaulted"] == []


async def test_a_later_answer_replaces_a_default_as_a_correction(
    api: httpx.AsyncClient, world: World
) -> None:
    due = (_utcnow() + timedelta(hours=25)).isoformat()
    filed = await _file(api, due=due, default_option="eu", apply_default_at_due=True)
    with patch.object(hi, "_utcnow", return_value=_utcnow() + timedelta(hours=26)):
        await api.post(f"{BASE}/expire", headers=AUTH)
    await api.post(f"{BASE}/{filed['id']}/ack", headers=AUTH)
    assert world.row(filed["id"]).picked_up_at is not None

    await _console_answer(world, filed["id"], "us")
    row = world.row(filed["id"])
    assert (row.status, row.approver_comment, row.answered_via) == (
        "approved",
        "us",
        "console",
    )
    assert row.picked_up_at is None
    text = _pending_text(world, "github.com/example/app", _utcnow())
    assert text is not None and "Correction to an earlier answer" in text
    assert "us" in text


# ---------------------------------------------------------------------------
# Contract with the CLI (bridge, preloop needs, preloop answer, canary)
# ---------------------------------------------------------------------------


async def test_list_filter_uses_the_cli_repo_key_verbatim(
    api: httpx.AsyncClient,
) -> None:
    filed = await _file(api, repository={"remote": "github.com/Example/App"})
    hit = await api.get(
        BASE, params={"repo_key": "github.com/Example/App"}, headers=AUTH
    )
    miss = await api.get(
        BASE, params={"repo_key": "github.com/example/other"}, headers=AUTH
    )
    assert [i["id"] for i in hit.json()["items"]] == [filed["id"]]
    assert hit.json()["items"][0]["repo_key"] == "github.com/Example/App"
    assert miss.json()["items"] == []


async def test_item_id_is_the_approval_request_id_and_decide_answers_it(
    api: httpx.AsyncClient, world: World
) -> None:
    """preloop answer posts /approval-requests/{id}/decide with an option."""
    filed = await _file(api)
    row = world.row(filed["id"])
    assert str(row.id) == filed["id"]
    assert row.tool_args["options"] == ["eu", "us"]
    async with _Service() as service:
        await service.approve_request(
            row.id, "us", user_id=world.approver_id, channel="cli"
        )
    decided = world.row(filed["id"])
    assert (decided.status, decided.approver_comment, decided.answered_via) == (
        "approved",
        "us",
        "cli",
    )


async def test_items_stay_in_the_pending_approval_list(
    api: httpx.AsyncClient, world: World
) -> None:
    """The canary finds the question via GET /approval-requests?status=pending."""
    from preloop.models.crud import crud_approval_request

    filed = await _file(api, continuation={"mode": "resume", "brief": "b"})
    with Session(world.engine) as db:
        rows = crud_approval_request.get_multi_by_account(
            db, account_id=str(world.account_id), status="pending"
        )
    assert filed["id"] in {str(r.id) for r in rows}


async def test_session_start_returns_pending_answers_for_the_repository(
    api: httpx.AsyncClient, world: World
) -> None:
    from preloop.api.endpoints.agent_permission import (
        AgentPermissionRepository,
        _session_start_item_answers,
    )

    filed = await _file(api, continuation={"mode": "resume", "brief": "b"})
    await _console_answer(world, filed["id"], "eu")
    here = AgentPermissionRepository(remote="github.com/example/app")
    elsewhere = AgentPermissionRepository(remote="github.com/example/other")
    text = _session_start_item_answers(world.identity(), here)
    assert text is not None and filed["id"] in text
    assert _session_start_item_answers(world.identity(), elsewhere) is None
    world.set_meta({})
    assert _session_start_item_answers(world.identity(), here) is None


async def test_session_start_request_reads_the_repository() -> None:
    from preloop.api.endpoints.agent_permission import AgentSessionStartRequest

    payload = AgentSessionStartRequest.model_validate(
        {
            "session_id": "s",
            "repository": {"remote": "github.com/example/app", "source": "hook_cwd"},
        }
    )
    assert hi.repo_key_for(payload.repository) == "github.com/example/app"


# ---------------------------------------------------------------------------
# Filing runs the policy an MCP ask_user call passes
# ---------------------------------------------------------------------------


def _ask_user_rule(
    world: World, action: str, expression: str | None = None
) -> uuid.UUID:
    """Store one access rule on the account's ``ask_user`` builtin."""
    with Session(world.engine) as db:
        config = models.ToolConfiguration(
            account_id=world.account_id,
            tool_name="ask_user",
            tool_source="builtin",
            is_enabled=True,
        )
        db.add(config)
        db.flush()
        rule = models.ToolAccessRule(
            account_id=world.account_id,
            tool_configuration_id=config.id,
            action=action,
            priority=0,
            condition_expression=expression,
            condition_type="cel" if expression else "simple",
            description="No questions about production",
            is_enabled=True,
        )
        db.add(rule)
        db.commit()
        return rule.id


def _item_count(world: World) -> int:
    with Session(world.engine) as db:
        return (
            db.query(models.ApprovalRequest)
            .filter(models.ApprovalRequest.account_id == world.account_id)
            .count()
        )


async def test_filing_is_refused_when_an_access_rule_denies_ask_user(
    api: httpx.AsyncClient, world: World
) -> None:
    _ask_user_rule(world, "deny")
    response = await api.post(BASE, json={"question": "Which region?"}, headers=AUTH)
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "access_rule_denied"
    assert "No questions about production" in detail["message"]
    assert _item_count(world) == 0


async def test_a_conditional_deny_reads_the_question_arguments(
    api: httpx.AsyncClient, world: World
) -> None:
    _ask_user_rule(world, "deny", 'args.question.contains("production")')
    refused = await api.post(
        BASE, json={"question": "Drop the production table?"}, headers=AUTH
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "access_rule_denied"
    filed = await _file(api, question="Which region?")
    assert filed["status"] == "pending"
    assert _item_count(world) == 1


async def test_the_cli_only_fields_are_not_shown_to_the_rules(
    api: httpx.AsyncClient, world: World
) -> None:
    seen: dict[str, Any] = {}

    async def allow(**kwargs: Any) -> tuple[str, None, None]:
        seen.update(kwargs)
        return ("allow", None, None)

    with patch("preloop.services.policy_evaluator.evaluate_policy_async", allow):
        await _file(api, kind="act")
    assert seen["tool_name"] == "ask_user"
    assert seen["tool_source"] == "builtin"
    assert seen["tool_args"]["kind"] == "act"
    assert "repository" not in seen["tool_args"]
    assert "dialog_shown" not in seen["tool_args"]
    assert seen["subject_context"]["api_key_id"] == str(world.api_key_id)
    assert seen["account_id"] == world.account_id


async def test_a_require_approval_rule_is_recorded_on_the_filed_item(
    api: httpx.AsyncClient, world: World
) -> None:
    rule_id = _ask_user_rule(world, "require_approval")
    filed = await _file(api)
    context = world.row(filed["id"]).rule_context
    assert isinstance(context, dict)
    assert str(rule_id) in str(context)


async def test_filing_fails_closed_when_the_rules_cannot_be_evaluated(
    api: httpx.AsyncClient, world: World
) -> None:
    async def broken(**_kwargs: Any) -> None:
        raise RuntimeError("database is away")

    with patch("preloop.services.policy_evaluator.evaluate_policy_async", broken):
        response = await api.post(BASE, json={"question": "q"}, headers=AUTH)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "policy_evaluation_failed"
    assert "database is away" not in response.text
    assert _item_count(world) == 0


async def test_filing_fails_closed_when_the_sensitive_policy_cannot_be_read(
    api: httpx.AsyncClient, world: World
) -> None:
    with patch(
        "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
        side_effect=RuntimeError("malformed block"),
    ):
        response = await api.post(BASE, json={"question": "q"}, headers=AUTH)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "policy_evaluation_failed"
    assert _item_count(world) == 0


class _SensitiveOutcome:
    """The parts of a sensitive-data outcome the filing route reads."""

    scan = None
    rule = None
    rule_id = "pii-1"
    reason = None
    approval_workflow = None

    def __init__(self, action: str, redact: tuple[str, ...] = ()) -> None:
        self.action = action
        self._redact = redact

    def upstream_redaction_types(self, _config: Any) -> tuple[str, ...]:
        return self._redact

    def detector_summary(self) -> dict[str, Any]:
        return {"pii.types_found": ["email"]}

    def rule_context(self) -> dict[str, Any]:
        return {"source": "sensitive_data_rule", "rule_id": self.rule_id}


def _sensitive(outcome: _SensitiveOutcome) -> Any:
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(
        patch(
            "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
            return_value=(object(), None),
        )
    )
    stack.enter_context(
        patch(
            "preloop.services.dynamic_fastmcp._evaluate_sensitive_tool_target",
            return_value=outcome,
        )
    )
    return stack


async def test_filing_is_refused_when_a_sensitive_data_rule_denies_the_arguments(
    api: httpx.AsyncClient, world: World
) -> None:
    with _sensitive(_SensitiveOutcome("deny")):
        response = await api.post(
            BASE, json={"question": "Mail jane.doe@example.com?"}, headers=AUTH
        )
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "sensitive_data_rule_denied"
    assert "email" in detail["message"]
    assert "jane.doe@example.com" not in detail["message"]
    assert _item_count(world) == 0


async def test_a_sensitive_data_rule_that_wants_a_person_is_recorded(
    api: httpx.AsyncClient, world: World
) -> None:
    with _sensitive(_SensitiveOutcome("require_approval")):
        filed = await _file(api)
    assert world.row(filed["id"]).rule_context == {
        "answer_window_seconds": 604800,
        "answer_window_source": "default",
        "source": "sensitive_data_rule",
        "rule_id": "pii-1",
        "tool_source": "builtin",
    }


async def test_a_redacting_rule_files_the_redacted_question(
    api: httpx.AsyncClient, world: World
) -> None:
    def redact(arguments: dict[str, Any], _config: Any) -> tuple[dict[str, Any], int]:
        return {**arguments, "question": "Mail [EMAIL]?"}, 1

    detectors = type("Detectors", (), {"with_types": lambda self, types: self})()
    with (
        _sensitive(_SensitiveOutcome("allow", redact=("email",))),
        patch(
            "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
            return_value=(object(), detectors),
        ),
        patch("preloop.services.sensitive_data.redact.redact_structure", redact),
    ):
        filed = await _file(api, question="Mail jane.doe@example.com?", kind="act")
    row = world.row(filed["id"])
    assert row.tool_args["question"] == "Mail [EMAIL]?"
    assert row.item_kind == "act"
    assert row.repo_key == "github.com/example/app"
    assert row.dialog_shown is True


async def test_a_stored_sensitive_data_rule_refuses_filing_unstubbed(
    api: httpx.AsyncClient, world: World
) -> None:
    """A real email rule in account settings, loaded and evaluated for real."""
    world.set_meta(
        {
            "human_items_enabled": True,
            "sensitive_data": {
                "rules": [
                    {
                        "id": "no-email",
                        "on": ["tool.args"],
                        "types": ["email"],
                        "action": "deny",
                    }
                ]
            },
        }
    )
    refused = await api.post(
        BASE,
        json={
            "question": "Mail jane.doe@example.com?",
            "repository": {"remote": "github.com/example/app"},
        },
        headers=AUTH,
    )
    assert refused.status_code == 403, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "sensitive_data_rule_denied"
    assert "jane.doe@example.com" not in detail["message"]
    assert _item_count(world) == 0

    # The same rule lets a question without an address through.
    filed = await _file(api, question="Which region?")
    assert world.row(filed["id"]).tool_args["question"] == "Which region?"


async def test_a_disabled_ask_user_is_refused_before_the_rules_run(
    api: httpx.AsyncClient, world: World
) -> None:
    rules = AsyncMock()
    with (
        patch("preloop.services.human_items.ask_user_enabled_for", return_value=False),
        patch("preloop.services.human_items.evaluate_filing_policy", rules),
    ):
        response = await api.post(BASE, json={"question": "q"}, headers=AUTH)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "tool_disabled"
    rules.assert_not_awaited()


# ---------------------------------------------------------------------------
# Act and provide items: done, skipped and a provided value
# ---------------------------------------------------------------------------


async def _console_decline(world: World, item_id: Any, comment: str | None) -> None:
    async with _Service() as service:
        await service.decline_request(
            uuid.UUID(str(item_id)),
            comment,
            user_id=world.approver_id,
            channel="console",
        )


async def _read(api: httpx.AsyncClient, filed: dict[str, Any]) -> dict[str, Any]:
    response = await api.get(
        f"{BASE}/{filed['id']}",
        headers={**AUTH, "X-Preloop-Item-Token": filed["token"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_act_item_done_reads_as_done(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, kind="act", question="Rotate the key", options=[])
    await _console_answer(world, filed["id"], "Done")
    state = await _read(api, filed)
    assert state["status"] == "approved"
    assert state["answer"] == "Done"
    assert state["outcome"] == "done"


async def test_act_item_skip_reads_as_skipped_not_declined(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, kind="act", question="Rotate the key", options=[])
    await _console_decline(world, filed["id"], "Skipped")
    state = await _read(api, filed)
    assert state["status"] == "declined"
    assert state["outcome"] == "skipped"
    assert state["answer"] == "Skipped"
    assert state["answered_via"] == "console"
    (answer,) = world.answers(filed["id"])
    assert "The person skipped this" in answer.body
    assert "treat it as not done" in answer.body
    assert "declined" not in answer.body.lower()
    assert "dismissed" not in answer.body.lower()


@pytest.mark.parametrize(
    "kind,approving,recorded",
    [
        ("act", True, "Done"),
        ("act", False, "Skipped"),
        ("provide", False, "Skipped"),
    ],
)
async def test_a_bare_decision_from_any_surface_records_the_same_words(
    api: httpx.AsyncClient, world: World, kind: str, approving: bool, recorded: str
) -> None:
    filed = await _file(api, kind=kind, question="Rotate the key", options=[])
    if approving:
        async with _Service() as service:
            await service.approve_request(
                uuid.UUID(filed["id"]), None, user_id=world.approver_id, channel="slack"
            )
    else:
        await _console_decline(world, filed["id"], None)
    assert world.row(filed["id"]).approver_comment == recorded


async def test_provide_item_returns_the_value_and_a_skip_says_so(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, kind="provide", question="Staging URL?", options=[])
    await _console_answer(world, filed["id"], "https://staging.example.com")
    state = await _read(api, filed)
    assert state["answer"] == "https://staging.example.com"
    assert state["outcome"] == "answered"

    skipped = await _file(api, kind="provide", question="Staging URL?", options=[])
    await _console_decline(world, skipped["id"], "Skipped")
    assert (await _read(api, skipped))["outcome"] == "skipped"
    (answer,) = world.answers(skipped["id"])
    assert "did not provide a value" in answer.body


async def test_a_dismissed_decide_item_keeps_its_wording(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api)
    await _console_decline(world, filed["id"], None)
    state = await _read(api, filed)
    assert state["outcome"] == "dismissed"
    assert world.row(filed["id"]).approver_comment is None
    (answer,) = world.answers(filed["id"])
    assert "dismissed without an answer" in answer.body


async def test_an_open_item_has_no_outcome(
    api: httpx.AsyncClient, world: World
) -> None:
    filed = await _file(api, kind="act")
    assert (await _read(api, filed))["outcome"] is None

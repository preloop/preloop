"""An unanswered question ends with the default its agent named, if allowed.

The real MCP server on a real database, with committed rows. Time passes by
moving the stored deadline, so no test waits. Nobody is contacted.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_approval_request,
    crud_approval_workflow,
    crud_tool_configuration,
    crud_user,
    tool_sets,
)
from preloop.models.schemas.approval_request import ApprovalRequestResponse
from preloop.models.db.session import get_async_db_session, get_session_factory
from preloop.services import (
    approval_helper,
    dynamic_fastmcp_http,
    question_defaults,
    tool_set_access,
)
from preloop.services.approval_service import ApprovalService
from preloop.services.dynamic_fastmcp import UserContext
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from preloop.services.subject_governance import set_account_governance_defaults
from preloop.sync.tasks import resolve_due_timeout_approvals
from tests.permission_helpers import grant_permission

pytestmark = pytest.mark.asyncio

ASK = {
    "question": "Which region should the example bucket use?",
    "options": ["eu-west-1", "us-east-1"],
    "default_option": "eu-west-1",
    "timeout_seconds": 180,
}


@dataclass
class World:
    """One account with one person, one route and one agent credential."""

    engine: Engine
    account_id: UUID
    user_id: UUID
    route_id: UUID
    caller: UserContext
    server: Any
    broadcast: AsyncMock

    async def call(self, name: str, **arguments: Any) -> Any:
        """Call a tool as the agent."""
        from fastmcp import Client

        async with Client(self.server) as client:
            return await client.call_tool_mcp(name, arguments)

    async def ask(self, **changed: Any) -> Any:
        """Ask the example question."""
        return await self.call("ask_user", **{**ASK, **changed})

    async def status(self) -> dict[str, Any]:
        """Poll the only request."""
        result = await self.call("get_approval_status", request_id=str(self.row.id))
        return dict(json.loads(result.content[0].text))

    @property
    def rows(self) -> list[models.ApprovalRequest]:
        """Every request of the account."""
        with Session(self.engine, expire_on_commit=False) as db:
            rows = crud_approval_request.get_multi_by_account(
                db, account_id=str(self.account_id)
            )
            db.expunge_all()
            return list(rows)

    @property
    def row(self) -> models.ApprovalRequest:
        """The only request: a person is asked once."""
        [row] = self.rows
        return row

    def pass_time(self, seconds: float) -> None:
        """Let a pending question get older."""
        with Session(self.engine) as db:
            for row in db.scalars(
                select(models.ApprovalRequest).where(
                    models.ApprovalRequest.account_id == self.account_id,
                    models.ApprovalRequest.status == "pending",
                )
            ):
                row.requested_at -= timedelta(seconds=seconds)
                if row.expires_at is not None:
                    row.expires_at -= timedelta(seconds=seconds)
            db.commit()

    def allow(self, allowed: bool | None) -> None:
        """Set the account switch, as a person does."""
        with Session(self.engine) as db:
            account = crud_account.get(db, id=self.account_id)
            crud_account.update(
                db,
                db_obj=account,
                obj_in={
                    "meta_data": set_account_governance_defaults(
                        account.meta_data,
                        defaults={question_defaults.SETTING: allowed},
                    )
                },
            )
            db.commit()

    def route(self, **values: Any) -> None:
        """Edit the approval route, as a person does."""
        with Session(self.engine) as db:
            route = crud_approval_workflow.get(
                db, id=self.route_id, account_id=str(self.account_id)
            )
            crud_approval_workflow.update(db, db_obj=route, obj_in=values)

    async def answer(self, verdict: str = "approve", text: str = "us-east-1") -> Any:
        """Decide as the person."""
        async with get_async_db_session() as db:
            service = ApprovalService(db, "http://localhost")
            decide = getattr(service, f"{verdict}_request")
            return await decide(
                self.row.id, text, user_id=self.user_id, channel="console"
            )

    def events(self) -> list[tuple[str, str]]:
        """The timeline of the only request."""
        with Session(self.engine) as db:
            return [
                (event.event_type, event.detail)
                for event in db.scalars(
                    select(models.ApprovalEvent)
                    .where(models.ApprovalEvent.approval_request_id == self.row.id)
                    .order_by(models.ApprovalEvent.timestamp)
                )
            ]


@pytest_asyncio.fixture
async def world(
    approval_db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[World]:
    """An account that allows defaults, and a wait that does not sleep."""
    with Session(approval_db_engine) as db:
        account_id = crud_account.create(db, obj_in={"organization_name": "Example"}).id
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account_id,
                "username": f"member-{account_id}",
                "email": "member@example.com",
                "hashed_password": "unused",
                "is_active": True,
            },
        )
        user_id = user.id
        grant_permission(db, user, "decide_approvals")
        route_id = crud_approval_workflow.create(
            db,
            account_id=str(account_id),
            obj_in={
                "approval_type": "standard",
                "name": "Default",
                "is_default": True,
                "approver_user_ids": [user_id],
            },
        ).id
    caller = UserContext(str(user_id), str(account_id), "member", has_tracker=True)
    broadcast = AsyncMock()
    monkeypatch.setattr(
        dynamic_fastmcp_http, "get_current_user_context", lambda: caller
    )
    monkeypatch.setattr(tool_set_access, "get_session_factory", get_session_factory)
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", AsyncMock())
    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", broadcast)
    monkeypatch.setattr(
        "preloop.services.approval_summary.generate_approval_summary",
        AsyncMock(return_value=None),
    )
    server = initialize_mcp_with_tools()
    server.set_user_context_provider(lambda: caller)
    world = World(
        approval_db_engine, account_id, user_id, route_id, caller, server, broadcast
    )
    world.allow(True)
    real_sleep = asyncio.sleep

    async def pass_quickly(seconds: float) -> None:
        world.pass_time(seconds)
        await real_sleep(0)

    monkeypatch.setattr(approval_helper.asyncio, "sleep", pass_quickly)
    monkeypatch.setattr(approval_helper, "_real_sleep", real_sleep, raising=False)
    try:
        yield world
    finally:
        with Session(approval_db_engine) as db:
            crud_account.delete_where_in(db, column="id", values=[account_id])
            db.commit()


@pytest.mark.parametrize("decision", ["approve", "decline"])
async def test_a_default_is_no_bypass_and_no_human_decision(
    world: World, decision: str
) -> None:
    """API clients read neither from it, at a window's end or at a due date."""
    world.route(async_approval_enabled=True)
    await world.ask()
    with Session(world.engine) as db:
        row = db.get(models.ApprovalRequest, world.row.id)
        assert row is not None
        row.timeout_decision = decision
        db.commit()
    async with get_async_db_session() as db:
        done = await ApprovalService(db, "").apply_item_default(world.row.id)
        assert done is not None
        read = ApprovalRequestResponse.model_validate(done)
    assert read.auto_approved_reason == "question_default"
    assert not read.was_bypassed and not read.decided_by_human


def assert_default_applied(row: models.ApprovalRequest) -> None:
    """The stored answer is the default, and no person stands behind it."""
    assert row.status == "approved"
    assert row.approver_comment == "eu-west-1"
    assert row.answered_via == "default"
    assert row.defaulted_at is not None and row.resolved_at is not None
    assert row.auto_approved_reason == "question_default"
    assert not row.responses


async def test_a_waiting_caller_gets_the_default(world: World) -> None:
    """The call returns the option and says that nobody answered."""
    result = await world.ask()
    row = world.row
    assert row.status == "pending" and row.defaulted_at is None
    said = json.loads(result.content[0].text)
    assert said["status"] == "question_open"
    assert "continue with your default_option: eu-west-1" in said["message"]
    assert "can still answer" in row.timeout_approval_notice


async def test_polling_distinguishes_the_wait_from_expiry(world: World) -> None:
    """The agent may continue before a person loses the chance to answer."""
    world.route(async_approval_enabled=True)
    pending = json.loads((await world.ask()).content[0].text)
    row = world.row
    assert pending["status"] == "pending_approval"
    assert "continue with your default_option: eu-west-1" in pending["message"]
    assert "stays open" in pending["message"]
    assert (row.rule_context or {})["mcp_execution"] == "poll"
    assert (row.expires_at - row.requested_at).total_seconds() == 604800

    early = await world.status()
    assert early["status"] == "pending" and early["remaining_seconds"] > 180
    assert "eu-west-1" in early["message"]
    for response in (pending, early):
        assert "get_approval_status" in response["message"]
        assert "Do not finish your turn" not in response["message"]
        assert "Nothing will wake" not in response["message"]
        assert response["poll_interval_seconds"] == 15

    world.pass_time(604801)
    late = await world.status()
    assert_default_applied(world.row)
    assert late["status"] == "approved" and late["default_applied"] is True
    assert late["default_option"] == "eu-west-1"
    assert "Nobody answered in time" in late["message"]
    assert late["approval_outcome"]["auto_approved_reason"] == "question_default"
    assert "nobody" in late["approval_outcome"]["decided_by"].lower()
    assert "Nobody answered in time" in json.dumps(late["tool_result"])
    # It left the list of what waits for a person.
    with Session(world.engine) as db:
        waiting = crud_approval_request.get_multi_by_account(
            db, account_id=str(world.account_id), status="pending"
        )
        assert not list(waiting)


async def test_the_sweep_applies_it_when_the_api_restarted(world: World) -> None:
    """No call and no poll is needed: the deadline is in the database."""
    world.route(async_approval_enabled=True)
    await world.ask()
    assert await resolve_due_timeout_approvals() == 0
    world.pass_time(604801)
    assert await resolve_due_timeout_approvals() >= 1
    assert_default_applied(world.row)
    # Only once.
    first = world.row.defaulted_at
    await resolve_due_timeout_approvals()
    assert world.row.defaulted_at == first
    assert (await world.status())["default_applied"] is True


async def test_a_caller_that_left_finds_a_note(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default applies without its caller, whose open session is told."""
    session_id = uuid4()
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(world.engine) as db:
        db.add(
            models.RuntimeSession(
                id=session_id,
                account_id=world.account_id,
                session_source_type="claude_code",
                session_source_id=f"example:{session_id}",
                runtime_principal_type="claude_code",
                runtime_principal_id="example",
                started_at=now,
                last_activity_at=now,
            )
        )
        db.commit()
    world.caller.runtime_session_id = str(session_id)
    real_sleep = approval_helper._real_sleep  # type: ignore[attr-defined]
    monkeypatch.setattr(approval_helper.asyncio, "sleep", lambda _: real_sleep(0.02))
    call = asyncio.create_task(
        approval_helper.require_approval(
            tool_name="ask_user",
            tool_source="builtin",
            account_id=str(world.account_id),
            arguments={
                "is_question": True,
                "question": ASK["question"],
                "options": ASK["options"],
                "default_option": "eu-west-1",
            },
            workflow_id=str(world.route_id),
            requested_timeout_seconds=180,
            return_comment_on_approve=True,
            question_default=True,
        )
    )
    for _ in range(200):
        await real_sleep(0.02)
        if world.rows:
            break
    await real_sleep(0.1)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert (world.row.rule_context or {}).get("wait_ended_at")
    world.pass_time(604801)
    await resolve_due_timeout_approvals()
    assert_default_applied(world.row)
    with Session(world.engine) as db:
        [note] = db.scalars(
            select(models.AgentControlCommand).where(
                models.AgentControlCommand.account_id == world.account_id
            )
        ).all()
        assert note.runtime_session_id == session_id and note.kind == "note"
        assert "Nobody answered" in note.body and "eu-west-1" in note.body


async def test_an_answer_in_time_wins_over_the_default(world: World) -> None:
    """A decision that holds the row lock at the deadline is not replaced."""
    world.route(async_approval_enabled=True)
    await world.ask()
    request_id = world.row.id
    world.pass_time(604801)
    with Session(world.engine) as db:
        row = crud_approval_request.get_for_update(db, request_id)
        assert row is not None
        row.status, row.approver_comment = "approved", "us-east-1"
        row.answered_via = "console"
        db.flush()
        sweep = asyncio.create_task(resolve_due_timeout_approvals())
        for _ in range(20):
            await approval_helper._real_sleep(0.02)  # type: ignore[attr-defined]
        assert not sweep.done(), "the sweep waits for the lock"
        db.commit()
    await sweep
    row = world.row
    assert (row.approver_comment, row.answered_via) == ("us-east-1", "console")
    assert row.defaulted_at is None


async def test_an_answer_just_before_the_deadline_wins(world: World) -> None:
    """The same through the person's own decision."""
    world.route(async_approval_enabled=True)
    await world.ask()
    world.pass_time(604798)
    await world.answer()
    world.pass_time(10)
    await resolve_due_timeout_approvals()
    assert world.row.approver_comment == "us-east-1"
    assert world.row.defaulted_at is None
    status = await world.status()
    assert "default_applied" not in status
    assert "User answered: us-east-1" in json.dumps(status["tool_result"])


async def test_a_declined_question_never_defaults(world: World) -> None:
    """Declining is an answer."""
    world.route(async_approval_enabled=True)
    await world.ask()
    await world.answer("decline", "Use neither")
    world.pass_time(400)
    await resolve_due_timeout_approvals()
    row = world.row
    assert row.status == "declined" and row.defaulted_at is None
    assert any("before the default was applied" in d for _, d in world.events())


@pytest.mark.parametrize(
    "account,route,allowed",
    [
        (None, {}, False),
        (False, {}, False),
        (True, {}, True),
        (True, {"question_defaults_on_timeout": False}, False),
        (None, {"question_defaults_on_timeout": True}, True),
        (None, {"timeout_decision": "approve"}, True),
        (
            None,
            {"timeout_decision": "approve", "question_defaults_on_timeout": False},
            False,
        ),
    ],
)
async def test_a_person_decides_whether_it_is_allowed(
    world: World, account: bool | None, route: dict[str, Any], allowed: bool
) -> None:
    """Route first, then a route that approves on timeout, then the account."""
    world.allow(account)
    world.route(**route)
    text = (await world.ask()).content[0].text
    row = world.row
    if allowed:
        assert row.status == "pending"
        assert "continue with your default_option" in text
        return
    # The question was asked, and ends as it does without a default.
    assert row.status == "pending" and row.defaulted_at is None
    assert row.expires_at - row.requested_at > timedelta(days=6)
    said = json.loads(text)
    assert said["status"] == "question_open"
    assert "default_option will not be applied" in said["message"]
    assert "Only a person can switch them on" in said["message"]


@pytest.mark.parametrize(
    "route,timeout,reason",
    [
        ({"approvals_required": 2}, 180, "several approvers"),
        ({"approval_mode": "ai_driven"}, 180, None),
        ({"approval_config": {"external_approval_link": True}}, 180, None),
        ({}, 60, "shorter than 120 seconds"),
    ],
)
async def test_some_questions_need_a_person(
    world: World, route: dict[str, Any], timeout: int, reason: str | None
) -> None:
    """Quorum, AI and external routes and short windows keep their rules."""
    world.route(async_approval_enabled=True, **route)
    with Session(world.engine) as db:
        workflow = crud_approval_workflow.get(
            db, id=world.route_id, account_id=str(world.account_id)
        )
        account = crud_account.get(db, id=world.account_id)
        assert question_defaults.refusal(workflow, account=account, seconds=timeout)
    if reason is None:
        return
    said = (await world.ask(timeout_seconds=timeout)).content[0].text
    assert reason in said
    world.pass_time(timeout + 5)
    await resolve_due_timeout_approvals()
    assert world.row.status == "pending" and world.row.defaulted_at is None


async def test_switching_it_off_stops_open_questions(world: World) -> None:
    """The setting is read again when the window ends."""
    world.route(async_approval_enabled=True)
    await world.ask()
    world.allow(False)
    world.pass_time(604801)
    await resolve_due_timeout_approvals()
    assert world.row.status == "expired" and world.row.defaulted_at is None


async def test_the_kill_switch_keeps_the_question(world: World) -> None:
    """Nothing goes ahead while a person has stopped the tools."""
    world.route(async_approval_enabled=True)
    await world.ask()
    with Session(world.engine) as db:
        db.add(
            models.AccountHalt(
                account_id=world.account_id,
                scope="tools",
                is_active=True,
                activated_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )
        db.commit()
    world.pass_time(604801)
    await resolve_due_timeout_approvals()
    assert world.row.status == "pending" and world.row.defaulted_at is None


@pytest.mark.parametrize(
    "arguments,problem",
    [
        ({"default_option": "ap-south-1"}, "must be one of the options"),
        (
            {
                "options": [],
                "input_schema": {
                    "type": "object",
                    "properties": {"region": {"type": "string"}},
                },
            },
            "cannot fill a form",
        ),
    ],
)
async def test_a_default_that_cannot_answer_is_refused(
    world: World, arguments: dict[str, Any], problem: str
) -> None:
    """The agent can fix it, so nobody is asked."""
    assert problem in (await world.ask(**arguments)).content[0].text
    assert not world.rows


async def test_one_question_with_a_tool_set_a_pin_and_a_default(world: World) -> None:
    """The rule in front of ask_user is neither asked nor defaulted."""
    with Session(world.engine) as db:
        crud_tool_configuration.create(
            db,
            config_in=schemas.ToolConfigurationCreate(
                account_id=str(world.account_id),
                tool_source="builtin",
                tool_name="ask_user",
                approval_workflow_id=world.route_id,
                is_enabled=True,
            ),
        )
        tool_sets.save(
            db,
            world.account_id,
            world.user_id,
            None,
            name="Support",
            slug="support",
            enabled=True,
            description="",
            include_builtins=True,
            members=set(),
            rules={(None, "ask_user"): "require_approval"},
        )
        world.caller.tool_set_slug = "support"
        world.caller.tool_surface = tool_sets.resolve(
            db, world.account_id, None, "support"
        )
    result = await world.ask()
    assert "continue with your default_option" in result.content[0].text
    assert world.row.status == "pending"
    assert (world.row.rule_context or {})["tool_set"] == "Support"


async def test_a_default_never_approves_a_call(world: World) -> None:
    """Only Preloop's own question can end with a default."""
    result = await world.call(
        "request_approval",
        operation="Delete",
        context="Example",
        reasoning="Old",
        default_option="yes",
    )
    assert result.isError or "default_option" in result.content[0].text
    async with get_async_db_session() as db:
        route = await db.get(models.ApprovalWorkflow, world.route_id)
        foreign = await ApprovalService(db, "http://localhost").create_approval_request(
            account_id=str(world.account_id),
            tool_configuration_id=None,
            approval_workflow_id=world.route_id,
            timeout_workflow=route,
            tool_name="ask_user",
            tool_args={"question": "Ship?", "default_option": "yes"},
            rule_context={"tool_source": "mcp", "default_on_timeout": True},
            timeout_seconds=180,
        )
        assert foreign.timeout_decision == "decline"
        assert question_defaults.refused(foreign) == "route"


async def test_a_later_answer_overrules_the_default(world: World) -> None:
    """It is recorded, it reaches the next poll, and the default stays on record."""
    world.route(async_approval_enabled=True)
    await world.ask()
    world.pass_time(604801)
    await world.status()
    await world.answer()
    row = world.row
    assert (row.status, row.approver_comment) == ("approved", "us-east-1")
    assert row.answered_via == "console" and row.auto_approved_reason is None
    assert row.defaulted_at is not None
    kinds = [kind for kind, _ in world.events()]
    assert "default_overruled" in kinds
    status = await world.status()
    assert status["default_overruled"] is True and "default_applied" not in status
    assert "stays done" in status["message"]
    assert "User answered: us-east-1" in json.dumps(status["tool_result"])

    from preloop.services import continuation

    words = continuation.approval_words(
        row, user=None, approved=True, comment="us-east-1", granted=False
    )
    assert "eu-west-1" in words.reply and "overrules it" in words.reply
    assert not continuation.caller_waits(row, False, datetime.now(UTC))


async def test_a_late_answer_is_not_lost(world: World) -> None:
    """A click after the deadline, before any sweep, overrules the default."""
    world.route(async_approval_enabled=True)
    await world.ask()
    world.pass_time(604801)
    await world.answer("decline", "Use neither")
    row = world.row
    assert row.status == "declined" and row.approver_comment == "Use neither"
    assert row.defaulted_at is not None and row.answered_via == "console"
    details = [detail for _, detail in world.events()]
    assert details.index("No answer, default applied") < next(
        i for i, d in enumerate(details) if d.startswith("Overruled the default")
    )


async def test_asking_again_does_not_move_the_deadline(world: World) -> None:
    """The deadline that people were told stays."""
    world.route(async_approval_enabled=True)
    world.caller.api_key_id = None
    await world.ask()
    first = world.row.expires_at
    with Session(world.engine) as db:
        agent = models.ManagedAgent(
            id=uuid4(),
            account_id=world.account_id,
            agent_kind="claude_code",
            session_source_type="claude_code",
            session_source_id="example",
            display_name="Example agent",
            lifecycle_updated_at=first,
            last_seen_at=first,
        )
        db.add(agent)
        db.flush()
        row = db.get(models.ApprovalRequest, world.row.id)
        assert row is not None
        row.managed_agent_id = agent.id
        agent_id = agent.id
        db.commit()
    from preloop.models.crud.approval_request import QUESTION_DIGEST, ask_again

    async with get_async_db_session() as adb:
        again = await ask_again(
            adb,
            account_id=world.account_id,
            managed_agent_id=agent_id,
            api_key_id=None,
            digest=(world.row.rule_context or {})[QUESTION_DIGEST],
            until=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=7),
        )
    assert again is not None and world.row.expires_at == first


async def test_notices_name_the_deadline_and_the_default(world: World) -> None:
    """One sentence for every surface, before the default applies."""
    world.route(async_approval_enabled=True)
    await world.ask()
    row = world.row
    notice = row.timeout_approval_notice
    assert notice == (
        f"If you do not answer by {row.expires_at:%H:%M} UTC, "
        "the agent may go ahead with: eu-west-1"
    ) or f"{row.expires_at:%Y-%m-%d %H:%M} UTC" in str(notice)


@pytest.mark.parametrize("channel", ["slack", "mattermost", "teams", "webhook"])
async def test_chat_messages_say_it_before_it_happens(
    world: World, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    """The deadline and the option, and no markup from the agent's option."""
    from preloop.services.event_webhooks import approval_shim, outbox

    world.route(async_approval_enabled=True)
    option = "*eu* [west](https://example.com)"
    await world.ask(options=[option, "us-east-1"], default_option=option)
    monkeypatch.setattr(
        approval_shim,
        "resolve_webhook_target",
        lambda _: (channel, "https://chat.example.com/hook"),
    )
    monkeypatch.setattr(
        approval_shim, "sync_shim_endpoint_async", AsyncMock(return_value=object())
    )
    queue = AsyncMock(return_value=SimpleNamespace(skipped_queue_full=False))
    monkeypatch.setattr(outbox, "enqueue_raw_delivery_async", queue)
    async with get_async_db_session() as db:
        service = ApprovalService(db, "https://preloop.example.com")
        row = await service.get_approval_request(world.row.id)
        assert row is not None
        assert await service.post_webhook_notification(row, row.approval_workflow)
    message = queue.await_args.kwargs["payload"]
    if channel == "webhook":
        assert message["tool_args"]["default_option"] == option
        return
    said = json.dumps(message, ensure_ascii=False)
    assert "If you do not answer by" in said and "the agent may go ahead with:" in said
    after = said.split("go ahead with:")[1][:60]
    if channel == "slack":
        assert "mrkdwn_in" not in said and f"{option}" in after
    else:
        assert "[west](" not in after


async def test_email_and_push_say_it_before_it_happens(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same sentence in the mail, its HTML and the notification."""
    from preloop.services.push_notifications.notification_payloads import (
        NotificationPayloadBuilder,
    )
    from preloop.utils import email

    world.route(async_approval_enabled=True)
    await world.ask(options=["<b>eu</b>", "us"], default_option="<b>eu</b>")
    notice = world.row.timeout_approval_notice
    assert notice and "the agent may go ahead with: <b>eu</b>" in notice
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(email, "send_email", lambda *parts: sent.append(parts))
    monkeypatch.setattr(email, "is_email_configured", lambda: True, raising=False)
    await email.send_approval_request_email(
        user_email="member@example.com",
        tool_name="ask_user",
        tool_args=world.row.tool_args,
        approval_url="https://preloop.example.com/console/approval/1",
        summary=ASK["question"],
        timeout_notice=notice,
    )
    [(_, _, text, body)] = sent
    assert notice in text
    assert "go ahead with: &lt;b&gt;eu&lt;/b&gt;" in body
    payload = NotificationPayloadBuilder.new_approval_request(
        request_id=str(world.row.id),
        tool_name="ask_user",
        tool_args=world.row.tool_args,
        summary=ASK["question"],
        timeout_notice=notice,
    )
    assert notice in json.dumps(payload, ensure_ascii=False)


async def test_a_parked_run_continues_with_the_default(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep releases the run, and its prompt does not name a person."""
    from preloop.services import approval_park

    released = AsyncMock(return_value=[])
    monkeypatch.setattr(approval_park, "resume_parked_executions", released)
    world.route(async_approval_enabled=True)
    await world.ask()
    world.pass_time(604801)
    await resolve_due_timeout_approvals()
    released.assert_any_await(world.row.id)
    async with get_async_db_session() as db:
        row = await ApprovalService(db, "").get_approval_request(world.row.id)
        assert row is not None
        answer = approval_park.answer_from_request(row)
    prompt = approval_park.answers_prompt_block(answer)
    assert "Nobody answered within the window" in prompt
    assert "eu-west-1" in prompt
    assert "by the human" not in prompt and "Human answer" not in prompt

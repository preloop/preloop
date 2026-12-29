"""A person corrects a call that the agent runs itself.

The hook endpoint and the permission prompt with the real rules, approval
service and database. No agent is started: the tests are the hook.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_permission
from preloop.models import models
from preloop.services import approval_edit, session_grant
from preloop.services.approval_edit import EditRefusedError
from preloop.services.permission_prompt import evaluate_permission_prompt
from tests.corrected_calls import Shop, shop_fixture  # noqa: F401

pytestmark = pytest.mark.asyncio

COMMAND = {"command": "rm -rf build", "description": "Clean", "timeout": 60}


class Hook:
    """One agent's permission hook."""

    def __init__(self, shop: Shop, session_id: UUID) -> None:
        self.shop = shop
        self.session_id = session_id

    def check(
        self,
        tool_input: dict[str, Any] | None = None,
        *,
        updates: bool = True,
        **values: Any,
    ) -> asyncio.Task[agent_permission.AgentPermissionCheckResponse]:
        """Ask whether the call may run."""
        fields: dict[str, Any] = {
            "tool_name": "Bash",
            "tool_input": dict(COMMAND if tool_input is None else tool_input),
            "source": "claude_code",
            "cwd": "/work/example",
            "evaluation_phase": "pre_tool_use",
            "hook_event_name": "PreToolUse",
            "accepts_updated_input": updates,
            **values,
        }
        return asyncio.create_task(
            agent_permission._agent_permission_check(
                agent_permission.AgentPermissionCheckRequest(**fields),
                "Bearer example",
            )
        )

    async def held(self, *args: Any, **values: Any) -> tuple[Any, UUID]:
        """Ask, and wait until a person can decide."""
        task = self.check(*args, **values)
        opened = asyncio.create_task(self.shop.opened.get())
        await asyncio.wait({task, opened}, timeout=15, return_when="FIRST_COMPLETED")
        assert opened.done(), task.result()
        return task, opened.result()

    def grant(self, request_id: UUID) -> None:
        """Let the call run once, as after a session that had ended."""
        with Session(self.shop.engine) as db:
            row = db.get(models.ApprovalRequest, request_id)
            assert session_grant.mint(db, row) is not None


@pytest.fixture
def hook(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Iterator[Hook]:
    """The hook of an onboarded agent, with a rule that holds every Bash call."""
    config_id, session_id = uuid4(), uuid4()
    with Session(shop.engine) as db:
        db.add(
            models.ToolConfiguration(
                id=config_id,
                account_id=shop.account_id,
                tool_name="Bash",
                tool_source="agent",
                approval_workflow_id=shop.workflow_id,
                is_enabled=True,
            )
        )
        db.add(
            models.RuntimeSession(
                id=session_id,
                account_id=shop.account_id,
                session_source_type="custom",
                session_source_id="example-session",
                started_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        db.commit()
    shop.config_id = config_id
    shop.rule(
        "require_approval", None, priority=100, approval_workflow_id=shop.workflow_id
    )
    identity = agent_permission.PermissionIdentity(
        account_id=str(shop.account_id),
        user_id=shop.people[0],
        managed_agent_id=shop.agent_id,
        runtime_session_id=session_id,
        managed_agent_name="Example agent",
        api_key_id=None,
        flow_execution_id=None,
        flow_id=None,
    )
    monkeypatch.setattr(
        agent_permission,
        "_resolve_permission_identity",
        lambda *_args, **_kwargs: identity,
    )
    yield Hook(shop, session_id)


async def test_the_hook_gets_the_complete_corrected_input(
    shop: Shop,
    hook: Hook,
) -> None:
    """Every argument is in the answer, and none of Preloop's own."""
    waiting, request_id = await hook.held()
    await shop.correct(request_id, command="rm -rf build/cache")
    answer = await asyncio.wait_for(waiting, 15)
    assert answer.decision == "allow"
    assert answer.updated_input == {**COMMAND, "command": "rm -rf build/cache"}
    assert "command is now" in (answer.argument_changes_note or "")
    assert answer.approval_outcome is not None
    assert answer.approval_outcome.changed_arguments[0].name == "command"


async def test_an_unchanged_call_has_no_new_input(shop: Shop, hook: Hook) -> None:
    """An ordinary approval reads as before."""
    waiting, request_id = await hook.held()
    await shop.decide(request_id, arguments_version=0)
    answer = await asyncio.wait_for(waiting, 15)
    assert answer.decision == "allow"
    assert "updated_input" not in answer.model_dump()


async def test_the_tools_own_directory_keeps_its_name(
    shop: Shop,
    hook: Hook,
) -> None:
    """A tool argument named cwd is not the directory of the session."""
    waiting, request_id = await hook.held({**COMMAND, "cwd": "/work/other"})
    with pytest.raises(EditRefusedError):
        await shop.correct(request_id, cwd="/etc")
    await shop.correct(request_id, tool_cwd="/work/third")
    answer = await asyncio.wait_for(waiting, 15)
    assert answer.updated_input == {**COMMAND, "cwd": "/work/third"}


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"updates": False}, approval_edit.HOOK_CANNOT),
        ({"tool_name": "ExitPlanMode"}, approval_edit.FIXED_TOOL),
    ],
)
async def test_a_hook_that_cannot_replace_input_offers_no_edit(
    shop: Shop,
    hook: Hook,
    values: dict[str, Any],
    reason: str,
) -> None:
    """The person reads why, and the API refuses."""
    if "tool_name" in values:
        values = {
            **values,
            "evaluation_phase": "permission_request",
            "hook_event_name": "PermissionRequest",
        }
    waiting, request_id = await hook.held(**values)
    assert shop.row(request_id).edit_refusal == reason
    with pytest.raises(EditRefusedError):
        await shop.correct(request_id, command="true")
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


@pytest.mark.parametrize(
    "values",
    [
        {"timeout": "60"},
        {"timeout": True},
        {"command": ["rm"]},
        {"command": {"a": 1}},
        {"command": None},
        {"extra": "x"},
        {"cwd": "/etc"},
        {"_preloop_source": "x"},
        {"command": "a\x00b"},
    ],
)
async def test_native_values_keep_their_type_and_fields(
    shop: Shop,
    hook: Hook,
    values: dict[str, Any],
) -> None:
    """Without a definition, the call the agent sent is the definition."""
    waiting, request_id = await hook.held()
    with pytest.raises(EditRefusedError):
        await shop.correct(request_id, **values)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    assert not shop.row(request_id).argument_edits


async def test_a_denied_command_is_refused_and_the_rule_is_named(
    shop: Shop,
    hook: Hook,
) -> None:
    """The rules judge the corrected command of this agent."""
    shop.rule(
        "deny", "args.command.contains('/etc')", priority=1, description="Not in /etc"
    )
    waiting, request_id = await hook.held()
    with pytest.raises(EditRefusedError, match="Not in /etc"):
        await shop.correct(request_id, command="rm -rf /etc")
    await shop.correct(request_id, command="ls")
    assert (await asyncio.wait_for(waiting, 15)).updated_input["command"] == "ls"


async def test_a_rule_that_changed_meanwhile_denies(shop: Shop, hook: Hook) -> None:
    """The corrected call is judged once more when the hook takes it."""
    waiting, request_id = await hook.held()
    await shop.correct(request_id, command="ls /tmp")
    shop.rule("deny", "args.command == 'ls /tmp'", priority=1)
    answer = await asyncio.wait_for(waiting, 15)
    assert answer.decision == "deny" and answer.updated_input is None


async def test_a_late_repeat_gets_the_corrected_input_once(
    shop: Shop,
    hook: Hook,
) -> None:
    """The agent repeats its original call after the hook had gone."""
    waiting, request_id = await hook.held()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await shop.correct(request_id, command="ls")
    hook.grant(request_id)
    first = await asyncio.wait_for(hook.check(), 15)
    assert first.decision == "allow"
    assert first.updated_input == {**COMMAND, "command": "ls"}
    again, second = await hook.held()
    assert second != request_id
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)


async def test_a_repeat_through_an_older_hook_is_denied(
    shop: Shop,
    hook: Hook,
) -> None:
    """It would run the original input, which nobody approved."""
    waiting, request_id = await hook.held()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await shop.correct(request_id, command="ls")
    hook.grant(request_id)
    answer = await asyncio.wait_for(hook.check(updates=False), 15)
    assert answer.decision == "deny" and answer.updated_input is None


@pytest.mark.parametrize("updates", [True, False])
async def test_a_decision_that_beats_the_deadline(
    shop: Shop,
    hook: Hook,
    updates: bool,
) -> None:
    """The hook gave up and learns about the correction from the expiry."""
    waiting, request_id = await hook.held()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await shop.correct(request_id, command="ls")
    answer = await agent_permission.expire_approval_by_hook(
        request_id,
        agent_permission.ApprovalExpireRequest(accepts_updated_input=updates),
        "Bearer example",
    )
    if updates:
        assert answer.status == "approved"
        assert answer.updated_input == {**COMMAND, "command": "ls"}
    else:
        assert answer.status == "declined" and answer.updated_input is None


async def test_the_permission_prompt_gets_the_corrected_input(
    shop: Shop,
    hook: Hook,
) -> None:
    """Claude Code's prompt tool runs what is in updatedInput."""

    def ask() -> asyncio.Task[dict[str, Any]]:
        return asyncio.create_task(
            evaluate_permission_prompt(
                base_url="https://example.com",
                account_id=str(shop.account_id),
                user_id=shop.people[0],
                managed_agent_id=shop.agent_id,
                runtime_session_id=hook.session_id,
                managed_agent_name="Example agent",
                source="claude_code",
                tool_name="Bash",
                tool_input=dict(COMMAND),
                wait_seconds=5,
            )
        )

    waiting = ask()
    request_id = await asyncio.wait_for(shop.opened.get(), 15)
    await shop.correct(request_id, command="ls")
    answer = await asyncio.wait_for(waiting, 15)
    assert answer == {
        "behavior": "allow",
        "updatedInput": {**COMMAND, "command": "ls"},
    }
    # Decided between two attempts: the next one collects it, once.
    waiting = ask()
    request_id = await asyncio.wait_for(shop.opened.get(), 15)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await shop.correct(request_id, command="pwd")
    answer = await asyncio.wait_for(ask(), 15)
    assert answer["updatedInput"]["command"] == "pwd"
    waiting = ask()
    assert await asyncio.wait_for(shop.opened.get(), 15) != request_id
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)

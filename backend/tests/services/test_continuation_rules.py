"""The rules a decision cannot get around: grants, consent, machine, account.

A decision can now make a call run or a session start. These tests pin what
limits that, on a real database: a late approval allows one exact call, a
person starts a session only where they already may, a worker continues only
on its own machine, and nothing crosses an account.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_request, session_supervision
from preloop.services import continuation, session_grant
from preloop.services.agent_control_dispatch import (
    ended_subagent_refused,
    resolve_session_control_mode,
    resumable_worker,
)
from preloop.services.agent_permission_service import (
    _spend_late_grant,
    request_agent_permission,
)
from preloop.services.approval_workflow_service import DEFAULT_APPROVAL_TYPE
from preloop.services.native_flow_park import command_fingerprint
from preloop.utils.approval_origin import SESSION_GRANT_MARKER

SVC = "preloop.services.agent_permission_service"
CALL = {"command": "git push origin main"}


def utcnow() -> datetime:
    """Naive UTC, as the models store it."""
    return datetime.now(UTC).replace(tzinfo=None)


def agent(db: Session, user: models.User, **values: Any) -> models.ManagedAgent:
    """A Claude Code agent enrolled on ``example-host`` with a connected sidecar."""
    from preloop.models.crud import crud_managed_agent_enrollment

    connection = uuid.uuid4()
    fields: dict[str, Any] = {
        "owner_user_id": user.id,
        "agent_kind": "claude_code",
        "session_source_type": "claude_code",
        "session_source_id": f"example-{uuid.uuid4().hex[:8]}",
        "display_name": "Example agent",
        "enrollment_hostname": "example-host",
        "lifecycle_updated_at": utcnow(),
        "last_seen_at": utcnow(),
        "control_connection_id": connection,
        "control_last_heartbeat_at": datetime.now(UTC),
        **values,
    }
    row = models.ManagedAgent(account_id=user.account_id, **fields)
    db.add(row)
    db.flush()
    crud_managed_agent_enrollment.create_for_agent(
        db,
        account_id=row.account_id,
        agent_id=row.id,
        created_by_user_id=user.id,
        enrollment_type="runtime_plugin_control",
        adapter_key="claude_code",
        validation_result={
            "control_channel_configured": True,
            "talk_connection_id": str(connection),
            "talk_capabilities": {"followup_prompts": True, "start_directory": True},
        },
        commit=False,
    )
    return row


def session(
    db: Session, owner: models.ManagedAgent, **values: Any
) -> models.RuntimeSession:
    """An ended session of the agent with its own native id and directory."""
    fields: dict[str, Any] = {
        "session_source_type": "claude_code",
        "session_source_id": f"{owner.session_source_id}:native-{uuid.uuid4().hex[:8]}",
        "runtime_principal_type": "claude_code",
        "runtime_principal_id": owner.session_source_id,
        "start_directory": "/work/example",
        "started_at": utcnow(),
        "last_activity_at": utcnow(),
        "ended_at": utcnow(),
        "control_owned": True,
        **values,
    }
    row = models.RuntimeSession(account_id=owner.account_id, **fields)
    db.add(row)
    db.flush()
    return row


def spawn(
    db: Session, worker: models.RuntimeSession, **values: Any
) -> models.SessionSpawn:
    """The finalized invocation of a worker that ran on ``example-host``."""
    fields: dict[str, Any] = {
        "alias": "docs",
        "task": "Refresh the docs",
        "host": "example-host.example.com",
        "claimed_at": utcnow(),
        "exited_at": utcnow(),
        "finalized_at": utcnow(),
        "exit_code": 0,
        **values,
    }
    row = models.SessionSpawn(
        account_id=worker.account_id,
        runtime_session_id=worker.id,
        parent_session_id=worker.parent_session_id,
        ticket_hash=uuid.uuid4().hex,
        ticket_expires_at=utcnow(),
        **fields,
    )
    db.add(row)
    db.flush()
    return row


def approval(
    db: Session,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
    *,
    status: str = "approved",
    tool_input: dict[str, Any] | None = None,
    resolved: timedelta = timedelta(0),
    **values: Any,
) -> models.ApprovalRequest:
    """A hook-recorded approval of one native call of ``asker``."""
    from preloop.models.crud import crud_approval_workflow
    from preloop.models.models.tool_configuration import ToolConfiguration
    from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate

    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(
            name=f"Calls {uuid.uuid4().hex[:6]}", approval_type="manual"
        ),
        account_id=str(asker.account_id),
    )
    db.flush()
    config = ToolConfiguration(
        tool_name=f"Bash-{uuid.uuid4().hex[:6]}",
        tool_source="agent",
        account_id=asker.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    call = CALL if tool_input is None else tool_input
    fields: dict[str, Any] = {
        "tool_args": {
            **call,
            SESSION_GRANT_MARKER: session_grant.grant_marker("Bash", call),
        },
        "resolved_at": (datetime.now(UTC) - resolved).replace(tzinfo=None)
        if status != "pending"
        else None,
        "managed_agent_id": owner.id,
        "runtime_session_id": asker.id,
        **values,
    }
    row = models.ApprovalRequest(
        account_id=asker.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        tool_name="Bash",
        status=status,
        requested_at=datetime.now(UTC),
        approval_token=f"late-{uuid.uuid4()}",
        **fields,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def owner(db_session: Session, test_user: models.User) -> models.ManagedAgent:
    """The agent of the signed-in person."""
    return agent(db_session, test_user)


@pytest.fixture
def asker(db_session: Session, owner: models.ManagedAgent) -> models.RuntimeSession:
    """The ended session that made the call."""
    return session(db_session, owner)


def spend(
    db: Session,
    row: models.ApprovalRequest,
    *,
    tool_input: dict[str, Any] | None = None,
    **changed: Any,
) -> str | None:
    """Try to spend a grant as the hook would for the call made now."""
    fields: dict[str, Any] = {
        "account_id": row.account_id,
        "managed_agent_id": row.managed_agent_id,
        "runtime_session_id": row.runtime_session_id,
        "tool_name": "Bash",
        "tool_input": CALL if tool_input is None else tool_input,
        **changed,
    }
    return session_grant.spend_in(db, commit=False, **fields)


# --- A late approval allows only the exact call that was shown ---------------


def test_a_late_approval_allows_the_exact_call_once(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """Same tool, arguments, agent and session: allowed, and only once."""
    row = approval(db_session, asker, owner)
    until = session_grant.mint(db_session, row, commit=False)
    assert until is not None
    assert until - datetime.now(UTC) <= timedelta(hours=1)
    assert until - datetime.now(UTC) > timedelta(minutes=59)
    assert spend(db_session, row) == str(row.id)
    assert spend(db_session, row) is None, "a second use asks again"
    db_session.refresh(row)
    assert row.tool_result["native_grant"]["execution_id"] == f"session:{asker.id}"
    assert session_grant.granted_until(row) == until


def test_changed_arguments_ask_again(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """One changed character is another call. The grant stays for the real one."""
    row = approval(db_session, asker, owner)
    session_grant.mint(db_session, row, commit=False)
    assert spend(db_session, row, tool_input={"command": "git push origin dev"}) is None
    assert spend(db_session, row, tool_input={**CALL, "timeout": 5}) is None
    assert spend(db_session, row, tool_name="Write") is None
    # The working directory and Preloop's own stamps are context, not the call.
    assert spend(db_session, row, tool_input={**CALL, "cwd": "/elsewhere"}) == str(
        row.id
    )


def test_the_grant_ends_after_an_hour(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """Counted from the decision."""
    old = approval(db_session, asker, owner, resolved=timedelta(minutes=61))
    session_grant.mint(db_session, old, commit=False)
    assert spend(db_session, old) is None
    fresh = approval(db_session, asker, owner, resolved=timedelta(minutes=59))
    session_grant.mint(db_session, fresh, commit=False)
    assert spend(db_session, fresh) == str(fresh.id)


def test_another_session_or_agent_cannot_use_the_grant(
    db_session: Session,
    test_user: models.User,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
) -> None:
    """Not a sibling session of the same agent, and not another agent."""
    row = approval(db_session, asker, owner)
    session_grant.mint(db_session, row, commit=False)
    sibling = session(db_session, owner)
    other_agent = agent(db_session, test_user)
    assert spend(db_session, row, runtime_session_id=sibling.id) is None
    assert spend(db_session, row, managed_agent_id=other_agent.id) is None
    assert spend(db_session, row, runtime_session_id=None) is None
    assert spend(db_session, row) == str(row.id)


def test_another_account_cannot_use_the_grant(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """The account is part of every statement that reads or spends a grant."""
    row = approval(db_session, asker, owner)
    session_grant.mint(db_session, row, commit=False)
    assert spend(db_session, row, account_id=uuid.uuid4()) is None
    assert not crud_approval_request.consume_native_grant(
        db_session,
        request_id=row.id,
        account_id=uuid.uuid4(),
        marker_key=SESSION_GRANT_MARKER,
        fingerprint=command_fingerprint("Bash", CALL),
        execution_id="x",
        commit=False,
    )
    assert spend(db_session, row) == str(row.id)


def test_an_approval_is_no_grant_until_it_is_made_one(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """An approval that a waiting hook can still take must not also be spent."""
    row = approval(db_session, asker, owner)
    assert spend(db_session, row) is None


@pytest.mark.parametrize("status", ["pending", "declined", "expired", "cancelled"])
def test_only_an_approval_becomes_a_grant(
    db_session: Session,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
    status: str,
) -> None:
    """A decline, an expiry and a dismissal (cancelled) allow nothing."""
    row = approval(db_session, asker, owner, status=status)
    assert session_grant.mint(db_session, row, commit=False) is None
    assert spend(db_session, row) is None


def test_the_call_that_waited_uses_up_the_approval(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """Whichever comes first, the hook or the grant, the call runs once."""
    taken = approval(db_session, asker, owner)
    assert crud_approval_request.mark_used_by_waiting_call(
        db_session,
        request_id=taken.id,
        account_id=taken.account_id,
        marker_key=SESSION_GRANT_MARKER,
        commit=False,
    )
    db_session.refresh(taken)
    assert session_grant.mint(db_session, taken, commit=False) is None
    assert spend(db_session, taken) is None

    granted = approval(db_session, asker, owner)
    assert session_grant.mint(db_session, granted, commit=False) is not None
    assert crud_approval_request.mark_used_by_waiting_call(
        db_session,
        request_id=granted.id,
        account_id=granted.account_id,
        marker_key=SESSION_GRANT_MARKER,
        commit=False,
    )
    assert spend(db_session, granted) is None


def test_a_request_without_a_session_or_marker_is_never_a_grant(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """A flow run keeps its own grant; a call without a session has none."""
    row = approval(db_session, asker, owner)
    row.tool_args = dict(CALL)
    db_session.flush()
    assert not session_grant.is_session_call(row)
    assert session_grant.mint(db_session, row, commit=False) is None
    loose = approval(db_session, asker, owner, runtime_session_id=None)
    assert session_grant.mint(db_session, loose, commit=False) is None


# --- The hook: what wins over a grant ---------------------------------------


@pytest.mark.asyncio
async def test_an_emergency_stop_wins_over_the_grant() -> None:
    """While tools are halted the grant is not even looked up."""
    with (
        patch(
            "preloop.services.kill_switch.tools_halted_async",
            new=AsyncMock(return_value=True),
        ),
        patch.object(session_grant, "spend") as spent,
    ):
        granted = await _spend_late_grant(
            AsyncMock(),
            account_id=str(uuid.uuid4()),
            managed_agent_id=uuid.uuid4(),
            runtime_session_id=uuid.uuid4(),
            tool_name="Bash",
            tool_input=CALL,
        )
    assert granted is None
    spent.assert_not_called()


@pytest.mark.asyncio
async def test_an_unreadable_halt_state_does_not_honour_a_grant() -> None:
    """A grant is never honoured on a guess."""
    with (
        patch(
            "preloop.services.kill_switch.tools_halted_async",
            new=AsyncMock(side_effect=RuntimeError("database is down")),
        ),
        patch.object(session_grant, "spend") as spent,
    ):
        granted = await _spend_late_grant(
            AsyncMock(),
            account_id=str(uuid.uuid4()),
            managed_agent_id=uuid.uuid4(),
            runtime_session_id=uuid.uuid4(),
            tool_name="Bash",
            tool_input=CALL,
        )
    assert granted is None
    spent.assert_not_called()


def _hook_kwargs(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = dict(
        base_url="http://localhost",
        account_id=str(uuid.uuid4()),
        user_id=uuid.uuid4(),
        managed_agent_id=uuid.uuid4(),
        runtime_session_id=uuid.uuid4(),
        managed_agent_name="Claude Code",
        source="claude_code",
        tool_name="Bash",
        tool_input=dict(CALL),
        agent_reasoning=None,
        client_decision=None,
    )
    values.update(overrides)
    return values


class _Hook:
    """Patch the collaborators of the hook's require-approval path."""

    def __init__(self, rule: tuple[Any, ...] | None, *, granted: str | None) -> None:
        self.rule = rule
        self.granted = granted
        self.account_id = str(uuid.uuid4())
        self.service = AsyncMock()
        self.approval = MagicMock(
            id=uuid.uuid4(), status="approved", approver_comment=None
        )
        self.service.create_and_notify = AsyncMock(return_value=self.approval)

    def __enter__(self) -> "_Hook":
        workflow = models.ApprovalWorkflow(
            id=uuid.uuid4(),
            account_id=self.account_id,
            name="Synthetic route",
            approval_type=DEFAULT_APPROVAL_TYPE,
            is_default=True,
            timeout_seconds=300,
        )
        account = MagicMock(meta_data={})
        setting = MagicMock()
        setting.first.return_value = (None, None)
        both = MagicMock()
        both.first.return_value = (account, None)
        pin = MagicMock()
        pin.scalars.return_value.first.return_value = None
        default = MagicMock()
        default.scalars.return_value.first.return_value = workflow
        db = AsyncMock()
        db.execute = AsyncMock(side_effect=[setting, both, pin, default])
        config = MagicMock(id=uuid.uuid4(), is_enabled=True)
        self.spend = AsyncMock(return_value=self.granted)
        self._patches = [
            patch(f"{SVC}.get_async_db_session"),
            patch("preloop.services.approval_service.ApprovalService"),
            patch(
                "preloop.models.crud.tool_configuration."
                "get_tool_config_by_name_and_source_async",
                new=AsyncMock(return_value=config),
            ),
            patch(
                f"{SVC}.apply_native_access_rules",
                new=AsyncMock(return_value=self.rule),
            ),
            patch(f"{SVC}._spend_late_grant", new=self.spend),
            patch(f"{SVC}.native_delivery_warning", return_value=None),
        ]
        started = [item.start() for item in self._patches]
        started[0].return_value.__aenter__.return_value = db
        started[1].return_value = self.service
        return self

    def __exit__(self, *error: object) -> None:
        for item in reversed(self._patches):
            item.stop()


REQUIRE = ("require_approval", "Pushes need a person", None, None)


@pytest.mark.asyncio
async def test_the_hook_spends_a_grant_instead_of_asking_again() -> None:
    """The repeated call passes once and raises no second approval."""
    request_id = str(uuid.uuid4())
    with _Hook(REQUIRE, granted=request_id) as hook:
        kwargs = _hook_kwargs(account_id=hook.account_id)
        decision, reason, used, timed_out = await request_agent_permission(**kwargs)
    assert (decision, used, timed_out) == ("allow", request_id, False)
    assert "allowed once" in reason
    hook.service.create_and_notify.assert_not_awaited()
    asked = hook.spend.await_args.kwargs
    assert asked["managed_agent_id"] == kwargs["managed_agent_id"]
    assert asked["runtime_session_id"] == kwargs["runtime_session_id"]
    assert (asked["tool_name"], asked["tool_input"]) == ("Bash", CALL)


@pytest.mark.asyncio
async def test_a_rule_that_now_denies_wins_over_the_grant() -> None:
    """Rules are applied first; a deny returns before any grant is read."""
    with _Hook(("deny", "Pushes are blocked", None, None), granted="unused") as hook:
        decision, reason, used, _ = await request_agent_permission(
            **_hook_kwargs(account_id=hook.account_id)
        )
    assert (decision, reason, used) == ("deny", "Pushes are blocked", None)
    hook.spend.assert_not_awaited()
    hook.service.create_and_notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_without_a_grant_the_call_asks_and_carries_its_fingerprint() -> None:
    """The fingerprint is stamped by the server when the request is made."""
    with _Hook(REQUIRE, granted=None) as hook:
        kwargs = _hook_kwargs(account_id=hook.account_id)
        decision, *_ = await request_agent_permission(**kwargs)
    assert decision == "allow"  # the synthetic approval is already approved
    created = hook.service.create_and_notify.await_args.kwargs
    assert created["server_args"][SESSION_GRANT_MARKER] == {
        "fingerprint": command_fingerprint("Bash", CALL)
    }
    assert created["runtime_session_id"] == kwargs["runtime_session_id"]


@pytest.mark.asyncio
async def test_a_flow_run_never_reads_a_session_grant() -> None:
    """A run keeps the grant of its park; the session path is not taken."""
    from preloop.services import native_flow_park

    with (
        _Hook(REQUIRE, granted="unused") as hook,
        patch.object(native_flow_park, "pending_park_reason", return_value=None),
        patch.object(native_flow_park, "consume_grant", return_value=None),
        patch.object(
            native_flow_park, "resolve_window", return_value=MagicMock(seconds=600)
        ),
        patch.object(native_flow_park, "park", return_value=True),
    ):
        hook.approval.status = "pending"
        hook.approval.expires_at = datetime.now(UTC) + timedelta(minutes=10)
        decision, *_ = await request_agent_permission(
            **_hook_kwargs(
                account_id=hook.account_id,
                flow_id=uuid.uuid4(),
                flow_execution_id=uuid.uuid4(),
                evaluation_phase="pre_tool_use",
            )
        )
    assert decision == "park"
    hook.spend.assert_not_awaited()
    created = hook.service.create_and_notify.await_args.kwargs
    assert SESSION_GRANT_MARKER not in created["server_args"]


def test_a_caller_cannot_plant_the_marker() -> None:
    """The name is reserved, so a call that sends it is refused."""
    from preloop.utils.reserved_arguments import argument_name_error

    assert argument_name_error({SESSION_GRANT_MARKER: {"fingerprint": "x"}})


# --- Who may resume or start ------------------------------------------------


def member(db: Session, user: models.User) -> models.User:
    """Another active person of the same account, with every permission."""
    from preloop.models.crud import crud_role, crud_user, crud_user_role

    other = crud_user.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "email": f"{uuid.uuid4().hex[:8]}@example.com",
            "username": f"member-{uuid.uuid4().hex[:8]}",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db.flush()
    role = crud_role.get_by_name(db, name="owner")
    if role:
        crud_user_role.create(db, obj_in={"user_id": other.id, "role_id": role.id})
    db.flush()
    return other


def test_the_owner_may_resume_and_start(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
) -> None:
    """The default ``ask_me`` does not stand in the way of the owner."""
    assert owner.others_may_start_sessions == "ask_me"
    assert continuation.start_blocker(db_session, owner, test_user, asker.id) is None
    found = continuation.target_for(
        db_session, str(test_user.account_id), asker, user=test_user
    )
    assert (found.resume_blocked, found.start_blocked) == (None, None)
    assert (found.host, found.directory) == ("example-host", "/work/example")
    assert found.name == "Example agent"


@pytest.mark.parametrize(
    "setting,allowed", [("ask_me", False), ("deny", False), ("allow", True)]
)
def test_others_follow_the_agents_setting(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    setting: str,
    allowed: bool,
) -> None:
    """Resuming does not skip the check a new session takes."""
    owner.others_may_start_sessions = setting
    db_session.flush()
    other = member(db_session, test_user)
    blocker = continuation.start_blocker(db_session, owner, other, asker.id)
    assert (blocker is None) is allowed
    found = continuation.target_for(
        db_session, str(test_user.account_id), asker, user=other
    )
    assert (found.resume_blocked is None) is allowed
    assert (found.start_blocked is None) is allowed
    plan = continuation.decide(continuation.Facts("approval", asker=found))
    if allowed:
        assert plan.default.action == "resume"
    else:
        assert plan.default.action == "hold"
        assert plan.default.reason.startswith(
            "Only the owner of Example agent may start its sessions."
        )


def test_a_decision_without_a_person_starts_nothing(
    db_session: Session, owner: models.ManagedAgent, asker: models.RuntimeSession
) -> None:
    """A one-time link names nobody who could hold the consent."""
    blocker = continuation.start_blocker(db_session, owner, None, asker.id)
    assert blocker == "Only a signed-in person can start a session."


def test_an_inactive_person_or_an_agent_credential_starts_nothing(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a person, and only while their account is active."""
    monkeypatch.setattr(
        "preloop.api.managed_credentials.is_managed_execution_credential",
        lambda _: True,
    )
    assert (
        continuation.start_blocker(db_session, owner, test_user, asker.id)
        == "Only a person can start a session."
    )
    monkeypatch.undo()
    test_user.is_active = False
    assert continuation.start_blocker(db_session, owner, test_user, asker.id)


def test_a_person_without_the_control_permission_starts_nothing(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deciding an approval is not the right to drive an agent."""
    monkeypatch.setattr(
        "preloop.utils.permissions.user_holds_permission", lambda *_: False
    )
    assert (
        continuation.start_blocker(db_session, owner, test_user, asker.id)
        == "You may not send prompts to agents."
    )


def test_nothing_crosses_an_account(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
) -> None:
    """Neither a person of another account nor a session of another account."""
    from preloop.models.crud import crud_account, crud_user

    account = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    stranger = crud_user.create(
        db_session,
        obj_in={
            "account_id": account.id,
            "email": "stranger@example.com",
            "username": "stranger",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db_session.flush()
    owner.others_may_start_sessions = "allow"
    db_session.flush()
    assert (
        continuation.start_blocker(db_session, owner, stranger, None)
        == "The agent belongs to another account."
    )
    # The same session read for the other account offers nothing at all.
    found = continuation.target_for(db_session, str(account.id), asker, user=stranger)
    assert found.resume_blocked == found.start_blocked
    assert found.resume_blocked == "The session belongs to another account."
    assert found.agent_id is None and found.directory is None
    plan = continuation.decide(continuation.Facts("approval", asker=found))
    assert [plan.default.action, *[s.action for s in plan.alternatives]] == [
        "hold",
        "hold",
    ]


# --- The machine -------------------------------------------------------------


def test_a_worker_continues_only_on_the_machine_it_ran_on(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
) -> None:
    """A host mismatch never resumes, and never starts, on the wrong machine."""
    here = spawn(db_session, asker)
    assert continuation.host_blocker(here, owner) is None
    same = continuation.target_for(
        db_session, str(test_user.account_id), asker, user=test_user, spawn=here
    )
    assert (same.resume_blocked, same.start_blocked) == (None, None)

    elsewhere = spawn(db_session, asker, host="other-host.example.com")
    assert continuation.host_blocker(elsewhere, owner) == (
        "The worker ran on other-host, and this agent runs on example-host."
    )
    found = continuation.target_for(
        db_session, str(test_user.account_id), asker, user=test_user, spawn=elsewhere
    )
    assert found.resume_blocked == found.start_blocked
    assert "other-host" in (found.resume_blocked or "")
    plan = continuation.decide(continuation.Facts("worker", asker=found))
    assert plan.default.action == "hold"


@pytest.mark.parametrize(
    "ran_on,runs_on",
    [(None, "example-host"), ("example-host", None), ("unknown-host", "unknown-host")],
)
def test_an_unknown_machine_is_not_a_match(
    db_session: Session,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    ran_on: str | None,
    runs_on: str | None,
) -> None:
    """Two unknown hosts are not the same host."""
    owner.enrollment_hostname = runs_on
    blocker = continuation.host_blocker(spawn(db_session, asker, host=ran_on), owner)
    assert blocker == "Preloop cannot confirm the machine this worker ran on."


def test_hostnames_are_compared_by_their_first_label(
    db_session: Session, owner: models.ManagedAgent, asker: models.RuntimeSession
) -> None:
    """A supervisor reports the full name, an enrollment the short one."""
    owner.enrollment_hostname = "Example-Host"
    assert (
        continuation.host_blocker(
            spawn(db_session, asker, host="example-host.lan"), owner
        )
        is None
    )


# --- Which ended children may be resumed ------------------------------------


def test_a_spawned_worker_with_its_own_id_may_be_resumed(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
) -> None:
    """It has a parent, and that alone is no longer a refusal."""
    parent = session(db_session, owner, ended_at=None)
    worker = session(db_session, owner, parent_session_id=parent.id)
    assert ended_subagent_refused(db_session, worker), "no supervisor started it"
    spawn(db_session, worker)
    assert resumable_worker(db_session, worker)
    assert not ended_subagent_refused(db_session, worker)
    mode = resolve_session_control_mode(
        db_session, account_id=str(test_user.account_id), session=worker
    )
    assert mode.mode == "command"


def test_a_subagent_inside_its_parents_process_stays_refused(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
) -> None:
    """An id shaped parent:agent, or a role, is not a session of its own."""
    parent = session(db_session, owner, ended_at=None)
    inside = session(
        db_session,
        owner,
        parent_session_id=parent.id,
        session_source_id=f"{owner.session_source_id}:native-1:agent-7",
    )
    spawn(db_session, inside)
    assert not resumable_worker(db_session, inside)
    assert ended_subagent_refused(db_session, inside)
    mode = resolve_session_control_mode(
        db_session, account_id=str(test_user.account_id), session=inside
    )
    assert (mode.mode, mode.reason_code) == ("note", "session_ended")

    role = session(
        db_session, owner, parent_session_id=parent.id, subagent_role="Explore"
    )
    spawn(db_session, role)
    assert ended_subagent_refused(db_session, role)
    found = continuation.target_for(
        db_session, str(test_user.account_id), inside, user=test_user
    )
    assert found.resume_blocked == (
        "It ran inside its parent's process and has no session of its own."
    )
    # The same agent can still start a new session in that directory.
    assert found.start_blocked is None


def test_a_spawn_of_another_account_does_not_make_a_session_resumable(
    db_session: Session, owner: models.ManagedAgent
) -> None:
    """The lookup is by account and session."""
    from preloop.models.crud import crud_account

    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    parent = session(db_session, owner, ended_at=None)
    worker = session(db_session, owner, parent_session_id=parent.id)
    row = spawn(db_session, worker)
    row.account_id = other.id
    db_session.flush()
    assert not session_supervision.has_spawn(
        db_session, str(owner.account_id), worker.id
    )
    assert ended_subagent_refused(db_session, worker)


# --- Exactly once ------------------------------------------------------------


def test_a_continuation_is_claimed_once(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> None:
    """A repeat, a retry and a second person find the claim taken."""
    row = approval(db_session, asker, owner)

    def claim() -> bool:
        return crud_approval_request.claim_continuation(
            db_session,
            request_id=row.id,
            account_id=row.account_id,
            key=continuation.RECEIPT_KEY,
            claim={"state": "sending"},
            commit=False,
        )

    assert claim()
    assert not claim()
    receipt = continuation.Receipt("resume", "started", session_id=asker.id).to_dict()
    crud_approval_request.store_continuation(
        db_session,
        request_id=row.id,
        account_id=row.account_id,
        key=continuation.RECEIPT_KEY,
        receipt=receipt,
        commit=False,
    )
    db_session.refresh(row)
    assert continuation.stored_receipt(row) == receipt
    assert not claim()


@pytest.mark.parametrize("status", ["pending", "cancelled", "expired"])
def test_only_a_decision_can_be_claimed(
    db_session: Session,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
    status: str,
) -> None:
    """Dismiss ends as cancelled: it can never start, resume or prompt."""
    row = approval(db_session, asker, owner, status=status)
    assert not crud_approval_request.claim_continuation(
        db_session,
        request_id=row.id,
        account_id=row.account_id,
        key=continuation.RECEIPT_KEY,
        claim={"state": "sending"},
        commit=False,
    )

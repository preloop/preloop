"""Lifetime of a flow execution's runtime (gateway) token across a worker handoff.

A deploy drains the flow-execution worker: in-flight handlers are cancelled so
the claim can be released and the execution re-dispatched, while the agent Job
keeps running in Kubernetes and a peer worker resumes monitoring it. The
interrupted worker must therefore leave the runtime token alone (the live agent
is still authenticating with it against the model gateway), and the worker that
actually finishes the execution must retire it.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_flow,
    crud_runtime_session,
    crud_user,
)
from preloop.models.models import Account, Flow
from preloop.models.models.flow_execution import FlowExecution
from preloop.models.models.user import User
from preloop.config import settings
from preloop.models.schemas.flow import FlowCreate
from preloop.services.flow_orchestrator import (
    FLOW_TIMEOUT_SECONDS_MAX,
    RUNTIME_DEADLINE_GRACE_SECONDS,
    FlowExecutionOrchestrator,
)
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.model_gateway_auth import authenticate_bearer_token


@pytest.fixture
def token_account(db_session: Session) -> Account:
    return crud_account.create(
        db_session,
        obj_in={
            "organization_name": f"Token Org {uuid4().hex[:8]}",
            "is_active": True,
        },
    )


@pytest.fixture
def token_user(db_session: Session, token_account: Account) -> User:
    user = crud_user.create(
        db_session,
        obj_in={
            "account_id": token_account.id,
            "email": f"token_{uuid4().hex[:8]}@example.com",
            "username": f"token_user_{uuid4().hex[:8]}",
            "full_name": "Runtime Token User",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "test_password",
            "user_source": "local",
        },
    )
    db_session.flush()
    db_session.refresh(user)
    token_account.primary_user_id = user.id
    db_session.add(token_account)
    db_session.commit()
    return user


@pytest.fixture
def token_flow(db_session: Session, token_account: Account, token_user: User) -> Flow:
    flow_in = FlowCreate(
        name="Runtime Token Flow",
        description="Flow used to exercise runtime token lifetime",
        trigger_event_source="github",
        trigger_event_types=["issue_created"],
        prompt_template="Fix issue: {{payload.issue.title}}",
        agent_type="openhands",
        agent_config={"max_iterations": 10},
        account_id=token_account.id,
    )
    return crud_flow.create(db=db_session, flow_in=flow_in, account_id=token_account.id)


@pytest.fixture
def trigger_data():
    return {
        "source": "github",
        "type": "issue_created",
        "event_id": "evt_runtime_token",
        "payload": {"issue": {"title": "Broken login", "number": 7}},
    }


def _new_orchestrator(db_session, flow, trigger_data):
    nats_client = AsyncMock()
    nats_client.is_connected = True
    return FlowExecutionOrchestrator(
        db=db_session,
        flow_id=flow.id,
        trigger_event_data=trigger_data,
        nats_client=nats_client,
    )


def _succeeding_executor():
    from preloop.agents.base import AgentExecutionResult, AgentStatus

    executor = AsyncMock()
    executor.start = AsyncMock(return_value="agent-session-ref")
    executor.get_status = AsyncMock(return_value=AgentStatus.SUCCEEDED)
    executor.get_result = AsyncMock(
        return_value=AgentExecutionResult(
            status=AgentStatus.SUCCEEDED,
            session_reference="agent-session-ref",
            output_summary="done",
            actions_taken=None,
            exit_code=0,
        )
    )
    executor.stop = AsyncMock()
    return executor


async def _run_until_drained(orchestrator) -> str:
    """Run an execution until a deploy drain cancels its monitoring task.

    Returns the plaintext runtime token minted for the execution.
    """
    minted = {}
    original = FlowExecutionOrchestrator._create_temporary_api_token

    def spy(self):
        token, key_id = original(self)
        minted["token"] = token
        return token, key_id

    with (
        patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=_succeeding_executor(),
        ),
        patch.object(FlowExecutionOrchestrator, "_create_temporary_api_token", spy),
        patch.object(
            orchestrator,
            "_monitor_agent_execution",
            new_callable=AsyncMock,
            side_effect=asyncio.CancelledError(),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await orchestrator.run()

    assert minted.get("token"), "no runtime token was minted"
    return minted["token"]


class TestRuntimeTokenSurvivesWorkerHandoff:
    """The interrupted worker must not disarm a still-running agent."""

    @pytest.mark.asyncio
    async def test_drained_worker_leaves_token_and_session_alive(
        self, db_session: Session, token_flow: Flow, token_user: User, trigger_data
    ):
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)

        token = await _run_until_drained(orchestrator)

        key = crud_api_key.get(db_session, id=orchestrator.temporary_api_key_id)
        assert key is not None
        assert key.is_active is True, (
            "the drained worker revoked the token of an agent that is still running"
        )

        # The credential still authenticates: this is exactly the call the live
        # agent makes against the model gateway after the handoff.
        auth = await authenticate_bearer_token(token, db_session)
        assert auth is not None
        assert auth.user.id == token_user.id

        session = crud_runtime_session.get_by_source(
            db_session,
            account_id=token_flow.account_id,
            session_source_type="flow_execution",
            session_source_id=str(orchestrator.execution_log.id),
        )
        assert session is not None
        assert session.ended_at is None
        assert orchestrator.execution_log.status not in (
            "SUCCEEDED",
            "FAILED",
            "STOPPED",
            "CANCELLED",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("interrupt", [False, True])
    async def test_resuming_worker_retires_token_and_session(
        self, db_session: Session, token_flow: Flow, trigger_data, interrupt: bool
    ):
        from preloop.services.flow_execution_runner import resume_existing_execution

        drained = _new_orchestrator(db_session, token_flow, trigger_data)
        token = await _run_until_drained(drained)
        execution_id = drained.execution_log.id
        key_id = drained.temporary_api_key_id

        # A peer worker picks the execution up: fresh orchestrator, no
        # temporary_api_key_id of its own, adopting the running agent.
        resuming = _new_orchestrator(db_session, token_flow, trigger_data)
        resuming.execution_log = drained.execution_log
        assert resuming.temporary_api_key_id is None

        with (
            patch("preloop.agents.create_agent_executor", return_value=AsyncMock()),
            patch.object(
                resuming,
                "_monitor_agent_execution",
                new_callable=AsyncMock,
                return_value={"status": "SUCCEEDED", "output_summary": "done"},
            ),
        ):
            if interrupt:
                with (
                    patch.object(
                        resuming,
                        "settle_commit_status",
                        AsyncMock(side_effect=asyncio.CancelledError),
                    ),
                    pytest.raises(asyncio.CancelledError),
                ):
                    await resume_existing_execution(resuming, "agent-session-ref")
            else:
                await resume_existing_execution(resuming, "agent-session-ref")

        key = crud_api_key.get(db_session, id=key_id)
        assert key is not None
        assert key.is_active is False
        assert await authenticate_bearer_token(token, db_session) is None

        session = crud_runtime_session.get_by_source(
            db_session,
            account_id=token_flow.account_id,
            session_source_type="flow_execution",
            session_source_id=str(execution_id),
        )
        assert session is not None
        assert session.ended_at is not None

    @pytest.mark.asyncio
    async def test_completed_run_still_revokes_its_token(
        self, db_session: Session, token_flow: Flow, trigger_data
    ):
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        minted = {}
        original = FlowExecutionOrchestrator._create_temporary_api_token

        def spy(self):
            token, key_id = original(self)
            minted["token"] = token
            return token, key_id

        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=_succeeding_executor(),
            ),
            patch.object(FlowExecutionOrchestrator, "_create_temporary_api_token", spy),
        ):
            await orchestrator.run()

        assert orchestrator.execution_log.status in ("SUCCEEDED", "FAILED")
        key = crud_api_key.get(db_session, id=orchestrator.temporary_api_key_id)
        assert key is not None
        assert key.is_active is False
        assert await authenticate_bearer_token(minted["token"], db_session) is None

    def test_cleanup_is_a_no_op_while_the_execution_runs(
        self, db_session: Session, token_flow: Flow, trigger_data
    ):
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        orchestrator.flow = token_flow
        execution = FlowExecution(flow_id=token_flow.id, status="RUNNING")
        db_session.add(execution)
        db_session.commit()
        db_session.refresh(execution)
        orchestrator.execution_log = execution

        token, key_id = orchestrator._create_temporary_api_token()
        assert token is not None

        orchestrator._cleanup_temporary_api_token()

        key = crud_api_key.get(db_session, id=key_id)
        assert key.is_active is True

        # Same call once the execution is terminal does revoke it.
        execution.status = "SUCCEEDED"
        db_session.add(execution)
        db_session.commit()

        orchestrator._cleanup_temporary_api_token()

        db_session.refresh(key)
        assert key.is_active is False

    def test_revocation_covers_every_key_of_the_execution(
        self, db_session: Session, token_flow: Flow, trigger_data
    ):
        """Two workers, two minted keys, one execution: both must be retired."""
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        orchestrator.flow = token_flow
        execution = FlowExecution(flow_id=token_flow.id, status="RUNNING")
        db_session.add(execution)
        db_session.commit()
        db_session.refresh(execution)
        orchestrator.execution_log = execution

        _, first_key_id = orchestrator._create_temporary_api_token()
        _, second_key_id = orchestrator._create_temporary_api_token()
        assert first_key_id != second_key_id

        revoked = orchestrator._revoke_execution_runtime_tokens()

        assert revoked == 2
        for key_id in (first_key_id, second_key_id):
            assert crud_api_key.get(db_session, id=key_id).is_active is False

    def test_late_attempt_only_revokes_its_own_token(
        self, db_session: Session, token_flow: Flow, trigger_data: dict
    ) -> None:
        """A previous monitor cannot invalidate a replacement's credential."""
        execution = FlowExecution(flow_id=token_flow.id, status="RUNNING")
        db_session.add(execution)
        db_session.commit()
        first = _new_orchestrator(db_session, token_flow, trigger_data)
        second = _new_orchestrator(db_session, token_flow, trigger_data)
        for monitor in (first, second):
            monitor.flow = token_flow
            monitor.execution_log = execution
        _, first_id = first._create_temporary_api_token()
        _, second_id = second._create_temporary_api_token()
        assert first._revoke_execution_runtime_tokens() == 1
        assert not crud_api_key.get(db_session, id=first_id).is_active
        assert crud_api_key.get(db_session, id=second_id).is_active

    def test_a_sibling_executions_token_is_untouched(
        self, db_session: Session, token_flow: Flow, trigger_data
    ):
        """Revocation is scoped to one execution, never to the flow."""
        sibling = _new_orchestrator(db_session, token_flow, trigger_data)
        sibling.flow = token_flow
        sibling_execution = FlowExecution(flow_id=token_flow.id, status="RUNNING")
        db_session.add(sibling_execution)
        db_session.commit()
        db_session.refresh(sibling_execution)
        sibling.execution_log = sibling_execution
        sibling_token, sibling_key_id = sibling._create_temporary_api_token()

        finishing = _new_orchestrator(db_session, token_flow, trigger_data)
        finishing.flow = token_flow
        finished_execution = FlowExecution(flow_id=token_flow.id, status="SUCCEEDED")
        db_session.add(finished_execution)
        db_session.commit()
        db_session.refresh(finished_execution)
        finishing.execution_log = finished_execution
        finishing._create_temporary_api_token()

        finishing._cleanup_temporary_api_token()

        assert crud_api_key.get(db_session, id=sibling_key_id).is_active is True


class TestRecoveryRetiresCredentials:
    """Recovery decides a run is over without running its orchestrator teardown."""

    @pytest.mark.asyncio
    async def test_startup_failure_recovery_revokes_token_and_ends_session(
        self, db_session: Session, token_flow: Flow, trigger_data
    ):
        from preloop.services.execution_recovery import ExecutionRecoveryService

        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        orchestrator.flow = token_flow
        execution = FlowExecution(flow_id=token_flow.id, status="RUNNING")
        db_session.add(execution)
        db_session.commit()
        db_session.refresh(execution)
        orchestrator.execution_log = execution

        token, key_id = orchestrator._create_temporary_api_token()
        assert execution.agent_session_reference is None

        await ExecutionRecoveryService()._resume_execution_monitoring(
            db_session, execution, AsyncMock()
        )

        db_session.refresh(execution)
        assert execution.status == "FAILED"
        assert crud_api_key.get(db_session, id=key_id).is_active is False
        assert await authenticate_bearer_token(token, db_session) is None

        session = crud_runtime_session.get_by_source(
            db_session,
            account_id=token_flow.account_id,
            session_source_type="flow_execution",
            session_source_id=str(execution.id),
        )
        assert session is not None
        assert session.ended_at is not None


SIX_HOURS = 21600
TWO_HOURS = 7200


def _running_execution(db_session: Session, flow: Flow) -> FlowExecution:
    execution = FlowExecution(flow_id=flow.id, status="RUNNING")
    db_session.add(execution)
    db_session.commit()
    db_session.refresh(execution)
    return execution


def _set_flow_timeout(db_session: Session, flow: Flow, seconds: Optional[int]) -> None:
    flow.timeout_seconds = seconds
    db_session.add(flow)
    db_session.commit()


def _lifetime_seconds(key, minted_at: datetime) -> float:
    """Seconds between the mint and the key's (naive UTC) expiry."""
    return (key.expires_at.replace(tzinfo=timezone.utc) - minted_at).total_seconds()


async def _authenticates_after(
    db_session: Session, token: str, elapsed_seconds: int
) -> bool:
    """Whether ``token`` still authenticates once ``elapsed_seconds`` have passed.

    The clock is not moved; the key's expiry is pulled back by the same
    amount, which is what the passage of time does to its remaining life.
    """
    context = await authenticate_bearer_token(token, db_session)
    assert context is not None, "the token must authenticate right after the mint"
    key = crud_api_key.get(db_session, id=context.api_key.id)
    original = key.expires_at
    key.expires_at = original - timedelta(seconds=elapsed_seconds)
    db_session.add(key)
    db_session.commit()
    try:
        return await authenticate_bearer_token(token, db_session) is not None
    finally:
        key.expires_at = original
        db_session.add(key)
        db_session.commit()


class TestRuntimeTokenOutlivesFlowBudget:
    """A run that may spend six hours must not lose its gateway token at two."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "flow_timeout, global_default",
        [
            pytest.param(SIX_HOURS, 3600, id="flow-timeout-seconds"),
            pytest.param(None, SIX_HOURS, id="global-default"),
        ],
    )
    async def test_token_still_authenticates_at_the_budget(
        self,
        db_session: Session,
        token_flow: Flow,
        trigger_data,
        flow_timeout: Optional[int],
        global_default: int,
    ):
        _set_flow_timeout(db_session, token_flow, flow_timeout)
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        orchestrator.flow = token_flow
        orchestrator.execution_log = _running_execution(db_session, token_flow)

        minted_at = datetime.now(timezone.utc)
        with patch.object(settings, "flow_execution_max_wait_seconds", global_default):
            assert orchestrator._execution_timeout_budget().seconds == SIX_HOURS
            token, key_id = orchestrator._create_temporary_api_token()

        assert token is not None
        key = crud_api_key.get(db_session, id=key_id)
        assert (
            _lifetime_seconds(key, minted_at)
            >= SIX_HOURS + RUNTIME_DEADLINE_GRACE_SECONDS
        )
        assert await _authenticates_after(db_session, token, SIX_HOURS)
        # ... and through the grace the runtime backstop is allowed.
        assert await _authenticates_after(
            db_session, token, SIX_HOURS + RUNTIME_DEADLINE_GRACE_SECONDS - 60
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "flow_timeout, global_default",
        [
            pytest.param(SIX_HOURS, 3600, id="flow-timeout-seconds"),
            pytest.param(None, SIX_HOURS, id="global-default"),
        ],
    )
    async def test_private_runner_lease_token_outlives_the_budget(
        self,
        db_session: Session,
        token_flow: Flow,
        flow_timeout: Optional[int],
        global_default: int,
    ):
        """The token a private runner receives with its lease (hello/heartbeat)."""
        from preloop.api.endpoints.runners import job_for_runner_replay

        _set_flow_timeout(db_session, token_flow, flow_timeout)
        execution = _running_execution(db_session, token_flow)

        with patch.object(settings, "flow_execution_max_wait_seconds", global_default):
            job = job_for_runner_replay(
                db_session,
                pending_job={"execution_id": str(execution.id)},
                mint_token=True,
            )

        token = job["account_api_token"]
        assert await _authenticates_after(db_session, token, SIX_HOURS)

    @pytest.mark.asyncio
    async def test_host_exec_mcp_token_outlives_the_budget(
        self, db_session: Session, token_flow: Flow
    ):
        """The MCP token hydrated into a host-exec lease."""
        from preloop.services.host_exec_delivery import hydrate_host_exec_job

        token_flow.timeout_seconds = SIX_HOURS
        token_flow.allowed_mcp_tools = [{"name": "get_pull_request"}]
        db_session.add(token_flow)
        db_session.commit()
        execution = _running_execution(db_session, token_flow)

        hydrated = await hydrate_host_exec_job(
            db_session,
            {
                "execution_id": str(execution.id),
                "flow_id": str(token_flow.id),
                "agent_type": "copilot",
                "prompt": "review",
                "model_identifier": None,
                "host_exec_profile": "copilot-seat",
                "timeout_seconds": SIX_HOURS,
                "agent_config": {"host_exec_profile": "copilot-seat"},
                "completion_protocol": "host_exec",
            },
        )

        token = hydrated["host_exec_mcp"]["token"]
        assert await _authenticates_after(db_session, token, SIX_HOURS)

    def test_short_budget_keeps_the_two_hour_floor(
        self, db_session: Session, token_flow: Flow
    ):
        """A ten-minute flow keeps the lifetime every run had before."""
        _set_flow_timeout(db_session, token_flow, 600)
        execution = _running_execution(db_session, token_flow)

        minted_at = datetime.now(timezone.utc)
        _, key_id = create_flow_runtime_token(
            db_session, flow=token_flow, execution_id=execution.id
        )

        lifetime = _lifetime_seconds(crud_api_key.get(db_session, id=key_id), minted_at)
        assert TWO_HOURS <= lifetime <= TWO_HOURS + 60

    def test_lifetime_follows_the_clamped_budget(
        self, db_session: Session, token_flow: Flow
    ):
        """An out-of-range timeout cannot mint a token past the one-day ceiling."""
        _set_flow_timeout(db_session, token_flow, 10 * FLOW_TIMEOUT_SECONDS_MAX)
        execution = _running_execution(db_session, token_flow)

        minted_at = datetime.now(timezone.utc)
        _, key_id = create_flow_runtime_token(
            db_session, flow=token_flow, execution_id=execution.id
        )

        lifetime = _lifetime_seconds(crud_api_key.get(db_session, id=key_id), minted_at)
        ceiling = (
            FLOW_TIMEOUT_SECONDS_MAX
            + RUNTIME_DEADLINE_GRACE_SECONDS
            + settings.flow_confirmation_nudge_timeout_seconds
            + RUNTIME_DEADLINE_GRACE_SECONDS
        )
        assert ceiling <= lifetime <= ceiling + 60

    @pytest.mark.asyncio
    @pytest.mark.parametrize("nudge_timeout", [300, 1800])
    async def test_token_covers_a_confirmation_nudge_started_at_the_deadline(
        self, db_session: Session, token_flow: Flow, trigger_data, nudge_timeout: int
    ):
        """The nudge reuses the token and starts when the main run is over.

        Worst case the main agent exits at its deadline, and the nudge then
        runs for its own timeout plus the runtime grace.
        """
        _set_flow_timeout(db_session, token_flow, SIX_HOURS)
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        orchestrator.flow = token_flow
        orchestrator.execution_log = _running_execution(db_session, token_flow)

        with patch.object(
            settings, "flow_confirmation_nudge_timeout_seconds", nudge_timeout
        ):
            token, _ = orchestrator._create_temporary_api_token()

        nudge_backstop = nudge_timeout + RUNTIME_DEADLINE_GRACE_SECONDS
        assert await _authenticates_after(db_session, token, SIX_HOURS + nudge_backstop)

    @pytest.mark.asyncio
    async def test_long_lived_token_is_still_revoked_when_the_run_ends(
        self, db_session: Session, token_flow: Flow, trigger_data
    ):
        """The longer expiry is a ceiling; the end of the run still retires it."""
        _set_flow_timeout(db_session, token_flow, SIX_HOURS)
        orchestrator = _new_orchestrator(db_session, token_flow, trigger_data)
        orchestrator.flow = token_flow
        execution = _running_execution(db_session, token_flow)
        orchestrator.execution_log = execution
        token, key_id = orchestrator._create_temporary_api_token()
        assert await authenticate_bearer_token(token, db_session) is not None

        execution.status = "SUCCEEDED"
        db_session.add(execution)
        db_session.commit()
        orchestrator._cleanup_temporary_api_token()

        assert crud_api_key.get(db_session, id=key_id).is_active is False
        assert await authenticate_bearer_token(token, db_session) is None


@pytest.mark.asyncio
async def test_cleanup_errors_preserve_handoff() -> None:
    """A database failure during terminal cleanup cannot replace redispatch."""
    from unittest.mock import MagicMock

    from preloop.services import flow_execution_runner as runner
    from preloop.services.flow_handoff import MonitorHandoff

    orchestrator = MagicMock(_is_recovered=True)
    orchestrator._execution_reached_terminal_state.return_value = True
    orchestrator._sync_runtime_session.side_effect = RuntimeError("session unavailable")
    orchestrator._revoke_execution_runtime_tokens.side_effect = RuntimeError(
        "token unavailable"
    )
    handoff = MonitorHandoff("agent-ref")
    with (
        patch.object(runner, "_resume_existing_execution", side_effect=handoff),
        pytest.raises(MonitorHandoff) as caught,
    ):
        await runner.resume_existing_execution(orchestrator, "agent-ref")
    assert caught.value is handoff
    orchestrator._sync_runtime_session.assert_called_once()
    orchestrator._revoke_execution_runtime_tokens.assert_called_once()

"""Tests for FlowExecutionOrchestrator."""

from tests.credential_fixtures import ai_model_with_secret
from tests.flow_fixtures import flow_run, running_execution

import json
import io
import os
import shutil
import subprocess
import tarfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from pathlib import Path
from types import SimpleNamespace

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.services.flow_orchestrator import (
    AGENT_EXEC_START_MARKER,
    COMPLETION_NUDGE_MARKER,
    COMPLETION_NUDGE_RESULT_MARKER,
    COMPLETION_NUDGE_UNSUPPORTED_MARKER,
    FLOW_TIMEOUT_SECONDS_MAX,
    FLOW_TIMEOUT_SECONDS_MIN,
    FLOW_AUDIT_SUCCESS_INSTRUCTION,
    FLOW_EVAL_SUCCESS_INSTRUCTION,
    FLOW_FAILURE_REPORT_PREFIX,
    FLOW_SUCCESS_INSTRUCTION,
    FLOW_SUCCESS_SENTINEL,
    FlowExecutionOrchestrator,
    TimeoutBudget,
    _project_identity_rank,
    payload_repository_identity,
    repository_path_from_git_url,
    _build_confirmation_nudge_prompt,
    _failure_report_in_log_lines,
    _artifact_failure_signal,
    _result_artifact_confirmation,
    _sentinel_in_log_lines,
    _success_instruction_for_prompt,
)
from preloop.agents.base import AgentStatus, AgentExecutionResult
from preloop.agents.container import AGENT_SESSION_SUFFIX_KEY, kubernetes_job_name
from preloop.models import models
from preloop.models.models import Flow, Account
from preloop.models.models.user import User
from preloop.models.schemas.flow import FlowCreate
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_api_usage,
    crud_flow,
    crud_runtime_session,
    crud_user,
)


@pytest.fixture
def evidence_archive() -> bytes:
    """Build a valid evidence archive for the persistence boundary."""
    output = io.BytesIO()
    content = b"Example execution evidence\n"
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        member = tarfile.TarInfo("evidence.txt")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return output.getvalue()


@pytest.fixture(autouse=True)
def no_account_stop_request():
    # Stop-intent behavior has real-DB coverage in test_kill_switch_durability.
    with patch(
        "preloop.services.flow_orchestrator.crud_flow_execution.get_stop_request",
        return_value=None,
    ):
        yield


@pytest.fixture
def test_account(db_session: Session) -> Account:
    """Create a test account (organization)."""
    account_data = {
        "organization_name": f"Test Org {uuid4().hex[:8]}",
        "is_active": True,
    }
    account = crud_account.create(db_session, obj_in=account_data)
    return account


@pytest.fixture
def test_user(db_session: Session, test_account: Account) -> User:
    """Create a test user for the account."""
    user_data = {
        "account_id": test_account.id,
        "email": f"orchestrator_test_{uuid4().hex[:8]}@example.com",
        "username": f"orchestrator_test_user_{uuid4().hex[:8]}",
        "full_name": "Orchestrator Test User",
        "is_active": True,
        "email_verified": True,
        "hashed_password": "test_password",
        "user_source": "local",
    }
    user = crud_user.create(db_session, obj_in=user_data)
    db_session.flush()
    db_session.refresh(user)
    test_account.primary_user_id = user.id
    db_session.add(test_account)
    db_session.commit()
    db_session.refresh(test_account)
    return user


@pytest.fixture
def test_flow(db_session: Session, test_account: Account, test_user: User) -> Flow:
    """Create a test flow."""
    from preloop.models.crud import crud_flow

    flow_in = FlowCreate(
        name="Test Orchestrator Flow",
        description="A test flow for orchestrator",
        trigger_event_source="github",
        trigger_event_types=["issue_created"],  # Use array field
        prompt_template="Fix issue: {{payload.issue.title}} - {{payload.issue.description}}",
        agent_type="openhands",
        agent_config={"max_iterations": 10},
        account_id=test_account.id,
    )
    flow = crud_flow.create(db=db_session, flow_in=flow_in, account_id=test_account.id)
    return flow


# Note: AIModel tests are skipped because ai_model table migration doesn't exist yet
# Will be re-enabled once the migration is created


@pytest.fixture
def mock_nats_client():
    """Create a mock NATS client."""
    mock_client = AsyncMock()
    mock_client.is_connected = True
    mock_client.publish = AsyncMock()
    return mock_client


@pytest.fixture
def event_data():
    """Create test event data."""
    return {
        "source": "github",
        "type": "issue_created",
        "event_id": "evt_123456",
        "payload": {
            "issue": {
                "title": "Bug in authentication",
                "description": "Users cannot login",
                "number": 42,
            },
            "repository": "test/repo",
        },
        "account_id": str(uuid4()),
    }


@pytest.fixture
def mock_agent_executor():
    """Create a mock agent executor that simulates successful execution.

    The mock also sets ``_success_sentinel_seen`` on the orchestrator so
    the sentinel-based status override (SUCCEEDED only if the sentinel was
    detected in logs) doesn't flip the result to FAILED.
    """
    mock_executor = AsyncMock()

    # Mock successful agent execution
    mock_executor.start = AsyncMock(return_value="mock-openhands-session-123")
    mock_executor.get_status = AsyncMock(return_value=AgentStatus.SUCCEEDED)
    mock_executor.get_result = AsyncMock(
        return_value=AgentExecutionResult(
            status=AgentStatus.SUCCEEDED,
            session_reference="mock-openhands-session-123",
            output_summary="Agent completed the task successfully",
            actions_taken=None,  # Let the orchestrator handle this field
            exit_code=0,
        )
    )
    mock_executor.stop = AsyncMock()

    # Store a flag so tests can opt-out of automatic sentinel triggering
    mock_executor._trigger_sentinel = True

    return mock_executor


def _gitlab_project(db_session, account_id, *, name, slug, identifier):
    """Create a GitLab tracker project owned by ``account_id``."""
    from preloop.models import models

    tracker = models.Tracker(
        name=f"gitlab-{identifier}",
        account_id=account_id,
        tracker_type="gitlab",
        url="https://gitlab.example.com",
        api_key="test-token",
        auth_type="api_token",
    )
    db_session.add(tracker)
    db_session.flush()
    organization = models.Organization(
        name=name,
        identifier=identifier,
        tracker_id=tracker.id,
    )
    db_session.add(organization)
    db_session.flush()
    project = models.Project(
        name=name,
        identifier=identifier,
        slug=slug,
        organization_id=organization.id,
        is_active=True,
    )
    db_session.add(project)
    db_session.flush()
    return project


class TestFlowExecutionOrchestrator:
    """Test suite for FlowExecutionOrchestrator."""

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("realtime_reads")
    async def test_full_lifecycle_success(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test complete execution lifecycle ending in success."""
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution log was created
            assert orchestrator.execution_log is not None
            assert orchestrator.execution_log.flow_id == test_flow.id
            assert orchestrator.execution_log.status == "SUCCEEDED"
            assert orchestrator.execution_log.trigger_event_id == "evt_123456"

            # Verify resolved prompt contains resolved placeholders
            assert (
                "Bug in authentication"
                in orchestrator.execution_log.resolved_input_prompt
            )
            assert (
                "Users cannot login" in orchestrator.execution_log.resolved_input_prompt
            )

            # Verify agent session reference was set
            assert orchestrator.execution_log.agent_session_reference is not None
            assert (
                "mock-openhands-session"
                in orchestrator.execution_log.agent_session_reference
            )
            assert orchestrator.runtime_session is not None
            assert orchestrator.runtime_session.session_source_type == "flow_execution"
            assert orchestrator.runtime_session.session_source_id == str(
                orchestrator.execution_log.id
            )
            assert orchestrator.runtime_session.session_reference == (
                "mock-openhands-session-123"
            )

            # Verify NATS updates were published
            assert (
                mock_nats_client.publish.call_count >= 3
            )  # At least PENDING, INITIALIZING, RUNNING, SUCCEEDED

    @pytest.mark.skip(
        reason="FK constraint prevents creating execution log for non-existent flow. "
        "This scenario should not occur in production as the trigger service validates flow_id."
    )
    @pytest.mark.asyncio
    async def test_flow_not_found(
        self,
        db_session: Session,
        mock_nats_client,
        event_data,
    ):
        """Test handling when flow is not found."""
        # This test is skipped because the DB schema has a foreign key constraint
        # from flow_execution to flow, so we cannot create an execution log for
        # a non-existent flow. In production, the FlowTriggerService only invokes
        # the orchestrator with valid flow_ids from the database.
        pass

    @pytest.mark.asyncio
    async def test_prompt_resolution_simple(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        mock_agent_executor,
    ):
        """Test simple prompt placeholder resolution."""
        event_data = {
            "source": "github",
            "type": "push",
            "payload": {"message": "Fixed bug #123"},
        }

        # Update flow with simple template
        test_flow.prompt_template = "Commit: {{payload.message}}"
        db_session.commit()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # The prompt should contain the resolved template
            # (plus the success sentinel instruction appended by the orchestrator)
            resolved_prompt = orchestrator.execution_log.resolved_input_prompt
            # Commit message text is trigger prose: the template keeps a
            # reference and the value travels in the data block.
            assert resolved_prompt.startswith(
                'Commit: [see field "payload.message" in the trigger_data block'
            )
            assert "<trigger_data>" in resolved_prompt
            assert "\nFixed bug #123\n</field>" in resolved_prompt
            # Verify the success sentinel instruction is appended
            assert "FLOW_EXECUTION_SUCCESS" in resolved_prompt
            assert resolved_prompt.endswith(FLOW_SUCCESS_INSTRUCTION)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("session_lost", [True, False])
    async def test_a_continuation_without_its_session_reads_that_first(
        self, session_lost: bool
    ):
        """The task text says "start by", so the warning has to come before it."""
        from preloop.services.approval_park import COLD_CONTINUATION_LEAD

        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={
                "_answers": {"session_lost": session_lost},
                "_answers_prompt": "RESUMED AFTER A HUMAN DECISION. Done.",
            },
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None, prompt_template="Start by adding a reaction."
        )
        resolved = await orchestrator._resolve_prompt()
        assert resolved.startswith(COLD_CONTINUATION_LEAD) is session_lost
        assert "RESUMED AFTER A HUMAN DECISION" in resolved

    @pytest.mark.asyncio
    async def test_prompt_resolution_normal_uses_sentinel_instruction(self):
        """Test normal prompts retain both confirmation channels."""
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None, prompt_template="Complete the requested task."
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        assert resolved_prompt.endswith(FLOW_SUCCESS_INSTRUCTION)
        assert "FLOW_EXECUTION_SUCCESS" in resolved_prompt
        assert "Never amend or squash" not in resolved_prompt
        assert "/workspace/result.json" in resolved_prompt
        assert '"pass"' in resolved_prompt
        assert '"fail"' in resolved_prompt

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("source", "asks_for_reaction"),
        [("bitbucket", False), ("azure_devops", False), ("gitlab", True)],
    )
    async def test_reviewer_prompt_asks_for_reactions_only_where_they_exist(
        self, source: str, asks_for_reaction: bool
    ) -> None:
        """No reaction call is requested on a tracker that ignores it."""
        from pathlib import Path

        import yaml

        preset = yaml.safe_load(
            (
                Path(__file__).parents[1] / "presets" / "002-pull-request-reviewer.yaml"
            ).read_text()
        )
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={"source": source, "payload": {}},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            prompt_template=preset["prompt_template"],
            prompt_customized=False,
            git_clone_config={"review_publication": {"required": True}},
        )
        resolved = await orchestrator._resolve_prompt()

        assert ('add_reaction="eyes"' in resolved) is asks_for_reaction
        assert ("`add_reaction`" in resolved) is asks_for_reaction
        assert "Submit findings with review_action" in resolved

    @pytest.mark.asyncio
    async def test_resume_prompt_includes_rebase_conflict_hint_before_success(self):
        """Resume prompts tell the agent to inspect rebase-conflict.txt.

        The rebase runs in the container after this prompt is resolved, so
        the hint is always present and the success instruction stays last.
        """
        from preloop.services.prompt_resolvers.execution import (
            RESUME_PUBLISHED_HISTORY_HINT,
            RESUME_REBASE_CONFLICT_HINT,
        )

        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={"_resume": {"execution_id": "prior"}},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None, prompt_template="Continue the implementation."
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        assert RESUME_PUBLISHED_HISTORY_HINT in resolved_prompt
        assert RESUME_REBASE_CONFLICT_HINT in resolved_prompt
        history_at = resolved_prompt.index(RESUME_PUBLISHED_HISTORY_HINT)
        hint_at = resolved_prompt.index(RESUME_REBASE_CONFLICT_HINT)
        success_at = resolved_prompt.index(FLOW_SUCCESS_INSTRUCTION)
        assert history_at < hint_at < success_at
        assert resolved_prompt.endswith(FLOW_SUCCESS_INSTRUCTION)

    @pytest.mark.parametrize(
        "eval_contract",
        [
            "Required shape: preloop.eval.result/v1",
            "Do NOT print sentinel markers or paste JSON into chat output.",
        ],
    )
    @pytest.mark.asyncio
    async def test_prompt_resolution_eval_uses_result_artifact_instruction(
        self,
        eval_contract: str,
    ):
        """Test eval prompts preserve their structured result contract."""
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None,
            prompt_template=(
                "Evaluate the subject and write a rich report.\n" + eval_contract
            ),
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        assert resolved_prompt.endswith(FLOW_EVAL_SUCCESS_INSTRUCTION)
        assert "FLOW_EXECUTION_SUCCESS" not in resolved_prompt
        assert '{"status": "success"}' not in resolved_prompt
        assert "/workspace/result.json" in resolved_prompt
        assert "`pass` and `fail`" in resolved_prompt
        assert "`error`" in resolved_prompt

    @pytest.mark.asyncio
    async def test_truncate_filter_bounds_a_simple_resolved_placeholder(self):
        """`|truncate(N)` caps a webhook field at N bytes and marks the cut.

        A pull request body is whatever its author (often a dependency bot)
        chose to write. Injecting it verbatim is how a 200 KiB release-notes
        body ends up in a single execve string.
        """
        huge = "R" * 200_000
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={"payload": {"description": huge}},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None,
            prompt_template="Body: {{payload.description|truncate(1024)}}",
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        assert huge not in resolved_prompt
        assert "R" * 1024 in resolved_prompt
        assert "R" * 1025 not in resolved_prompt
        assert "[truncated by Preloop" in resolved_prompt
        assert "200000" in resolved_prompt

    @pytest.mark.asyncio
    async def test_placeholder_without_a_filter_is_left_unbounded(self):
        """Templates that ask for no cap keep the old verbatim behaviour."""
        body = "B" * 5000
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={"payload": {"description": body}},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None, prompt_template="Body: {{payload.description}}"
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        assert body in resolved_prompt
        assert "[truncated by Preloop" not in resolved_prompt

    @pytest.mark.asyncio
    async def test_the_same_field_can_carry_two_different_caps(self):
        """Dedup is on the raw placeholder text, not on the field name."""
        value = "X" * 4000
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={"payload": {"description": value}},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None,
            prompt_template=(
                "Short: {{payload.description|truncate(10)}}\n"
                "Long: {{payload.description|truncate(2000)}}"
            ),
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        # The cut marker is set off by a blank line, so each capped value
        # ends its own line. Both live in the data block, one entry each.
        assert "\n" + "X" * 10 + "\n\n[truncated by Preloop" in resolved_prompt
        assert "\n" + "X" * 2000 + "\n\n[truncated by Preloop" in resolved_prompt
        assert resolved_prompt.count('<field name="payload.description">') == 2
        assert "X" * 2001 not in resolved_prompt
        assert resolved_prompt.count("[truncated by Preloop") == 2

    @pytest.mark.parametrize(
        "audit_schema_marker",
        [
            # The schema ids actually present in the preset prompt texts:
            "preloop.cra.sbomaudit/v1",  # 004-sbom-verify
            "preloop.cra.releaseaudit/v1",  # 006-release-security-audit
            # preloop.cra.vulnscan/v1 (005) deliberately absent: since its
            # prompt carries a top-level "status" completion field it uses
            # the generic instruction (see test below).
        ],
    )
    @pytest.mark.asyncio
    async def test_prompt_resolution_audit_uses_verdict_instruction(
        self,
        audit_schema_marker: str,
    ):
        """Audit prompts get the verdict-contract confirmation instruction."""
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={},
            nats_client=MagicMock(),
        )
        orchestrator.flow = MagicMock(
            git_clone_config=None,
            prompt_template=(
                "As your FINAL action, write /workspace/result.json.\n"
                f'Required shape ({audit_schema_marker}): {{ "schema": '
                f'"{audit_schema_marker}", "verdict": "pass" }}'
            ),
        )

        resolved_prompt = await orchestrator._resolve_prompt()

        assert resolved_prompt.endswith(FLOW_AUDIT_SUCCESS_INSTRUCTION)
        # result.json + verdict is the confirmation channel...
        assert '"verdict"' in resolved_prompt
        assert '"pass_with_findings"' in resolved_prompt
        # ...but the sentinel is NOT forbidden (unlike eval): it stays
        # available, and required for shapes without a top-level verdict.
        assert "FLOW_EXECUTION_SUCCESS" in resolved_prompt
        assert "allowed and harmless" in resolved_prompt
        assert "bare status object" in resolved_prompt

    def test_instruction_selection_audit_vs_eval_vs_generic(self):
        """Contract routing: eval wins first, then audit, else generic."""
        assert (
            _success_instruction_for_prompt("shape: preloop.eval.result/v1")
            is FLOW_EVAL_SUCCESS_INSTRUCTION
        )
        assert (
            _success_instruction_for_prompt("shape: preloop.cra.releaseaudit/v1")
            is FLOW_AUDIT_SUCCESS_INSTRUCTION
        )
        assert (
            _success_instruction_for_prompt("Fix the bug and open a PR.")
            is FLOW_SUCCESS_INSTRUCTION
        )
        # 005's vulnscan contract carries a top-level "status" completion
        # field (preset revision #283), so it routes to the GENERIC
        # instruction whose result.json-status branch matches its contract;
        # the audit instruction's no-verdict sentinel fallback would be
        # misleading for it.
        assert (
            _success_instruction_for_prompt("shape: preloop.cra.vulnscan/v1")
            is FLOW_SUCCESS_INSTRUCTION
        )
        # The due-diligence contract's verdict vocabulary
        # ("recorded" | "error") is not a recognized completion
        # confirmation, so it keeps the generic sentinel instruction.
        assert (
            _success_instruction_for_prompt("shape: preloop.cra.duediligence/v1")
            is FLOW_SUCCESS_INSTRUCTION
        )

    @pytest.mark.asyncio
    async def test_prompt_resolution_nested(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test nested placeholder resolution."""
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify nested placeholders were resolved
            resolved = orchestrator.execution_log.resolved_input_prompt
            assert "Bug in authentication" in resolved
            assert "Users cannot login" in resolved
            assert "{{" not in resolved  # No unresolved placeholders

    @pytest.mark.asyncio
    async def test_prompt_resolution_missing_placeholder(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        mock_agent_executor,
    ):
        """Test handling of missing placeholders."""
        event_data = {
            "source": "github",
            "type": "issue_created",
            "payload": {},  # Missing issue data
        }

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution succeeded even with missing placeholders
            assert orchestrator.execution_log.status == "SUCCEEDED"
            # Unresolved placeholders should remain in template
            assert "{{" in orchestrator.execution_log.resolved_input_prompt

    @pytest.mark.asyncio
    async def test_execution_context_without_ai_model(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test execution context when no AI model is specified."""
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution succeeded without AI model
            assert orchestrator.execution_log.status == "SUCCEEDED"
            assert orchestrator.ai_model is None

    @pytest.mark.skip(reason="AIModel table migration not yet created")
    @pytest.mark.asyncio
    async def test_execution_context_with_ai_model(
        self,
        db_session: Session,
        mock_nats_client,
        event_data,
    ):
        """Test execution context includes AI model details."""
        # This test will be re-enabled once ai_model table migration is created
        pass

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("realtime_reads")
    async def test_nats_updates_published(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test that NATS updates are published at each stage."""
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify NATS publish was called multiple times
            assert mock_nats_client.publish.call_count >= 3

            # Verify subject format
            first_call = mock_nats_client.publish.call_args_list[0]
            subject = first_call[0][0]
            assert subject.startswith("flow-updates.")

    @pytest.mark.asyncio
    async def test_nats_client_not_connected(
        self,
        db_session: Session,
        test_flow: Flow,
        event_data,
        mock_agent_executor,
    ):
        """Test handling when NATS client is not connected."""
        mock_nats = AsyncMock()
        mock_nats.is_connected = False
        mock_nats.publish = AsyncMock()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats,
            )

            # Should not raise error even if NATS is unavailable
            await orchestrator.run()

            # Verify execution succeeded despite NATS issues
            assert orchestrator.execution_log.status == "SUCCEEDED"
            # NATS publish should not have been called
            mock_nats.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_lifecycle_states(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test that execution goes through correct lifecycle states."""
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Check final state
            assert orchestrator.execution_log.status == "SUCCEEDED"

            # Verify timestamps
            assert orchestrator.execution_log.start_time is not None
            assert orchestrator.execution_log.created_at is not None

    @pytest.mark.asyncio
    async def test_agent_config_passed_to_context(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test that agent_config is included in execution context."""
        # Set specific agent config
        test_flow.agent_config = {"max_iterations": 20, "custom_param": "value"}
        db_session.commit()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution succeeded with custom config
            assert orchestrator.execution_log.status == "SUCCEEDED"
            assert orchestrator.flow.agent_config["max_iterations"] == 20
            assert orchestrator.flow.agent_config["custom_param"] == "value"

    @pytest.mark.asyncio
    async def test_allowed_mcp_servers_in_context(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test that allowed_mcp_servers are included in context."""
        # Set MCP server restrictions
        test_flow.allowed_mcp_servers = ["github", "slack"]
        db_session.commit()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            assert orchestrator.execution_log.status == "SUCCEEDED"
            assert orchestrator.flow.allowed_mcp_servers == ["github", "slack"]

    @pytest.mark.asyncio
    async def test_trigger_event_details_stored(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test that trigger event details are stored in execution log."""
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify event details were stored
            assert orchestrator.execution_log.trigger_event_details is not None
            assert (
                orchestrator.execution_log.trigger_event_details["source"] == "github"
            )
            assert (
                orchestrator.execution_log.trigger_event_details["type"]
                == "issue_created"
            )
            assert (
                orchestrator.execution_log.trigger_event_details["payload"]["issue"][
                    "title"
                ]
                == "Bug in authentication"
            )

    @pytest.mark.asyncio
    async def test_error_handling_during_execution(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test error handling when an exception occurs during execution."""

        # Patch _prepare_execution_context to raise an exception
        # (this is called after execution log is created)
        with patch.object(
            FlowExecutionOrchestrator,
            "_prepare_execution_context",
            side_effect=Exception("Test error"),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution was marked as FAILED
            assert orchestrator.execution_log is not None
            assert orchestrator.execution_log.status == "FAILED"
            assert "Test error" in orchestrator.execution_log.error_message
            assert orchestrator.execution_log.end_time is not None

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("realtime_reads")
    async def test_nats_publish_error_handling(
        self,
        db_session: Session,
        test_flow: Flow,
        event_data,
        mock_agent_executor,
    ):
        """Test handling NATS publish errors."""
        # Mock NATS client that raises errors when publishing
        mock_nats = AsyncMock()
        mock_nats.is_connected = True
        mock_nats.publish = AsyncMock(side_effect=Exception("NATS publish failed"))

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats,
            )

            # Should not raise error even if NATS publish fails
            await orchestrator.run()

            # Verify execution succeeded despite NATS errors
            assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.asyncio
    async def test_execution_log_not_created_nats_warning(
        self,
        db_session: Session,
        test_flow: Flow,
        event_data,
    ):
        """Test NATS publish warning when execution log not created yet."""
        mock_nats = AsyncMock()
        mock_nats.is_connected = True

        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data=event_data,
            nats_client=mock_nats,
        )

        # Try to publish update before execution log is created
        await orchestrator._publish_update("test", {"data": "value"})

        # Should not raise error, just skip publishing
        mock_nats.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_prompt_resolution_with_resolver_error(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test prompt resolution when a resolver raises an error."""
        # Update template to use a resolver that will fail
        test_flow.prompt_template = (
            "Project: {{project.name}} Issue: {{payload.issue.title}}"
        )
        db_session.commit()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution succeeded even with resolver errors
            assert orchestrator.execution_log.status == "SUCCEEDED"
            # Project resolver should have failed but left placeholder
            assert (
                "{{project.name}}" in orchestrator.execution_log.resolved_input_prompt
            )

    @pytest.mark.asyncio
    async def test_prompt_resolution_returns_none(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test prompt resolution when resolver returns None."""
        # Use a placeholder that will resolve to None
        test_flow.prompt_template = "Account: {{account.nonexistent}}"
        db_session.commit()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution succeeded
            assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.asyncio
    async def test_simple_resolve_exception_handling(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        mock_agent_executor,
    ):
        """Test simple_resolve handles exceptions gracefully."""
        # Event data with non-dict value in path
        event_data = {
            "source": "github",
            "type": "test",
            "payload": "string_value",  # Not a dict
        }

        test_flow.prompt_template = "{{payload.nested.value}}"
        db_session.commit()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Should succeed even with resolution errors
            assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.skip(
        reason="FK constraint prevents creating flow with non-existent account. "
        "This edge case cannot occur in production. Coverage tested via code review."
    )
    @pytest.mark.asyncio
    async def test_temporary_api_token_creation_account_not_found(
        self,
        db_session: Session,
        mock_nats_client,
        event_data,
        mock_agent_executor,
        test_flow: Flow,
    ):
        """Test handling when account not found for API token creation."""
        # This scenario is prevented by FK constraint in production
        pass

    @pytest.mark.asyncio
    async def test_temporary_api_token_creation_error(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test handling when API token creation raises an error."""
        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=mock_agent_executor,
            ),
            patch.object(
                FlowExecutionOrchestrator,
                "_create_temporary_api_token",
                side_effect=Exception("Token creation failed"),
            ),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            # Should handle error during token creation
            # The actual exception will be caught in _create_temporary_api_token
            # but let's test the flow continues
            await orchestrator.run()

    def test_create_temporary_api_token_uses_primary_user_and_runtime_context(
        self,
        db_session: Session,
        test_flow: Flow,
        test_user: User,
        mock_nats_client: AsyncMock,
    ) -> None:
        """Temporary flow credentials should use the primary account user and runtime context."""
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={"source": "test"},
            nats_client=mock_nats_client,
        )
        orchestrator.flow = test_flow
        execution = running_execution(db_session, test_flow)
        execution_id = execution.id

        with patch.object(orchestrator, "execution_log", execution):
            token_value, token_id = orchestrator._create_temporary_api_token()

        assert token_value is not None
        assert token_id is not None

        stored_key = crud_api_key.get(db_session, id=token_id)
        assert stored_key is not None
        assert stored_key.user_id == test_user.id
        assert stored_key.account_id == test_user.account_id
        assert stored_key.key is None
        assert stored_key.key_hash is not None
        assert orchestrator.runtime_session is not None
        runtime_session = crud_runtime_session.get_by_source(
            db_session,
            account_id=test_user.account_id,
            session_source_type="flow_execution",
            session_source_id=str(execution_id),
        )
        assert runtime_session is not None
        assert runtime_session.id == orchestrator.runtime_session.id
        assert stored_key.context_data is not None
        assert stored_key.context_data["flow_execution_id"] == str(execution_id)
        assert stored_key.context_data["runtime_session_id"] == str(runtime_session.id)
        assert stored_key.context_data["runtime_principal"]["type"] == "flow_execution"
        assert stored_key.context_data["runtime_principal"]["id"] == str(execution_id)
        assert (
            stored_key.context_data["runtime_principal"]["username"]
            == test_user.username
        )

    @pytest.mark.asyncio
    async def test_bearer_token_end_to_end(
        self,
        db_session: Session,
        test_flow: Flow,
        test_user: User,
        mock_nats_client: AsyncMock,
    ) -> None:
        """Resolve the primary account user's key from its bearer value."""
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={"source": "test"},
            nats_client=mock_nats_client,
        )
        orchestrator.flow = test_flow
        execution = running_execution(db_session, test_flow)
        with patch.object(orchestrator, "execution_log", execution):
            token, key_id = orchestrator._create_temporary_api_token()
        assert token is not None
        assert key_id is not None

        from preloop.services.model_gateway_auth import authenticate_bearer_token

        res = await authenticate_bearer_token(token, db_session)
        assert res is not None
        assert res.user.id == test_user.id
        assert res.account_id == test_user.account_id
        assert res.api_key_id == key_id

    @pytest.mark.parametrize("builtin", [False, True])
    @pytest.mark.parametrize("foreign", [False, True])
    def test_temporary_api_token_requires_existing_execution(
        self,
        db_session: Session,
        test_flow: models.Flow,
        mock_nats_client: AsyncMock,
        test_user: models.User,
        foreign: bool,
        builtin: bool,
    ) -> None:
        """Check the public writer and the worker before credential preparation."""
        from preloop.models.crud import CRUDBase
        from preloop.services.flow_runtime_token import create_flow_runtime_token

        execution_id = uuid4()
        if foreign:
            other = crud_account.create(
                db_session, obj_in={"organization_name": "Other account"}
            )
            _, execution = flow_run(db_session, other.id)
            execution_id = UUID(str(execution.id))

        with pytest.raises(ValueError, match="Runtime source unavailable"):
            crud_runtime_session.upsert_by_source(
                db_session,
                account_id=test_flow.account_id,
                session_source_type="flow_execution",
                session_source_id=str(execution_id),
            )

        assert (
            crud_runtime_session.get_by_source(
                db_session,
                account_id=test_flow.account_id,
                session_source_type="flow_execution",
                session_source_id=str(execution_id),
            )
            is None
        )

        flow = test_flow
        if builtin:
            flow = CRUDBase(models.Flow).update(
                db_session, db_obj=test_flow, obj_in={"builtin_agent": True}
            )
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=flow.id,
            trigger_event_data=(
                {"_conversation_owner_user_id": str(test_user.id)} if builtin else {}
            ),
            nats_client=mock_nats_client,
        )
        orchestrator.flow = flow
        target = models.FlowExecution(
            id=execution_id, flow_id=flow.id, status="RUNNING"
        )
        with (
            patch.object(orchestrator, "execution_log", target),
            patch(
                "preloop.services.flow_orchestrator.create_flow_runtime_token",
                wraps=create_flow_runtime_token,
            ) as request,
            patch.object(
                crud_api_key, "create_runtime_key", side_effect=AssertionError
            ) as mint,
            patch("preloop.services.flow_orchestrator.emit_account_event") as emit,
            patch("preloop.plugins.base.get_plugin_manager") as plugins,
        ):
            assert orchestrator._create_temporary_api_token() == (None, None)
        request.assert_not_called()
        mint.assert_not_called()
        emit.assert_not_called()
        audit = plugins.return_value.get_service.return_value.log_runtime_session_event
        audit.assert_not_called()
        assert orchestrator.runtime_session is None

        assert not crud_runtime_session.ordinary_source(
            db_session, flow.account_id, "flow_execution", str(execution_id)
        )

    @pytest.mark.asyncio
    async def test_temporary_api_token_cleanup_token_not_found(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test cleanup when temporary API token not found."""
        import uuid

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            # Set a non-existent token ID
            orchestrator.temporary_api_key_id = uuid.uuid4()

            await orchestrator.run()

            # Should succeed and handle missing token gracefully
            assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.skip(
        reason="Cleanup error handling is difficult to test with mocks. "
        "Error path tested via code review."
    )
    @pytest.mark.asyncio
    async def test_temporary_api_token_cleanup_error(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Test handling error during API token cleanup."""
        # Error handling verified via code review
        pass

    @pytest.mark.asyncio
    async def test_agent_start_error(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test handling when agent start fails."""
        # Mock agent executor that fails to start
        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(side_effect=Exception("Agent start failed"))

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution was marked as FAILED
            assert orchestrator.execution_log.status == "FAILED"
            assert "Agent start failed" in orchestrator.execution_log.error_message

    @pytest.mark.asyncio
    async def test_monitor_agent_execution_error(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test handling error during agent monitoring."""
        # Mock agent executor that fails during monitoring
        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(return_value="session-123")
        mock_executor.get_status = AsyncMock(side_effect=Exception("Monitoring error"))
        mock_executor.stop = AsyncMock()
        mock_executor.cleanup = AsyncMock()

        # Mock stream_logs to return empty async iterator
        async def empty_logs(session_ref):
            if False:  # Never executes, but makes this an async generator
                yield

        mock_executor.stream_logs = empty_logs

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution was marked as FAILED with monitoring error
            assert orchestrator.execution_log.status == "FAILED"
            assert "Monitoring error" in orchestrator.execution_log.error_message

    @pytest.mark.asyncio
    async def test_agent_execution_timeout(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test handling when agent execution times out."""
        # Mock agent executor that never completes
        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(return_value="session-123")
        mock_executor.get_status = AsyncMock(return_value=AgentStatus.RUNNING)
        mock_executor.stop = AsyncMock()
        mock_executor.stream_logs = AsyncMock()

        # Mock asyncio.sleep to speed up test
        async def fast_sleep(seconds):
            pass

        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=mock_executor,
            ),
            patch(
                "preloop.services.flow_orchestrator.asyncio.sleep",
                side_effect=fast_sleep,
            ),
            patch.object(
                FlowExecutionOrchestrator, "_monitor_agent_execution"
            ) as mock_monitor,
        ):
            # Mock timeout scenario
            mock_monitor.return_value = {
                "status": "FAILED",
                "error_message": "Execution timed out after 3600 seconds",
                "actions_taken": [],
                "mcp_usage_logs": [],
            }

            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify execution was marked as FAILED due to timeout
            assert orchestrator.execution_log.status == "FAILED"
            assert "timed out" in orchestrator.execution_log.error_message.lower()

    @pytest.mark.asyncio
    async def test_result_artifact_persisted_end_to_end(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """The artifact returned by the executor lands in flow_execution.result.

        Covers the orchestrator wiring: _monitor_agent_execution's returned
        dict -> FlowExecutionUpdate.result -> DB (success path).
        """
        from preloop.models.models.flow_execution import FlowExecution

        artifact = {
            "schema": "preloop.eval.result/v1",
            "status": "pass",
            "summary": "all checks green",
            "metrics": {"latency_ms": 12},
        }
        mock_agent_executor.get_result_artifact = AsyncMock(return_value=artifact)

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            assert orchestrator.execution_log.status == "SUCCEEDED"
            mock_agent_executor.get_result_artifact.assert_awaited()

            # Re-read from the DB: the JSONB column must round-trip.
            persisted = (
                db_session.query(FlowExecution)
                .filter(FlowExecution.id == orchestrator.execution_log.id)
                .one()
            )
            assert persisted.result == artifact

    @pytest.mark.asyncio
    async def test_evidence_archive_persisted(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
        evidence_archive: bytes,
    ):
        """The evidence pack captured before cleanup lands in the DB.

        Covers the wiring: get_evidence_archive (executor, pre-cleanup) ->
        orchestrator stash -> flow_execution.evidence_archive at finalize.
        """
        from preloop.models.models.flow_execution import FlowExecution

        archive = evidence_archive
        mock_agent_executor.get_result_artifact = AsyncMock(
            return_value={"status": "success"}
        )
        mock_agent_executor.get_evidence_archive = AsyncMock(return_value=archive)

        # Exercise inline legacy persistence when artifact-store ingestion is
        # unavailable; normal ingestion stores the pack outside the row.
        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=mock_agent_executor,
            ),
            patch.object(
                FlowExecutionOrchestrator, "_ingest_legacy_evidence", return_value=None
            ),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            assert orchestrator.execution_log.status == "SUCCEEDED"
            mock_agent_executor.get_evidence_archive.assert_awaited()

            persisted = (
                db_session.query(FlowExecution)
                .filter(FlowExecution.id == orchestrator.execution_log.id)
                .one()
            )
            persisted_archive = bytes(persisted.evidence_archive)
            with tarfile.open(
                fileobj=io.BytesIO(persisted_archive), mode="r:gz"
            ) as pack:
                member = pack.extractfile("evidence.txt")
                assert member is not None
                assert member.read() == b"Example execution evidence\n"

    @pytest.mark.asyncio
    async def test_dossier_evidence_matches_captured_pack_before_persist(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
        evidence_archive: bytes,
    ):
        """dossier_manifest.evidence must not lag the captured evidence pack.

        Regression for issue #506: the dossier is built before the captured
        archive is persisted on the execution row, so load_evidence still
        reports "missing" at that point. The orchestrator's in-memory receipt
        must drive the dossier so result.dossier_manifest and
        evidence-status agree that the pack is available.
        """
        import hashlib

        from preloop.models.models.flow_execution import FlowExecution

        archive = evidence_archive
        mock_agent_executor.get_result_artifact = AsyncMock(
            return_value={"status": "success"}
        )
        mock_agent_executor.get_evidence_archive = AsyncMock(return_value=archive)

        # Exercise inline legacy persistence when artifact-store ingestion is
        # unavailable; normal ingestion stores the pack outside the row.
        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=mock_agent_executor,
            ),
            patch.object(
                FlowExecutionOrchestrator, "_ingest_legacy_evidence", return_value=None
            ),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )
            orchestrator._product_evidence_context = {"product_evidence": True}
            await orchestrator.run()

            assert orchestrator.execution_log.status == "SUCCEEDED"
            persisted = (
                db_session.query(FlowExecution)
                .filter(FlowExecution.id == orchestrator.execution_log.id)
                .one()
            )
            persisted_archive = bytes(persisted.evidence_archive)
            with tarfile.open(
                fileobj=io.BytesIO(persisted_archive), mode="r:gz"
            ) as pack:
                member = pack.extractfile("evidence.txt")
                assert member is not None
                assert member.read() == b"Example execution evidence\n"
            evidence = persisted.result["dossier_manifest"]["evidence"]
            assert evidence["status"] == "available"
            assert evidence["transport"] == "legacy"
            assert evidence["sha256"] == hashlib.sha256(persisted_archive).hexdigest()
            assert persisted.evidence_receipt["status"] == "available"

    @pytest.mark.asyncio
    async def test_no_evidence_archive_leaves_column_null(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        mock_agent_executor,
    ):
        """Executors returning no archive (or none captured) persist NULL."""
        from preloop.models.models.flow_execution import FlowExecution

        mock_agent_executor.get_result_artifact = AsyncMock(return_value=None)
        mock_agent_executor.get_evidence_archive = AsyncMock(return_value=None)

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            persisted = (
                db_session.query(FlowExecution)
                .filter(FlowExecution.id == orchestrator.execution_log.id)
                .one()
            )
            assert persisted.evidence_archive is None

    @pytest.mark.asyncio
    async def test_result_artifact_persisted_on_failure_path(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """A run that fails during monitoring still keeps its artifact.

        The agent may have written result.json before the monitor gave up;
        every terminal path of _monitor_agent_execution must capture it.
        """
        from preloop.models.models.flow_execution import FlowExecution

        artifact = {
            "schema": "preloop.eval.result/v1",
            "status": "error",
            "summary": "run aborted mid-eval",
        }

        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(return_value="session-123")
        mock_executor.get_status = AsyncMock(side_effect=Exception("Monitoring error"))
        mock_executor.stop = AsyncMock()
        mock_executor.cleanup = AsyncMock()
        mock_executor.get_result_artifact = AsyncMock(return_value=artifact)

        async def empty_logs(session_ref):
            if False:  # Never executes, but makes this an async generator
                yield

        mock_executor.stream_logs = empty_logs

        async def fast_sleep(seconds):
            pass

        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=mock_executor,
            ),
            patch(
                "preloop.services.flow_orchestrator.asyncio.sleep",
                side_effect=fast_sleep,
            ),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            assert orchestrator.execution_log.status == "FAILED"
            mock_executor.get_result_artifact.assert_awaited()

            persisted = (
                db_session.query(FlowExecution)
                .filter(FlowExecution.id == orchestrator.execution_log.id)
                .one()
            )
            assert persisted.result == artifact

    @pytest.mark.asyncio
    async def test_user_stop_command(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test handling user stop command."""
        import asyncio

        # Mock agent executor
        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(return_value="session-123")
        mock_executor.get_status = AsyncMock(return_value=AgentStatus.RUNNING)
        mock_executor.stop = AsyncMock()
        mock_executor.stream_logs = AsyncMock(return_value=iter([]))

        captured_handler = None

        async def mock_subscribe(subject, cb):
            nonlocal captured_handler
            captured_handler = cb
            return AsyncMock()

        mock_nats_client.subscribe = mock_subscribe

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            # Start the orchestrator in background
            run_task = asyncio.create_task(orchestrator.run())

            # Wait for subscription to be set up
            await asyncio.sleep(0.2)

            # Simulate user sending stop command
            if captured_handler:
                mock_msg = AsyncMock()
                mock_msg.data.decode.return_value = json.dumps({"command": "stop"})
                await captured_handler(mock_msg)

            # Wait for run to complete
            await asyncio.sleep(0.2)
            run_task.cancel()

            try:
                await run_task
            except asyncio.CancelledError:
                # Expected when cancelling the orchestrator run task in the test.
                pass

    @pytest.mark.asyncio
    async def test_unknown_command_type(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test handling unknown command type."""
        import asyncio

        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(return_value="session-123")
        mock_executor.get_status = AsyncMock(return_value=AgentStatus.SUCCEEDED)
        mock_executor.get_result = AsyncMock(
            return_value=AgentExecutionResult(
                status=AgentStatus.SUCCEEDED,
                session_reference="session-123",
                output_summary="Done",
                actions_taken=None,
                exit_code=0,
            )
        )
        mock_executor.stream_logs = AsyncMock(return_value=iter([]))

        captured_handler = None

        async def mock_subscribe(subject, cb):
            nonlocal captured_handler
            captured_handler = cb
            return AsyncMock()

        mock_nats_client.subscribe = mock_subscribe

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            run_task = asyncio.create_task(orchestrator.run())

            # Wait for subscription
            await asyncio.sleep(0.2)

            # Send unknown command
            if captured_handler:
                mock_msg = AsyncMock()
                mock_msg.data.decode.return_value = json.dumps(
                    {"command": "unknown_command"}
                )
                await captured_handler(mock_msg)

            await asyncio.sleep(0.2)

            try:
                await run_task
            except Exception:
                # Run task may still be active; ignore cleanup races in this test.
                pass

    @pytest.mark.asyncio
    async def test_command_subscription_error(
        self,
        db_session: Session,
        test_flow: Flow,
        event_data,
        mock_agent_executor,
    ):
        """Test handling error when setting up command subscription."""
        # Mock NATS that fails to subscribe
        mock_nats = AsyncMock()
        mock_nats.is_connected = True
        mock_nats.subscribe = AsyncMock(side_effect=Exception("Subscription failed"))
        mock_nats.publish = AsyncMock()

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats,
            )

            await orchestrator.run()

            # Execution should still succeed
            assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.asyncio
    async def test_execution_log_update_error(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
    ):
        """Test handling error when updating execution log fails."""
        from preloop.models import crud

        # Mock agent executor
        mock_executor = AsyncMock()
        mock_executor.start = AsyncMock(side_effect=Exception("Agent failed"))

        # Mock crud_flow_execution.update to fail
        original_update = crud.crud_flow_execution.update

        def mock_update_with_error(*args, **kwargs):
            if kwargs.get("obj_in").status == "FAILED":
                raise Exception("Database update failed")
            return original_update(*args, **kwargs)

        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=mock_executor,
            ),
            patch(
                "preloop.models.crud.crud_flow_execution.update",
                side_effect=mock_update_with_error,
            ),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            # Should handle update error gracefully
            await orchestrator.run()

            # Execution log exists but update might have failed
            assert orchestrator.execution_log is not None

    @pytest.mark.asyncio
    async def test_ai_model_query_with_uuid_conversion(
        self,
        db_session: Session,
        mock_nats_client,
        event_data,
        mock_agent_executor,
        test_account: Account,
    ):
        """Test AI model query with UUID string conversion."""
        from preloop.models.crud import crud_flow
        from preloop.models.schemas.flow import FlowCreate
        from uuid import uuid4

        # Create an AI model
        ai_model_id = uuid4()
        ai_model = ai_model_with_secret(
            id=str(ai_model_id),
            name="Test Model",
            model_identifier="gpt-5.4",
            provider_name="openai",
            api_endpoint="https://api.openai.com/v1",
            api_key="test-key",
            model_parameters={},
        )
        db_session.add(ai_model)
        db_session.commit()

        # Create flow with AI model
        flow_in = FlowCreate(
            name="Test Flow with AI Model",
            description="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],  # Use array field
            prompt_template="Test",
            agent_type="openhands",
            agent_config={},
            account_id=test_account.id,
            ai_model_id=str(ai_model_id),
        )
        flow = crud_flow.create(
            db=db_session, flow_in=flow_in, account_id=test_account.id
        )

        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=mock_agent_executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )

            await orchestrator.run()

            # Verify AI model was loaded
            assert orchestrator.ai_model is not None
            assert orchestrator.ai_model.name == "Test Model"
            assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.asyncio
    async def test_gemini_flow_keeps_gateway_enabled_model_routing(
        self,
        db_session: Session,
        mock_nats_client,
        test_account: Account,
    ):
        """Gemini should now retain full gateway routing when configured."""
        from uuid import uuid4

        ai_model = ai_model_with_secret(
            id=str(uuid4()),
            name="Gemini Gateway Model",
            model_identifier="gemini-2.5-pro",
            provider_name="google",
            api_endpoint="https://generativelanguage.googleapis.com/v1beta",
            api_key="gemini-secret",
            model_parameters={},
            meta_data={
                "gateway": {
                    "enabled": True,
                    "url": "https://review.preloop.ai/openai/v1",
                    "model_alias": "gemini/gemini-2.5-pro",
                }
            },
        )
        db_session.add(ai_model)
        db_session.commit()

        test_flow = crud_flow.create(
            db=db_session,
            flow_in=FlowCreate(
                name="Gemini Gateway Flow",
                description="Test Gemini gateway routing",
                trigger_event_source="github",
                trigger_event_types=["issue_created"],
                prompt_template="Handle {{payload.issue.title}}",
                agent_type="gemini",
                agent_config={},
                account_id=test_account.id,
                ai_model_id=str(ai_model.id),
            ),
            account_id=test_account.id,
        )

        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "github",
                "type": "issue_created",
                "payload": {"issue": {"title": "Test issue"}},
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()

        execution_context = await orchestrator._prepare_execution_context()

        assert execution_context["model_gateway_enabled"] is True
        assert execution_context["model_provider"] == "preloop"
        assert execution_context["model_identifier"] == "gemini/gemini-2.5-pro"
        assert (
            execution_context["model_endpoint"] == "https://review.preloop.ai/openai/v1"
        )
        assert execution_context["model_api_key"] is None
        assert "model_gateway_disabled_reason" not in execution_context
        # Harness waits (the Codex stream idle bound) are kept inside it.
        assert (
            execution_context["flow_timeout_seconds"]
            == orchestrator._execution_timeout_budget().seconds
        )

    def test_resolve_trigger_project_id_prefers_event_project(
        self, db_session: Session, test_flow: Flow, mock_nats_client
    ):
        """Webhook project should win over flow.trigger_project_ids[0]."""
        android_id = str(uuid4())
        ios_id = str(uuid4())
        test_flow.trigger_project_ids = [ios_id, android_id]

        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "gitlab",
                "account_id": str(test_flow.account_id),
                "tracker_id": str(uuid4()),
                "project_id": android_id,
                "payload": {
                    "project": {"path_with_namespace": "spacecode/preloop-android"}
                },
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()

        assert orchestrator._resolve_trigger_project_id() == android_id

    def test_payload_matches_selected_project_without_tracker_id(
        self,
        db_session: Session,
        test_flow: Flow,
        test_account: Account,
        mock_nats_client,
    ):
        """A CI payload names one selected project, not trigger_project_ids[0]."""
        admin = _gitlab_project(
            db_session,
            test_account.id,
            name="Preloop Admin",
            slug="spacecode/preloop-admin",
            identifier="1",
        )
        enterprise = _gitlab_project(
            db_session,
            test_account.id,
            name="Preloop Enterprise",
            slug=None,
            identifier="21",
        )
        test_flow.trigger_project_ids = [str(admin.id), str(enterprise.id)]
        test_flow.git_clone_config = {"enabled": True, "repositories": []}
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "gitlab",
                "type": "merge_request_updated",
                "payload": {
                    "project": {
                        "id": 21,
                        "path_with_namespace": "spacecode/preloop-ee",
                        "git_http_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
                        "web_url": "https://gitlab.example.com/spacecode/preloop-ee",
                    }
                },
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()

        assert orchestrator._resolve_trigger_project_id() == str(enterprise.id)
        clone = orchestrator._git_clone_config_for_trigger()
        assert clone["repositories"] == [
            {
                "project_id": str(enterprise.id),
                "clone_path": "/workspace",
                "repository_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
            }
        ]

    def test_payload_outside_selected_projects_is_not_the_first_project(
        self,
        db_session: Session,
        test_flow: Flow,
        test_account: Account,
        mock_nats_client,
    ):
        """A repository the flow did not select is not replaced with another."""
        admin = _gitlab_project(
            db_session,
            test_account.id,
            name="Preloop Admin",
            slug="spacecode/preloop-admin",
            identifier="1",
        )
        test_flow.trigger_project_ids = [str(admin.id)]
        test_flow.git_clone_config = {
            "enabled": True,
            "repositories": [
                {
                    "repository_url": "https://gitlab.example.com/spacecode/preloop-admin.git",
                    "project_id": str(admin.id),
                }
            ],
        }
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "project": {
                        "id": 21,
                        "path_with_namespace": "spacecode/preloop-ee",
                        "git_http_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
                    }
                },
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()

        assert orchestrator._resolve_trigger_project_id() is None
        assert orchestrator._git_clone_config_for_trigger()["repositories"] == []

    def test_unrestricted_flow_matches_payload_against_the_account(
        self,
        db_session: Session,
        test_flow: Flow,
        test_account: Account,
        mock_nats_client,
    ):
        """No selected repositories means the payload may name any account project."""
        enterprise = _gitlab_project(
            db_session,
            test_account.id,
            name="Preloop Enterprise",
            slug="spacecode/preloop-ee",
            identifier="21",
        )
        test_flow.trigger_project_ids = []
        test_flow.git_clone_config = {"enabled": True, "repositories": []}
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "project": {
                        "id": 21,
                        "path_with_namespace": "spacecode/preloop-ee",
                    }
                },
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()

        assert orchestrator._resolve_trigger_project_id() == str(enterprise.id)

    def test_clone_list_keeps_only_the_payload_repository(
        self, db_session: Session, test_flow: Flow, mock_nats_client
    ):
        """Several configured clone URLs narrow to the one the payload names."""
        test_flow.trigger_project_ids = []
        test_flow.git_clone_config = {
            "enabled": True,
            "repositories": [
                {
                    "repository_url": "https://gitlab.example.com/spacecode/preloop-admin.git"
                },
                {
                    "repository_url": "https://gitlab.example.com/spacecode/preloop-ee.git"
                },
            ],
        }
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "project": {
                        "path_with_namespace": "spacecode/preloop-ee",
                        "git_http_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
                    }
                },
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()

        clone = orchestrator._git_clone_config_for_trigger()
        assert clone["repositories"] == [
            {"repository_url": "https://gitlab.example.com/spacecode/preloop-ee.git"}
        ]

    @pytest.mark.skip(
        reason="FK constraint prevents creating flow with non-existent AI model. "
        "This edge case cannot occur in production. Coverage tested via code review."
    )
    @pytest.mark.asyncio
    async def test_ai_model_not_found_warning(
        self,
        db_session: Session,
        mock_nats_client,
        event_data,
        mock_agent_executor,
        test_flow: Flow,
    ):
        """Test warning when AI model not found."""
        # This scenario is prevented by FK constraint in production
        pass


class TestPayloadRepositorySelection:
    """Selection logic that does not need a migrated database."""

    def _orchestrator(self, flow, event):
        orchestrator = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
        orchestrator.flow = flow
        orchestrator.db = MagicMock()
        orchestrator.trigger_event_data = event
        return orchestrator

    def test_identifier_match_beats_the_first_selected_project(self):
        """Project 21 is selected even when another project is listed first."""
        from types import SimpleNamespace

        admin_id = "admin"
        enterprise_id = "enterprise"
        flow = SimpleNamespace(
            trigger_project_ids=[admin_id, enterprise_id],
            git_clone_config={"enabled": True, "repositories": []},
            account_id="acct",
        )
        event = {
            "source": "gitlab",
            "payload": {
                "project": {
                    "id": 21,
                    "path_with_namespace": "spacecode/preloop-ee",
                    "git_http_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
                }
            },
        }
        orchestrator = self._orchestrator(flow, event)
        enterprise = SimpleNamespace(id=enterprise_id, slug=None, identifier="21")
        orchestrator._projects_matching_identity = lambda identity, selected: (
            [(enterprise, "gitlab")] if selected == {admin_id, enterprise_id} else []
        )

        assert orchestrator._resolve_trigger_project_id() == enterprise_id
        clone = orchestrator._git_clone_config_for_trigger()
        assert clone["repositories"][0]["project_id"] == enterprise_id
        assert (
            clone["repositories"][0]["repository_url"]
            == "https://gitlab.example.com/spacecode/preloop-ee.git"
        )

    def test_unselected_repository_does_not_fall_back(self):
        """A payload outside the selection is not cloned as the first project."""
        from types import SimpleNamespace

        flow = SimpleNamespace(
            trigger_project_ids=["admin"],
            git_clone_config={
                "enabled": True,
                "repositories": [
                    {
                        "project_id": "admin",
                        "repository_url": "https://gitlab.example.com/spacecode/preloop-admin.git",
                    }
                ],
            },
            account_id="acct",
        )
        event = {
            "source": "gitlab",
            "payload": {
                "project": {
                    "id": 21,
                    "path_with_namespace": "spacecode/preloop-ee",
                }
            },
        }
        orchestrator = self._orchestrator(flow, event)
        orchestrator._projects_matching_identity = lambda identity, selected: []

        assert orchestrator._resolve_trigger_project_id() is None
        with patch("preloop.services.flow_orchestrator.logger.warning") as warning:
            clone = orchestrator._git_clone_config_for_trigger()
        assert clone["repositories"] == []
        warning.assert_called_once()
        assert "no repository will be cloned" in warning.call_args.args[0]

    def test_unrestricted_flow_accepts_an_account_project(self):
        """With no selection, the payload may name any project on the account."""
        from types import SimpleNamespace

        flow = SimpleNamespace(
            trigger_project_ids=[],
            git_clone_config={"enabled": True, "repositories": []},
            account_id="acct",
        )
        event = {
            "source": "gitlab",
            "payload": {"project": {"path_with_namespace": "spacecode/preloop-ee"}},
        }
        orchestrator = self._orchestrator(flow, event)
        project = SimpleNamespace(
            id="enterprise", slug="spacecode/preloop-ee", identifier="21"
        )

        def projects(identity, selected):
            assert selected is None
            return [(project, "gitlab")]

        orchestrator._projects_matching_identity = projects
        assert orchestrator._resolve_trigger_project_id() == "enterprise"

    def test_project_lookup_runs_once_per_orchestrator(self):
        """Clone narrowing and the execution context share one project query."""
        from types import SimpleNamespace

        flow = SimpleNamespace(
            trigger_project_ids=["admin", "enterprise"],
            git_clone_config={"enabled": True, "repositories": []},
            account_id="acct",
        )
        event = {
            "source": "gitlab",
            "payload": {
                "project": {
                    "id": 21,
                    "path_with_namespace": "spacecode/preloop-ee",
                    "git_http_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
                }
            },
        }
        orchestrator = self._orchestrator(flow, event)
        calls = {"n": 0}

        def projects(identity, selected):
            calls["n"] += 1
            return [
                (
                    SimpleNamespace(id="enterprise", slug=None, identifier="21"),
                    "gitlab",
                )
            ]

        orchestrator._projects_matching_identity = projects
        assert orchestrator._resolve_trigger_project_id() == "enterprise"
        assert (
            orchestrator._resolve_trigger_project_id(allow_first_project_fallback=False)
            == "enterprise"
        )
        assert (
            orchestrator._git_clone_config_for_trigger()["repositories"][0][
                "project_id"
            ]
            == "enterprise"
        )
        assert calls["n"] == 1


class TestPayloadRepositoryIdentity:
    """Provider payload shapes the clone selector reads."""

    @pytest.mark.parametrize(
        ("url", "path"),
        [
            (
                "https://gitlab.example.com/spacecode/preloop-ee.git",
                "spacecode/preloop-ee",
            ),
            ("https://github.com/preloop/preloop", "preloop/preloop"),
            ("git@gitlab.example.com:group/sub/repo.git", "group/sub/repo"),
            ("ssh://git@github.com/preloop/preloop.git", "preloop/preloop"),
            ("https://gitlab.example.com", None),
        ],
    )
    def test_repository_path_from_git_url(self, url, path):
        assert repository_path_from_git_url(url) == path

    def test_github_payload(self):
        identity = payload_repository_identity(
            {
                "source": "github",
                "payload": {
                    "repository": {
                        "id": 42,
                        "full_name": "preloop/preloop",
                        "clone_url": "https://github.com/preloop/preloop.git",
                    }
                },
            }
        )
        assert identity == {
            "source": "github",
            "path": "preloop/preloop",
            "external_id": "42",
            "clone_url": "https://github.com/preloop/preloop.git",
        }

    def test_gitlab_payload_uses_project_id_and_git_url(self):
        identity = payload_repository_identity(
            {
                "source": "gitlab",
                "payload": {
                    "project": {
                        "id": 21,
                        "path_with_namespace": "spacecode/preloop-ee",
                        "git_http_url": "https://gitlab.example.com/spacecode/preloop-ee.git",
                        "web_url": "https://gitlab.example.com/spacecode/preloop-ee",
                    }
                },
            }
        )
        assert identity["path"] == "spacecode/preloop-ee"
        assert identity["external_id"] == "21"
        assert (
            identity["clone_url"]
            == "https://gitlab.example.com/spacecode/preloop-ee.git"
        )

    def test_bitbucket_payload_uses_uuid_and_html_link(self):
        identity = payload_repository_identity(
            {
                "source": "bitbucket",
                "payload": {
                    "repository": {
                        "full_name": "workspace/repo",
                        "uuid": "{11111111-2222-3333-4444-555555555555}",
                        "links": {
                            "html": {"href": "https://bitbucket.org/workspace/repo"}
                        },
                    }
                },
            }
        )
        assert identity["path"] == "workspace/repo"
        assert identity["external_id"] == "11111111-2222-3333-4444-555555555555"
        assert identity["clone_url"] == "https://bitbucket.org/workspace/repo"

    def test_gitlab_numeric_id_does_not_match_a_github_project(self):
        project = SimpleNamespace(slug=None, identifier="21")
        identity = {
            "source": "gitlab",
            "path": "spacecode/preloop-ee",
            "external_id": "21",
        }
        assert _project_identity_rank(project, "github", identity) == 0
        assert _project_identity_rank(project, "gitlab", identity) == 2


class TestWorkspaceSeedValidation:
    """Trigger-payload workspace_files are validated before any agent starts."""

    @staticmethod
    def _orchestrator(db_session, test_flow, mock_nats_client, payload):
        orchestrator = FlowExecutionOrchestrator(
            db=db_session,
            flow_id=test_flow.id,
            trigger_event_data={
                "source": "webhook",
                "type": "webhook",
                "payload": payload,
            },
            nats_client=mock_nats_client,
        )
        orchestrator._get_flow_details()
        orchestrator._create_execution_log()
        return orchestrator

    @pytest.mark.asyncio
    async def test_traversal_path_fails_context_preparation(
        self, db_session: Session, test_flow: Flow, mock_nats_client
    ):
        """A `..` seed path must abort before the agent container starts."""
        from preloop.utils.workspace_seed import WorkspaceSeedError

        orchestrator = self._orchestrator(
            db_session,
            test_flow,
            mock_nats_client,
            {
                "workspace_files": [
                    {"path": "../../etc/passwd", "content_base64": "eA=="}
                ]
            },
        )
        with pytest.raises(WorkspaceSeedError, match="escapes /workspace"):
            await orchestrator._prepare_execution_context()

    @pytest.mark.asyncio
    async def test_oversized_seed_fails_context_preparation(
        self, db_session: Session, test_flow: Flow, mock_nats_client
    ):
        """Seeds above the per-file cap must abort with a clear message."""
        import base64

        from preloop.utils.workspace_seed import (
            MAX_TOTAL_SEED_ENCODED_BYTES,
            WorkspaceSeedError,
        )

        # Encoded size just over the total cap (the cap applies to the
        # base64 form). A single file this large also exceeds the per-file
        # budget, which is what the message now names.
        too_big = base64.b64encode(
            b"x" * (MAX_TOTAL_SEED_ENCODED_BYTES // 4 * 3 + 3)
        ).decode("ascii")
        assert len(too_big) > MAX_TOTAL_SEED_ENCODED_BYTES
        orchestrator = self._orchestrator(
            db_session,
            test_flow,
            mock_nats_client,
            {"workspace_files": [{"path": "big.bin", "content_base64": too_big}]},
        )
        with pytest.raises(WorkspaceSeedError, match="per-file cap"):
            await orchestrator._prepare_execution_context()

    @pytest.mark.asyncio
    async def test_valid_seed_files_flow_into_context(
        self, db_session: Session, test_flow: Flow, mock_nats_client
    ):
        """Valid workspace_files pass validation and stay on the trigger data
        so the agent layer can materialize them."""
        import base64

        content = base64.b64encode(b'{"fixture": true}').decode("ascii")
        orchestrator = self._orchestrator(
            db_session,
            test_flow,
            mock_nats_client,
            {
                "workspace_files": [
                    {"path": "fixtures/input.json", "content_base64": content}
                ]
            },
        )
        execution_context = await orchestrator._prepare_execution_context()
        seeded = execution_context["trigger_event_data"]["payload"]["workspace_files"]
        assert seeded[0]["path"] == "fixtures/input.json"


def _confirmation_executor(
    *,
    status=AgentStatus.SUCCEEDED,
    monitor_status=None,
    exit_code=0,
    error_message=None,
    artifact=None,
    failure_analysis=None,
):
    """Mock executor for exercising the success-confirmation contract.

    Streams no logs, so tests set ``_agent_exec_started`` /
    ``_success_sentinel_seen`` on the orchestrator directly to simulate
    what the log stream would have detected.

    ``monitor_status`` overrides ``get_status`` so the grace-period path
    can keep the container "running" while ``get_result`` still returns
    a finished ``status``.
    """
    executor = AsyncMock()
    executor.start = AsyncMock(return_value="session-confirmation-123")
    executor.get_status = AsyncMock(return_value=monitor_status or status)
    executor.get_result = AsyncMock(
        return_value=AgentExecutionResult(
            status=status,
            session_reference="session-confirmation-123",
            output_summary="agent finished",
            error_message=error_message,
            exit_code=exit_code,
            failure_analysis=failure_analysis,
        )
    )
    executor.stop = AsyncMock()
    executor.cleanup = AsyncMock()
    executor.get_result_artifact = AsyncMock(return_value=artifact)

    async def empty_logs(session_ref):
        if False:  # pragma: no cover - makes this an async generator
            yield

    executor.stream_logs = empty_logs
    return executor


class TestSuccessConfirmationChannels:
    """Fail-closed positive-confirmation contract (two redundant channels).

    Exit code 0 is NEVER sufficient for success (agent CLIs exit 0 even when
    the agent died mid-task). Success requires an explicit act by the agent:
    the printed sentinel OR a result.json with a success status. An explicit
    failure status in result.json wins over everything.
    """

    async def _run(
        self,
        db_session,
        test_flow,
        mock_nats_client,
        event_data,
        executor,
        *,
        sentinel_seen,
    ):
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )
            # Simulate real log streaming: the agent-exec-start marker was
            # seen, so the confirmation contract is armed.
            orchestrator._agent_exec_started = True
            if sentinel_seen:
                orchestrator._success_sentinel_seen.set()
            await orchestrator.run()
            return orchestrator

    @pytest.mark.asyncio
    async def test_exit_zero_without_any_confirmation_fails(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """Contract regression guard: exit 0 + neither channel -> FAILED."""
        executor = _confirmation_executor()
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            sentinel_seen=False,
        )

        assert orchestrator.execution_log.status == "FAILED"
        # The diagnostic must make this failure class recognizable at a
        # glance and name BOTH confirmation channels.
        error_message = orchestrator.execution_log.error_message
        assert "FLOW_EXECUTION_SUCCESS" in error_message
        assert "result.json" in error_message

    @pytest.mark.asyncio
    async def test_exit_zero_with_sentinel_succeeds(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """Channel 1: the printed sentinel confirms success."""
        executor = _confirmation_executor()
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            sentinel_seen=True,
        )

        assert orchestrator.execution_log.status == "SUCCEEDED"

    @pytest.mark.asyncio
    async def test_exit_zero_with_result_artifact_success_succeeds(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """Channel 2: result.json with a success status confirms success."""
        artifact = {"status": "success", "review_action": "approve"}
        executor = _confirmation_executor(artifact=artifact)
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            sentinel_seen=False,
        )

        assert orchestrator.execution_log.status == "SUCCEEDED"
        assert orchestrator.execution_log.result == artifact

    @pytest.mark.asyncio
    @pytest.mark.parametrize("validate", [False, True])
    @pytest.mark.parametrize("native", [False, True])
    @pytest.mark.parametrize("sentinel", [False, True])
    async def test_error_verdict_cannot_be_saved_as_success(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        validate: bool,
        native: bool,
        sentinel: bool,
    ) -> None:
        """Schema validity and success markers cannot soften a result error."""
        test_flow.result_schema = {"type": "object"}
        test_flow.validate_result = validate
        test_flow.agent_config = {"native_result": native}
        artifact = {"status": "success", "verdict": "error", "success": False}
        executor = _confirmation_executor(artifact=artifact)
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            sentinel_seen=sentinel,
        )
        assert orchestrator.execution_log.status == "FAILED"
        if native and not validate:
            assert orchestrator.execution_log.failure_category == "flow_config"
            executor.start.assert_not_called()
        else:
            assert (
                orchestrator.execution_log.failure_category == "agent_reported_failure"
            )
            assert orchestrator.execution_log.result == artifact

    @pytest.mark.asyncio
    async def test_result_artifact_failure_wins_over_sentinel(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """An explicit failure report in result.json beats a printed sentinel."""
        artifact = {"status": "failure", "reason": "could not submit review"}
        executor = _confirmation_executor(artifact=artifact)
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            sentinel_seen=True,
        )

        assert orchestrator.execution_log.status == "FAILED"
        assert "result.json" in orchestrator.execution_log.error_message
        assert orchestrator.execution_log.result == artifact

    @pytest.mark.asyncio
    async def test_nonzero_exit_fails_despite_confirmations(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """A nonzero exit is a failure even if both channels claim success."""
        from preloop.agents.failure_analysis import AgentFailureAnalysis

        executor = _confirmation_executor(
            status=AgentStatus.FAILED,
            exit_code=1,
            error_message="Agent process exited with code 1",
            artifact={"status": "success"},
            failure_analysis=AgentFailureAnalysis(
                message="Agent process exited with code 1", transient=False
            ),
        )
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            sentinel_seen=True,
        )

        assert orchestrator.execution_log.status == "FAILED"

    def _monitor_orchestrator(self, mock_nats_client, event_data, *, sentinel_seen):
        """Orchestrator stub for calling ``_monitor_agent_execution`` directly."""
        from unittest.mock import MagicMock

        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(),
            flow_id=uuid4(),
            trigger_event_data=event_data,
            nats_client=mock_nats_client,
        )
        orchestrator._agent_exec_started = True
        if sentinel_seen:
            orchestrator._success_sentinel_seen.set()
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()
        # Main added a DB-backed tool-loop probe; this stub has no session.
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        return orchestrator

    @pytest.mark.asyncio
    async def test_eval_fail_verdict_does_not_fail_the_flow(
        self, mock_nats_client, event_data
    ):
        """Eval ``status: fail`` is a completed verdict, not a flow failure.

        Per 003-observe-eval.yaml, fail means the subject's checks failed
        but the eval ran to completion. Channel 2 therefore confirms the
        flow succeeded.
        """
        artifact = {
            "schema": "preloop.eval.result/v1",
            "status": "fail",
            "summary": "subject checks failed",
        }
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=False
        )
        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123",
            _confirmation_executor(artifact=artifact),
        )

        assert result["status"] == "SUCCEEDED"
        assert result["result"] == artifact

    @pytest.mark.asyncio
    async def test_audit_fail_verdict_does_not_fail_the_flow(
        self, mock_nats_client, event_data
    ):
        """Audit ``verdict: fail`` (no sentinel) confirms flow completion.

        Per the preloop.cra.* contracts, a failing audit is a completed
        audit — channel 2 must recognize the verdict vocabulary even though
        the artifact carries no "status" key.
        """
        artifact = json.loads(
            (
                Path(__file__).resolve().parent
                / "fixtures"
                / "cra"
                / "result-releaseaudit.json"
            ).read_text()
        )
        artifact["sbom_audit"]["valid"] = False
        artifact["sbom_audit"]["minimum_elements"]["passed"] = False
        artifact["sbom_audit"]["verdict"] = "fail"
        artifact["verdict"] = "fail"
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=False
        )
        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123",
            _confirmation_executor(artifact=artifact),
        )

        expected = dict(artifact)
        expected["runner"] = {
            "kind": "hosted",
            "id": None,
            "attested_by": "control_plane",
        }
        expected["sbom_audit"] = dict(expected["sbom_audit"])
        expected["sbom_audit"]["minimum_elements_measured"] = {
            "status": "skipped",
            "reason": "no SBOM seeds reachable",
        }
        # The platform derives the VEX-closed tally and the limitations at
        # persist and stamps this run's values on the drift block.
        expected["vuln_scan"] = {**expected["vuln_scan"], "closed_by_vex": 0}
        expected["drift"] = {
            **expected["drift"],
            "closed_by_vex": {"previous": None, "current": 0},
            "limitations": {"previous": None, "current": []},
        }
        assert result["status"] == "SUCCEEDED"
        assert result["result"] == expected

    @pytest.mark.asyncio
    async def test_audit_error_verdict_overrides_to_failed(
        self, mock_nats_client, event_data
    ):
        """Audit ``verdict: error`` means the audit could not complete."""
        artifact = json.loads(
            (
                Path(__file__).resolve().parent
                / "fixtures"
                / "cra"
                / "result-sbomaudit.json"
            ).read_text()
        )
        artifact["verdict"] = "error"
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=True
        )
        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123",
            _confirmation_executor(artifact=artifact),
        )

        expected = dict(artifact)
        expected["runner"] = {
            "kind": "hosted",
            "id": None,
            "attested_by": "control_plane",
        }
        expected["minimum_elements_measured"] = {
            "status": "skipped",
            "reason": "no SBOM seeds reachable",
        }
        assert result["status"] == "FAILED"
        assert "result.json" in (
            result["error_message"] or ""
        ) or "CRA result.json" in (result["error_message"] or "")
        assert result["result"] == expected

    @pytest.mark.asyncio
    async def test_unrecognized_verdict_without_sentinel_still_fails(
        self, mock_nats_client, event_data
    ):
        """Incomplete known CRA schema fails closed instead of confirming."""
        artifact = {"schema": "preloop.cra.duediligence/v1", "verdict": "recorded"}
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=False
        )
        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123",
            _confirmation_executor(artifact=artifact),
        )

        assert result["status"] == "FAILED"
        assert result["result"]["error"] == "cra_result_invalid"
        assert "raw" in result["result"]

    @pytest.mark.asyncio
    async def test_result_artifact_error_overrides_to_failed(
        self, mock_nats_client, event_data
    ):
        """Eval ``status: error`` means the run itself could not complete."""
        artifact = {
            "schema": "preloop.eval.result/v1",
            "status": "error",
            "summary": "eval aborted",
        }
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=True
        )
        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123",
            _confirmation_executor(artifact=artifact),
        )

        assert result["status"] == "FAILED"
        assert "result.json" in result["error_message"]
        assert result["result"] == artifact

    @pytest.mark.asyncio
    async def test_result_artifact_failed_overrides_to_failed(
        self, mock_nats_client, event_data
    ):
        """Plain ``failed`` remains an explicit flow-failure confirmation."""
        artifact = {"status": "failed", "reason": "could not submit review"}
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=True
        )
        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123",
            _confirmation_executor(artifact=artifact),
        )

        assert result["status"] == "FAILED"
        assert "result.json" in result["error_message"]
        assert result["result"] == artifact

    @pytest.mark.asyncio
    async def test_grace_success_stops_runtime_after_artifact_capture(
        self, mock_nats_client, event_data
    ):
        """A confirmed completion cannot leave a Kubernetes Job retrying."""
        executor = _confirmation_executor(
            monitor_status=AgentStatus.RUNNING,
            artifact={"status": "success"},
        )
        executor.stop = AsyncMock()
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=True
        )
        order = []

        async def capture(*args):
            order.append("capture")
            return {"status": "success"}

        async def stop(*args):
            order.append("stop")

        orchestrator._capture_result_artifact = AsyncMock(side_effect=capture)
        executor.stop.side_effect = stop
        with patch(
            "preloop.services.flow_orchestrator.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            result = await orchestrator._monitor_agent_execution(
                "session-confirmation-123", executor
            )
        assert result["status"] == "SUCCEEDED"
        assert order == ["capture", "stop"]
        executor.stop.assert_awaited_once_with("session-confirmation-123")

    @pytest.mark.asyncio
    async def test_grace_period_failure_override_includes_exit_code(
        self, mock_nats_client, event_data
    ):
        """Grace-period failure override must carry exit_code for retries."""
        from preloop.agents.failure_analysis import AgentFailureAnalysis

        artifact = {"status": "error", "summary": "eval aborted after sentinel"}
        analysis = AgentFailureAnalysis(
            message="eval aborted after sentinel", transient=False
        )
        executor = _confirmation_executor(
            status=AgentStatus.SUCCEEDED,
            monitor_status=AgentStatus.RUNNING,
            exit_code=0,
            artifact=artifact,
            failure_analysis=analysis,
        )
        orchestrator = self._monitor_orchestrator(
            mock_nats_client, event_data, sentinel_seen=True
        )

        with patch(
            "preloop.services.flow_orchestrator.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            result = await orchestrator._monitor_agent_execution(
                "session-confirmation-123", executor
            )

        assert result["status"] == "FAILED"
        assert result["exit_code"] == 0
        assert result["failure_analysis"] is not None
        assert result["failure_analysis"]["transient"] is False
        assert result["result"] == artifact
        assert orchestrator._retry_decision(result) is not None


class TestResultArtifactConfirmation:
    """Eval ``fail`` is a verdict; only error/failed/failure fail the flow."""

    def test_fail_is_success_confirmation(self):
        assert _result_artifact_confirmation({"status": "fail"}) == "success"

    def test_error_is_failure_confirmation(self):
        assert _result_artifact_confirmation({"status": "error"}) == "failure"

    def test_failed_is_failure_confirmation(self):
        assert _result_artifact_confirmation({"status": "failed"}) == "failure"

    def test_failure_is_failure_confirmation(self):
        assert _result_artifact_confirmation({"status": "failure"}) == "failure"

    def test_pass_is_success_confirmation(self):
        assert _result_artifact_confirmation({"status": "pass"}) == "success"


class TestReviewPublicationConfirmation:
    """EE #202: an unposted review must not confirm success.

    The preset spells the field ``review_posted``; production agents also
    wrote ``review_posted_to_github``. Both fail the flow when false.
    """

    @pytest.mark.parametrize("key", ["review_posted", "review_posted_to_github"])
    def test_unposted_review_with_action_is_failure(self, key):
        artifact = {"status": "success", "review_action": "approve", key: False}
        assert _result_artifact_confirmation(artifact) == "failure"

    @pytest.mark.parametrize("key", ["review_posted", "review_posted_to_github"])
    def test_unposted_review_with_blocker_is_failure(self, key):
        artifact = {
            "status": "success",
            "review_action": None,
            key: False,
            "blocker": "GitHub App 401",
        }
        assert _result_artifact_confirmation(artifact) == "failure"

    def test_contradictory_aliases_are_failure(self):
        artifact = {
            "status": "success",
            "review_action": "comment",
            "review_posted": True,
            "review_posted_to_github": False,
        }
        assert _result_artifact_confirmation(artifact) == "failure"

    @pytest.mark.parametrize("key", ["review_posted", "review_posted_to_github"])
    def test_posted_review_is_success(self, key):
        artifact = {"status": "success", "review_action": "approve", key: True}
        assert _result_artifact_confirmation(artifact) == "success"

    def test_deliberate_no_post_stays_success(self):
        # Preset Step 8.2: a deliberate skip is review_posted false with
        # review_action null and no blocker.
        artifact = {"status": "success", "review_posted": False, "review_action": None}
        assert _result_artifact_confirmation(artifact) == "success"

    def test_missing_review_action_is_not_a_deliberate_skip(self):
        artifact = {"status": "success", "review_posted": False}
        assert _result_artifact_confirmation(artifact) == "failure"

    @pytest.mark.parametrize("key", ["review_posted", "review_posted_to_github"])
    def test_failure_signal_names_the_publication_field(self, key):
        artifact = {"status": "success", "review_action": "approve", key: False}
        assert _artifact_failure_signal(artifact) == (key, False)


class TestResultArtifactVerdictConfirmation:
    """Audit contracts confirm completion via top-level ``verdict``.

    Vocabulary (preloop.cra.sbomaudit/v1, preloop.cra.releaseaudit/v1):
    pass | pass_with_findings | fail are completed-run verdicts — a failing
    audit is a completed flow (same semantics as eval) — while ``error``
    means the audit itself could not complete.
    """

    @pytest.mark.parametrize(
        "verdict", ["pass", "passed", "pass_with_findings", "fail"]
    )
    def test_completed_verdicts_confirm_success(self, verdict):
        artifact = {"schema": "preloop.cra.releaseaudit/v1", "verdict": verdict}
        assert _result_artifact_confirmation(artifact) == "success"

    def test_verdict_is_normalized(self):
        assert (
            _result_artifact_confirmation({"verdict": "  Pass_With_Findings "})
            == "success"
        )

    def test_error_verdict_is_failure_confirmation(self):
        artifact = {"schema": "preloop.cra.releaseaudit/v1", "verdict": "error"}
        assert _result_artifact_confirmation(artifact) == "failure"

    def test_unrecognized_verdict_is_no_confirmation(self):
        # e.g. the due-diligence contract's "recorded" — not a completion
        # confirmation; the sentinel remains required for those flows.
        assert _result_artifact_confirmation({"verdict": "recorded"}) is None

    def test_non_string_verdict_is_no_confirmation(self):
        assert _result_artifact_confirmation({"verdict": True}) is None

    def test_neither_status_nor_verdict_is_no_confirmation(self):
        assert _result_artifact_confirmation({"schema": "x", "checks": []}) is None

    def test_failure_in_either_field_wins(self):
        # status stays authoritative: an explicit failure status is not
        # softened by a passing verdict...
        assert (
            _result_artifact_confirmation({"status": "error", "verdict": "pass"})
            == "failure"
        )
        # An error verdict also overrides a contradictory success status.
        assert (
            _result_artifact_confirmation({"status": "success", "verdict": "error"})
            == "failure"
        )

    def test_unrecognized_status_falls_back_to_verdict(self):
        assert (
            _result_artifact_confirmation(
                {"status": "wat", "verdict": "pass_with_findings"}
            )
            == "success"
        )
        assert (
            _result_artifact_confirmation({"status": None, "verdict": "error"})
            == "failure"
        )


def _milestones(orchestrator, name):
    """All logged milestones with the given name."""
    return [
        m
        for m in orchestrator.execution_logger.get_milestones()
        if m["milestone"] == name
    ]


class TestSentinelLogScanHelpers:
    """Exact-line scanning over complete refetched logs (layer 3 primitives)."""

    def test_sentinel_found_after_exec_marker(self):
        lines = [
            "prompt echo ...",
            AGENT_EXEC_START_MARKER,
            "doing work",
            f"  {FLOW_SUCCESS_SENTINEL}  ",
        ]
        assert _sentinel_in_log_lines(lines) is True

    def test_sentinel_before_marker_is_prompt_echo(self):
        lines = [
            FLOW_SUCCESS_SENTINEL,
            AGENT_EXEC_START_MARKER,
            "doing work",
        ]
        assert _sentinel_in_log_lines(lines) is False

    def test_sentinel_without_marker_scans_all_lines(self):
        # Marker missing from refetched logs (runtime truncation): safe to
        # scan everything because instructions embed the sentinel INLINE.
        assert _sentinel_in_log_lines(["a", FLOW_SUCCESS_SENTINEL]) is True

    def test_inline_sentinel_is_not_a_match(self):
        assert (
            _sentinel_in_log_lines([f"print this marker: {FLOW_SUCCESS_SENTINEL}"])
            is False
        )

    def test_empty_logs_no_match(self):
        assert _sentinel_in_log_lines([]) is False

    def test_failure_report_reason_extracted(self):
        lines = [
            AGENT_EXEC_START_MARKER,
            f"{FLOW_FAILURE_REPORT_PREFIX} git push was rejected",
        ]
        assert _failure_report_in_log_lines(lines) == "git push was rejected"

    def test_failure_report_before_marker_ignored(self):
        lines = [
            f"{FLOW_FAILURE_REPORT_PREFIX} echoed from prompt",
            AGENT_EXEC_START_MARKER,
            "all good",
        ]
        assert _failure_report_in_log_lines(lines) is None

    def test_quoted_failure_report_ignored(self):
        # Lines quoted into the nudge prompt ("> ...") must never match.
        assert (
            _failure_report_in_log_lines([f"> {FLOW_FAILURE_REPORT_PREFIX} old"])
            is None
        )

    def test_failure_report_without_reason_gets_placeholder(self):
        assert (
            _failure_report_in_log_lines([FLOW_FAILURE_REPORT_PREFIX])
            == "no reason given"
        )


class TestConfirmationNudgePrompt:
    """The minimal follow-up prompt for the confirmation round."""

    def test_prompt_names_both_channels(self):
        prompt = _build_confirmation_nudge_prompt("original task", [], 4096)
        assert "/workspace/result.json" in prompt
        assert FLOW_SUCCESS_SENTINEL in prompt
        assert FLOW_FAILURE_REPORT_PREFIX in prompt
        assert "original task" in prompt

    def test_prompt_echo_cannot_trigger_exact_line_detectors(self):
        """Regression guard: embedding a prior run's sentinel/failure lines
        must not let the nudge prompt's own echo confirm or fail the run."""
        prior_logs = [
            FLOW_SUCCESS_SENTINEL,
            f"{FLOW_FAILURE_REPORT_PREFIX} old failure",
            AGENT_EXEC_START_MARKER,
        ]
        prompt = _build_confirmation_nudge_prompt("task", prior_logs, 4096)
        assert _sentinel_in_log_lines(prompt.splitlines()) is False
        assert _failure_report_in_log_lines(prompt.splitlines()) is None

    def test_token_ceiling_bounds_prior_context(self):
        huge_prompt = "p" * 100_000
        huge_logs = ["l" * 200] * 1000
        prompt = _build_confirmation_nudge_prompt(huge_prompt, huge_logs, 1000)
        # ~4 chars/token, split between prompt excerpt and log tail, plus the
        # fixed instruction scaffolding.
        assert len(prompt) < 1000 * 4 + 2000

    def test_token_ceiling_has_sane_floor(self):
        prompt = _build_confirmation_nudge_prompt("task", ["line"], 1)
        assert "task" in prompt
        assert "> line" in prompt


class TestNudgeCapabilityFlags:
    """Which runtimes may be re-invoked for the confirmation round."""

    def test_codex_and_opencode_support_the_nudge(self):
        from preloop.agents.codex import CodexAgent
        from preloop.agents.opencode import OpenCodeAgent

        assert CodexAgent.supports_confirmation_nudge is True
        assert OpenCodeAgent.supports_confirmation_nudge is True

    def test_other_runtimes_default_to_no_op(self):
        from preloop.agents.base import AgentExecutor
        from preloop.agents.aider import AiderAgent
        from preloop.agents.gemini import GeminiAgent
        from preloop.agents.openhands import OpenHandsAgent
        from preloop.agents.remote_runner import RemoteRunnerExecutor

        assert AgentExecutor.supports_confirmation_nudge is False
        assert AiderAgent.supports_confirmation_nudge is False
        assert GeminiAgent.supports_confirmation_nudge is False
        assert OpenHandsAgent.supports_confirmation_nudge is False
        assert RemoteRunnerExecutor.supports_confirmation_nudge is False


class TestPostExitLogRescan:
    """Layer 3: refetch the COMPLETE runtime logs before failing the run."""

    def _monitor_orchestrator(self, mock_nats_client, event_data):
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(),
            flow_id=uuid4(),
            trigger_event_data=event_data,
            nats_client=mock_nats_client,
        )
        orchestrator._agent_exec_started = True
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        return orchestrator

    @pytest.mark.asyncio
    async def test_reconnect_tail_regression_rescan_recovers_sentinel(
        self, mock_nats_client, event_data
    ):
        """The known edge: a late stream reconnect loses the log tail, the
        live detector never sees the sentinel, and a completed run used to be
        marked FAILED. The post-exit refetch must recover it."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[
                "prompt echo",
                AGENT_EXEC_START_MARKER,
                "did the work",
                FLOW_SUCCESS_SENTINEL,
            ]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "SUCCEEDED"
        executor.get_logs.assert_awaited_once_with(
            "session-confirmation-123", tail=None
        )
        rescans = _milestones(orchestrator, "post_exit_log_rescan")
        assert len(rescans) == 1
        assert rescans[0]["details"]["sentinel_found"] is True
        # The rescan confirmed the run, so the (more expensive) nudge must
        # not have been attempted.
        assert _milestones(orchestrator, "confirmation_nudge_used") == []
        assert _milestones(orchestrator, "success_confirmation_missing") == []

    @pytest.mark.asyncio
    async def test_rescan_ignores_sentinel_from_prompt_echo(
        self, mock_nats_client, event_data
    ):
        """A sentinel line before the exec-start marker stays prompt echo."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[
                FLOW_SUCCESS_SENTINEL,
                AGENT_EXEC_START_MARKER,
                "did the work, forgot to confirm",
            ]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        assert "FLOW_EXECUTION_SUCCESS" in result["error_message"]
        rescans = _milestones(orchestrator, "post_exit_log_rescan")
        assert rescans[0]["details"]["sentinel_found"] is False

    @pytest.mark.asyncio
    async def test_rescan_tolerates_executors_without_usable_logs(
        self, mock_nats_client, event_data
    ):
        """A non-list get_logs result (mocks, broken runtimes) is treated as
        no logs and the ladder proceeds to fail closed."""
        executor = _confirmation_executor()  # AsyncMock get_logs -> MagicMock
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        rescans = _milestones(orchestrator, "post_exit_log_rescan")
        assert rescans[0]["details"] == {"sentinel_found": False, "line_count": 0}

    @pytest.mark.asyncio
    async def test_rescan_recovers_sentinel_end_to_end(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """Full-lifecycle version of the reconnect-tail regression."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[AGENT_EXEC_START_MARKER, FLOW_SUCCESS_SENTINEL]
        )
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )
            orchestrator._agent_exec_started = True
            await orchestrator.run()

        assert orchestrator.execution_log.status == "SUCCEEDED"


class TestConfirmationNudge:
    """Layer 2: the one-shot confirmation round."""

    def _monitor_orchestrator(self, mock_nats_client, event_data):
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(),
            flow_id=uuid4(),
            trigger_event_data=event_data,
            nats_client=mock_nats_client,
        )
        orchestrator._agent_exec_started = True
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        orchestrator._execution_context = {
            "prompt": "original task prompt",
            "agent_type": "codex",
            "agent_config": {},
        }
        return orchestrator

    def _nudge_executor(self, *, logs=None, artifact=None):
        """Mock executor for the nudge session itself."""
        nudge_executor = AsyncMock()
        nudge_executor.get_status = AsyncMock(return_value=AgentStatus.SUCCEEDED)
        nudge_executor.get_logs = AsyncMock(return_value=logs or [])
        nudge_executor.get_result_artifact = AsyncMock(return_value=artifact)
        nudge_executor.get_evidence_archive = AsyncMock(return_value=None)
        return nudge_executor

    def _wire_nudge(self, orchestrator, executor, nudge_executor):
        """Mark the original executor nudge-capable and stub the session."""
        executor.supports_confirmation_nudge = True
        orchestrator._start_agent_session = AsyncMock(
            return_value=("nudge-session-1", nudge_executor)
        )

    @pytest.mark.asyncio
    async def test_nudge_confirms_success_via_sentinel(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])  # layer 3 finds nothing
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        nudge_executor = self._nudge_executor(
            logs=[AGENT_EXEC_START_MARKER, FLOW_SUCCESS_SENTINEL]
        )
        self._wire_nudge(orchestrator, executor, nudge_executor)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "SUCCEEDED"
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert len(nudges) == 1
        assert nudges[0]["details"]["outcome"] == "confirmed_success"
        assert nudges[0]["details"]["channel"] == "sentinel"
        assert _milestones(orchestrator, "success_confirmation_missing") == []
        # The nudge session was cleaned up.
        nudge_executor.cleanup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_nudge_context_is_minimal_and_side_effect_free(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._execution_context = {
            "prompt": "original task prompt",
            "agent_type": "codex",
            "agent_config": {},
            "git_clone_config": {"repositories": [{"url": "x"}]},
            "custom_commands": {"post": ["push things"]},
        }
        nudge_executor = self._nudge_executor(
            logs=[AGENT_EXEC_START_MARKER, FLOW_SUCCESS_SENTINEL]
        )
        self._wire_nudge(orchestrator, executor, nudge_executor)

        await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        orchestrator._start_agent_session.assert_awaited_once()
        nudge_context = orchestrator._start_agent_session.await_args.args[0]
        assert nudge_context["confirmation_nudge"] is True
        # No clone/push/PR or custom-command side effects in the nudge round.
        assert nudge_context["git_clone_config"] is None
        assert nudge_context["custom_commands"] is None
        # Token ceiling forwarded for runtimes that honor model parameters.
        assert nudge_context["model_parameters"]["max_output_tokens"] == 4096
        assert "original task prompt" in nudge_context["prompt"]
        # The nudge is a SECOND session for the same execution, started while
        # the original agent Job is still around (it lingers until its TTL).
        # Without its own session name it can only ever fail with a 409 name
        # conflict on Kubernetes.
        assert nudge_context[AGENT_SESSION_SUFFIX_KEY] == "nudge"
        assert kubernetes_job_name(
            "exec-1", session_suffix=nudge_context[AGENT_SESSION_SUFFIX_KEY]
        ) != kubernetes_job_name("exec-1")
        # The original context object is untouched.
        assert orchestrator._execution_context["git_clone_config"] is not None

    @pytest.mark.asyncio
    async def test_nudge_token_ceiling_clamps_larger_inherited_limit(
        self, mock_nats_client, event_data
    ):
        """A larger flow-level output limit must not defeat the nudge cap."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._execution_context = {
            "prompt": "original task prompt",
            "agent_type": "codex",
            "agent_config": {},
            "model_parameters": {"max_output_tokens": 128000, "temperature": 0.2},
        }
        nudge_executor = self._nudge_executor(
            logs=[AGENT_EXEC_START_MARKER, FLOW_SUCCESS_SENTINEL]
        )
        self._wire_nudge(orchestrator, executor, nudge_executor)

        await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        nudge_context = orchestrator._start_agent_session.await_args.args[0]
        # The inherited 128k limit is clamped down to the nudge ceiling.
        assert nudge_context["model_parameters"]["max_output_tokens"] == 4096
        # Unrelated model parameters pass through untouched.
        assert nudge_context["model_parameters"]["temperature"] == 0.2
        # The original context object is untouched.
        assert (
            orchestrator._execution_context["model_parameters"]["max_output_tokens"]
            == 128000
        )

    @pytest.mark.asyncio
    async def test_nudge_token_ceiling_respects_tighter_existing_limit(
        self, mock_nats_client, event_data
    ):
        """A tighter pre-existing output limit is kept as-is."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._execution_context = {
            "prompt": "original task prompt",
            "agent_type": "codex",
            "agent_config": {},
            "model_parameters": {"max_output_tokens": 1024},
        }
        nudge_executor = self._nudge_executor(
            logs=[AGENT_EXEC_START_MARKER, FLOW_SUCCESS_SENTINEL]
        )
        self._wire_nudge(orchestrator, executor, nudge_executor)

        await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        nudge_context = orchestrator._start_agent_session.await_args.args[0]
        assert nudge_context["model_parameters"]["max_output_tokens"] == 1024

    @pytest.mark.asyncio
    async def test_nudge_confirms_success_via_result_artifact_and_merges(
        self, mock_nats_client, event_data
    ):
        # The original run wrote a rich report without a recognized
        # completion status; the nudge completes it.
        original_artifact = {"schema": "x", "notes": "rich report"}
        executor = _confirmation_executor(artifact=original_artifact)
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        nudge_executor = self._nudge_executor(artifact={"status": "success"})
        self._wire_nudge(orchestrator, executor, nudge_executor)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "SUCCEEDED"
        # Rich original fields preserved, completion status landed on top.
        assert result["result"] == {
            "schema": "x",
            "notes": "rich report",
            "status": "success",
        }
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["channel"] == "result_artifact"

    @pytest.mark.asyncio
    async def test_nudge_explicit_failure_line_fails_with_agent_reason(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        nudge_executor = self._nudge_executor(
            logs=[
                AGENT_EXEC_START_MARKER,
                f"{FLOW_FAILURE_REPORT_PREFIX} the review was never posted",
            ]
        )
        self._wire_nudge(orchestrator, executor, nudge_executor)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        assert "the review was never posted" in result["error_message"]
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["outcome"] == "explicit_failure"

    @pytest.mark.asyncio
    async def test_nudge_explicit_failure_artifact_fails_with_agent_reason(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        nudge_executor = self._nudge_executor(
            artifact={"status": "failure", "reason": "task died before submit"}
        )
        self._wire_nudge(orchestrator, executor, nudge_executor)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        assert "task died before submit" in result["error_message"]

    @pytest.mark.asyncio
    async def test_nudge_without_confirmation_fails_closed(
        self, mock_nats_client, event_data
    ):
        """No confirmation after the nudge => the existing
        success_confirmation_missing failure, message unchanged."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        nudge_executor = self._nudge_executor(logs=["nothing to see"])
        self._wire_nudge(orchestrator, executor, nudge_executor)

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        assert "FLOW_EXECUTION_SUCCESS" in result["error_message"]
        assert "result.json" in result["error_message"]
        missing = _milestones(orchestrator, "success_confirmation_missing")
        assert len(missing) == 1
        assert missing[0]["details"]["nudge_outcome"] == "no_confirmation"

    @pytest.mark.asyncio
    async def test_nudge_no_ops_for_unsupported_runtime(
        self, mock_nats_client, event_data
    ):
        """Runtimes without validated resume/fresh-invocation support are
        never re-invoked; the run fails closed as before."""
        executor = _confirmation_executor()  # no supports_confirmation_nudge=True
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._start_agent_session = AsyncMock()

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        assert "FLOW_EXECUTION_SUCCESS" in result["error_message"]
        orchestrator._start_agent_session.assert_not_awaited()
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["outcome"] == "skipped_unsupported_runtime"

    @pytest.mark.asyncio
    async def test_nudge_is_single_shot(self, mock_nats_client, event_data):
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        executor = _confirmation_executor()
        nudge_executor = self._nudge_executor(logs=["still nothing"])
        self._wire_nudge(orchestrator, executor, nudge_executor)

        first = await orchestrator._run_confirmation_nudge(executor, [])
        second = await orchestrator._run_confirmation_nudge(executor, [])

        assert first["outcome"] == "no_confirmation"
        assert second["outcome"] == "skipped_already_used"
        orchestrator._start_agent_session.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_nudge_skipped_without_execution_context(
        self, mock_nats_client, event_data
    ):
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._execution_context = None
        executor = _confirmation_executor()
        executor.supports_confirmation_nudge = True
        orchestrator._start_agent_session = AsyncMock()

        outcome = await orchestrator._run_confirmation_nudge(executor, [])

        assert outcome["outcome"] == "skipped_no_execution_context"
        orchestrator._start_agent_session.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_nudge_timeout_fails_closed(self, mock_nats_client, event_data):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        nudge_executor = self._nudge_executor()
        nudge_executor.get_status = AsyncMock(return_value=AgentStatus.RUNNING)
        self._wire_nudge(orchestrator, executor, nudge_executor)

        with patch(
            "preloop.services.flow_orchestrator.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            result = await orchestrator._monitor_agent_execution(
                "session-confirmation-123", executor
            )

        assert result["status"] == "FAILED"
        assert "FLOW_EXECUTION_SUCCESS" in result["error_message"]
        nudge_executor.stop.assert_awaited_once()
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["outcome"] == "timeout"

    @pytest.mark.asyncio
    async def test_nudge_start_error_fails_closed(self, mock_nats_client, event_data):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        executor.supports_confirmation_nudge = True
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._start_agent_session = AsyncMock(
            side_effect=RuntimeError("no capacity")
        )

        result = await orchestrator._monitor_agent_execution(
            "session-confirmation-123", executor
        )

        assert result["status"] == "FAILED"
        assert "FLOW_EXECUTION_SUCCESS" in result["error_message"]
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["outcome"] == "error"
        assert "no capacity" in nudges[0]["details"]["reason"]


class TestInPlaceCompletionNudge:
    """The cheap layer: the agent script reminds itself in its own container.

    The orchestrator's part is small on purpose: read the markers the script
    prints, publish them as timeline events, and stand down from its own
    (much more expensive) second-session nudge.
    """

    def _monitor_orchestrator(self, mock_nats_client, event_data):
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(),
            flow_id=uuid4(),
            trigger_event_data=event_data,
            nats_client=mock_nats_client,
        )
        orchestrator._agent_exec_started = True
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        orchestrator._execution_context = {
            "prompt": "original task prompt",
            "agent_type": "codex",
            "agent_config": {},
        }
        return orchestrator

    def _streaming_executor(self, lines):
        executor = _confirmation_executor()

        async def stream(session_ref):
            for line in lines:
                yield line

        executor.stream_logs = stream
        executor.get_logs = AsyncMock(return_value=[])
        return executor

    async def _stream(self, orchestrator, lines):
        """Run the live log reader over a fixed set of lines.

        The reader is exercised directly rather than through the monitor
        loop: what is under test is marker parsing, and the monitor's
        streaming task is racy by design (it finishes when the runtime
        closes the stream, not when the decision is taken).
        """
        await orchestrator._stream_logs_to_nats(
            self._streaming_executor(lines), "session-1"
        )

    @pytest.mark.asyncio
    async def test_marker_in_live_stream_logs_the_timeline_event(
        self, mock_nats_client, event_data
    ):
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        await self._stream(
            orchestrator,
            [
                AGENT_EXEC_START_MARKER,
                "did the work",
                COMPLETION_NUDGE_MARKER,
                FLOW_SUCCESS_SENTINEL,
                f"{COMPLETION_NUDGE_RESULT_MARKER} exit=0",
            ],
        )

        # The reminder round confirmed on the same channel as any other run.
        assert orchestrator._success_sentinel_seen.is_set()
        nudges = _milestones(orchestrator, "completion_nudge")
        assert len(nudges) == 1
        assert nudges[0]["details"]["mode"] == "in_place"
        assert nudges[0]["details"]["source"] == "live_stream"
        outcomes = _milestones(orchestrator, "completion_nudge_result")
        assert outcomes[0]["details"]["exit_code"] == 0

    @pytest.mark.asyncio
    async def test_result_marker_is_not_mistaken_for_the_start_marker(
        self, mock_nats_client, event_data
    ):
        """The result marker starts with the start marker's text, so a
        prefix match would log the round twice with the wrong source."""
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        await self._stream(
            orchestrator,
            [
                AGENT_EXEC_START_MARKER,
                f"{COMPLETION_NUDGE_RESULT_MARKER} exit=7",
                FLOW_SUCCESS_SENTINEL,
            ],
        )

        assert len(_milestones(orchestrator, "completion_nudge")) == 0
        outcomes = _milestones(orchestrator, "completion_nudge_result")
        assert len(outcomes) == 1
        assert outcomes[0]["details"]["exit_code"] == 7

    @pytest.mark.asyncio
    async def test_marker_recovered_from_the_post_exit_refetch(
        self, mock_nats_client, event_data
    ):
        """The reconnect that loses a sentinel loses these markers too; the
        complete logs are the authoritative view."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[
                AGENT_EXEC_START_MARKER,
                "work",
                COMPLETION_NUDGE_MARKER,
                "still nothing",
            ]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        nudges = _milestones(orchestrator, "completion_nudge")
        assert nudges[0]["details"]["source"] == "post_exit_rescan"

    @pytest.mark.asyncio
    async def test_marker_before_exec_start_is_prompt_echo(
        self, mock_nats_client, event_data
    ):
        """Same arming rule as the sentinel: a marker quoted in the prompt
        echo is not evidence that a round ran."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[COMPLETION_NUDGE_MARKER, AGENT_EXEC_START_MARKER, "work"]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        await orchestrator._monitor_agent_execution("session-1", executor)

        assert _milestones(orchestrator, "completion_nudge") == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("start_marker_present", [True, False])
    async def test_in_place_failure_reason_is_preserved_without_second_session(
        self, mock_nats_client, event_data, start_marker_present
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[
                AGENT_EXEC_START_MARKER,
                *([COMPLETION_NUDGE_MARKER] if start_marker_present else []),
                f"{FLOW_FAILURE_REPORT_PREFIX} finalizer was not invoked with judgement JSON",
                f"{COMPLETION_NUDGE_RESULT_MARKER} exit=0",
            ]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._start_agent_session = AsyncMock()
        result = await orchestrator._monitor_agent_execution("session-1", executor)
        assert result["status"] == "FAILED"
        assert (
            "finalizer was not invoked with judgement JSON" in result["error_message"]
        )
        orchestrator._start_agent_session.assert_not_awaited()
        outcomes = _milestones(orchestrator, "confirmation_nudge_used")
        assert outcomes[0]["details"]["outcome"] == "explicit_failure"
        assert outcomes[0]["details"]["channel"] == "inplace_failure_report"

    @pytest.mark.asyncio
    async def test_in_place_failure_uses_live_logs_when_refetch_fails(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(side_effect=RuntimeError("logs unavailable"))
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._start_agent_session = AsyncMock()
        await self._stream(
            orchestrator,
            [
                AGENT_EXEC_START_MARKER,
                COMPLETION_NUDGE_MARKER,
                f"{FLOW_FAILURE_REPORT_PREFIX} finalizer was not invoked",
                f"{COMPLETION_NUDGE_RESULT_MARKER} exit=0",
            ],
        )
        result = await orchestrator._monitor_agent_execution("session-1", executor)
        assert result["status"] == "FAILED"
        assert "finalizer was not invoked" in result["error_message"]
        orchestrator._start_agent_session.assert_not_awaited()
        outcomes = _milestones(orchestrator, "confirmation_nudge_used")
        assert outcomes[0]["details"]["outcome"] == "explicit_failure"

    @pytest.mark.asyncio
    async def test_in_place_failure_quoted_in_tool_output_is_not_a_report(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[
                AGENT_EXEC_START_MARKER,
                COMPLETION_NUDGE_MARKER,
                '{"type":"item.completed","item":{"text":"FLOW_EXECUTION_FAILED: quoted"}}',
                f"{COMPLETION_NUDGE_RESULT_MARKER} exit=0",
            ]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        result = await orchestrator._monitor_agent_execution("session-1", executor)
        assert result["status"] == "FAILED"
        assert "quoted" not in result["error_message"]
        outcomes = _milestones(orchestrator, "confirmation_nudge_used")
        assert outcomes[0]["details"]["outcome"] == "skipped_inplace_nudge_used"

    @pytest.mark.asyncio
    async def test_in_place_round_stands_down_the_session_nudge(
        self, mock_nats_client, event_data
    ):
        """Asking twice is two model calls for one answer, and the second
        session knows strictly less than the container did."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[AGENT_EXEC_START_MARKER, COMPLETION_NUDGE_MARKER]
        )
        executor.supports_confirmation_nudge = True
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._start_agent_session = AsyncMock()

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        orchestrator._start_agent_session.assert_not_awaited()
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["outcome"] == "skipped_inplace_nudge_used"
        # The operator learns from the message alone that the agent was asked.
        assert "reminded once in its own container" in result["error_message"]
        assert (
            _milestones(orchestrator, "success_confirmation_missing")[0]["details"][
                "inplace_nudge"
            ]
            is True
        )

    @pytest.mark.asyncio
    async def test_recorded_actions_stand_down_the_session_nudge(
        self, mock_nats_client, event_data
    ):
        """A nudge re-invokes the agent. Once a comment or a push is on
        record, a model that decides to finish the job repeats it."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(return_value=[])
        executor.supports_confirmation_nudge = True
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)
        orchestrator._start_agent_session = AsyncMock()
        orchestrator.execution_logger.log_agent_action(
            "api_called", "posted a review comment"
        )

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        orchestrator._start_agent_session.assert_not_awaited()
        nudges = _milestones(orchestrator, "confirmation_nudge_used")
        assert nudges[0]["details"]["outcome"] == "skipped_actions_recorded"
        assert nudges[0]["details"]["action_count"] == 1

    @pytest.mark.asyncio
    async def test_unsupported_marker_does_not_count_as_a_round(
        self, mock_nats_client, event_data
    ):
        """A CLI without a resume flag never asked anything, so the
        orchestrator keeps its own options open."""
        executor = _confirmation_executor()
        executor.get_logs = AsyncMock(
            return_value=[
                AGENT_EXEC_START_MARKER,
                f"{COMPLETION_NUDGE_UNSUPPORTED_MARKER} codex",
            ]
        )
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        await orchestrator._monitor_agent_execution("session-1", executor)

        assert _milestones(orchestrator, "completion_nudge") == []
        assert orchestrator._inplace_nudge_seen is False
        assert orchestrator._inplace_nudge_unsupported is True
        missing = _milestones(orchestrator, "success_confirmation_missing")
        assert missing[0]["details"]["inplace_nudge_unsupported"] is True


class TestWiderCompletionSignalFallback:
    """Runtimes that cannot be resumed at all: accept the written report."""

    def _monitor_orchestrator(self, mock_nats_client, event_data):
        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(),
            flow_id=uuid4(),
            trigger_event_data=event_data,
            nats_client=mock_nats_client,
        )
        orchestrator._agent_exec_started = True
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        return orchestrator

    @pytest.mark.asyncio
    async def test_bare_result_report_completes_a_non_resumable_runtime(
        self, mock_nats_client, event_data
    ):
        """There is nobody left to ask: a report the agent actually wrote is
        the best evidence available, even in an unrecognized vocabulary."""
        executor = _confirmation_executor(artifact={"outcome": "all checks ran"})
        executor.get_logs = AsyncMock(return_value=[])
        executor.supports_inplace_completion_nudge = False
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "SUCCEEDED"
        accepted = _milestones(orchestrator, "completion_signal_accepted")
        assert accepted[0]["details"]["signal"] == "result_artifact_present"
        assert accepted[0]["details"]["keys"] == ["outcome"]

    @pytest.mark.asyncio
    async def test_resumable_runtime_still_fails_closed(
        self, mock_nats_client, event_data
    ):
        """The agent was asked directly in its own container and declined to
        confirm, which outweighs the presence of a file."""
        executor = _confirmation_executor(artifact={"outcome": "all checks ran"})
        executor.get_logs = AsyncMock(return_value=[])
        executor.supports_inplace_completion_nudge = True
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        assert _milestones(orchestrator, "completion_signal_accepted") == []

    @pytest.mark.asyncio
    async def test_empty_report_is_not_a_completion_signal(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor(artifact={})
        executor.get_logs = AsyncMock(return_value=[])
        executor.supports_inplace_completion_nudge = False
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        assert _milestones(orchestrator, "completion_signal_accepted") == []

    @pytest.mark.asyncio
    async def test_timeout_status_is_not_success_for_a_non_resumable_runtime(
        self, mock_nats_client, event_data
    ):
        """A report that says the work did not finish must not be recorded
        as SUCCEEDED just because the runtime cannot be asked again."""
        executor = _confirmation_executor(artifact={"status": "timeout"})
        executor.get_logs = AsyncMock(return_value=[])
        executor.supports_inplace_completion_nudge = False
        orchestrator = self._monitor_orchestrator(mock_nats_client, event_data)

        result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        assert _milestones(orchestrator, "completion_signal_accepted") == []


class TestPerFlowTimeoutBudget:
    """Item 3: each flow may own its wall-clock budget."""

    def _orchestrator(self, mock_nats_client, event_data, timeout_seconds):
        db = MagicMock()
        db.execute.return_value.first.return_value = None
        orchestrator = FlowExecutionOrchestrator(
            db=db,
            flow_id=uuid4(),
            trigger_event_data=event_data,
            nats_client=mock_nats_client,
        )
        orchestrator.flow = MagicMock(id=uuid4(), timeout_seconds=timeout_seconds)
        orchestrator._agent_exec_started = True
        orchestrator.execution_log = type("ExecutionLogStub", (), {"id": uuid4()})()
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        return orchestrator

    def test_flow_without_a_budget_uses_the_deployment_default(
        self, mock_nats_client, event_data
    ):
        orchestrator = self._orchestrator(mock_nats_client, event_data, None)

        budget = orchestrator._execution_timeout_budget()

        assert budget.seconds == settings.flow_execution_max_wait_seconds
        assert budget.source == "default"

    def test_tiny_deployment_default_is_floored(self, mock_nats_client, event_data):
        """A mistyped FLOW_EXECUTION_MAX_WAIT_SECONDS must not make every
        flow unrunnable."""
        orchestrator = self._orchestrator(mock_nats_client, event_data, None)

        with patch.object(settings, "flow_execution_max_wait_seconds", 10):
            budget = orchestrator._execution_timeout_budget()

        assert budget.seconds == FLOW_TIMEOUT_SECONDS_MIN
        assert budget.source == "default"

    def test_flow_budget_wins(self, mock_nats_client, event_data):
        orchestrator = self._orchestrator(mock_nats_client, event_data, 1800)

        budget = orchestrator._execution_timeout_budget()

        assert budget.seconds == 1800
        assert budget.source == "flow"

    @pytest.mark.parametrize(
        "configured,expected",
        [(1, FLOW_TIMEOUT_SECONDS_MIN), (10**9, FLOW_TIMEOUT_SECONDS_MAX)],
    )
    def test_out_of_range_budgets_are_clamped(
        self, mock_nats_client, event_data, configured, expected
    ):
        """A typo must not make a flow unrunnable, and a runaway value must
        not hold a worker slot for a week."""
        orchestrator = self._orchestrator(mock_nats_client, event_data, configured)

        assert orchestrator._execution_timeout_budget().seconds == expected

    def test_garbage_budget_falls_back_to_the_default(
        self, mock_nats_client, event_data
    ):
        orchestrator = self._orchestrator(mock_nats_client, event_data, "soon")

        budget = orchestrator._execution_timeout_budget()

        assert budget.seconds == settings.flow_execution_max_wait_seconds
        assert budget.source == "default"

    @pytest.mark.asyncio
    async def test_monitor_stops_the_agent_at_the_flow_budget(
        self, mock_nats_client, event_data
    ):
        """The budget is enforced, and the message names it so an operator
        can tell 'stuck' from 'needs more time' without reading the code."""
        executor = _confirmation_executor(monitor_status=AgentStatus.RUNNING)
        orchestrator = self._orchestrator(mock_nats_client, event_data, 60)

        with patch(
            "preloop.services.flow_orchestrator.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            result = await orchestrator._monitor_agent_execution("session-1", executor)

        assert result["status"] == "FAILED"
        assert "60 seconds" in result["error_message"]
        assert "this flow's timeout budget" in result["error_message"]
        executor.stop.assert_awaited_once_with("session-1")
        started = _milestones(orchestrator, "agent_monitoring_started")
        assert started[0]["details"]["timeout_seconds"] == 60
        assert started[0]["details"]["timeout_source"] == "flow"
        timed_out = _milestones(orchestrator, "agent_execution_timeout")
        assert timed_out[0]["details"] == {
            "timeout_seconds": 60,
            "timeout_source": "flow",
            # Wall-clock seconds since launch, now part of the evidence.
            "elapsed_seconds": 60,
        }

    _IDLE_WARN = (
        "2026-09-27T03:34:41.594867Z  WARN codex_core::responses_retry: stream "
        "disconnected - retrying sampling request (1/5 in 187ms)... retries=1 "
        "max_retries=5 sampling_error=stream disconnected before completion: "
        "idle timeout waiting for SSE"
    )

    async def _time_out(self, orchestrator, executor, lines):
        for line in lines:
            orchestrator.execution_logger.log_agent_output(line)
        with patch(
            "preloop.services.flow_orchestrator.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            return await orchestrator._monitor_agent_execution("session-1", executor)

    @pytest.mark.asyncio
    async def test_timeout_on_a_silent_stream_names_the_stall(
        self, mock_nats_client, event_data
    ):
        """#872: a run that spent its budget on a stream that sent nothing
        says so, instead of reading like a run that needed more time."""
        executor = _confirmation_executor(monitor_status=AgentStatus.RUNNING)
        orchestrator = self._orchestrator(mock_nats_client, event_data, 900)

        result = await self._time_out(
            orchestrator,
            executor,
            [
                "PRELOOP_STREAM_IDLE_TIMEOUT_SECONDS=450",
                "PRELOOP_AGENT_EXEC_START",
                "user",
                "Review this diff.",
                self._IDLE_WARN,
                "ERROR: Reconnecting... 1/5",
            ],
        )

        assert result["status"] == "FAILED"
        assert result["failure_category"] == "model_stream_idle"
        assert result["error_message"].startswith(
            "Execution timed out after 900 seconds (this flow's timeout budget) "
            "while waiting on a silent model stream."
        )
        assert "450 seconds" in result["error_message"]
        assert result["result"]["stream_stall"] == {
            "reason": "model_stream_idle",
            "idle_reconnects": 1,
            "retries_exhausted": False,
            "stream_idle_timeout_seconds": 450,
            "last_signal": self._IDLE_WARN,
        }
        executor.stop.assert_awaited_once_with("session-1")
        stalled = _milestones(orchestrator, "agent_stream_stalled")
        assert stalled[0]["details"]["reason"] == "model_stream_idle"
        assert (
            orchestrator._terminal_failure_category("FAILED", result)
            == "model_stream_idle"
        )

    @pytest.mark.asyncio
    async def test_stall_keeps_the_agent_result_artifact(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor(
            monitor_status=AgentStatus.RUNNING,
            artifact={"status": "running", "note": "half done"},
        )
        orchestrator = self._orchestrator(mock_nats_client, event_data, 900)
        orchestrator._capture_result_artifact = AsyncMock(
            return_value={"status": "running", "note": "half done"}
        )

        result = await self._time_out(orchestrator, executor, [self._IDLE_WARN])

        assert result["result"]["note"] == "half done"
        assert result["result"]["stream_stall"]["idle_reconnects"] == 1

    @pytest.mark.asyncio
    async def test_timeout_after_the_stream_recovered_stays_a_timeout(
        self, mock_nats_client, event_data
    ):
        executor = _confirmation_executor(monitor_status=AgentStatus.RUNNING)
        orchestrator = self._orchestrator(mock_nats_client, event_data, 900)

        result = await self._time_out(
            orchestrator,
            executor,
            [self._IDLE_WARN, "ERROR: Reconnecting... 1/5", "codex", "Reading."],
        )

        assert "failure_category" not in result
        assert "silent model stream" not in result["error_message"]
        assert "this flow's timeout budget" in result["error_message"]
        assert not _milestones(orchestrator, "agent_stream_stalled")
        assert orchestrator._terminal_failure_category("FAILED", result) == "timeout"

    @pytest.mark.asyncio
    async def test_timeout_keeps_budget_advice_if_usage_read_fails(
        self, mock_nats_client: AsyncMock, event_data: dict
    ) -> None:
        """A usage lookup failure must not mask the expired deadline."""
        executor = _confirmation_executor(monitor_status=AgentStatus.RUNNING)
        orchestrator = self._orchestrator(mock_nats_client, event_data, 900)
        with patch.object(
            crud_api_usage,
            "find_model_call_timeout_evidence",
            side_effect=SQLAlchemyError,
        ):
            result = await self._time_out(orchestrator, executor, [])

        assert orchestrator._terminal_failure_category("FAILED", result) == "timeout"
        assert result["error_message"] == (
            "Execution timed out after 900 seconds (this flow's timeout budget). "
            "Raise timeout_seconds on the flow if the work genuinely needs longer."
        )
        orchestrator.db.rollback.assert_called_once()

    def test_budget_labels_match_the_timeout_messages(self):
        for budget in (
            TimeoutBudget(seconds=900, source="flow"),
            TimeoutBudget(seconds=900, source="default"),
            TimeoutBudget(seconds=600, source="flow", consumed_seconds=300),
        ):
            assert budget.label() in budget.timeout_message()

    def test_timeout_message_takes_its_budget_name_from_label(self, monkeypatch):
        """One place names the budget; rewording it reaches both messages."""
        monkeypatch.setattr(TimeoutBudget, "label", lambda self: "BUDGET-NAME")

        for budget in (
            TimeoutBudget(seconds=900, source="flow"),
            TimeoutBudget(seconds=900, source="default"),
            TimeoutBudget(seconds=600, source="flow", consumed_seconds=300),
        ):
            assert "BUDGET-NAME" in budget.timeout_message()

    def test_timeout_messages_stay_in_the_timeout_category(self):
        """The failure-category classifier keys off this sentence."""
        from preloop.services.flow_failure_category import derive_failure_category

        for source in ("flow", "default"):
            message = TimeoutBudget(seconds=1800, source=source).timeout_message()
            assert (
                derive_failure_category(status="FAILED", error_message=message)
                == "timeout"
            )
            assert "1800" in message
            assert "timeout_seconds" in message
            assert "—" not in message


class TestFlowTimeoutSecondsField:
    """The API/schema surface of the budget."""

    def test_schema_accepts_a_budget(self):
        flow_in = FlowCreate(
            name="Budgeted flow",
            prompt_template="do the thing",
            agent_type="codex",
            agent_config={},
            timeout_seconds=1800,
        )
        assert flow_in.timeout_seconds == 1800

    def test_schema_defaults_to_unset(self):
        flow_in = FlowCreate(
            name="Default flow",
            prompt_template="do the thing",
            agent_type="codex",
            agent_config={},
        )
        assert flow_in.timeout_seconds is None

    @pytest.mark.parametrize("bad", [0, 59, 86401])
    def test_schema_rejects_out_of_range_budgets(self, bad):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            FlowCreate(
                name="Bad flow",
                prompt_template="do the thing",
                agent_type="codex",
                agent_config={},
                timeout_seconds=bad,
            )

    @pytest.mark.parametrize("idle", [30, 90, 3600])
    def test_schema_accepts_a_stream_idle_bound(self, idle):
        flow_in = FlowCreate(
            name="Reviewer",
            prompt_template="review",
            agent_type="codex",
            agent_config={"stream_idle_timeout_seconds": idle},
        )
        assert flow_in.agent_config["stream_idle_timeout_seconds"] == idle

    @pytest.mark.parametrize("bad", [0, 29, 3601, "90", True, 90.5])
    def test_schema_rejects_a_bad_stream_idle_bound(self, bad):
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="stream_idle_timeout_seconds"):
            FlowCreate(
                name="Reviewer",
                prompt_template="review",
                agent_type="codex",
                agent_config={"stream_idle_timeout_seconds": bad},
            )

    def test_budget_persists_through_the_crud_layer(
        self, db_session: Session, test_account: Account
    ):
        flow_in = FlowCreate(
            name="Persisted budget flow",
            prompt_template="do the thing",
            agent_type="codex",
            agent_config={},
            timeout_seconds=7200,
            account_id=test_account.id,
        )
        flow = crud_flow.create(
            db=db_session, flow_in=flow_in, account_id=test_account.id
        )

        assert flow.timeout_seconds == 7200


class _ProbeExecutor:
    """Runtime whose workspace answers are scripted (#851).

    ``answers`` is consumed one probe at a time and the last value repeats,
    so a test spells the sequence it wants to exercise and nothing else.
    """

    supports_inplace_completion_nudge = True

    def __init__(self, answers, *, deliver=True):
        self._answers = list(answers)
        self._deliver = deliver
        self.probe_count = 0
        self.nudges = []
        self.stopped = []

    async def probe_workspace_changed(self, session_reference):
        self.probe_count += 1
        if len(self._answers) > 1:
            return self._answers.pop(0)
        return self._answers[0] if self._answers else None

    async def deliver_live_nudge(self, session_reference, prompt):
        self.nudges.append(prompt)
        return self._deliver

    async def stop(self, session_reference):
        self.stopped.append(session_reference)


def _no_progress_orchestrator(
    mock_nats_client, event_data, agent_config, *, retry_of=None, trigger_details=None
):
    """Orchestrator with just enough state for the guard's own decisions."""
    orchestrator = FlowExecutionOrchestrator(
        db=MagicMock(),
        flow_id=uuid4(),
        trigger_event_data=event_data,
        nats_client=mock_nats_client,
    )
    orchestrator.flow = MagicMock(id=uuid4(), agent_config=agent_config)
    orchestrator.agent_type = "codex"
    orchestrator.execution_log = MagicMock(
        id=uuid4(),
        retry_of_execution_id=retry_of,
        trigger_event_details=trigger_details or {},
    )
    return orchestrator


class TestNoProgressLiveGuard:
    """One reminder, then a stop, for a run that has changed nothing (#851).

    The guard's only evidence is the workspace. Everything here is about
    what it does with an answer it does not have, an answer it does not
    like, and the one answer that ends its involvement for good.
    """

    GUARD = {"no_progress_after_seconds": 900, "no_progress_grace_seconds": 600}

    @pytest.mark.asyncio
    async def test_unconfigured_flow_is_never_probed(
        self, mock_nats_client, event_data
    ):
        """Default off: no probe, no nudge, no stop, whatever the elapsed."""
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, {"max_iterations": 10}
        )
        executor = _ProbeExecutor([False])

        assert await orchestrator._check_no_progress(executor, "s-1", 86_400) is False
        assert executor.probe_count == 0
        assert executor.nudges == []

    @pytest.mark.asyncio
    async def test_nothing_happens_before_the_deadline(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False])

        assert await orchestrator._check_no_progress(executor, "s-1", 899) is False
        assert executor.probe_count == 0

    @pytest.mark.asyncio
    async def test_clean_workspace_at_the_deadline_gets_exactly_one_reminder(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False])

        assert await orchestrator._check_no_progress(executor, "s-1", 900) is False
        # Still inside the grace period: reminded, not stopped, not reminded
        # a second time.
        assert await orchestrator._check_no_progress(executor, "s-1", 1_000) is False

        assert len(executor.nudges) == 1
        nudge = _milestones(orchestrator, "no_progress_nudge")
        assert len(nudge) == 1
        assert nudge[0]["details"]["delivered"] is True
        assert nudge[0]["details"]["elapsed"] == 900
        assert _milestones(orchestrator, "no_progress_stop") == []

    @pytest.mark.asyncio
    async def test_still_clean_after_the_grace_period_stops_the_run(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False])

        await orchestrator._check_no_progress(executor, "s-1", 900)
        # One second short of the grace period: still the run's own time.
        assert await orchestrator._check_no_progress(executor, "s-1", 1_499) is False
        # The first probe after it, one minute later, ends the run.
        assert await orchestrator._check_no_progress(executor, "s-1", 1_560) is True

        stops = _milestones(orchestrator, "no_progress_stop")
        assert len(stops) == 1
        assert stops[0]["details"]["grace_seconds"] == 600

    @pytest.mark.asyncio
    async def test_a_run_with_a_workspace_diff_is_never_touched(
        self, mock_nats_client, event_data
    ):
        """The rule that keeps this from interrupting working runs."""
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        # Changed once, then the file is reverted: the guard has already
        # stood down and must not come back.
        executor = _ProbeExecutor([True, False])

        assert await orchestrator._check_no_progress(executor, "s-1", 900) is False
        assert await orchestrator._check_no_progress(executor, "s-1", 5_000) is False

        assert executor.probe_count == 1
        assert executor.nudges == []
        assert _milestones(orchestrator, "no_progress_stop") == []

    @pytest.mark.asyncio
    async def test_an_unanswered_probe_is_not_a_clean_workspace(
        self, mock_nats_client, event_data
    ):
        """Kubernetes, an unreadable checkout, a failed exec: no verdict."""
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([None])

        for elapsed in (900, 1_500, 9_000):
            assert (
                await orchestrator._check_no_progress(executor, "s-1", elapsed) is False
            )

        assert executor.nudges == []
        assert _milestones(orchestrator, "no_progress_nudge") == []
        assert _milestones(orchestrator, "no_progress_stop") == []

    @pytest.mark.asyncio
    async def test_a_failing_probe_is_not_a_clean_workspace(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False])
        executor.probe_workspace_changed = AsyncMock(
            side_effect=RuntimeError("docker exec failed")
        )

        assert await orchestrator._check_no_progress(executor, "s-1", 900) is False
        assert _milestones(orchestrator, "no_progress_nudge") == []

    @pytest.mark.asyncio
    async def test_a_runtime_without_resume_gets_the_stop_without_a_reminder(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False])
        executor.supports_inplace_completion_nudge = False

        await orchestrator._check_no_progress(executor, "s-1", 900)
        assert executor.nudges == []
        nudge = _milestones(orchestrator, "no_progress_nudge")[0]
        assert nudge["details"]["delivered"] is False
        assert "resume" in nudge["details"]["detail"]

        # The clock still runs, so the stop is not deferred forever.
        assert await orchestrator._check_no_progress(executor, "s-1", 1_500) is True

    @pytest.mark.asyncio
    async def test_an_undelivered_reminder_still_ends_in_a_stop(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False], deliver=False)

        await orchestrator._check_no_progress(executor, "s-1", 900)
        assert (
            _milestones(orchestrator, "no_progress_nudge")[0]["details"]["delivered"]
            is False
        )
        assert await orchestrator._check_no_progress(executor, "s-1", 1_500) is True

    @pytest.mark.asyncio
    async def test_the_probe_runs_at_most_once_a_minute(
        self, mock_nats_client, event_data
    ):
        """The poll loop ticks every 5 seconds; the probe is a container exec."""
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.GUARD
        )
        executor = _ProbeExecutor([False])

        for elapsed in range(900, 960, 5):
            await orchestrator._check_no_progress(executor, "s-1", elapsed)

        assert executor.probe_count == 1

    def test_the_reminder_asks_for_an_edit_and_a_commit(self):
        from preloop.agents.completion_nudge import build_no_progress_nudge_prompt

        prompt = build_no_progress_nudge_prompt(900)
        assert "15 minutes" in prompt
        assert "commit" in prompt
        assert "/workspace/result.json" in prompt
        # It must not read as the completion reminder, which says the
        # opposite ("do not start new work").
        assert _sentinel_in_log_lines(prompt.splitlines()) is False


class TestNoProgressClassification:
    """``agent_no_progress``: the agent failed and produced no commit."""

    async def _run(
        self,
        db_session,
        test_flow,
        mock_nats_client,
        event_data,
        executor,
        *,
        no_commits,
    ):
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )
            orchestrator._agent_exec_started = True
            # What the log reader would have set from the container's own
            # post-execution git block.
            orchestrator._post_exec_no_commits = no_commits
            await orchestrator.run()
            return orchestrator

    @pytest.mark.asyncio
    async def test_agent_failure_without_a_commit_is_named(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        executor = _confirmation_executor(
            artifact={"status": "failure", "summary": "could not find the module"}
        )

        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            no_commits=True,
        )

        assert orchestrator.execution_log.status == "FAILED"
        assert orchestrator.execution_log.failure_category == "agent_no_progress"

    @pytest.mark.asyncio
    async def test_agent_failure_after_a_commit_keeps_its_own_category(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """A run that produced work and then failed is a different problem."""
        executor = _confirmation_executor(
            artifact={"status": "failure", "summary": "tests still red"}
        )

        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            no_commits=False,
        )

        assert orchestrator.execution_log.status == "FAILED"
        assert orchestrator.execution_log.failure_category != "agent_no_progress"

    @pytest.mark.asyncio
    async def test_a_crash_before_the_git_block_is_not_no_progress(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """No marker was printed, so no claim is made about the workspace."""
        executor = _confirmation_executor(
            status=AgentStatus.FAILED,
            exit_code=137,
            error_message="Container exited with code 137",
        )

        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            no_commits=False,
        )

        assert orchestrator.execution_log.status == "FAILED"
        assert orchestrator.execution_log.failure_category != "agent_no_progress"

    @pytest.mark.asyncio
    async def test_a_successful_run_without_commits_is_not_a_failure(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        """Review flows commit nothing by design."""
        executor = _confirmation_executor(artifact={"status": "success"})

        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            executor,
            no_commits=True,
        )

        assert orchestrator.execution_log.status == "SUCCEEDED"
        assert orchestrator.execution_log.failure_category is None

    @pytest.mark.asyncio
    async def test_the_marker_is_read_off_the_log_stream(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(mock_nats_client, event_data, {})
        orchestrator._agent_exec_started = True
        orchestrator._sync_runtime_tool_activity_metrics = AsyncMock(return_value=None)
        executor = _confirmation_executor()

        async def stream(session_ref):
            yield AGENT_EXEC_START_MARKER
            yield "No commits on preloop/issue-851, skipping push"
            yield "PRELOOP_NO_COMMITS preloop/issue-851"

        executor.stream_logs = stream
        await orchestrator._stream_logs_to_nats(executor, "s-1")

        assert orchestrator._post_exec_no_commits is True


class TestNoProgressRetry:
    """At most one escalated retry, and never a retry of a retry."""

    RETRY_ON = {
        "retry_on_no_progress": {
            "enabled": True,
            "ai_model_id": "22222222-2222-4222-8222-222222222222",
            "reasoning_effort": "high",
        }
    }

    def _trigger_service(self):
        service = MagicMock()
        service.trigger_flow = AsyncMock(return_value={"id": str(uuid4())})
        return service

    @pytest.mark.asyncio
    async def test_one_retry_is_created_with_the_escalation(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client,
            event_data,
            self.RETRY_ON,
            trigger_details={"payload": {"number": 851}},
        )
        service = self._trigger_service()

        with patch(
            "preloop.services.flow_trigger_service.FlowTriggerService",
            return_value=service,
        ):
            await orchestrator._retry_after_no_progress("agent_no_progress")

        service.trigger_flow.assert_awaited_once()
        kwargs = service.trigger_flow.await_args.kwargs
        assert kwargs["retry_of_execution_id"] == orchestrator.execution_log.id
        assert kwargs["test_mode"] is False
        assert kwargs["no_progress_escalation"] == {
            "ai_model_id": "22222222-2222-4222-8222-222222222222",
            "reasoning_effort": "high",
        }
        assert kwargs["trigger_event_data"]["payload"] == {"number": 851}
        assert len(_milestones(orchestrator, "no_progress_retry_started")) == 1

    @pytest.mark.asyncio
    async def test_the_original_routing_record_is_not_carried_over(
        self, mock_nats_client, event_data
    ):
        """The escalation writes a new one; the old model must not win."""
        from preloop.models.models.flow_execution import ROUTING_RECORD_KEY

        orchestrator = _no_progress_orchestrator(
            mock_nats_client,
            event_data,
            self.RETRY_ON,
            trigger_details={ROUTING_RECORD_KEY: {"ai_model_id": "old-model"}},
        )
        service = self._trigger_service()

        with patch(
            "preloop.services.flow_trigger_service.FlowTriggerService",
            return_value=service,
        ):
            await orchestrator._retry_after_no_progress("agent_no_progress")

        payload = service.trigger_flow.await_args.kwargs["trigger_event_data"]
        assert ROUTING_RECORD_KEY not in payload

    @pytest.mark.asyncio
    async def test_a_retry_is_never_retried(self, mock_nats_client, event_data):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.RETRY_ON, retry_of=uuid4()
        )
        service = self._trigger_service()

        with patch(
            "preloop.services.flow_trigger_service.FlowTriggerService",
            return_value=service,
        ):
            await orchestrator._retry_after_no_progress("agent_no_progress")

        service.trigger_flow.assert_not_awaited()
        assert len(_milestones(orchestrator, "no_progress_retry_skipped")) == 1

    @pytest.mark.asyncio
    async def test_the_default_flow_retries_nothing(self, mock_nats_client, event_data):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, {"max_iterations": 10}
        )
        service = self._trigger_service()

        with patch(
            "preloop.services.flow_trigger_service.FlowTriggerService",
            return_value=service,
        ):
            await orchestrator._retry_after_no_progress("agent_no_progress")

        service.trigger_flow.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_other_failures_are_not_retried_by_this_path(
        self, mock_nats_client, event_data
    ):
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.RETRY_ON
        )
        service = self._trigger_service()

        with patch(
            "preloop.services.flow_trigger_service.FlowTriggerService",
            return_value=service,
        ):
            await orchestrator._retry_after_no_progress("model_transient")
            await orchestrator._retry_after_no_progress(None)

        service.trigger_flow.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_retry_that_cannot_start_does_not_raise(
        self, mock_nats_client, event_data
    ):
        """The original execution is already terminal and correctly written."""
        orchestrator = _no_progress_orchestrator(
            mock_nats_client, event_data, self.RETRY_ON
        )
        service = self._trigger_service()
        service.trigger_flow = AsyncMock(side_effect=RuntimeError("flow is paused"))

        with patch(
            "preloop.services.flow_trigger_service.FlowTriggerService",
            return_value=service,
        ):
            await orchestrator._retry_after_no_progress("agent_no_progress")

        failures = _milestones(orchestrator, "no_progress_retry_failed")
        assert len(failures) == 1
        assert "flow is paused" in failures[0]["details"]["reason"]


class TestRoutedReasoningEffort:
    """A label rule can ask for more thinking, not just another model (#851).

    The effort is written by the controller onto the routing record, so the
    only job here is carrying it into the parameters the harness reads and
    saying on the execution which label decided.
    """

    def _orchestrator(self, record):
        from preloop.models.models.flow_execution import ROUTING_RECORD_KEY

        orchestrator = FlowExecutionOrchestrator(
            db=MagicMock(spec=Session),
            flow_id=uuid4(),
            trigger_event_data={ROUTING_RECORD_KEY: record} if record else {},
            nats_client=MagicMock(),
        )
        orchestrator.execution_logger = MagicMock()
        return orchestrator

    def test_effort_reaches_the_model_parameters(self):
        orchestrator = self._orchestrator(
            {
                "schema_version": 1,
                "source": "label",
                "matched_label": "complexity:high",
                "rule_id": "by-label-1",
                "reasoning_effort": "high",
                "agent_type": "codex",
                "ai_model_id": str(uuid4()),
            }
        )
        context = {"model_parameters": {"temperature": 0.2}}

        applied = orchestrator._apply_routed_reasoning_effort(context)

        assert applied == "high"
        assert context["model_parameters"]["reasoning_effort"] == "high"
        # The model row's own parameters survive the overlay.
        assert context["model_parameters"]["temperature"] == 0.2

    def test_the_execution_says_which_label_decided(self):
        orchestrator = self._orchestrator(
            {
                "schema_version": 1,
                "source": "label",
                "matched_label": "complexity:high",
                "rule_id": "by-label-1",
                "reasoning_effort": "high",
                "agent_type": "codex",
            }
        )

        orchestrator._apply_routed_reasoning_effort({})

        milestone, details = orchestrator.execution_logger.log_milestone.call_args[0]
        assert milestone == "model_by_label"
        assert details["label"] == "complexity:high"
        assert details["reasoning_effort"] == "high"

    def test_a_label_rule_without_an_effort_still_shows_up(self):
        orchestrator = self._orchestrator(
            {
                "schema_version": 1,
                "source": "label",
                "matched_label": "complexity:low",
                "rule_id": "by-label-2",
                "agent_type": "codex",
            }
        )
        context = {"model_parameters": {}}

        assert orchestrator._apply_routed_reasoning_effort(context) is None
        assert "reasoning_effort" not in context["model_parameters"]
        assert orchestrator.execution_logger.log_milestone.called

    def test_a_default_run_is_left_alone(self):
        orchestrator = self._orchestrator(
            {
                "schema_version": 1,
                "source": "default",
                "agent_type": "codex",
            }
        )
        context = {"model_parameters": {"temperature": 0.2}}

        assert orchestrator._apply_routed_reasoning_effort(context) is None
        assert context["model_parameters"] == {"temperature": 0.2}
        assert not orchestrator.execution_logger.log_milestone.called

    def test_a_run_with_no_routing_record_is_left_alone(self):
        orchestrator = self._orchestrator(None)
        context = {}

        assert orchestrator._apply_routed_reasoning_effort(context) is None
        assert context == {}

    def test_a_nonsense_effort_is_ignored(self):
        """The record is controller-written, but a stale one must not crash
        a run either."""
        orchestrator = self._orchestrator(
            {
                "schema_version": 1,
                "source": "label",
                "matched_label": "complexity:high",
                "reasoning_effort": {"effort": "high"},
                "agent_type": "codex",
            }
        )
        context = {"model_parameters": {}}

        assert orchestrator._apply_routed_reasoning_effort(context) is None
        assert "reasoning_effort" not in context["model_parameters"]


class TestMissingPublication:
    """A run configured to open a PR that ends without one is not a success."""

    async def _run(
        self,
        db_session,
        test_flow,
        mock_nats_client,
        event_data,
        *,
        no_commits,
        is_resume=False,
    ):
        executor = _confirmation_executor(artifact={"status": "success"})
        with (
            patch(
                "preloop.services.flow_orchestrator.create_executor_for_execution",
                return_value=executor,
            ),
            patch.object(
                FlowExecutionOrchestrator,
                "_publication_lookup_enabled",
                return_value=True,
            ),
            patch.object(
                FlowExecutionOrchestrator,
                "_publication_is_resume",
                return_value=is_resume,
            ),
            patch.object(
                FlowExecutionOrchestrator,
                "_publication_target_branch",
                return_value="preloop/issue-1",
            ),
            patch.object(
                FlowExecutionOrchestrator,
                "_publication_tracker_clients",
                AsyncMock(return_value=[]),
            ),
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )
            orchestrator._agent_exec_started = True
            orchestrator._post_exec_no_commits = no_commits
            await orchestrator.run()
            return orchestrator

    @pytest.mark.asyncio
    @pytest.mark.parametrize("no_commits", [True, False])
    async def test_success_without_a_pull_request_fails_with_a_reason(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        no_commits: bool,
    ):
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            no_commits=no_commits,
        )

        log = orchestrator.execution_log
        assert log.status == "FAILED"
        assert log.failure_category == "publication_missing"
        assert log.error_message.startswith("publication_missing: ")
        assert "preloop/issue-1" in log.error_message
        record = log.result["publication_missing"]
        assert record["status"] == "not_published"
        assert record["branch"] == "preloop/issue-1"
        assert ("no commits" in record["reason"]) is no_commits

    @pytest.mark.asyncio
    async def test_a_resume_onto_an_existing_pr_is_not_judged(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            no_commits=True,
            is_resume=True,
        )

        assert orchestrator.execution_log.status == "SUCCEEDED"
        assert "publication_missing" not in (orchestrator.execution_log.result or {})


class TestResultSchemaGate:
    """#868: a flow result schema is checked at capture; SUCCEEDED means usable."""

    SCHEMA = {
        "type": "object",
        "required": ["status", "verdict"],
        "properties": {"status": {"type": "string"}, "verdict": {"type": "string"}},
    }

    async def _run(self, db_session, test_flow, mock_nats_client, event_data, artifact):
        executor = _confirmation_executor(artifact=artifact)
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=test_flow.id,
                trigger_event_data=event_data,
                nats_client=mock_nats_client,
            )
            orchestrator._agent_exec_started = True
            await orchestrator.run()
            return orchestrator

    def _set_schema(self, db_session, flow, schema, validate=True):
        flow.result_schema = schema
        flow.validate_result = validate
        db_session.add(flow)
        db_session.flush()

    @pytest.mark.asyncio
    async def test_missing_required_field_fails_with_category(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        self._set_schema(db_session, test_flow, self.SCHEMA)
        orchestrator = await self._run(
            db_session, test_flow, mock_nats_client, event_data, {"status": "success"}
        )

        log = orchestrator.execution_log
        assert log.status == "FAILED"
        assert log.failure_category == "result_schema_invalid"
        assert "$.verdict" in log.error_message
        # The document is still persisted for the consumer to inspect.
        assert log.result["status"] == "success"
        assert log.result_schema_validation == {
            "valid": False,
            "errors": [
                {"path": "$.verdict", "message": "'verdict' is a required property"}
            ],
            "error_count": 1,
        }

    @pytest.mark.asyncio
    async def test_conforming_document_succeeds(
        self, db_session: Session, test_flow: Flow, mock_nats_client, event_data
    ):
        self._set_schema(db_session, test_flow, self.SCHEMA)
        orchestrator = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            event_data,
            {"status": "success", "verdict": "PASS"},
        )

        log = orchestrator.execution_log
        assert log.status == "SUCCEEDED"
        assert log.failure_category is None
        assert log.result_schema_validation["valid"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("validate", [True, False])
    async def test_no_schema_or_toggle_off_is_unchanged(
        self,
        db_session: Session,
        test_flow: Flow,
        mock_nats_client,
        event_data,
        validate: bool,
    ):
        schema = None if validate else self.SCHEMA
        self._set_schema(db_session, test_flow, schema, validate=validate)
        orchestrator = await self._run(
            db_session, test_flow, mock_nats_client, event_data, {"status": "success"}
        )

        log = orchestrator.execution_log
        assert log.status == "SUCCEEDED"
        assert log.result_schema_validation is None

    def test_cra_validated_document_is_exempt(self):
        orchestrator = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
        orchestrator.flow = SimpleNamespace(
            result_schema=self.SCHEMA, validate_result=True
        )
        orchestrator.execution_logger = MagicMock()
        orchestrator._cra_persist_decision = SimpleNamespace(
            validation=SimpleNamespace(skipped=False)
        )
        orchestrator._check_result_schema({"schema": "preloop.cra.vulnscan/v1"})
        assert orchestrator._result_schema_validation is None

        orchestrator._cra_persist_decision = SimpleNamespace(
            validation=SimpleNamespace(skipped=True)
        )
        orchestrator._check_result_schema({"status": "success"})
        assert orchestrator._result_schema_validation["valid"] is False

    def test_gate_leaves_non_success_alone(self):
        orchestrator = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
        orchestrator.execution_logger = MagicMock()
        orchestrator._result_schema_validation = {
            "valid": False,
            "errors": [{"path": "$", "message": "x"}],
            "error_count": 1,
        }
        result = {"status": "FAILED", "error_message": "timed out"}
        assert orchestrator._apply_result_schema_gate("FAILED", result) == (
            "FAILED",
            result,
        )


def test_merged_confirmation_artifact_is_rechecked_against_the_schema():
    """Review on #1539: the nudge-completed document is the one validated."""
    orchestrator = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
    orchestrator.flow = SimpleNamespace(
        result_schema=TestResultSchemaGate.SCHEMA, validate_result=True
    )
    orchestrator.execution_logger = MagicMock()
    orchestrator._cra_persist_decision = None
    orchestrator._check_result_schema({"status": "success"})
    assert orchestrator._result_schema_validation["valid"] is False

    def fake_cra(artifact, session_reference=None):
        orchestrator._cra_persist_decision = SimpleNamespace(
            validation=SimpleNamespace(skipped=True)
        )
        return artifact

    orchestrator._persist_cra_result_boundary = fake_cra
    merged = {"status": "success", "verdict": "PASS"}
    assert orchestrator._persist_merged_artifact(merged, "s") == merged
    assert orchestrator._result_schema_validation["valid"] is True


@pytest.fixture(scope="module")
def review_cli_binary(tmp_path_factory):
    """Build the actual entry point so this checks the process exit code too."""
    if shutil.which("go") is None:
        pytest.skip("Go is needed for the orchestrator/CLI integration regression")
    binary = tmp_path_factory.mktemp("review-cli") / "preloop"
    subprocess.run(
        ["go", "build", "-o", str(binary), "./cmd/preloop"],
        cwd=Path(__file__).resolve().parents[2] / "cli",
        check=True,
        capture_output=True,
        timeout=180,
        env={**os.environ, "PRELOOP_DISABLE_TELEMETRY": "true"},
    )
    return binary


class TestReviewPublicationGate:
    """EE #202: a required review is proven by a server receipt, not a claim."""

    PR_URL = "https://github.com/example-org/example-repo/pull/7"
    HEAD = "a" * 40
    INCIDENT_ARTIFACT = {
        "status": "success",
        "review_action": "approve",
        "review_posted_to_github": False,
        "blocker": "GitHub App 401: could not post the review",
        "findings_count": 2,
    }

    @pytest.fixture
    def review_flow(self, db_session: Session, test_account: Account) -> Flow:
        from preloop.models.crud import crud_flow

        flow_in = FlowCreate(
            name="Example PR Reviewer",
            trigger_event_source="github",
            trigger_event_types=["pull_request_opened"],
            prompt_template="Review {{trigger_event.payload.object_attributes.url}}",
            agent_type="openhands",
            agent_config={"max_iterations": 10},
            git_clone_config={
                "enabled": False,
                "review_publication": {"required": True},
            },
            account_id=test_account.id,
        )
        return crud_flow.create(
            db=db_session, flow_in=flow_in, account_id=test_account.id
        )

    @pytest.fixture
    def pr_event(self):
        return {
            "source": "github",
            "type": "pull_request_opened",
            "event_id": "evt_review_1",
            "payload": {
                "object_attributes": {
                    "url": self.PR_URL,
                    "last_commit": {"id": self.HEAD},
                }
            },
            "account_id": str(uuid4()),
        }

    async def _run(
        self,
        db_session,
        flow,
        nats,
        event,
        artifact,
        *,
        receipt=None,
        sentinel=True,
    ):
        from preloop.models.crud import crud_review_publication_receipt

        executor = _confirmation_executor(artifact=artifact)
        holder = {}

        async def artifact_after_review(*_args, **_kwargs):
            # The MCP tool writes the receipt while the agent runs.
            if receipt is not None:
                crud_review_publication_receipt.record(
                    db_session,
                    account_id=flow.account_id,
                    execution_id=holder["orch"].execution_log.id,
                    provider="github",
                    **receipt,
                )
            return artifact

        executor.get_result_artifact = AsyncMock(side_effect=artifact_after_review)
        with patch(
            "preloop.services.flow_orchestrator.create_executor_for_execution",
            return_value=executor,
        ):
            orchestrator = FlowExecutionOrchestrator(
                db=db_session,
                flow_id=flow.id,
                trigger_event_data=event,
                nats_client=nats,
            )
            holder["orch"] = orchestrator
            orchestrator._agent_exec_started = True
            if sentinel:
                orchestrator._success_sentinel_seen.set()
            await orchestrator.run()
        return orchestrator

    def _receipt(self, action="approve", **overrides):
        values = {
            "repository": "example-org/example-repo",
            "pull_request": "7",
            "review_action": action,
            "head_sha": self.HEAD,
            "provider_review_id": "101",
        }
        values.update(overrides)
        return values

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "publication_field", ["review_posted", "review_posted_to_github"]
    )
    async def test_incident_artifact_fails_with_report_preserved(
        self, db_session, review_flow, mock_nats_client, pr_event, publication_field
    ):
        artifact = dict(self.INCIDENT_ARTIFACT)
        artifact[publication_field] = artifact.pop("review_posted_to_github")
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            artifact,
        )
        log = orch.execution_log
        assert log.status == "FAILED"
        assert publication_field in log.error_message
        assert log.result["review_publication"]["status"] == "not_published"
        assert log.result["blocker"].startswith("GitHub App 401")
        assert log.result["findings_count"] == 2

    @pytest.mark.parametrize(
        "artifact",
        [
            # The run says it posted, with the preset spelling and the alias,
            # but the server holds no receipt.
            {"status": "success", "review_action": "approve", "review_posted": True},
            {
                "status": "success",
                "review_action": "comment",
                "review_posted_to_github": True,
            },
            {"status": "success"},
            None,
            {},
            {"status": "success", "review_posted": "malformed-boolean"},
        ],
    )
    @pytest.mark.asyncio
    async def test_claimed_publication_without_receipt_fails(
        self, db_session, review_flow, mock_nats_client, pr_event, artifact
    ):
        orch = await self._run(
            db_session, review_flow, mock_nats_client, pr_event, artifact
        )
        log = orch.execution_log
        assert log.status == "FAILED"
        assert log.error_message.startswith("review_publication_incomplete")
        assert log.result["review_publication"]["status"] == "not_published"

    @pytest.mark.parametrize("action", ["approve", "comment", "request_changes"])
    @pytest.mark.asyncio
    async def test_receipt_for_this_run_succeeds(
        self, db_session, review_flow, mock_nats_client, pr_event, action
    ):
        artifact = {"status": "success", "review_action": action, "review_posted": True}
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            artifact,
            receipt=self._receipt(action),
        )
        log = orch.execution_log
        assert log.status == "SUCCEEDED"
        assert log.result["review_publication"]["status"] == "published"
        assert log.result["review_publication"]["review_action"] == action
        from preloop.models.crud import execution_outcome

        revision = review_flow.config_revision
        original_prompt = review_flow.prompt_template
        review_flow.prompt_template = "Review the updated definition"
        db_session.commit()
        outcome = execution_outcome.read(
            db_session,
            execution_id=log.id,
            account_id=review_flow.account_id,
            project_id=None,
            offset=0,
        )
        assert outcome["configurations"] == [{"revision": revision, "stage": "launch"}]
        assert outcome["delivery"]["state"] == "delivered"
        page = execution_outcome.definition_page(
            db_session,
            execution_id=log.id,
            account_id=review_flow.account_id,
            project_id=None,
            revision=revision,
            offset=0,
        )
        assert json.loads(page["definition_json"])["prompt_template"] == original_prompt

    @staticmethod
    def _review_activity(status="succeeded", repo="example-org/example-repo", ref="#7"):
        """A gateway-recorded ``update_pull_request`` review call."""
        return SimpleNamespace(
            id=uuid4(),
            tool_name="update_pull_request",
            status=status,
            metadata_={
                "work_ref": {
                    "via": "builtin",
                    "kind": "pull_request",
                    "action": "reviewed",
                    "ref": ref,
                    "repo": repo,
                    "review_state": "approved",
                }
            },
        )

    async def _run_with_activity(
        self, db_session, flow, nats, event, activities, receipt=None
    ):
        from preloop.models.crud import crud_runtime_session_activity

        artifact = {"status": "success", "review_action": "approve"}
        with patch.object(
            crud_runtime_session_activity,
            "list_tool_calls_for_flow_execution",
            return_value=activities,
        ) as listed:
            orch = await self._run(
                db_session, flow, nats, event, artifact, receipt=receipt
            )
        return orch, listed

    @pytest.mark.asyncio
    async def test_no_receipt_with_delivered_review_activity_is_unverified(
        self, db_session, review_flow, mock_nats_client, pr_event, caplog
    ):
        """Version skew (#2208): the API wrote no receipt, the gateway saw the review."""
        activity = self._review_activity()
        with caplog.at_level("WARNING", logger="preloop.services.flow_orchestrator"):
            orch, _ = await self._run_with_activity(
                db_session, review_flow, mock_nats_client, pr_event, [activity]
            )
        log = orch.execution_log
        assert log.status == "SUCCEEDED"
        outcome = log.result["review_publication"]
        assert outcome["status"] == "unverified"
        assert outcome["status"] != "published"
        assert outcome["reason"] == "receipt_unavailable"
        assert outcome["activity_id"] == str(activity.id)
        assert outcome["head_sha"] == self.HEAD
        assert "receipt_id" not in outcome
        assert any("unverified" in record.getMessage() for record in caplog.records)

    @pytest.mark.parametrize(
        "activities",
        [
            [],
            # Another pull request, another repository, a failed or refused
            # call, a non-review update, and a bare number with no repository.
            [_review_activity.__func__(ref="#8")],
            [_review_activity.__func__(repo="example-org/other")],
            [_review_activity.__func__(status="failed")],
            [_review_activity.__func__(status="denied")],
            [_review_activity.__func__(repo=None)],
        ],
        ids=["none", "other-pr", "other-repo", "failed", "denied", "no-repo"],
    )
    @pytest.mark.asyncio
    async def test_no_receipt_without_matching_activity_fails(
        self, db_session, review_flow, mock_nats_client, pr_event, activities
    ):
        orch, _ = await self._run_with_activity(
            db_session, review_flow, mock_nats_client, pr_event, activities
        )
        log = orch.execution_log
        assert log.status == "FAILED"
        assert log.error_message == "review_publication_incomplete: no_receipt"
        assert log.failure_category == "review_not_posted"
        assert log.result["review_publication"] == {
            "status": "not_published",
            "reason": "no_receipt",
        }

    @pytest.mark.parametrize(
        ("overrides", "reason"),
        [
            ({"pull_request": "8"}, "receipt_for_other_pull_request"),
            ({"head_sha": "b" * 40}, "receipt_for_other_head"),
        ],
    )
    @pytest.mark.asyncio
    async def test_receipt_for_other_target_fails_despite_activity(
        self, db_session, review_flow, mock_nats_client, pr_event, overrides, reason
    ):
        orch, _ = await self._run_with_activity(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            [self._review_activity()],
            receipt=self._receipt(**overrides),
        )
        log = orch.execution_log
        assert log.status == "FAILED"
        assert log.result["review_publication"] == {
            "status": "not_published",
            "reason": reason,
        }

    @pytest.mark.asyncio
    async def test_matching_receipt_is_published_without_reading_activity(
        self, db_session, review_flow, mock_nats_client, pr_event
    ):
        orch, listed = await self._run_with_activity(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            [self._review_activity()],
            receipt=self._receipt(),
        )
        assert orch.execution_log.status == "SUCCEEDED"
        assert orch.execution_log.result["review_publication"]["status"] == (
            "published"
        )
        listed.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "published", [False, True], ids=["provider-401", "receipt"]
    )
    async def test_trigger_wait_process_exit_matches_publication(
        self,
        db_session,
        review_flow,
        mock_nats_client,
        pr_event,
        review_cli_binary,
        tmp_path,
        published,
    ):
        """Serve the persisted orchestrator verdict to the real CLI over loopback.

        Provider/model work is mocked; the HTTP shim only exposes the run that
        the real orchestrator persisted. A generic success sentinel cannot make
        an undelivered review return process exit zero to CI.
        """
        artifact = (
            {"status": "success", "review_action": "approve", "review_posted": True}
            if published
            else dict(self.INCIDENT_ARTIFACT)
        )
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            artifact,
            receipt=self._receipt() if published else None,
        )
        db_session.refresh(orch.execution_log)
        log = orch.execution_log
        assert log.status == ("SUCCEEDED" if published else "FAILED")
        assert log.result["review_publication"]["status"] == (
            "published" if published else "not_published"
        )
        if not published:
            assert log.result["blocker"] == self.INCIDENT_ARTIFACT["blocker"]
            assert log.result["findings_count"] == 2
        flow_path = f"/api/v1/flows/{review_flow.id}"
        execution_path = f"/api/v1/flows/executions/{log.id}"
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib request-handler interface
                requests.append(("GET", self.path))
                if self.path == flow_path:
                    response = {"id": str(review_flow.id), "name": review_flow.name}
                elif self.path == execution_path:
                    response = {
                        "id": str(log.id),
                        "status": log.status,
                        "result": log.result,
                        "error_message": log.error_message,
                    }
                elif self.path.startswith(execution_path + "/logs"):
                    response = {"logs": [], "source": "database"}
                else:
                    self.send_error(404)
                    return
                self.respond(response)

            def do_POST(self):  # noqa: N802 - stdlib request-handler interface
                requests.append(("POST", self.path))
                if self.path != flow_path + "/trigger":
                    self.send_error(404)
                    return
                self.respond({"id": str(log.id), "status": "RUNNING"})

            def respond(self, response):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [
                    str(review_cli_binary),
                    "--config",
                    str(tmp_path / "config.yaml"),
                    "--url",
                    f"http://127.0.0.1:{server.server_port}",
                    "--token",
                    "synthetic-test-token",
                    "flow",
                    "trigger",
                    str(review_flow.id),
                    "--wait",
                    "--timeout",
                    "5s",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                env={**os.environ, "PRELOOP_DISABLE_TELEMETRY": "true"},
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        assert result.returncode == (0 if published else 1), result.stderr
        assert ("POST", flow_path + "/trigger") in requests
        assert ("GET", execution_path) in requests
        if not published:
            assert "FAILED" in result.stderr

    @pytest.mark.parametrize(
        "overrides",
        [
            {"pull_request": "8"},
            {"repository": "example-org/other-repo"},
            {"head_sha": "b" * 40},
        ],
    )
    @pytest.mark.asyncio
    async def test_receipt_for_another_target_fails(
        self, db_session, review_flow, mock_nats_client, pr_event, overrides
    ):
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            {"status": "success", "review_action": "approve", "review_posted": True},
            receipt=self._receipt(**overrides),
        )
        assert orch.execution_log.status == "FAILED"

    @pytest.mark.asyncio
    async def test_flow_without_requirement_keeps_existing_behaviour(
        self, db_session, test_flow, mock_nats_client, pr_event
    ):
        orch = await self._run(
            db_session,
            test_flow,
            mock_nats_client,
            pr_event,
            {"status": "success", "review_action": "approve", "review_posted": True},
        )
        assert orch.execution_log.status == "SUCCEEDED"
        assert "review_publication" not in (orch.execution_log.result or {})

    @pytest.mark.asyncio
    async def test_stored_source_preset_does_not_gate_the_flow(
        self, db_session, review_flow, mock_nats_client, pr_event
    ) -> None:
        """Incident 2026-11-04: the requirement is a per-flow opt-in.

        The deploy-time preset sync set ``required: true`` on the stored
        Pull Request Reviewer preset while the API still ran a build without
        the receipt-writing MCP tool; every flow derived from the preset
        inherited the gate and failed with ``no_receipt`` although its review
        was delivered. A flow with no ``review_publication`` block of its own
        must stay ungated whatever its source preset says.
        """
        from preloop.models import schemas

        preset = crud_flow.create(
            db=db_session,
            flow_in=FlowCreate(
                name="Stored reviewer preset",
                prompt_template="Review",
                agent_type="openhands",
                agent_config={},
                is_preset=True,
                git_clone_config={"review_publication": {"required": True}},
            ),
            account_id=None,
        )
        crud_flow.update(
            db_session,
            db_obj=review_flow,
            account_id=review_flow.account_id,
            flow_in=schemas.FlowUpdate(
                source_preset_id=preset.id,
                git_clone_config={"enabled": False},
            ),
        )
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            {"status": "success", "review_posted": True},
        )
        assert orch.execution_log.status == "SUCCEEDED"
        assert "review_publication" not in (orch.execution_log.result or {})

    def test_gate_never_reads_the_source_preset(self) -> None:
        """A flow without its own block is ungated without a preset lookup."""
        orch = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
        orch.db = MagicMock()
        orch.flow = SimpleNamespace(
            git_clone_config={"enabled": False},
            source_preset_id=uuid4(),
        )
        orch.execution_log = SimpleNamespace(id=uuid4())
        orch.execution_logger = MagicMock()
        artifact = {"review_posted": True, "findings_count": 2}
        with patch("preloop.services.flow_orchestrator.crud_flow.get") as get:
            status, result, merged = orch._apply_review_publication_gate(
                "SUCCEEDED",
                {"status": "SUCCEEDED"},
                dict(artifact),
            )
        assert status == "SUCCEEDED"
        assert result == {"status": "SUCCEEDED"}
        assert merged == artifact
        get.assert_not_called()
        orch.db.rollback.assert_not_called()

    def test_explicit_opt_out_does_not_read_source_preset(self) -> None:
        orch = FlowExecutionOrchestrator.__new__(FlowExecutionOrchestrator)
        orch.db = MagicMock()
        orch.flow = SimpleNamespace(
            git_clone_config={"review_publication": {"required": False}},
            source_preset_id=uuid4(),
        )
        with patch("preloop.services.flow_orchestrator.crud_flow.get") as get:
            assert orch._apply_review_publication_gate("SUCCEEDED", {}, {}) == (
                "SUCCEEDED",
                {},
                {},
            )
            get.assert_not_called()

    @pytest.mark.asyncio
    async def test_manual_trigger_rejects_older_head_receipt(
        self, db_session, review_flow, mock_nats_client
    ) -> None:
        from preloop.services.preset_runner import build_pull_request_trigger_payload

        event = build_pull_request_trigger_payload(
            {"number": 7, "url": self.PR_URL, "head_sha": self.HEAD},
            SimpleNamespace(
                id=uuid4(),
                name="example-repo",
                slug="example-org/example-repo",
                settings={},
                meta_data={},
            ),
            SimpleNamespace(
                id=uuid4(),
                account_id=review_flow.account_id,
                tracker_type="github",
                url="https://github.com",
            ),
        )
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            event,
            {"status": "success", "review_posted": True},
            receipt=self._receipt(head_sha="b" * 40),
        )
        assert orch.execution_log.status == "FAILED"
        assert (
            orch.execution_log.result["review_publication"]["reason"]
            == "receipt_for_other_head"
        )

    @pytest.mark.asyncio
    async def test_manual_trigger_can_skip_already_reviewed_head(
        self, db_session, review_flow, mock_nats_client, pr_event
    ) -> None:
        from preloop.services.preset_runner import build_pull_request_trigger_payload

        prior = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            pr_event,
            {"status": "success", "review_posted": True},
            receipt=self._receipt(),
        )
        assert prior.execution_log.status == "SUCCEEDED"
        event = build_pull_request_trigger_payload(
            {"number": 7, "url": self.PR_URL, "head_sha": self.HEAD},
            SimpleNamespace(
                id=uuid4(),
                name="example-repo",
                slug="example-org/example-repo",
                settings={},
                meta_data={},
            ),
            SimpleNamespace(
                id=uuid4(),
                account_id=review_flow.account_id,
                tracker_type="github",
                url="https://github.com",
            ),
        )
        orch = await self._run(
            db_session,
            review_flow,
            mock_nats_client,
            event,
            {"status": "success", "review_action": None, "review_posted": False},
        )
        assert orch.execution_log.status == "SUCCEEDED"
        assert (
            orch.execution_log.result["review_publication"]["status"]
            == "already_reviewed"
        )


@pytest.mark.parametrize("result", [{"verdict": "error"}, {"status": "error"}])
@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED"])
def test_private_runner_completion_persists_result_failure(
    db_session: Session, test_flow: Flow, result: dict, status: str
) -> None:
    """Private completion cannot bypass the result failure contract."""
    from preloop.models import crud, schemas

    execution = crud.crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate(
            flow_id=test_flow.id,
            status="RUNNING",
        ),
    )
    execution = crud.crud_flow_execution.apply_runner_completion(
        db_session,
        db_obj=execution,
        status=status,
        result=result,
    )
    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == "agent_reported_failure"
    assert execution.result == result


def test_queued_runner_stop_names_cancellation(
    db_session: Session, test_flow: Flow
) -> None:
    """Stopping an unleased queued run records the cancellation category."""
    from preloop.models import crud, schemas

    execution = crud.crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate(flow_id=test_flow.id, status="RUNNING"),
    )
    crud.crud_flow_execution.update(
        db_session,
        db_obj=execution,
        obj_in={
            "agent_session_reference": f"runner:queued:example-pool:{execution.id}"
        },
    )
    crud.crud_flow_execution.request_runner_stop(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "STOPPED"
    assert execution.failure_category == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result,expected_status",
    [
        ({"status": "error"}, "FAILED"),
        ({"verdict": "error"}, "FAILED"),
        ({"verdict": "fail"}, "SUCCEEDED"),
        ({"verdict": "request_changes"}, "SUCCEEDED"),
    ],
)
async def test_recovery_monitor_applies_captured_result_contract(
    db_session: Session, test_flow: Flow, result: dict, expected_status: str
) -> None:
    """A recovered container success must still honor its captured result."""
    from datetime import datetime, timedelta, timezone

    from preloop.models import crud, schemas
    from preloop.services.execution_monitor import ExecutionMonitor

    execution = crud.crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate(flow_id=test_flow.id, status="RUNNING"),
    )
    crud.crud_flow_execution.update(
        db_session,
        db_obj=execution,
        obj_in={
            "start_time": datetime.now(timezone.utc) - timedelta(minutes=10),
            "agent_session_reference": "example-container",
            "result": result,
        },
    )
    executor = AsyncMock()
    executor.get_status.return_value = AgentStatus.SUCCEEDED
    with patch("preloop.agents.create_executor_for_execution", return_value=executor):
        await ExecutionMonitor(stale_threshold_minutes=5)._check_execution(
            db_session, execution
        )
    db_session.flush()
    db_session.refresh(execution)
    assert execution.status == expected_status
    assert execution.failure_category == (
        "agent_reported_failure" if expected_status == "FAILED" else None
    )
    assert execution.result == result


@pytest.mark.parametrize("stopped", [False, True])
def test_queue_expiry_is_a_failure_and_preserves_user_stop(
    db_session: Session,
    test_flow: Flow,
    stopped: bool,
) -> None:
    """Unleased expiry names the pool; a real user stop keeps precedence."""
    from preloop.models import crud, schemas

    execution = crud.crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate(
            flow_id=test_flow.id,
            status="STOPPED" if stopped else "RUNNING",
        ),
    )
    crud.crud_flow_execution.update(
        db_session,
        db_obj=execution,
        obj_in={
            "agent_session_reference": f"runner:queued:review-pool:{execution.id}",
        },
    )
    changed = crud.crud_flow_execution.fail_unleased_runner_execution(
        db_session,
        execution_id=execution.id,
        pool="review-pool",
        wait_seconds=180,
    )
    assert changed is not stopped
    db_session.refresh(execution)
    if stopped:
        assert execution.status == "STOPPED"
        assert execution.failure_category == "cancelled"
    else:
        assert execution.status == "FAILED"
        assert execution.failure_category == "runner_unavailable"
        assert "review-pool" in execution.error_message
        assert "180 seconds" in execution.error_message
        assert "timeout_seconds" not in execution.error_message
        crud.crud_flow_execution.request_runner_stop(
            db_session, execution_id=execution.id
        )
        db_session.refresh(execution)
        assert execution.status == "FAILED"


def test_queue_expiry_cannot_take_a_runner_assignment(
    db_session: Session,
    test_flow: Flow,
) -> None:
    """An assignment created before the deadline keeps its running outcome."""
    from preloop.models import crud, schemas

    execution = crud.crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate(
            flow_id=test_flow.id,
            status="RUNNING",
        ),
    )
    crud.crud_flow_execution.update(
        db_session,
        db_obj=execution,
        obj_in={
            "agent_session_reference": f"runner:queued:review-pool:{execution.id}",
        },
    )
    runner = crud.crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_flow.account_id,
            "name": "Example runner",
            "token_hash": "0" * 64,
        },
    )
    crud.crud_flow_runner.create_assignment(
        db_session,
        runner_id=runner.id,
        execution_id=execution.id,
    )
    assert not crud.crud_flow_execution.fail_unleased_runner_execution(
        db_session,
        execution_id=execution.id,
        pool="review-pool",
        wait_seconds=180,
    )
    db_session.refresh(execution)
    assert execution.status == "RUNNING"
    assert execution.failure_category is None


@pytest.mark.asyncio
async def test_monitor_queue_deadline_does_not_cancel_unleased_run(
    mock_nats_client: AsyncMock,
    event_data: dict,
) -> None:
    """The flow's shorter timeout uses the queue cause, without stopping a job."""
    from datetime import datetime, timezone
    from preloop.agents.remote_runner import RemoteRunnerExecutor

    executor = RemoteRunnerExecutor(
        "codex",
        {},
        db=MagicMock(),
        pool="review-pool",
        account_id=uuid4(),
    )
    executor.fail_if_unleased = MagicMock(return_value=True)
    executor.stop = AsyncMock()
    orchestrator = FlowExecutionOrchestrator(
        MagicMock(), uuid4(), event_data, mock_nats_client
    )
    orchestrator.flow = SimpleNamespace(timeout_seconds=180)
    orchestrator.execution_log = SimpleNamespace(id=uuid4())
    orchestrator._listen_for_commands = AsyncMock()
    orchestrator._stream_logs_to_nats = AsyncMock()
    orchestrator._execution_deadline = MagicMock(
        return_value=SimpleNamespace(
            deadline=datetime.now(timezone.utc),
            elapsed_seconds=lambda: 180,
            expired=lambda: True,
        )
    )
    result = await orchestrator._monitor_agent_execution(
        "runner:queued:review-pool:example", executor
    )
    assert result["status"] == "FAILED"
    assert result["failure_category"] == "runner_unavailable"
    assert "review-pool" in result["error_message"]
    assert "180 seconds" in result["error_message"]
    assert "timeout_seconds" not in result["error_message"]
    executor.stop.assert_not_called()


def test_monitoring_error_message_names_raising_frame() -> None:
    """A monitor failure names the exception type and where it was raised."""
    from datetime import datetime, timezone

    from preloop.services.flow_orchestrator import _monitoring_error_message

    try:
        datetime.now(timezone.utc) - datetime.now(timezone.utc).replace(tzinfo=None)
    except TypeError as exc:
        message = _monitoring_error_message(exc)
    assert message.startswith("Monitoring error: TypeError: can't subtract")
    assert "test_flow_orchestrator.py:" in message
    assert "in test_monitoring_error_message_names_raising_frame" in message


def test_exception_location_prefers_the_preloop_caller() -> None:
    """A third-party raising frame yields its Preloop caller, not a server path."""
    from preloop.services.flow_orchestrator import _exception_location

    lib: dict = {}
    exec(  # noqa: S102 - builds frames with chosen file paths
        compile(
            "def fail():\n    raise ValueError('x')",
            "/usr/lib/python3/json/decoder.py",
            "exec",
        ),
        lib,
    )
    caller: dict = {"fail": lib["fail"]}
    exec(  # noqa: S102
        compile(
            "def poll():\n    fail()",
            "/srv/app/backend/preloop/agents/remote_runner.py",
            "exec",
        ),
        caller,
    )
    try:
        caller["poll"]()
    except ValueError as exc:
        location = _exception_location(exc)
    assert location == "preloop/agents/remote_runner.py:2 in poll"


def test_exception_location_trims_frames_outside_the_package() -> None:
    """Without a Preloop frame only the last two path parts remain."""
    import types

    from preloop.services.flow_orchestrator import _exception_location

    code = compile("raise ValueError('x')", "/usr/lib/python3/json/decoder.py", "exec")
    try:
        exec(code, {})  # noqa: S102 - builds a frame with a third-party path
    except ValueError as exc:
        tb = exc.__traceback__
        assert isinstance(tb, types.TracebackType)
        location = _exception_location(exc.with_traceback(tb.tb_next))
    assert location == "json/decoder.py:1 in <module>"


def test_monitor_exception_report_omits_locals_and_message(monkeypatch) -> None:
    """The tracker gets the type and frames, never locals or the message."""
    import sentry_sdk

    from preloop.services.flow_orchestrator import _report_monitor_exception

    captured: list = []
    monkeypatch.setattr(
        sentry_sdk, "capture_event", lambda event, hint=None: captured.append(event)
    )
    secret = "prompt-text-marker"
    try:
        token = secret  # noqa: F841 - a local the event must not carry
        raise TypeError(f"bad value {secret}")
    except TypeError as exc:
        _report_monitor_exception(exc)
    assert len(captured) == 1
    assert secret not in repr(captured[0])
    (entry,) = captured[0]["exception"]["values"]
    assert entry["type"] == "TypeError"
    frame = entry["stacktrace"]["frames"][-1]
    assert frame["function"] == (
        "test_monitor_exception_report_omits_locals_and_message"
    )
    assert frame["lineno"]


async def _notify_terminal_with_chain_hook(chain_hook):
    """Run ``_notify_terminal`` with every collaborator but the chain hook stubbed.

    Returns the orchestrator and the lifecycle hook stub, which runs right
    after the chain hook.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch
    from uuid import uuid4

    from sqlalchemy.orm import Session

    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    orchestrator = FlowExecutionOrchestrator(
        db=MagicMock(spec=Session),
        flow_id=uuid4(),
        trigger_event_data={},
        nats_client=MagicMock(),
    )
    orchestrator.flow = SimpleNamespace(id=uuid4(), notifications=None)
    orchestrator.execution_log = SimpleNamespace(
        id=uuid4(), failure_category=None, result=None, trigger_event_details={}
    )
    orchestrator.execution_logger = MagicMock()
    lifecycle = AsyncMock()
    with (
        patch(
            "preloop.services.flow_orchestrator.crud_flow_execution."
            "claim_terminal_effects",
            return_value=True,
        ),
        patch(
            "preloop.services.delivery_report_email.distribute_failure",
            new=AsyncMock(return_value=None),
        ),
        patch.object(orchestrator, "_publish_platform_review", new=AsyncMock()),
        patch.object(orchestrator, "_emit_execution_finished_webhook"),
        patch(
            "preloop.services.flow_chain_trigger.chain_execution_finished",
            new=chain_hook,
        ),
        patch(
            "preloop.services.issue_lifecycle_runtime.lifecycle_execution_finished",
            new=lifecycle,
        ),
    ):
        await orchestrator._notify_terminal(status="SUCCEEDED")
    return orchestrator, lifecycle


@pytest.mark.asyncio
async def test_notify_terminal_calls_the_chain_hook_with_the_finished_run():
    """protects=a terminal status hands the stored execution, its flow and the
    status to chain_execution_finished (#1417); fails_when=the hook is not
    called or gets another execution; no_claim=every other post-terminal
    step is stubbed and the database is a mock."""
    from unittest.mock import AsyncMock

    hook = AsyncMock(return_value=[])
    orchestrator, lifecycle = await _notify_terminal_with_chain_hook(hook)

    hook.assert_awaited_once_with(
        orchestrator.db, orchestrator.execution_log, orchestrator.flow, "SUCCEEDED"
    )
    lifecycle.assert_awaited_once()


@pytest.mark.asyncio
async def test_notify_terminal_survives_the_chain_hook_raising():
    """protects=an exception inside the chain hook does not leave
    _notify_terminal and the lifecycle hook after it still runs;
    fails_when=a chained-trigger failure skips the later post-terminal steps
    or propagates to the caller; no_claim=the raise is injected and every
    other step is stubbed."""
    from unittest.mock import AsyncMock

    hook = AsyncMock(side_effect=RuntimeError("synthetic chain failure"))
    _, lifecycle = await _notify_terminal_with_chain_hook(hook)

    hook.assert_awaited_once()
    lifecycle.assert_awaited_once()

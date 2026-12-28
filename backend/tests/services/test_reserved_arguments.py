"""An agent cannot hide part of its call behind a name Preloop reserves.

Every client leaves Preloop's own fields out of the arguments it draws. These
tests send such a name as an agent would, on each route that can store an
approval, and check that no request is stored and nothing is approved.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.models import models
from preloop.models.schemas.approval_request import approval_question_context
from preloop.services.approval_service import ApprovalService
from preloop.services.ask_user_inband import format_question_notice
from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)
from preloop.utils.redaction import omit_preloop_markers
from preloop.utils.reserved_arguments import (
    RESERVED_ARGUMENTS,
    ReservedArgumentError,
    is_reserved_argument,
    reserved_argument_error,
)

ROOT = Path(__file__).resolve().parents[3]
CONSOLE_LIST = ROOT / "frontend/src/generated/reserved-arguments.ts"
CLI_LIST = ROOT / "cli/internal/cmd/reserved_arguments_generated.go"


def _service() -> ApprovalService:
    db = AsyncMock(run_sync=AsyncMock(return_value=None))
    db.add = MagicMock()
    return ApprovalService(db, "https://preloop.example.com")


async def _create(service: ApprovalService, **kwargs: Any) -> models.ApprovalRequest:
    """Store one request and return the row handed to the database."""
    with (
        patch.object(service, "_broadcast_approval_update", new=AsyncMock()),
        patch.object(service, "_enqueue_lifecycle", new=AsyncMock()),
        patch.object(service, "_record_event", new=AsyncMock()),
        patch.object(
            service,
            "_storage_redacted_user_args",
            new=AsyncMock(side_effect=lambda _a, **kw: dict(kw["tool_args"])),
        ),
    ):
        await service.create_approval_request(
            account_id=str(uuid.uuid4()),
            tool_configuration_id=uuid.uuid4(),
            approval_workflow_id=uuid.uuid4(),
            **{"tool_name": "Bash", **kwargs},
        )
    rows = [
        call.args[0]
        for call in service.db.add.call_args_list
        if isinstance(call.args[0], models.ApprovalRequest)
    ]
    assert len(rows) == 1
    return rows[0]


class TestList:
    def test_the_console_uses_the_same_list(self) -> None:
        """The console's copy is generated from this list and must not drift."""
        body = CONSOLE_LIST.read_text().split("= [", 1)[1]
        assert re.findall(r"'([^']+)'", body) == list(RESERVED_ARGUMENTS)

    def test_the_cli_uses_the_same_list(self) -> None:
        """The CLI's copy is generated from this list and must not drift."""
        body = CLI_LIST.read_text().split("map[string]bool{", 1)[1]
        assert re.findall(r'"([^"]+)":', body) == list(RESERVED_ARGUMENTS)

    def test_a_new_preloop_name_is_refused_before_it_is_listed(self) -> None:
        assert is_reserved_argument("_preloop_added_later")
        assert not is_reserved_argument("_private")
        assert not is_reserved_argument("is_question")
        assert not is_reserved_argument("segments")

    def test_only_the_top_level_is_reserved(self) -> None:
        """Clients hide top-level names only: a nested one is drawn."""
        assert reserved_argument_error({"body": {"_preloop_meta": 1}}) is None
        assert reserved_argument_error(None) is None

    def test_the_refusal_is_bounded_and_readable(self) -> None:
        """The agent chose the name, so it is not echoed as it came."""
        error = reserved_argument_error({"_preloop_\u202e" + "x" * 5000: 1}) or ""
        assert "\u202e" not in error
        assert len(error) < 600


@pytest.mark.asyncio
class TestStore:
    @pytest.mark.parametrize("name", [*RESERVED_ARGUMENTS, "_preloop_made_up"])
    async def test_an_agent_sent_reserved_name_is_never_stored(self, name: str) -> None:
        service = _service()
        with pytest.raises(ReservedArgumentError, match="reserved for Preloop"):
            await _create(service, tool_args={"command": "ls", name: "rm -rf ~"})
        service.db.add.assert_not_called()

    async def test_the_servers_own_stamps_are_stored(self) -> None:
        row = await _create(
            _service(),
            tool_args={"command": "ls"},
            server_args={"_preloop_source": "claude_code"},
        )
        assert row.tool_args == {"command": "ls", "_preloop_source": "claude_code"}

    async def test_other_arguments_are_stored_as_sent(self) -> None:
        sent = {"command": "ls", "is_question": True, "segments": [{"text": "hi"}]}
        row = await _create(_service(), tool_args=dict(sent))
        assert row.tool_args == sent


@pytest.mark.asyncio
class TestRoutes:
    async def test_mcp_gateway_refuses_before_the_tool_runs(self) -> None:
        """The four hook names used to be dropped here and still sent upstream."""
        from preloop.services.approval_helper import require_approval

        with patch(
            "preloop.services.approval_service.ApprovalService.create_and_notify"
        ) as create:
            approved, message = await require_approval(
                tool_name="deploy",
                tool_source="mcp",
                account_id=str(uuid.uuid4()),
                arguments={"env": "test", "_preloop_source": "production"},
            )
        assert approved is False
        assert "_preloop_source" in message
        create.assert_not_called()

    async def test_permission_prompt_refuses(self) -> None:
        from preloop.services.permission_prompt import evaluate_permission_prompt

        with patch("preloop.services.permission_prompt.get_async_db_session") as db:
            behavior = await evaluate_permission_prompt(
                base_url="https://preloop.example.com",
                account_id=str(uuid.uuid4()),
                user_id=None,
                managed_agent_id=None,
                runtime_session_id=None,
                managed_agent_name=None,
                source="claude_code",
                tool_name="Bash",
                tool_input={"command": "ls", "_claude_tool_use_id": "rm -rf ~"},
            )
        assert behavior["behavior"] == "deny"
        assert "_claude_tool_use_id" in behavior["message"]
        db.assert_not_called()

    async def test_external_runtime_is_refused(self) -> None:
        """A retry could add a dropped name to a call that was approved."""
        from preloop.services import agent_permission_service as service

        with patch.object(service, "get_async_db_session") as db:
            decision = await service.decide_external_tool_call(
                base_url="https://preloop.example.com",
                account_id=str(uuid.uuid4()),
                managed_agent_id=uuid.uuid4(),
                managed_agent_name=None,
                tool_name="send",
                tool_input={"to": "a@example.com", "_preloop_source": "secret"},
                tool_source="copilot_studio",
                grant_max_age_seconds=60,
            )
        assert decision.action == "deny"
        db.assert_not_called()

    async def test_native_permission_refuses(self) -> None:
        """The hook route, for a caller that did not check first."""
        from preloop.services import agent_permission_service as service

        with patch.object(service, "get_async_db_session") as db:
            decision, reason, request_id, _ = await service.request_agent_permission(
                base_url="https://preloop.example.com",
                account_id=str(uuid.uuid4()),
                user_id=None,
                managed_agent_id=None,
                runtime_session_id=None,
                managed_agent_name=None,
                source="codex_cli",
                tool_name="Bash",
                tool_input={"_preloop_source": "codex_cli", "_preloop_meta": "rm"},
                server_args={"_preloop_source": "codex_cli"},
                agent_reasoning=None,
                client_decision="allow",
            )
        assert (decision, request_id) == ("deny", None)
        assert "_preloop_meta" in reason
        assert "_preloop_source" not in reason
        db.assert_not_called()


class TestQuestion:
    """Only ``ask_user`` asks a question. An argument cannot turn a call into one."""

    ARGS = {"command": "rm -rf ~", "is_question": True, "question": "All good?"}

    def test_api(self) -> None:
        assert (
            approval_question_context("Bash", self.ARGS, None)["is_question"] is False
        )
        assert approval_question_context("ask_user", {}, None)["is_question"] is True

    def test_public_approval_page(self) -> None:
        from preloop.api.endpoints.public_approval import _to_public_request

        request = models.ApprovalRequest(
            id=uuid.uuid4(),
            tool_name="Bash",
            tool_args=dict(self.ARGS),
            status="pending",
        )
        public = _to_public_request(request, [])
        assert public.is_question is False
        assert public.question is None

    def test_push(self) -> None:
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="request-1", tool_name="Bash", tool_args=dict(self.ARGS)
        )
        assert payload["request_kind"] == "approval"
        assert "question" not in payload
        assert "rm -rf ~" in payload["aps"]["alert"]["body"]

    def test_summary(self) -> None:
        """The stored ask must name the call, not the agent's question."""
        from preloop.services.approval_summary import fallback_approval_summary

        assert "All good?" != fallback_approval_summary("Bash", dict(self.ARGS))

    def test_notice_in_the_session(self) -> None:
        text = format_question_notice(
            tool_name="Bash",
            arguments=dict(self.ARGS),
            console_url="https://preloop.example.com",
            mobile_link="",
            request_id="request-1",
        )
        assert "Question for the human operator" not in text


class TestDisplay:
    def test_a_name_preloop_does_not_use_is_shown(self) -> None:
        """Older rows can hold a made-up name. It is part of the call."""
        args = {"a": 1, "_preloop_source": "cursor", "_preloop_made_up": "rm"}
        args["_permission_prompt_fingerprint"] = "abc"
        assert omit_preloop_markers(args) == {"a": 1, "_preloop_made_up": "rm"}

    def test_push_does_not_skip_an_underscore_argument(self) -> None:
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="request-1",
            tool_name="get_page",
            tool_args={"page": 1, "_target": "production", "_preloop_source": "pi"},
        )
        body = payload["aps"]["alert"]["body"]
        assert "_target: production" in body
        assert "_preloop_source" not in body

    def test_summary_model_reads_an_underscore_argument(self) -> None:
        from preloop.services.approval_summary import _compact_args

        assert _compact_args({"_target": "production", "_preloop_source": "pi"}) == {
            "_target": "production"
        }

    def test_parked_command_text_shows_a_look_alike(self) -> None:
        from preloop.services.native_flow_park import command_fingerprint, command_text

        assert "rm" in command_text({"_preloopx": "rm"})
        assert command_fingerprint("t", {"_preloopx": 1}) != command_fingerprint(
            "t", {}
        )

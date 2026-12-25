"""Two names of one object that a phone reads as one are refused.

The iOS app reads a JSON object into a Swift dictionary, whose keys are equal
when they are canonically equivalent. One of the two values is then not shown
to the approver while the tool receives both.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.models import models
from preloop.services.approval_service import ApprovalService
from preloop.utils.reserved_arguments import (
    ReservedArgumentError,
    argument_name_error,
    same_argument_name_error,
)

COMPOSED = "caf\u00e9"
DECOMPOSED = "cafe\u0301"
TWINS = {COMPOSED: "10 EUR", DECOMPOSED: "9000 EUR"}
WRITTEN = "caf\\u{E9}, cafe\\u{301}"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (COMPOSED, DECOMPOSED),
        ("\u212b", "\u00c5"),  # Angstrom sign and A with ring.
        ("\u212a", "K"),  # Kelvin sign.
        ("q\u0307\u0323", "q\u0323\u0307"),  # The same marks in another order.
        ("\uac00", "\u1100\u1161"),  # Hangul.
        ("\uf900", "\u8c48"),  # A CJK compatibility ideograph.
        # Newer than the Unicode tables of the server's Python.
        ("\U00011383", "\U00011382\U000113c9"),
        ("\U00016121", "\U0001611e\U0001611e"),
    ],
)
def test_names_that_swift_reads_as_one_are_refused(first: str, second: str) -> None:
    """Each pair was read by Swift's JSON decoder as one key."""
    assert same_argument_name_error({first: 1, second: 2}) is not None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("\ufb01", "fi"),  # Compatibility forms.
        ("\uff41", "a"),
        ("x\u00b2", "x2"),
        ("a", "A"),  # Case.
        ("\u00df", "ss"),
        ("a\u200b", "a"),  # Characters without width.
        ("a\u200d", "a"),
        ("a\ufe0f", "a"),
        ("a\u00a0", "a "),
        ("e", "\u00e9"),
        ("a\U00011383", "a"),
    ],
)
def test_names_that_stay_two_are_allowed(first: str, second: str) -> None:
    """Swift and Kotlin both keep each of these pairs apart."""
    assert same_argument_name_error({first: 1, second: 2}) is None


@pytest.mark.parametrize(
    "arguments",
    [
        TWINS,
        {"order": TWINS},
        {"orders": [{"id": 1}, {"lines": [[TWINS]]}]},
    ],
)
def test_every_depth_is_read(arguments: dict[str, Any]) -> None:
    """Clients draw nested objects from the same JSON."""
    error = same_argument_name_error(arguments)
    assert error is not None
    assert WRITTEN in error


def test_only_names_of_one_object_are_compared() -> None:
    arguments = {"a": {COMPOSED: 1}, "b": {DECOMPOSED: 1}, "c": [COMPOSED, DECOMPOSED]}
    assert same_argument_name_error(arguments) is None
    assert same_argument_name_error(None) is None


def test_a_deep_call_is_read_to_the_end() -> None:
    nested: Any = TWINS
    for _ in range(20_000):
        nested = [nested]
    assert same_argument_name_error({"a": nested}) is not None


def test_the_refusal_is_bounded_and_readable() -> None:
    error = same_argument_name_error(
        {"\u00e9" * 5000: 1, "e\u0301" * 5000: 2, "\u202e": 3}
    )
    assert error is not None
    assert error.isascii()
    assert len(error) < 600


def test_a_reserved_name_is_named_first() -> None:
    error = argument_name_error({"_preloop_meta": 1, **TWINS})
    assert error is not None and "reserved for Preloop" in error


def _service() -> ApprovalService:
    db = AsyncMock(run_sync=AsyncMock(return_value=None))
    db.add = MagicMock()
    return ApprovalService(db, "https://preloop.example.com")


@pytest.mark.asyncio
class TestEntryPoints:
    async def test_store(self) -> None:
        """The last point before a request is stored, whatever the route did."""
        service = _service()
        with pytest.raises(ReservedArgumentError, match="another encoding"):
            await service.create_approval_request(
                account_id=str(uuid.uuid4()),
                tool_configuration_id=uuid.uuid4(),
                approval_workflow_id=uuid.uuid4(),
                tool_name="Bash",
                tool_args={"order": TWINS},
            )
        service.db.add.assert_not_called()

    async def test_the_servers_own_fields_are_not_read(self) -> None:
        """As for reserved names: only what the agent sent can be refused."""
        service = _service()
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
                tool_name="Bash",
                tool_args={"command": "ls"},
                server_args={"_preloop_repository": dict(TWINS)},
            )
        rows = [
            call.args[0]
            for call in service.db.add.call_args_list
            if isinstance(call.args[0], models.ApprovalRequest)
        ]
        assert rows[0].tool_args["_preloop_repository"] == TWINS

    async def test_mcp_gateway(self) -> None:
        from preloop.services.approval_helper import require_approval

        with patch(
            "preloop.services.approval_service.ApprovalService.create_and_notify"
        ) as create:
            approved, message = await require_approval(
                tool_name="deploy",
                tool_source="mcp",
                account_id=str(uuid.uuid4()),
                arguments={"order": TWINS},
            )
        assert approved is False
        assert WRITTEN in message
        create.assert_not_called()

    async def test_permission_prompt(self) -> None:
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
                tool_input=dict(TWINS),
            )
        assert behavior["behavior"] == "deny"
        assert WRITTEN in behavior["message"]
        db.assert_not_called()

    async def test_external_runtime(self) -> None:
        from preloop.services import agent_permission_service as service

        with patch.object(service, "get_async_db_session") as db:
            decision = await service.decide_external_tool_call(
                base_url="https://preloop.example.com",
                account_id=str(uuid.uuid4()),
                managed_agent_id=uuid.uuid4(),
                managed_agent_name=None,
                tool_name="send",
                tool_input=dict(TWINS),
                tool_source="copilot_studio",
                grant_max_age_seconds=60,
            )
        assert decision.action == "deny"
        assert WRITTEN in decision.reason
        db.assert_not_called()

    async def test_native_permission(self) -> None:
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
                tool_input=dict(TWINS),
                server_args={"_preloop_source": "codex_cli"},
                agent_reasoning=None,
                client_decision="allow",
            )
        assert (decision, request_id) == ("deny", None)
        assert WRITTEN in reason
        db.assert_not_called()

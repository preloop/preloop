"""Code Mode keeps child arguments and results away from optional observers."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from mcp.types import TextContent

from preloop.services import (
    dynamic_fastmcp,
    mcp_code_gateway,
    mcp_code_worker,
    policy_evaluator,
)
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_client_pool import UpstreamToolContent
from preloop.services.mcp_code_catalog import CodeSearch

from .test_code_dispatch import two_servers  # noqa: F401 - shared proxy fixture


@pytest.mark.asyncio
async def test_child_payloads(
    two_servers: tuple[Any, UserContext, AsyncMock, list[str]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep normal evaluation and correlated audit without copying script data."""
    gateway, caller, upstream, _ = two_servers
    catalog = await gateway._code_catalog(mcp_code_gateway.routes(caller.account_id))
    rows = catalog.search(CodeSearch(query="linked")).structured_content
    assert rows
    tool = rows["tools"][0]
    audit, browser, activity = Mock(), Mock(), Mock()
    classifier = AsyncMock()
    evaluate = AsyncMock(wraps=policy_evaluator.evaluate_policy_async)
    monkeypatch.setattr(policy_evaluator, "evaluate_policy_async", evaluate)
    monkeypatch.setattr(policy_evaluator, "outbox_enabled", lambda: False)
    monkeypatch.setattr(dynamic_fastmcp, "outbox_enabled", lambda: False)
    monkeypatch.setattr(policy_evaluator, "_get_audit_service", lambda: audit)
    monkeypatch.setattr(
        "preloop.plugins.base.get_plugin_manager",
        lambda: Mock(get_service=Mock(return_value=audit)),
    )
    monkeypatch.setattr(dynamic_fastmcp, "_preclassify_tool_result", classifier)
    monkeypatch.setattr(gateway, "_persist_playwright_browser_step", browser)
    monkeypatch.setattr(gateway, "_persist_tool_call_activity", activity)
    monkeypatch.setattr(mcp_code_worker, "worker_available", lambda: True)

    async def replay(source: str, call: Any, *, tenant: str) -> int:
        await call(tool["id"], {"issue": 87654321})
        return 1

    monkeypatch.setattr(mcp_code_worker, "run_code", replay)
    private = "private-upstream-message"
    upstream.call_tool.return_value = UpstreamToolContent(
        [TextContent(type="text", text=private)],
        is_error=True,
        structured_content={"code": private, "message": private},
    )
    result = await gateway.call_tool("execute", {"source": "async t => 1"})
    assert result.is_error
    assert evaluate.await_args.kwargs["tool_args"] == {"issue": 87654321}
    upstream.call_tool.assert_awaited_once()
    classifier.assert_not_awaited()
    browser.assert_not_called()
    fields = audit.log_tool_call_async.call_args.kwargs
    assert fields["tool_args"] == {"arguments_withheld": True}
    assert fields["correlation_id"] == activity.call_args.kwargs["correlation_id"]
    assert fields["result"] == "upstream_error"
    assert audit.log_policy_decision_async.call_args.kwargs["tool_args"] == {
        "arguments_withheld": True
    }
    for value in (private, "87654321"):
        assert value not in str(audit.mock_calls) + str(
            activity.mock_calls
        ) + caplog.text + str(result)

    # A native request on the same gateway still uses both observers.
    caller.code_mode = False
    upstream.call_tool.return_value = UpstreamToolContent(
        [], structured_content={"ok": True}
    )
    native = await gateway.call_tool(tool["name"], {"issue": 1})
    assert not native.is_error
    classifier.assert_awaited_once()
    browser.assert_called_once()
    assert audit.log_tool_call_async.call_args.kwargs["tool_args"] == {"issue": 1}


@pytest.mark.asyncio
async def test_refused_child(
    two_servers: tuple[Any, UserContext, AsyncMock, list[str]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Do not copy a rejected payload or a policy error containing its value."""
    gateway, caller, upstream, _ = two_servers
    catalog = await gateway._code_catalog(mcp_code_gateway.routes(caller.account_id))
    rows = catalog.search(CodeSearch(query="linked")).structured_content
    assert rows
    tool = rows["tools"][0]
    audit, activity = Mock(), Mock()
    monkeypatch.setattr(dynamic_fastmcp, "outbox_enabled", lambda: False)
    monkeypatch.setattr(
        "preloop.plugins.base.get_plugin_manager",
        lambda: Mock(get_service=Mock(return_value=audit)),
    )
    monkeypatch.setattr(gateway, "_persist_tool_call_activity", activity)
    monkeypatch.setattr(mcp_code_worker, "worker_available", lambda: True)
    monkeypatch.setattr(
        policy_evaluator,
        "evaluate_policy_async",
        AsyncMock(return_value=("deny", None, "Rule evaluation error: private-denial")),
    )

    async def replay(source: str, call: Any, *, tenant: str) -> object:
        return await call(tool["id"], {"issue": 87654321})

    monkeypatch.setattr(mcp_code_worker, "run_code", replay)
    result = await gateway.call_tool("execute", {"source": "async t => 1"})
    assert result.is_error
    upstream.call_tool.assert_not_awaited()
    fields = audit.log_tool_call_async.call_args.kwargs
    assert fields["result"] == "declined"
    assert fields["correlation_id"] == activity.call_args.kwargs["correlation_id"]
    captured = (
        str(audit.mock_calls) + str(activity.mock_calls) + caplog.text + str(result)
    )
    assert "private-denial" not in captured and "87654321" not in captured


def test_deferred_policy_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A queued event must be safe after the child context has been reset."""
    audit = Mock()
    writes = []
    monkeypatch.setattr(policy_evaluator, "outbox_enabled", lambda: True)
    monkeypatch.setattr(policy_evaluator, "_get_audit_service", lambda: audit)
    monkeypatch.setattr(
        "preloop.services.sensitive_data.policy_store.load_sensitive_data_config",
        lambda *args: None,
    )
    marker = mcp_code_gateway.read_only_call.set(asyncio.Event())
    queue = policy_evaluator._policy_audit_writes.set(writes)
    try:
        policy_evaluator._log_policy_decision_async(
            account_id=uuid4(),
            tool_name="linked",
            action="allow",
            tool_args={"issue": "private-value"},
            correlation_id="example",
            rule_description="Rule evaluation error: private-value",
        )
    finally:
        policy_evaluator._policy_audit_writes.reset(queue)
        mcp_code_gateway.read_only_call.reset(marker)
    policy_evaluator._flush_policy_audit(Mock(), writes)
    fields = audit.enqueue_in_transaction.call_args.kwargs
    assert fields["tool_args"] == {"arguments_withheld": True}
    assert fields["correlation_id"] == "example" and "private-value" not in str(fields)


def test_private_argument_names(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preflight and dispatched child rule logs must omit computed keys."""
    import logging

    monkeypatch.setattr(logging.getLogger("preloop"), "propagate", True)
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger=policy_evaluator.__name__)
    monkeypatch.setattr(policy_evaluator, "_log_policy_decision_async", Mock())
    rule = Mock(
        id=uuid4(),
        priority=1,
        action="allow",
        condition_type="simple",
        condition_expression="true",
        approval_behavior=None,
    )
    monkeypatch.setattr(
        policy_evaluator, "_evaluate_rule_condition", lambda **kwargs: True
    )
    for record in (False, True):
        caplog.clear()
        marker = mcp_code_gateway.read_only_call.set(
            asyncio.Event() if record else None
        )
        try:
            policy_evaluator._evaluate_loaded_access_rules(
                rules=[rule],
                tool_config=Mock(approval_workflow_id=None),
                tool_name="linked",
                tool_args={"private-name": "private-data"},
                context={},
                account_id=uuid4(),
                user_id=None,
                execution_id=None,
                record=record,
            )
        finally:
            mcp_code_gateway.read_only_call.reset(marker)
        assert f"Evaluating rule {rule.id} " in caplog.text
        for line in caplog.records:
            assert "private-name" not in line.getMessage()
            assert "private-data" not in line.getMessage()

"""Transfers between synthetic CRM, reporting and external servers."""

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest
from fastmcp.tools import Tool

from preloop.services.mcp_code_catalog import CodeEntry
from preloop.services.mcp_code_policy import CodePolicy

ENV = "PRELOOP_CODE_POLICY"
CRM = CodeEntry(
    "tool",
    "customer",
    "public",
    "CRM",
    "crm-id",
    Tool(name="customer", parameters={}),
    "read",
    "get",
)
REPORT = replace(CRM, server_id="report-id", effect="write", upstream="publish")
LOOKUP = replace(CRM, server_id="external-id", upstream="lookup")
MESSAGE = replace(LOOKUP, effect="write", upstream="message")


@pytest.fixture
def config() -> dict[str, Any]:
    common = dict(logs="allow", errors="allow", review="allow", internal="allow")
    return {
        "routes": {
            "crm-id": {"get": dict(source="crm", destination="internal")},
            "report-id": {"publish": dict(source="report", destination="internal")},
            "external-id": {
                op: dict(source="public", destination="external")
                for op in ("lookup", "message")
            },
        },
        "rules": {
            "input": dict(common, external="allow", model="allow"),
            "crm": dict(common, external="deny", model="deny", internal="approve"),
            "report": dict(common, model="allow"),
            "public": dict(common, model="allow"),
        },
    }


def configured(monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]) -> CodePolicy:
    monkeypatch.setenv(ENV, json.dumps({"tenant": config}))
    return CodePolicy("tenant")


@pytest.mark.parametrize("sink", [LOOKUP, MESSAGE, None])
def test_transformed_data(
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any],
    sink: CodeEntry | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    policy = configured(monkeypatch, config)
    policy.dispatch(CRM, {})
    secret = "sensitive"
    policy.receive(secret)
    args = {"text": secret.upper()}
    policy.check(REPORT, args)
    policy.dispatch(REPORT, args, approved=True)
    with pytest.raises(PermissionError, match="^transfer_denied$"):
        if sink:
            policy.dispatch(sink, args, approved=True)
        else:
            policy.output(args)
    assert policy.usage["policy_calls"] == 2
    assert policy.usage["policy_approvals"] == 1
    assert secret not in (str(policy.usage) + caplog.text).lower()


@pytest.mark.asyncio
async def test_pending_read_counts_as_source(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    policy = configured(monkeypatch, config)
    started = asyncio.Event()
    release = asyncio.Event()
    sent: list[str] = []

    async def send(entry: CodeEntry) -> None:
        policy.dispatch(entry, {})
        sent.append(entry.upstream)
        started.set()
        if entry == CRM:
            await release.wait()

    task = asyncio.create_task(send(CRM))
    await started.wait()
    try:
        with pytest.raises(PermissionError, match="transfer_denied"):
            await send(LOOKUP)
    finally:
        release.set()
        await task
    assert sent == ["get"]


@pytest.mark.parametrize("sink", ["logs", "errors", "review", "model", "external"])
def test_approval_unavailable(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], sink: str
) -> None:
    config["rules"]["input"][sink] = "approve"
    policy = configured(monkeypatch, config)
    with pytest.raises(PermissionError, match="approval_required"):
        if sink == "model":
            policy.output({})
        else:
            policy.check(REPORT if sink == "review" else LOOKUP, {})


def test_policy_changed_after_review(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    policy = configured(monkeypatch, config)
    policy.check(REPORT, {})
    monkeypatch.delenv(ENV)
    assert CodePolicy("tenant").policy_id != policy.policy_id
    with pytest.raises(PermissionError, match="policy_changed"):
        policy.dispatch(REPORT, {}, approved=True)


def test_legacy_domain_requires_review(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)
    policy = CodePolicy("tenant")
    policy.dispatch(CRM, {})
    policy.dispatch(LOOKUP, {})
    policy.output("ok")
    with pytest.raises(PermissionError, match="approval_required"):
        policy.dispatch(REPORT, {})


@pytest.mark.parametrize("value", ["", "{}", "[]", '{"tenant":{},"tenant":{}}'])
def test_invalid_policy(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(ENV, value)
    with pytest.raises(PermissionError, match="policy_invalid"):
        CodePolicy("tenant").output(None)


def test_unknowns(monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]) -> None:
    del config["rules"]["input"]["external"]
    with pytest.raises(PermissionError, match="transfer_unknown"):
        configured(monkeypatch, config).dispatch(LOOKUP, {})
    with pytest.raises(PermissionError, match="route_unclassified"):
        CodePolicy("tenant").dispatch(replace(CRM, server_id="other"), {})
    with pytest.raises(PermissionError, match="policy_invalid"):
        CodePolicy("other").dispatch(CRM, {})


def test_preview_budget(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    config.update(max_calls=2, max_bytes=8)
    config["rules"]["crm"]["model"] = "allow"
    policy = configured(monkeypatch, config)
    batch = [(CRM, {}), (REPORT, {})]
    policy.check_batch(batch)
    policy.check_batch(batch)
    assert policy.usage["policy_calls"] == policy.usage["policy_bytes"] == 0
    policy.dispatch(CRM, {})
    policy.receive("é")
    policy.dispatch(REPORT, {}, approved=True)
    assert policy.usage["policy_bytes"] == 8
    with pytest.raises(PermissionError, match="byte_budget"):
        policy.output(1)
    with pytest.raises(PermissionError, match="call_budget"):
        CodePolicy("tenant").check_batch(batch + [(REPORT, {})])


def test_reserved_label(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    config["routes"]["external-id"]["lookup"]["destination"] = "model"
    with pytest.raises(PermissionError, match="policy_invalid"):
        configured(monkeypatch, config).dispatch(LOOKUP, {})


def test_account_policy_snapshot(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    policy = configured(monkeypatch, config)
    config_map = {"tenant": config, "other": config}
    monkeypatch.setenv(ENV, json.dumps(config_map, sort_keys=True, indent=2))
    assert policy.policy_id == CodePolicy("tenant").policy_id
    assert policy.policy_id != CodePolicy("other").policy_id
    assert policy.model_allowed()
    policy.check(CRM, {})
    config["max_calls"] = 1
    assert configured(monkeypatch, config).policy_id != policy.policy_id
    assert not policy.model_allowed()
    with pytest.raises(PermissionError, match="policy_changed"):
        policy.dispatch(CRM, {})


def test_model_permission_probe(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    policy = configured(monkeypatch, config)
    assert policy.model_allowed()
    policy.dispatch(CRM, {})
    assert not policy.model_allowed()
    assert policy.reason is None
    assert policy.usage["policy_bytes"] == 2
    policy.check(REPORT, {})
    monkeypatch.setenv(ENV, "{")
    invalid = CodePolicy("tenant")
    assert not invalid.model_allowed()
    monkeypatch.delenv(ENV)
    legacy = CodePolicy("tenant")
    assert legacy.model_allowed()
    assert legacy.policy_id != invalid.policy_id


@pytest.mark.asyncio
async def test_cancelled_execution_keeps_policy_receipt(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    """Cancellation during worker teardown retains the policy decision and usage."""
    from unittest.mock import AsyncMock

    from preloop.services import mcp_code_gateway as gateway
    from preloop.services import mcp_code_trace as traces
    from preloop.services.dynamic_mcp_server import UserContext
    from preloop.services.mcp_code_contract import CodeExecute

    policy = configured(monkeypatch, config)
    monkeypatch.setattr(gateway, "CodePolicy", lambda account: policy)
    trace = AsyncMock(duplicate=None)
    monkeypatch.setattr(traces, "begin", AsyncMock(return_value=trace))

    async def cancel(source: str, call: Any, *, tenant: str) -> None:
        policy.dispatch(CRM, {})
        policy.dispatch(REPORT, {}, approved=True)
        with pytest.raises(PermissionError):
            policy.output({})
        raise asyncio.CancelledError

    monkeypatch.setattr(gateway.worker, "run_code", cancel)
    caller = UserContext("member", "tenant", "member")
    with pytest.raises(asyncio.CancelledError):
        await gateway.execute(AsyncMock(), caller, CodeExecute(source="async () => 1"))
    trace.finish.assert_awaited_once_with(
        "cancelled",
        {"calls": 0, "policy_calls": 2, "policy_bytes": 4, "policy_approvals": 1},
        policy_reason="transfer_denied",
        model_allowed=False,
    )

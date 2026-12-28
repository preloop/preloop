"""Mutation workflows against synthetic gateway routes and human decisions."""

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastmcp.tools import Tool

from preloop.services.mcp_code_catalog import CodeEntry
from preloop.services.mcp_code_changes import Changes, FrozenCall
from preloop.services.mcp_code_worker import CodeWorkerError

SERVER = str(uuid4())
ARGS = {"target": 1, "version": "v1"}


def route(name: str) -> CodeEntry:
    return CodeEntry(
        name,
        name,
        name,
        "tracker",
        SERVER,
        Tool(name=name, parameters={}),
        "read" if name == "get" else "write",
        name,
    )


@pytest.fixture
def trace() -> AsyncMock:
    receipts = AsyncMock()
    receipts.propose.return_value = "decision-digest"
    receipts.decision.return_value = "approved"
    receipts.claim_write.side_effect = [f"child-{i}" for i in range(32)]
    return receipts


async def resolve(name: str, args: dict[str, Any]) -> tuple[CodeEntry, str | None]:
    return route(name), None if name == "get" else "version"


@pytest.mark.asyncio
async def test_live_dependent_calls_have_distinct_decisions(trace: AsyncMock) -> None:
    dispatch = AsyncMock(side_effect=[{"id": 77}, {"ok": True}])
    changes = Changes(trace, "interactive", resolve, dispatch)
    created = await changes.call("create", ARGS)
    assert isinstance(created, dict)
    comment = {"target": created["id"], "version": 1, "body": "Hello"}
    assert await changes.call("comment", comment) == {"ok": True}
    await changes.apply()
    assert [row.args[0][0].arguments for row in trace.propose.await_args_list] == [
        ARGS,
        comment,
    ]
    assert [row.args[2] for row in dispatch.await_args_list] == ["child-0", "child-1"]
    assert trace.decision.await_count == 2
    for i, record in enumerate(trace.record.await_args_list):
        assert record.kwargs["audit_id"] == f"child-{i}"


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [0, 1, 27, 32])
async def test_frozen_plan(trace: AsyncMock, size: int) -> None:
    dispatch = AsyncMock()
    changes = Changes(trace, "plan", resolve, dispatch)
    for i in range(size):
        args = {"target": i, "version": 2, "patch": {"state": "closed"}}
        assert await changes.propose("close", args) is None
        args["patch"]["state"] = "open"
    dispatch.assert_not_awaited()
    results = await asyncio.gather(
        changes.apply(), changes.apply(), return_exceptions=True
    )
    assert sum(isinstance(result, PermissionError) for result in results) == 1
    assert trace.propose.await_count == int(size > 0)
    assert trace.record.await_count == size
    assert [row.args[1]["target"] for row in dispatch.await_args_list] == list(
        range(size)
    )
    for i, claim in enumerate(trace.claim_write.await_args_list):
        assert claim.kwargs == {"digest": "decision-digest", "index": i}
        assert claim.args[0].preview()["arguments"]["patch"] == {"state": "closed"}


@pytest.mark.asyncio
async def test_overflow_rejects_whole_plan(trace: AsyncMock) -> None:
    changes = Changes(trace, "plan", resolve, AsyncMock())
    for _ in range(32):
        await changes.propose("close", ARGS)
    with pytest.raises(CodeWorkerError, match="call_limit"):
        await changes.propose("close", ARGS)
    with pytest.raises(PermissionError):
        await changes.apply()
    trace.propose.assert_not_awaited()


@pytest.mark.asyncio
async def test_plan_reads_real_results_only(trace: AsyncMock) -> None:
    dispatch = AsyncMock(return_value=ARGS)
    changes = Changes(trace, "plan", resolve, dispatch)
    assert await changes.call("get", {}) == ARGS
    await changes.propose("close", ARGS)
    with pytest.raises(CodeWorkerError, match="interactive_required"):
        await changes.call("close", ARGS)
    dispatch.assert_awaited_once()
    trace.propose.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["expired", "denied", "forged"])
async def test_block_following_writes(trace: AsyncMock, decision: str) -> None:
    trace.decision.side_effect = ["approved", decision]
    dispatch = AsyncMock()
    changes = Changes(trace, "interactive", resolve, dispatch)
    await changes.call("first", ARGS)
    with pytest.raises(CodeWorkerError if decision == "expired" else PermissionError):
        await changes.call("second", ARGS)
    with pytest.raises(PermissionError):
        await changes.call("third", ARGS)
    dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_disconnect_during_approval(trace: AsyncMock) -> None:
    reviewing = asyncio.Event()

    async def hold() -> str:
        reviewing.set()
        return "pending"

    trace.decision.side_effect = hold
    dispatch = AsyncMock()
    changes = Changes(trace, "interactive", resolve, dispatch)
    first = asyncio.create_task(changes.call("first", ARGS))
    await reviewing.wait()
    next_call = asyncio.create_task(changes.call("second", ARGS))
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(PermissionError):
        await next_call
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["denied", "drift", "lost", "revoked"])
async def test_stop_after_first_effect(trace: AsyncMock, failure: str) -> None:
    async def refresh(name: str, args: dict[str, Any]) -> tuple[CodeEntry, str]:
        if name == "second" and trace.record.await_count:
            if failure == "revoked":
                raise PermissionError
            if failure == "drift":
                return replace(route(name), upstream="different"), "version"
        return route(name), "version"

    dispatch = AsyncMock(
        side_effect=[{}, ConnectionError() if failure == "lost" else PermissionError()]
    )
    changes = Changes(trace, "plan", refresh, dispatch)
    for name in ("first", "second", "third"):
        await changes.propose(name, ARGS)
    with pytest.raises(ConnectionError if failure == "lost" else PermissionError):
        await changes.apply()
    assert dispatch.await_count == (1 if failure in ("drift", "revoked") else 2)
    assert trace.record.await_args.kwargs["uncertain"] is (failure == "lost")


@pytest.mark.asyncio
async def test_single_destination(trace: AsyncMock) -> None:
    resolver = AsyncMock(
        side_effect=[
            (route("get"), None),
            (replace(route("close"), server_id=str(uuid4())), "version"),
        ]
    )
    changes = Changes(trace, "plan", resolver, AsyncMock())
    await changes.call("get", {})
    with pytest.raises(PermissionError):
        await changes.propose("close", ARGS)
    trace.propose.assert_not_awaited()


@pytest.mark.parametrize("version", [None, False, " ", "*", [], {}])
def test_require_version(version: Any) -> None:
    with pytest.raises(CodeWorkerError, match="invalid_call"):
        FrozenCall.from_entry(route("write"), {"version": version})


@pytest.mark.parametrize(
    "extra",
    [
        {"nested": [{"password": "private"}]},
        {"_preloop_source": "hidden"},
        {"url": "https://user:pass@example.com/"},
    ],
)
def test_reject_sensitive_inputs_before_storage(extra: dict[str, Any]) -> None:
    with pytest.raises(PermissionError):
        FrozenCall.from_entry(route("write"), ARGS | extra)


@pytest.mark.asyncio
async def test_resolver_cannot_change_approved_inputs(trace: AsyncMock) -> None:
    async def altered(name: str, args: dict[str, Any]) -> tuple[CodeEntry, str]:
        if trace.propose.await_count:
            # Python equality treats True and 1 as equal. JSON does not.
            args["target"] = True
        return route(name), "version"

    changes = Changes(trace, "plan", altered, AsyncMock())
    await changes.propose("close", dict(ARGS))
    with pytest.raises(PermissionError):
        await changes.apply()
    trace.claim_write.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("expired", [True, False])
async def test_claim_rejected_after_review(trace: AsyncMock, expired: bool) -> None:
    from preloop.services.mcp_code_trace import TraceConflictError, TraceExpiredError

    trace.claim_write.side_effect = TraceExpiredError if expired else TraceConflictError
    dispatch = AsyncMock()
    changes = Changes(trace, "plan", resolve, dispatch)
    await changes.propose("close", ARGS)
    with pytest.raises(CodeWorkerError if expired else PermissionError):
        await changes.apply()
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["policy", "identity"])
async def test_last_row_preflight_blocks_entire_plan(
    trace: AsyncMock, reason: str
) -> None:
    async def check(name: str, args: dict[str, Any]) -> tuple[CodeEntry, str]:
        revision = "original"
        if trace.decision.await_count and name == "last":
            if reason == "policy":
                raise PermissionError
            revision = "changed"
        return replace(route(name), identity_revision=revision), "version"

    dispatch = AsyncMock()
    changes = Changes(trace, "plan", check, dispatch)
    for name in ("first", "last"):
        await changes.propose(name, ARGS)
    with pytest.raises(PermissionError):
        await changes.apply()
    trace.claim_write.assert_not_awaited()
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_interactive_identity_change(trace: AsyncMock) -> None:
    original = replace(route("write"), identity_revision="original")
    resolver = AsyncMock(
        side_effect=[(original, "version"), (route("write"), "version")]
    )
    changes = Changes(trace, "interactive", resolver, AsyncMock())
    with pytest.raises(PermissionError):
        await changes.call("write", ARGS)
    call = trace.propose.await_args.args[0][0]
    assert call.model_dump()["identity_revision"] == "original"
    assert "identity_revision" not in call.preview()
    trace.claim_write.assert_not_awaited()

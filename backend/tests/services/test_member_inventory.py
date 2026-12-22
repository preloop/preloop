"""Bounded lookups of a member's own upstream tools: sharing, limits, isolation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from preloop.services import dynamic_fastmcp, member_inventory
from preloop.services.dynamic_fastmcp import (
    GrantDispatchSnapshot,
    _member_inventory,
    _member_inventory_key,
)
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.grant_introspection import GrantResult
from preloop.services.member_connections import SignInRequiredError
from preloop.services.member_inventory import MemberInventories

pytestmark = pytest.mark.asyncio


class Upstream:
    """Counts questions and answers them when told to."""

    def __init__(self, *names: str) -> None:
        """Answer with ``names`` once ``ready`` is set."""
        self.names = frozenset(names)
        self.ready = asyncio.Event()
        self.asked = 0
        self.running = 0
        self.peak = 0
        self.error: Exception | None = None

    async def __call__(self) -> frozenset[str]:
        """Record one question and wait for permission to answer."""
        self.asked += 1
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await self.ready.wait()
        finally:
            self.running -= 1
        if self.error:
            raise self.error
        return self.names


async def test_equal_questions_share_one_answer_until_it_expires() -> None:
    """Concurrent and later callers of one key reuse it; other keys never do."""
    now = [0.0]
    store = MemberInventories(reuse_seconds=30, clock=lambda: now[0])
    ours, theirs = Upstream("read"), Upstream("write")
    waiting = [asyncio.create_task(store.names("ours", ours)) for _ in range(5)]
    waiting.append(asyncio.create_task(store.names("theirs", theirs)))
    await asyncio.sleep(0)
    ours.ready.set()
    theirs.ready.set()
    assert await asyncio.gather(*waiting) == [{"read"}] * 5 + [{"write"}]
    now[0] = 29.9
    assert await store.names("ours", ours) == {"read"}
    assert (ours.asked, theirs.asked) == (1, 1)
    now[0] = 30
    await store.names("ours", ours)
    assert ours.asked == 2


async def test_a_failure_reaches_every_waiter_and_is_not_kept() -> None:
    """The next listing asks again instead of remembering the outage."""
    store = MemberInventories()
    upstream = Upstream("read")
    upstream.error = ConnectionError("down")
    upstream.ready.set()
    results = await asyncio.gather(
        *(store.names("a", upstream) for _ in range(3)), return_exceptions=True
    )
    assert [type(result) for result in results] == [ConnectionError] * 3
    upstream.error = None
    assert await store.names("a", upstream) == {"read"}
    assert upstream.asked == 2


async def test_a_disconnecting_caller_does_not_end_the_lookup() -> None:
    """The remaining caller still gets the answer it was waiting for."""
    store = MemberInventories()
    upstream = Upstream("read")
    gone, stays = (asyncio.create_task(store.names("a", upstream)) for _ in range(2))
    await asyncio.sleep(0)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gone
    upstream.ready.set()
    assert await stays == {"read"}
    assert upstream.asked == 1


async def test_lookups_are_limited_and_end_at_the_deadline() -> None:
    """A dead server frees its place, also when nobody waits for it any more."""
    store = MemberInventories(lookup_seconds=0.05, max_listing=2)
    dead = Upstream()
    results = await asyncio.gather(
        *(store.names(key, dead) for key in range(6)), return_exceptions=True
    )
    assert {type(result) for result in results} == {TimeoutError}
    assert dead.peak == 2 and dead.running == 0
    alive = Upstream("read")
    alive.ready.set()
    assert await store.names("alive", alive) == {"read"}


async def test_answers_are_bounded() -> None:
    """The least recently used answer goes first."""
    store = MemberInventories(max_entries=2)
    upstream = Upstream("read")
    upstream.ready.set()
    for key in ("a", "b", "a", "c", "a", "b"):
        await store.names(key, upstream)
    assert upstream.asked == 4


def _snapshot(**config: Any) -> GrantDispatchSnapshot:
    """Resolve one member's sign-in to one server."""
    return GrantDispatchSnapshot(
        account_id="account",
        tool_name="read",
        server_name="Mail",
        upstream_name="read",
        client_config={
            "server_id": "server",
            "url": "https://example.com/mcp",
            "auth_type": "oauth",
            "auth_config": {"access_token": "synthetic"},
            "transport": "http-streaming",
            **config,
        },
        registry_revision="r1",
        grant_revision="g1",
        identity={
            "mode": "member",
            "user_id": "ours",
            "connection_id": "c1",
            "authorization_id": "a1",
        },
        connection_version=1,
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda s: replace(s, account_id="other"),
        lambda s: replace(s, registry_revision="r2"),
        lambda s: replace(s, grant_revision="g2"),
        lambda s: replace(s, connection_version=2),
        lambda s: replace(s, identity={**s.identity, "user_id": "theirs"}),
        lambda s: replace(s, identity={**s.identity, "connection_id": "c2"}),
        lambda s: replace(s, identity={**s.identity, "authorization_id": "a2"}),
        lambda s: replace(s, identity={**s.identity, "assignment_id": "x"}),
        lambda s: _snapshot(server_id="other"),
        lambda s: _snapshot(url="https://example.com/other"),
        lambda s: _snapshot(auth_config={"access_token": "rotated"}),
    ],
    ids=[
        "account",
        "server-changed",
        "grant-changed",
        "reconnected",
        "member",
        "connection",
        "authorization",
        "assignment",
        "server",
        "url",
        "token",
    ],
)
async def test_any_change_of_the_sign_in_asks_again(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[GrantDispatchSnapshot], GrantDispatchSnapshot],
) -> None:
    """An answer belongs to one member, connection and server state."""
    first = _snapshot()
    second = change(first)
    assert _member_inventory_key(first) == _member_inventory_key(_snapshot())
    pool = AsyncMock()
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    prepare = AsyncMock()
    monkeypatch.setattr(dynamic_fastmcp, "_prepare_grant_dispatch", prepare)
    caller = UserContext("user", "account", "member")
    for snapshot, asked in ((first, 1), (first, 1), (second, 2)):
        prepare.return_value = (snapshot, None)
        server_id = snapshot.client_config["server_id"]
        assert await _member_inventory(caller, server_id, "read") == frozenset()
        assert pool.get_client.await_count == asked


@pytest.mark.parametrize(
    "outcome",
    [
        (_snapshot(), GrantResult({}, "grant_inactive")),
        (None, None),
        (replace(_snapshot(), identity={"mode": "service"}), None),
        SignInRequiredError("server", "Mail", reason="reconnect_required"),
        TimeoutError(),
    ],
    ids=["denied", "gone", "not-a-member", "revoked", "timeout"],
)
async def test_a_known_answer_does_not_outlive_the_grant(
    monkeypatch: pytest.MonkeyPatch, outcome: Any
) -> None:
    """The grant is checked before every reuse, and unknown stays unknown."""
    pool = AsyncMock()
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    prepare = AsyncMock(return_value=(_snapshot(), None))
    monkeypatch.setattr(dynamic_fastmcp, "_prepare_grant_dispatch", prepare)
    caller = UserContext("user", "account", "member")
    assert await _member_inventory(caller, "server", "read") == frozenset()
    if isinstance(outcome, Exception):
        prepare.side_effect = outcome
    else:
        prepare.return_value = outcome
    assert await _member_inventory(caller, "server", "read") is None
    assert pool.get_client.await_count == 1


async def test_a_stuck_grant_check_ends_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preparation counts too: it can refresh a token or ask a verifier."""

    async def stuck(*_: Any, **__: Any) -> None:
        await asyncio.Event().wait()

    store = MemberInventories(lookup_seconds=0.05, max_preparing=1)
    member_inventory._inventories.set(store)
    monkeypatch.setattr(dynamic_fastmcp, "_prepare_grant_dispatch", stuck)
    caller = UserContext("user", "account", str(uuid4()))
    async with asyncio.timeout(5):
        assert await _member_inventory(caller, "server", "read") is None
    assert not store.preparing.locked()

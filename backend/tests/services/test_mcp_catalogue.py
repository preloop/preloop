"""The shared tool catalogue: what is reused, what is not, and who sees what.

Two stores stand for two replicas. Each is warmed before a change and must see
the change on its next read, without being told.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastmcp.server.middleware.dereference import DereferenceRefsMiddleware
from fastmcp.tools import Tool
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_configuration,
    tool_sets,
)
from preloop.services import dynamic_fastmcp, mcp_catalogue, mcp_tool_discovery
from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_catalogue import CatalogueStore, ProxiedTool
from preloop.services.mcp_discovery import SearchTools, search_tools
from sqlalchemy import event, text
from sqlalchemy.orm import Session

SCHEMA = {
    "type": "object",
    "properties": {"topic": {"type": "string"}},
    "required": ["topic"],
}


def _definition(name: str, **values: Any) -> dict[str, Any]:
    """Describe one upstream tool as a scan stores it."""
    return {
        "name": name,
        "description": f"Run {name}",
        "input_schema": SCHEMA,
        "annotations": {"readOnlyHint": True},
        "discovered_at": "2026-01-01",
        **values,
    }


def _server(
    db: Session, account_id: UUID, name: str, *tools: dict[str, Any], **values: Any
) -> models.MCPServer:
    """Add one active server and its scanned tools."""
    server = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": account_id,
            "name": name,
            "url": "https://example.com/mcp",
            **values,
        },
    )
    crud_mcp_tool.replace_inventory(db, server_id=server.id, tools=list(tools))
    db.commit()
    return server


def _configure(
    db: Session, server: models.MCPServer, tool: str, **values: Any
) -> models.ToolConfiguration:
    """Add one server-bound tool configuration."""
    row = models.ToolConfiguration(
        account_id=server.account_id,
        tool_source="mcp",
        tool_name=tool,
        upstream_name=tool,
        mcp_server_id=server.id,
        **values,
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def sessions(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], Iterator[Session]]:
    """Give every catalogue read its own session over the test's rows."""
    bind = db_session.get_bind()

    def open_session() -> Iterator[Session]:
        yield Session(bind=bind, join_transaction_mode="create_savepoint")

    monkeypatch.setattr(dynamic_fastmcp, "get_db", open_session)
    return open_session


class Replica:
    """One process: its own catalogue store and its own MCP server."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Start with nothing cached."""
        self._monkeypatch = monkeypatch
        self.store = CatalogueStore()
        self.server = DynamicFastMCP("replica")

    async def list(self, caller: UserContext) -> dict[str, Tool]:
        """Answer one stateless request of ``caller``."""
        self._monkeypatch.setattr(mcp_tool_discovery, "catalogue_store", self.store)
        caller.mcp_tools_cache = None
        self.server.set_user_context_provider(lambda: caller)
        return {tool.name: tool for tool in await self.server.list_tools()}


@pytest.fixture
def replicas(
    sessions: Callable[[], Iterator[Session]], monkeypatch: pytest.MonkeyPatch
) -> list[Replica]:
    """Two processes of one deployment."""
    return [Replica(monkeypatch), Replica(monkeypatch)]


def _caller(account_id: UUID, **values: Any) -> UserContext:
    """Build a plain caller of the account."""
    return UserContext(str(uuid4()), str(account_id), "member", **values)


@pytest.fixture
def statements(db_session: Session) -> Iterator[list[str]]:
    """Record the statements sent to the database."""
    seen: list[str] = []
    engine = db_session.get_bind().engine

    def record(_: Any, __: Any, statement: str, *rest: Any) -> None:
        if not statement.startswith(("SAVEPOINT", "RELEASE", "ROLLBACK")):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    yield seen
    event.remove(engine, "before_cursor_execute", record)


# --- cost: counted, never timed ---------------------------------------------


@pytest.mark.asyncio
async def test_repeat_listing_derives_nothing(
    db_session: Session,
    test_user: models.User,
    replicas: list[Replica],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unchanged tool is hashed, inlined and modelled once, for all callers."""
    account = test_user.account_id
    _server(db_session, account, "Desk", *(_definition(f"t{i}") for i in range(30)))
    counts = {"hash": 0, "inline": 0, "wrapper": 0}

    def counted(key: str, function: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            counts[key] += 1
            return function(*args, **kwargs)

        return call

    for name, key in (("schema_fingerprint", "hash"), ("dereference_refs", "inline")):
        monkeypatch.setattr(
            mcp_catalogue, name, counted(key, getattr(mcp_catalogue, name))
        )
    replica = replicas[0]
    monkeypatch.setattr(
        replica.server,
        "_create_proxied_tool_wrapper",
        counted("wrapper", replica.server._create_proxied_tool_wrapper),
    )
    first = await replica.list(_caller(account))
    after_first = dict(counts)
    second = await replica.list(_caller(account))
    assert counts == after_first == {"hash": 0, "inline": 30, "wrapper": 0}
    assert all(second[name] is first[name] for name in first if name.startswith("t"))

    # A call needs its own wrapper only, and hashes only that schema.
    caller = _caller(account)
    await replica.list(caller)
    assert caller.mcp_proxied_tools is not None
    for _ in range(2):
        replica.server._ensure_proxied_wrapper(
            str(account), caller.mcp_proxied_tools["t7"]
        )
    assert counts == {"hash": 1, "inline": 30, "wrapper": 1}


@pytest.mark.asyncio
async def test_dispatch_resolves_settings_of_the_called_tool_only(
    db_session: Session,
    test_user: models.User,
    replicas: list[Replica],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dispatch asks about one tool, and a listing never reuses its answer."""
    account = test_user.account_id
    server = _server(
        db_session, account, "Desk", *(_definition(f"t{i}") for i in range(30))
    )
    for name in ("t3", "t7"):
        _configure(db_session, server, name, justification_mode="required")
    resolve = dynamic_fastmcp.resolve_justification_modes
    asked: list[tuple[list[str], list[str]]] = []

    def recorded(
        db: Any, caller: Any, meta: Any, configs: Any, builtins: Any, proxies: Any
    ) -> dict[tuple[bool, str], str]:
        names, routes = list(builtins), list(proxies)
        asked.append((names, [route[0] for route in routes]))
        return resolve(db, caller, meta, configs, names, routes)

    monkeypatch.setattr(dynamic_fastmcp, "resolve_justification_modes", recorded)
    replica, caller = replicas[0], _caller(account)
    monkeypatch.setattr(mcp_tool_discovery, "catalogue_store", replica.store)
    replica.server.set_user_context_provider(lambda: caller)

    def explained(tools: list[Tool]) -> set[str]:
        return {
            tool.name
            for tool in tools
            if "justification" in tool.parameters["required"]
        }

    async def dispatch(name: str) -> list[Tool]:
        token = dynamic_fastmcp._invocation_catalogue.set(name)
        try:
            return list(await replica.server.list_tools())
        finally:
            dynamic_fastmcp._invocation_catalogue.reset(token)

    called = await dispatch("t7")
    assert asked == [([], ["t7"])]
    assert explained([tool for tool in called if tool.name == "t7"]) == {"t7"}
    await dispatch("t7")
    assert len(asked) == 1  # The same call may use it again.

    listed = await replica.server.list_tools()
    external = [tool for tool in listed if tool.name.startswith("t")]
    assert explained(external) == {"t3", "t7"}
    assert len(asked[1][1]) == 30
    # The tools offered do not depend on which one is called.
    assert [tool.name for tool in called] == [tool.name for tool in listed]


def test_queries_do_not_grow_with_servers(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    statements: list[str],
) -> None:
    """Building and verifying cost the same for two servers as for twelve."""
    costs = []
    for user, servers in ((test_user, 2), (test_viewer_user, 12)):
        account = user.account_id
        for index in range(servers):
            _server(db_session, account, f"S{index}", _definition(f"tool_{index}"))
        store = CatalogueStore()
        cost = []
        for _ in range(2):
            statements.clear()
            catalogue = store.get(db_session, str(account))
            cost.append(len(statements))
        assert len(catalogue.enabled) == servers
        costs.append(cost)
    assert costs == [[5, 3], [5, 3]]


def test_a_rescan_reads_one_server_and_keeps_unchanged_tools(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scan rewrites every row of its server. Equal definitions stay shared."""
    account = test_user.account_id
    desk = _server(db_session, account, "Desk", _definition("a"), _definition("b"))
    _server(db_session, account, "Files", _definition("c"))
    store = CatalogueStore()
    before = {
        tool.name: tool for _, tool in store.get(db_session, str(account)).enabled
    }
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=desk.id,
        tools=[
            _definition("a", discovered_at="2026-01-02"),
            _definition("b", discovered_at="2026-01-02", description="Changed"),
        ],
    )
    db_session.commit()
    read = MagicMock(wraps=crud_mcp_tool.get_definitions)
    monkeypatch.setattr(crud_mcp_tool, "get_definitions", read)
    after = {tool.name: tool for _, tool in store.get(db_session, str(account)).enabled}
    assert read.call_args.kwargs["server_ids"] == [desk.id]
    assert after["a"] is before["a"] and after["c"] is before["c"]
    assert after["b"] is not before["b"] and after["b"].description == "Changed"


# --- invalidation ------------------------------------------------------------


def _rescan(db: Session, server: models.MCPServer) -> None:
    crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            _definition(
                "read",
                input_schema={"type": "object", "properties": {"id": {}}},
            ),
            _definition("added"),
        ],
    )


def _raw_write(db: Session, server: models.MCPServer) -> None:
    # ``updated_at`` does not move here.
    db.execute(
        text("UPDATE mcp_tool SET description = 'Edited' WHERE mcp_server_id = :id"),
        {"id": server.id},
    )


def _disable_tool(db: Session, server: models.MCPServer) -> None:
    _configure(db, server, "read", is_enabled=False)


def _require_reason(db: Session, server: models.MCPServer) -> None:
    _configure(db, server, "read", justification_mode="required")


def _govern(**store: Any) -> Callable[[Session, models.MCPServer], None]:
    def change(db: Session, server: models.MCPServer) -> None:
        account = crud_account.get(db, id=server.account_id)
        assert account is not None
        crud_account.update(db, db_obj=account, obj_in={"meta_data": store})

    return change


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_rescan, {"read": {"id"}, "added": {"topic"}}),
        (_raw_write, {"read": {"topic"}, "write": {"topic"}}),
        (_disable_tool, {"write": {"topic"}}),
        (_require_reason, {"read": {"topic", "justification"}, "write": {"topic"}}),
        (lambda db, s: setattr(s, "status", "error"), {}),
        (
            lambda db, s: setattr(s, "tool_prefix", "desk"),
            {"desk_read": {"topic"}, "desk_write": {"topic"}},
        ),
        (lambda db, s: db.delete(s), {}),
        (
            _govern(
                subject_governance={
                    "account_defaults": {"justification_mode": "optional"},
                    "api_keys": {
                        "key-1": {
                            "tool_rules": {"write": [{"action": "require_approval"}]}
                        }
                    },
                }
            ),
            {"read": {"topic"}, "write": {"topic", "justification"}},
        ),
        (
            _govern(
                subject_governance={
                    "api_keys": {"key-1": {"tool_enabled_overrides": {"read": False}}}
                }
            ),
            {"write": {"topic"}},
        ),
    ],
    ids=[
        "rescan",
        "raw-write",
        "disabled",
        "justification",
        "server-down",
        "prefix",
        "server-deleted",
        "rule",
        "governance",
    ],
)
async def test_every_replica_sees_a_change_at_once(
    db_session: Session,
    test_user: models.User,
    replicas: list[Replica],
    change: Callable[[Session, models.MCPServer], None],
    expected: dict[str, set[str]],
) -> None:
    """The next listing reflects the change, and the one after reverting it."""
    account = test_user.account_id
    server = _server(
        db_session, account, "Desk", _definition("read"), _definition("write")
    )
    names = {"read", "write", "added", "desk_read", "desk_write"}

    async def seen(replica: Replica) -> dict[str, tuple[set[str], str]]:
        tools = await replica.list(_caller(account, api_key_id="key-1"))
        return {
            name: (set(tool.parameters["properties"]), tool.description or "")
            for name, tool in tools.items()
            if name in names
        }

    for replica in replicas:
        assert set(await seen(replica)) == {"read", "write"}
    change(db_session, server)
    db_session.commit()
    for replica in replicas:
        listed = await seen(replica)
        assert {name: fields for name, (fields, _) in listed.items()} == expected
        if change is _raw_write:
            assert {description for _, description in listed.values()} == {"Edited"}


@pytest.mark.asyncio
async def test_configuration_removal_is_seen(
    db_session: Session, test_user: models.User, replicas: list[Replica]
) -> None:
    """Deleting the last configuration row restores the default."""
    account = test_user.account_id
    server = _server(db_session, account, "Desk", _definition("read"))
    row = _configure(db_session, server, "read", is_enabled=False)
    assert "read" not in await replicas[0].list(_caller(account))
    row.is_enabled = True
    db_session.commit()
    assert "read" in await replicas[0].list(_caller(account))
    row.is_enabled = False
    db_session.commit()
    assert "read" not in await replicas[0].list(_caller(account))
    db_session.delete(row)
    db_session.commit()
    assert "read" in await replicas[0].list(_caller(account))


def _route(server_id: UUID) -> SimpleNamespace:
    """A listing row as the server query returns it."""
    fields = dict(
        id=server_id,
        name="Desk",
        tool_prefix=None,
        connection_mode="shared",
        auth_type="none",
    )
    return SimpleNamespace(_mapping=fields)


def test_rows_written_during_a_build_are_not_kept_for_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Newer rows stored under an older version are replaced on the next read."""
    server_id = uuid4()
    versions = iter(["v1", "v2", "v2"])
    contents = iter(["half-written", "final"])
    monkeypatch.setattr(
        crud_mcp_server,
        "get_active_visible_routes",
        lambda db, account_id: [_route(server_id)],
    )
    monkeypatch.setattr(
        crud_mcp_tool,
        "get_inventory_versions",
        lambda db, server_ids: {server_id: next(versions)},
    )
    monkeypatch.setattr(
        crud_mcp_tool,
        "get_definitions",
        lambda db, server_ids: [
            SimpleNamespace(
                mcp_server_id=server_id, **_definition("read", description=text)
            )
            for text in [next(contents)]
        ],
    )
    monkeypatch.setattr(crud_tool_configuration, "get_version", lambda *a, **k: None)
    monkeypatch.setattr(crud_tool_configuration, "get_listing_rows", lambda *a, **k: [])
    store = CatalogueStore()
    seen = [store.get(MagicMock(), "a").enabled[0][1].description for _ in range(3)]
    assert seen == ["half-written", "final", "final"]


def test_concurrent_requests_share_one_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """A burst on a cold process reads the definitions once."""
    server_id = uuid4()
    arrived = threading.Barrier(6)
    read = MagicMock(
        side_effect=lambda db, server_ids: [
            SimpleNamespace(mcp_server_id=server_id, **_definition("read"))
        ]
    )

    def version(*_: Any, **__: Any) -> None:
        arrived.wait(timeout=10)

    monkeypatch.setattr(
        crud_mcp_server,
        "get_active_visible_routes",
        lambda db, account_id: [_route(server_id)],
    )
    monkeypatch.setattr(
        crud_mcp_tool, "get_inventory_versions", lambda db, server_ids: {server_id: "v"}
    )
    monkeypatch.setattr(crud_mcp_tool, "get_definitions", read)
    monkeypatch.setattr(crud_tool_configuration, "get_version", version)
    monkeypatch.setattr(crud_tool_configuration, "get_listing_rows", lambda *a, **k: [])
    store = CatalogueStore()
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: store.get(MagicMock(), "a"), range(6)))
    read.assert_called_once()
    assert all(result is results[0] for result in results)


def test_store_is_bounded(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """The least recently listed account goes first; the current one stays."""
    first, second = str(test_user.account_id), str(test_viewer_user.account_id)
    for account in (first, second):
        _server(db_session, UUID(account), "Desk", _definition("a"), _definition("b"))
    store = CatalogueStore(max_tools=1)
    kept = store.get(db_session, first)
    assert store.get(db_session, first) is kept
    store.get(db_session, second)
    assert store.get(db_session, first) is not kept


# --- isolation ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_accounts_never_share_entries(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    replicas: list[Replica],
) -> None:
    """Equal names in two accounts stay two tools, whoever lists first."""
    replica = replicas[0]
    ours, theirs = test_user.account_id, test_viewer_user.account_id
    _server(db_session, ours, "Ours", _definition("read", description="Ours"))
    _server(
        db_session,
        theirs,
        "Theirs",
        _definition("read", description="Theirs"),
        _definition("secret"),
    )
    for _ in range(2):
        listed = await replica.list(_caller(theirs))
        assert listed["read"].description == "Theirs" and "secret" in listed
        caller = _caller(ours)
        listed = await replica.list(caller)
        assert listed["read"].description == "Ours" and "secret" not in listed
        assert caller.mcp_proxy_server_names == {"read": "Ours"}
        assert set(caller.mcp_proxied_tools or {}) == {"read"}


@pytest.mark.asyncio
async def test_callers_of_one_account_are_filtered_separately(
    db_session: Session,
    test_user: models.User,
    replicas: list[Replica],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every kind of narrowing applies to its own caller, before and after others."""
    account = test_user.account_id
    server = _server(
        db_session,
        account,
        "Desk",
        *(_definition(name) for name in ("read", "write", "purge")),
    )
    agent = models.ManagedAgent(
        account_id=account,
        display_name="Reviewer",
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=str(uuid4()),
        last_seen_at=datetime(2026, 1, 1),
        lifecycle_updated_at=datetime(2026, 1, 1),
    )
    db_session.add(agent)
    db_session.commit()
    _configure(
        db_session,
        server,
        "read",
        managed_agent_id=agent.id,
        justification_mode="required",
    )
    _govern(
        subject_governance={
            "api_keys": {"key-1": {"tool_enabled_overrides": {"purge": False}}}
        }
    )(db_session, server)
    db_session.commit()
    granted: list[Any] = [SimpleNamespace(server_id=server.id, tools=["write"])]
    monkeypatch.setattr(
        "preloop.models.crud.crud_restricted_runtime.authorized_resources",
        lambda *a, **k: list(granted),
    )

    def with_set() -> UserContext:
        caller = _caller(account)
        caller.tool_surface = tool_sets.ToolSurface(
            True, False, frozenset({(server.id, "read")})
        )
        return caller

    def restricted() -> UserContext:
        return _caller(
            account,
            api_key_id=str(uuid4()),
            credential_type="restricted_runtime",
            api_key_scopes=("mcp:read",),
        )

    everything = {"read", "write", "purge"}
    narrowed: list[tuple[Callable[[], UserContext], set[str]]] = [
        (lambda: _caller(account), everything),
        (lambda: _caller(account, api_key_id="key-1"), {"read", "write"}),
        (with_set, {"read"}),
        (lambda: _caller(account, allowed_flow_tools=["write"]), {"write"}),
        (restricted, {"write"}),
        (lambda: _caller(account, managed_agent_id=str(agent.id)), everything),
    ]
    replica = replicas[0]
    for make, expected in [*narrowed, *reversed(narrowed)]:
        caller = make()
        listed = await replica.list(caller)
        assert set(listed) & everything == expected
        # The agent's own setting changes its copy and nobody else's.
        if "read" in listed:
            asks = "justification" in listed["read"].parameters["properties"]
            assert asks is (caller.managed_agent_id == str(agent.id))
    # A withdrawn grant applies to the next listing of the same credential.
    granted.clear()
    assert await replica.list(restricted()) == {}


@pytest.mark.asyncio
async def test_member_inventory_is_never_shared(
    db_session: Session,
    test_user: models.User,
    replicas: list[Replica],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each member's own upstream listing decides, on every request."""
    account = test_user.account_id
    _server(
        db_session,
        account,
        "Mail",
        _definition("read"),
        _definition("send"),
        auth_type="oauth",
        connection_mode="per_member",
    )
    inventories: dict[str | None, set[str] | None] = {}
    lookup = AsyncMock(side_effect=lambda caller, *_: inventories[caller.user_id])
    monkeypatch.setattr(dynamic_fastmcp, "_member_inventory", lookup)
    first, second = _caller(account), _caller(account)
    for one, two in (({"read"}, {"send"}), ({"send"}, None)):
        inventories.update({first.user_id: one, second.user_id: two})
        assert set(await replicas[0].list(first)) & {"read", "send"} == one
        assert set(await replicas[0].list(second)) & {"read", "send"} == (
            two or {"read", "send"}
        )
    assert lookup.await_count == 4


# --- one listing, one build --------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", [False, True])
async def test_plain_listing_builds_once_and_keeps_routes(
    db_session: Session,
    test_user: models.User,
    replicas: list[Replica],
    monkeypatch: pytest.MonkeyPatch,
    bridge: bool,
) -> None:
    """The management bridge must not make external tools look built in."""
    account = test_user.account_id
    _server(db_session, account, "Desk", _definition("read"))
    replica = replicas[0]
    if bridge:
        replica.server.management_bridge = MagicMock(admit=AsyncMock(return_value=None))
    get = MagicMock(wraps=replica.store.get)
    monkeypatch.setattr(replica.store, "get", get)
    caller = _caller(account)
    assert "read" in await replica.list(caller)
    get.assert_called_once()
    assert caller.mcp_proxy_server_names == {"read": "Desk"}


@pytest.mark.asyncio
async def test_replay_prepares_a_wrapper_this_process_never_built(
    db_session: Session, test_user: models.User, replicas: list[Replica]
) -> None:
    """An approval can be resumed by a process that never served the call."""
    account = str(test_user.account_id)
    _server(db_session, test_user.account_id, "Desk", _definition("read"))
    server = replicas[1].server
    internal = f"account_{account.replace('-', '_')}_read"
    server.set_user_context_provider(lambda: None)
    assert await server.get_tool(internal) is None
    await server._ensure_replay_wrapper(account, "read")
    assert await server.get_tool(internal) is not None
    assert server._replay_schema_error(internal, {"gone": 1}) is not None
    await server._ensure_replay_wrapper(account, "unknown")
    assert await server.get_tool(f"{internal[:-4]}unknown") is None


# --- derived forms equal what the request used to compute --------------------


@pytest.mark.asyncio
async def test_references_are_inlined_as_the_stock_middleware_does(
    db_session: Session, test_user: models.User, replicas: list[Replica]
) -> None:
    """Clients receive the same schema as before, and the stored one is kept."""
    schema = {
        "type": "object",
        "$defs": {"Kind": {"type": "string", "enum": ["a", "b"]}},
        "properties": {"kind": {"$ref": "#/$defs/Kind", "default": "a"}},
    }
    account = test_user.account_id
    _server(db_session, account, "Desk", _definition("read", input_schema=schema))
    caller = _caller(account)
    listed = (await replicas[0].list(caller))["read"]

    async def raw(_: Any) -> list[Tool]:
        return [Tool(name="read", parameters=schema)]

    [stock] = await DereferenceRefsMiddleware().on_list_tools(
        MagicMock(), cast(Any, raw)
    )
    assert listed.parameters == stock.parameters
    assert "$ref" not in str(listed.parameters)
    assert caller.mcp_proxied_tools is not None
    assert caller.mcp_proxied_tools["read"].input_schema == schema


@pytest.mark.parametrize("query", ["", "meeting notes", "topics", "meetnig", "Desk"])
def test_search_over_shared_tools_matches_plain_tools(query: str) -> None:
    """Reused terms rank and suggest exactly like freshly computed ones."""
    values: list[tuple[str, str, dict[str, Any]]] = [
        ("listMeetings", "Find meetings", {"topic": {}}),
        ("notes_search", "Search the notes", {"meetingId": {}}),
        ("purge", "Remove everything", {}),
    ]
    plain, shared = (
        [
            kind(name=name, description=about, parameters={"properties": fields})
            for name, about, fields in values
        ]
        for kind in (Tool, ProxiedTool)
    )
    servers = {"purge": "Desk"}
    request = SearchTools(query=query)
    expected = search_tools(request, plain, servers, "Built-in").structured_content
    for _ in range(2):
        found = search_tools(request, shared, servers, "Built-in").structured_content
        assert found == expected
    # A copy with other parameters does not answer with the original's terms.
    changed = shared[2].model_copy(update={"parameters": {"properties": {"zebra": {}}}})
    page = search_tools(SearchTools(query="zebra"), [changed], {}, "Built-in")
    assert page.structured_content is not None
    assert [tool["name"] for tool in page.structured_content["tools"]] == ["purge"]

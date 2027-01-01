"""Shared descriptions of an account's external MCP tools.

Building the tool list of a large account is expensive: every stored schema is
read, decoded and turned into a model. Those descriptions are the same for
every caller of the account, so one immutable copy per account is kept in this
process and reused.

Nothing here authorizes anything. The copy only says what a tool looks like,
which server serves it, and which configuration rows the account has. Callers
apply credentials, tool sets, grants, member inventories and governance to it
again on every request.

A copy is never trusted without asking the database first. Every read compares
the row versions of the tools and the configuration rows, plus the current
values of the visible servers. PostgreSQL changes a row's version on every
write, whichever process or statement made it, so a committed change is seen by
the next request on every replica. No invalidation message can be lost, because
none is sent.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from uuid import UUID

from fastmcp.tools import Tool
from fastmcp.utilities.json_schema import dereference_refs
from mcp.shared.inbound import X_MCP_HEADER_KEY
from mcp.types import ToolAnnotations
from pydantic import PrivateAttr
from sqlalchemy.orm import Session

from preloop.models.crud import crud_mcp_server, crud_mcp_tool, crud_tool_configuration
from preloop.services.mcp_discovery import SearchTerms, index_tool
from preloop.services.mcp_tool_collisions import (
    exposed_tool_name,
    first_wins,
    is_valid_mcp_tool_name,
)
from preloop.services.tool_schema_tokens import apply_justification_to_schema

logger = logging.getLogger(__name__)

#: Tools kept across all accounts of this process. The least recently listed
#: accounts are dropped first; the account being listed is always kept.
MAX_CACHED_TOOLS = 10_000


def upstream_tool_annotations(mcp_tool: Any) -> Optional[ToolAnnotations]:
    """Rebuild a proxied tool's upstream annotations, unchanged.

    Args:
        mcp_tool: The cached ``MCPTool`` row for the proxied tool.

    Returns:
        The stored upstream annotations, or None when the upstream sent none
        or the stored value is not a valid annotations object.
    """
    stored = getattr(mcp_tool, "annotations", None)
    if not isinstance(stored, dict) or not stored:
        return None
    try:
        return ToolAnnotations.model_validate(stored)
    except ValueError:
        logger.warning(
            "Ignoring invalid stored annotations for proxied tool %r",
            getattr(mcp_tool, "name", None),
        )
        return None


def schema_fingerprint(schema: Any) -> str:
    """Return a stable digest of a stored upstream input schema.

    Args:
        schema: The tool's ``input_schema`` (JSON-compatible, possibly None).

    Returns:
        A hex SHA-256 of the canonical JSON form.
    """
    canonical = json.dumps(schema or {}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def declares_param_headers(schema: Any) -> bool:
    """Whether a schema mentions ``x-mcp-header`` anywhere.

    Broader than the protocol's rule, which also restricts where the key may
    stand: a no is certain, a yes means the exact check has to run.

    Args:
        schema: A tool's input schema (JSON-compatible, possibly None).

    Returns:
        True when the key occurs at any depth.
    """
    pending = [schema]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if X_MCP_HEADER_KEY in value:
                return True
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


class ProxiedTool(Tool):
    """The advertised form of an external tool, shared between requests.

    Treat instances as immutable. ``$ref`` is already inlined, so the list
    middleware does not walk the schema again for every request.
    """

    _terms: Optional[tuple[Any, Any, SearchTerms]] = PrivateAttr(default=None)

    def search_terms(self) -> SearchTerms:
        """Return this tool's search terms, computed once.

        ``model_copy`` carries private attributes over, so the memo names the
        values it was computed from and a changed copy computes its own.
        """
        memo = self._terms
        if (
            memo is None
            or memo[0] is not self.parameters
            or memo[1] is not self.description
        ):
            memo = (self.parameters, self.description, index_tool(self))
            self._terms = memo
        return memo[2]


@dataclass(frozen=True, slots=True)
class CatalogueServer:
    """The parts of an MCP server that listing needs. Never credentials."""

    id: UUID
    name: str
    tool_prefix: Optional[str]
    connection_mode: str
    auth_type: str
    transport: str = "http-streaming"
    account_id: UUID | None = None
    owner_user_id: UUID | None = None
    runner_shared: bool = False
    only_me: bool = False


@dataclass(frozen=True, slots=True)
class CatalogueConfig:
    """The scalar parts of a ``ToolConfiguration`` row that listing needs."""

    id: UUID
    tool_name: str
    upstream_name: Optional[str]
    tool_source: str
    mcp_server_id: Optional[UUID]
    managed_agent_id: Optional[UUID]
    is_enabled: bool
    approval_workflow_id: Optional[UUID]
    justification_mode: Optional[str]


class CatalogueTool:
    """One external tool: its stored definition and the forms derived from it.

    Derived values are computed on first use and kept. Two threads may compute
    the same one at once; both results are equal, so the last one stays.
    """

    __slots__ = (
        "server",
        "name",
        "exposed_name",
        "description",
        "input_schema",
        "annotations",
        "wrapper_ok",
        "_fingerprint",
        "_advertised",
        "_param_headers",
    )

    def __init__(self, server: Any, row: Any) -> None:
        """Copy the definition of ``row`` as served by ``server``."""
        self.server = server
        self.name: str = row.name
        self.exposed_name = exposed_tool_name(
            getattr(server, "tool_prefix", None), row.name
        )
        self.description: Optional[str] = row.description
        self.input_schema: Any = row.input_schema
        self.annotations: Any = getattr(row, "annotations", None)
        #: Whether a call wrapper can be generated; None until checked.
        self.wrapper_ok: Optional[bool] = None
        self._fingerprint: Optional[str] = None
        self._advertised: dict[Optional[str], ProxiedTool] = {}
        self._param_headers: Optional[bool] = None

    @property
    def param_headers(self) -> bool:
        """Whether the schema mentions parameter headers, computed once."""
        if self._param_headers is None:
            self._param_headers = declares_param_headers(self.input_schema)
        return self._param_headers

    @property
    def fingerprint(self) -> str:
        """Digest of the stored schema, computed once."""
        if self._fingerprint is None:
            self._fingerprint = schema_fingerprint(self.input_schema)
        return self._fingerprint

    def advertised(self, justification_mode: Optional[str] = None) -> ProxiedTool:
        """Return the client-facing tool, with justification when required.

        Args:
            justification_mode: ``optional``, ``required`` or None.

        Returns:
            A shared tool. Callers must copy it before changing it.
        """
        tool = self._advertised.get(justification_mode)
        if tool is None:
            parameters = dereference_refs(self.input_schema)
            if justification_mode:
                parameters = apply_justification_to_schema(
                    parameters, justification_mode
                )
            tool = ProxiedTool(
                name=self.exposed_name,
                description=self.description or "",
                parameters=parameters,
                annotations=upstream_tool_annotations(self),
            )
            self._advertised[justification_mode] = tool
        return tool

    def describes(self, row: Any) -> bool:
        """Whether ``row`` still has the definition this entry was built from."""
        return bool(
            self.name == row.name
            and self.description == row.description
            and self.annotations == row.annotations
            and self.input_schema == row.input_schema
        )


def as_catalogue_tool(server: Any, tool: Any) -> CatalogueTool:
    """Return ``tool`` when it is already an entry, else describe the row."""
    return tool if isinstance(tool, CatalogueTool) else CatalogueTool(server, tool)


@dataclass(frozen=True, slots=True)
class _ServerInventory:
    """One server's tools at one inventory version, sorted by name."""

    server: CatalogueServer
    version: Optional[str]
    tools: tuple[CatalogueTool, ...]


@dataclass(frozen=True, slots=True)
class AccountCatalogue:
    """Everything an account's callers share, at one database version."""

    inventories: tuple[_ServerInventory, ...]
    configs_version: Optional[str]
    configs: tuple[CatalogueConfig, ...]
    #: Enabled tools after first-wins, in listing order.
    enabled: tuple[tuple[CatalogueServer, CatalogueTool], ...]

    @property
    def size(self) -> int:
        """Number of tool definitions held."""
        return sum(len(inventory.tools) for inventory in self.inventories)

    def matches(
        self,
        servers: Iterable[CatalogueServer],
        versions: dict[UUID, str],
        configs_version: Optional[str],
    ) -> bool:
        """Whether this copy still describes the given database state."""
        return self.configs_version == configs_version and [
            (inventory.server, inventory.version) for inventory in self.inventories
        ] == [(server, versions.get(server.id)) for server in servers]


def _enabled_tools(
    inventories: Iterable[_ServerInventory], configs: Iterable[CatalogueConfig]
) -> tuple[tuple[CatalogueServer, CatalogueTool], ...]:
    """Apply name ownership, name validity and account enablement.

    First-wins per exposed name (#1135): servers come own-first, each by
    created_at then id, so the oldest active server owns a name and newer
    servers' same-named tools are shadowed (not listed, not callable). A
    disabled owner still owns its name.
    """
    # Key enablement by the same upstream identity used at dispatch.
    enablement = {
        (config.upstream_name, config.mcp_server_id): config.is_enabled
        for config in configs
        if config.tool_source == "mcp"
    }
    enabled = []
    for server, tool, exposed_name in first_wins(
        (inventory.server, tool)
        for inventory in inventories
        for tool in inventory.tools
    ):
        if not is_valid_mcp_tool_name(exposed_name):
            logger.warning(
                "Skipping MCP tool %r from server %s: not a valid MCP tool name",
                exposed_name,
                server.name,
            )
        elif enablement.get((tool.name, server.id), True):
            enabled.append((server, tool))
    return tuple(enabled)


class CatalogueStore:
    """Process-local account catalogues, each verified on every read.

    Methods run in worker threads and use the caller's session.
    """

    def __init__(self, max_tools: int = MAX_CACHED_TOOLS) -> None:
        """Create an empty store holding at most ``max_tools`` definitions."""
        self._max_tools = max_tools
        self._lock = threading.Lock()
        self._accounts: OrderedDict[str, AccountCatalogue] = OrderedDict()
        self._building: dict[str, threading.Lock] = {}

    def clear(self) -> None:
        """Forget every account."""
        with self._lock:
            self._accounts.clear()

    def get(self, db: Session, account_id: str) -> AccountCatalogue:
        """Return the account's catalogue as of now.

        Three queries whatever the number of servers: visible servers,
        inventory versions and configuration version. A change adds one read of
        the servers' definitions, of the configuration rows, or of both. (An
        account hook that shares servers between accounts may add its own.)

        Args:
            db: Database session.
            account_id: Account whose tools are listed.

        Returns:
            A shared immutable catalogue.
        """
        key = str(account_id)
        # Versions are read before the rows they stand for. A write in between
        # stores newer rows under an older version, which the next read
        # rejects; the opposite order could keep an old row for good.
        servers = [
            CatalogueServer(**row._mapping)
            for row in crud_mcp_server.get_active_visible_routes(db, account_id=key)
        ]
        versions = crud_mcp_tool.get_inventory_versions(
            db, server_ids=[server.id for server in servers]
        )
        configs_version = crud_tool_configuration.get_version(db, account_id=key)
        with self._lock:
            current = self._accounts.get(key)
            if current and current.matches(servers, versions, configs_version):
                self._accounts.move_to_end(key)
                return current
            building = self._building.setdefault(key, threading.Lock())
        # One build per account at a time. Those who waited usually find the
        # version they read already built.
        with building:
            with self._lock:
                current = self._accounts.get(key)
            if current and current.matches(servers, versions, configs_version):
                return current
            built = self._build(db, key, current, servers, versions, configs_version)
            with self._lock:
                self._accounts[key] = built
                self._accounts.move_to_end(key)
                total = sum(item.size for item in self._accounts.values())
                while total > self._max_tools and len(self._accounts) > 1:
                    evicted, dropped = self._accounts.popitem(last=False)
                    self._building.pop(evicted, None)
                    total -= dropped.size
            return built

    @staticmethod
    def _build(
        db: Session,
        account_id: str,
        current: Optional[AccountCatalogue],
        servers: list[CatalogueServer],
        versions: dict[UUID, str],
        configs_version: Optional[str],
    ) -> AccountCatalogue:
        """Read what changed since ``current`` and keep everything else."""
        known = (
            {inventory.server.id: inventory for inventory in current.inventories}
            if current
            else {}
        )

        def kept(server: CatalogueServer) -> Optional[_ServerInventory]:
            inventory = known.get(server.id)
            if (
                inventory
                and inventory.server == server
                and inventory.version == versions.get(server.id)
            ):
                return inventory
            return None

        changed = [
            server.id
            for server in servers
            if server.id in versions and kept(server) is None
        ]
        rows: dict[UUID, list[Any]] = {}
        for row in crud_mcp_tool.get_definitions(db, server_ids=changed):
            rows.setdefault(row.mcp_server_id, []).append(row)
        inventories = []
        for server in servers:
            inventory = kept(server)
            if inventory is None:
                before = known.get(server.id)
                # A rescan rewrites every row. Keep the entries whose
                # definition did not change, with all they have computed.
                reusable = (
                    {tool.name: tool for tool in before.tools}
                    if before and before.server == server
                    else {}
                )
                tools = []
                for row in sorted(rows.get(server.id, ()), key=lambda r: r.name):
                    entry = reusable.get(row.name)
                    if entry is None or not entry.describes(row):
                        entry = CatalogueTool(server, row)
                    tools.append(entry)
                inventory = _ServerInventory(
                    server, versions.get(server.id), tuple(tools)
                )
            inventories.append(inventory)
        configs = (
            current.configs
            if current and current.configs_version == configs_version
            else tuple(
                CatalogueConfig(**row._mapping)
                for row in crud_tool_configuration.get_listing_rows(
                    db, account_id=account_id
                )
            )
        )
        return AccountCatalogue(
            inventories=tuple(inventories),
            configs_version=configs_version,
            configs=configs,
            enabled=_enabled_tools(inventories, configs),
        )


#: Shared by every MCP request of this process.
catalogue_store = CatalogueStore()

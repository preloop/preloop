"""Share database reads between many read-only policy evaluations.

A console page shows the outcome of thousands of tools. Each outcome must come
from the evaluator that enforces a live call, so the evaluator itself takes one
of these and asks it for a row before it asks the database. Nothing here
decides anything, and a recorded evaluation never uses it.
"""

from collections.abc import Callable, Hashable, Iterable
from typing import Any, TypeVar, cast
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import policy_reads, tool_registry

T = TypeVar("T")

#: Up to this many tools are read by name instead of by server.
SMALL_PAGE = 200


class PolicyReads:
    """Rows already read in this request, by what they were asked for."""

    def __init__(self) -> None:
        self._kept: dict[tuple[Hashable, ...], Any] = {}

    def keep(self, key: tuple[Hashable, ...], value: Any) -> None:
        """Store a row that a bulk query has already read."""
        self._kept[key] = value

    def once(self, key: tuple[Hashable, ...], read: Callable[[], T]) -> T:
        """Return the kept row, or read and keep it. Errors are not kept."""
        if key not in self._kept:
            self._kept[key] = read()
        return cast(T, self._kept[key])

    def registry_state(
        self, db: Session, account_id: UUID, server_id: UUID | None, tool_name: str
    ) -> str | None:
        """Read whether a tool was reviewed when it was first seen."""

        def read() -> str | None:
            entry = tool_registry.find(
                db,
                account_id=account_id,
                server_id=server_id,
                server_label=None,
                tool_name=tool_name,
            )
            return entry.state if entry else None

        return self.once(("registry", server_id, tool_name), read)

    def tool_rules(
        self, server_id: UUID, upstream_name: str
    ) -> tuple[models.ToolConfiguration | None, list[models.ToolAccessRule]]:
        """Return a bulk-read tool's configuration and all its saved rules."""
        config = self._kept.get(("config", server_id, upstream_name))
        if config is None:
            return None, []
        return config, self._kept.get(("all_rules", config.id), [])

    @classmethod
    def for_tools(
        cls, db: Session, account_id: UUID, routes: Iterable[tuple[UUID, str, str]]
    ) -> "PolicyReads":
        """Read the configuration, rules and registry state of many tools.

        Args:
            db: Database session, read only.
            account_id: Account that owns every returned row.
            routes: ``(server id, upstream name, exposed name)`` per discovered
                tool.

        Returns:
            Reads that answer for each route without another query.
        """
        reads = cls()
        wanted = list(routes)
        servers = {server for server, _, _ in wanted}
        names = {upstream for _, upstream, _ in wanted}
        configs, rules = policy_reads.configurations(
            db, account_id, servers, names if len(names) <= SMALL_PAGE else ()
        )
        states = policy_reads.registry_states(db, account_id, servers)
        for server, upstream, exposed in wanted:
            config = configs.get((server, upstream))
            reads.keep(("tool", server, upstream), True)
            reads.keep(("config", server, upstream), config)
            reads.keep(("registry", server, exposed), states.get((server, exposed)))
            if config is not None:
                saved = rules.get(config.id, [])
                reads.keep(("all_rules", config.id), saved)
                reads.keep(("rules", config.id), [r for r in saved if r.is_enabled])
        return reads


def read_once(
    reads: PolicyReads | None, key: tuple[Hashable, ...], read: Callable[[], T]
) -> T:
    """Read directly unless a bulk evaluation shares its rows."""
    return read() if reads is None else reads.once(key, read)

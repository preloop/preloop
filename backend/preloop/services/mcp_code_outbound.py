"""One reviewed operation's binding across gateway and proxy middleware."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from preloop.services.mcp_code_catalog import CodeEntry

if TYPE_CHECKING:
    from preloop.services.dynamic_fastmcp import GrantDispatchSnapshot


def _canonical(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(slots=True)
class WriteGuard:
    """Pin the approved payload and track the point of possible remote effects."""

    entry: CodeEntry
    arguments: str = field(repr=False)
    dispatched: bool = False
    closed: bool = False

    def matches_route(self, snapshot: "GrantDispatchSnapshot") -> bool:
        """Check the concrete sign-in, server and operation again at dispatch."""
        from preloop.services.mcp_code_preflight import identity_revision

        return (
            not self.closed
            and not self.dispatched
            and self.entry.name == snapshot.tool_name
            and self.entry.server_id == str(snapshot.client_config["server_id"])
            and self.entry.upstream == snapshot.upstream_name
            and self.entry.identity_revision == identity_revision(snapshot)
        )

    def matches(self, snapshot: "GrantDispatchSnapshot", args: dict[str, Any]) -> bool:
        """Compare JSON including nulls and scalar types after wrapper conversion."""
        return self.matches_route(snapshot) and _canonical(args) == self.arguments


current_write: ContextVar[WriteGuard | None] = ContextVar(
    "mcp_code_outbound_write", default=None
)


@contextmanager
def bind_write(entry: CodeEntry, args: dict[str, Any]) -> Iterator[WriteGuard]:
    """Bind one frozen write to its child task, including any inherited contexts."""
    if (
        current_write.get() is not None
        or entry.effect != "write"
        or not entry.server_id
        or not entry.identity_revision
        or entry.version_field == "justification"
    ):
        raise PermissionError
    # The gateway consumes justification before calling the external tool.
    outbound = {key: value for key, value in args.items() if key != "justification"}
    guard = WriteGuard(entry, _canonical(outbound))
    token = current_write.set(guard)
    try:
        yield guard
    finally:
        guard.closed = True
        current_write.reset(token)

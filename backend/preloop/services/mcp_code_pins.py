"""Restrict one gateway invocation to a reviewed flow version."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from preloop.services.dynamic_mcp_server import UserContext
    from preloop.services.mcp_code_catalog import CodeEntry
    from preloop.services.mcp_code_contract import CodeExecute
    from preloop.services.mcp_code_flows import CodeFlowSnapshot

_active: ContextVar[CodeFlowSnapshot | None] = ContextVar("code_flow", default=None)


@contextmanager
def run_pinned(snapshot: CodeFlowSnapshot) -> Iterator[None]:
    """Isolate mutable JSON data and revalidate it before launch."""
    from preloop.services.mcp_code_flows import CodeFlowSnapshot

    copy = CodeFlowSnapshot.model_validate(snapshot.model_dump())
    token = _active.set(copy)
    try:
        yield
    finally:
        _active.reset(token)


def inputs() -> dict[str, object]:
    """Only trusted, validated flow inputs enter the disposable worker."""
    snapshot = _active.get()
    return dict(snapshot.inputs) if snapshot else {}


def bindings(
    caller: UserContext, request: CodeExecute, limits: dict[str, int]
) -> tuple[str, ...]:
    """Refuse caller, source or budget drift before starting a worker."""
    snapshot = _active.get()
    if snapshot is None:
        return ()
    if (
        str(snapshot.owner_id) != caller.user_id
        or not request.request_id
        or caller.flow_execution_id != request.request_id
        or snapshot.source != request.source
        or snapshot.mode != request.mode
        or snapshot.limits != limits
    ):
        raise PermissionError
    return tuple(snapshot.schemas)


def verify(entry: CodeEntry | None) -> None:
    """Check every binding at launch and again at each child dispatch."""
    snapshot = _active.get()
    if snapshot is not None and (
        entry is None
        or entry.id not in snapshot.schemas
        or entry.schema_digest != snapshot.schemas[entry.id]
        or entry.public_name != snapshot.tools[entry.id]
        or entry.server_id != snapshot.servers[entry.id]
        or entry.effect != snapshot.effects[entry.id]
    ):
        raise PermissionError

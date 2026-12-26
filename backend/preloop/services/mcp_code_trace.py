"""Durable, payload-free receipts for read-only MCP Code Mode."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import mcp_code_execution as storage
from preloop.services.db_executor import run_db_async
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_code_catalog import CodeEntry

T = TypeVar("T")
_ERRORS = {
    "invalid_input",
    "unavailable",
    "denied",
    "limit_exceeded",
    "timeout",
    "cancelled",
    "tool_failed",
}


class TraceUnavailableError(Exception):
    """Stop the worker if a durable transition cannot be confirmed."""


class TraceCancelledError(Exception):
    """Cancellation won the lock before this claim."""


class ChildReceipt(BaseModel):
    """Gateway-assigned operation metadata only."""

    id: str
    sequence: int
    tool_id: str | None
    tool_name: str | None
    server_id: str | None
    started_at: datetime
    state: str = "dispatched"
    policy: str = "pending"
    error: str | None = None
    latency_ms: int | None = None
    audit_id: str | None = None
    approval_id: str | None = None
    cost: float | None = None


class ExecutionStatus(BaseModel):
    """Public projection intentionally omits caller and session identifiers."""

    model_config = ConfigDict(from_attributes=True)
    execution_id: UUID = Field(validation_alias="id")
    mode: str
    source_digest: str
    limits: dict[str, int]
    usage: dict[str, int]
    state: str
    error: str | None
    cancel_requested: bool
    started_at: datetime
    finished_at: datetime | None
    children: list[ChildReceipt]


def _identity(caller: UserContext) -> dict[str, str | None]:
    fields = (
        "user_id",
        "api_key_id",
        "managed_agent_id",
        "oauth_client_id",
        "runtime_principal_type",
        "runtime_principal_id",
        "runtime_session_id",
        "flow_execution_id",
        "requester_session_digest",
        "tool_set_slug",
    )
    return {
        name: str(value) if (value := getattr(caller, name)) else None
        for name in fields
    }


def _authorized(owner: dict[str, str | None], caller: UserContext) -> bool:
    current = _identity(caller)
    if current["user_id"] != owner["user_id"]:
        return False
    # A human owner can review their own calls from the console. Machine
    # credentials never acquire that broader authority via a shared owner.
    if not current["api_key_id"] and not current["oauth_client_id"]:
        return bool(current["user_id"] and not current["managed_agent_id"])
    return all(
        current[k] == owner[k]
        for k in current
        if k not in {"requester_session_digest", "tool_set_slug"}
    )


def _error(code: str | None) -> str | None:
    return code if code is None or code in _ERRORS else "tool_failed"


async def _run(operation: Callable[[Session], T]) -> T:
    try:
        return await run_db_async(operation)
    except (SQLAlchemyError, OSError):
        raise TraceUnavailableError from None


def _complete(row: models.MCPCodeExecution, error: str | None) -> str:
    row.finished_at = datetime.now(UTC)
    row.error = "cancelled" if row.cancel_requested else _error(error)
    states = {c["state"] for c in row.children}
    if "dispatched" in states:
        row.children = [
            {**c, "state": "unknown", "policy": "unknown"}
            if c["state"] == "dispatched"
            else c
            for c in row.children
        ]
        row.state = "unknown"
        row.error = row.error or "unavailable"
    elif row.error == "cancelled":
        row.state = "cancelled"
    elif row.error:
        row.state = "partial" if "completed" in states else "failed"
    else:
        row.state = "completed"
    return row.state


@dataclass(frozen=True)
class Trace:
    """An in-process execution handle. The public ID conveys no authority."""

    account_id: UUID
    execution_id: str

    async def _change(self, operation: Callable[[models.MCPCodeExecution], T]) -> T:
        def update(db: Session) -> T:
            row = storage.get(
                db,
                account_id=self.account_id,
                execution_id=UUID(self.execution_id),
                lock=True,
            )
            if row is None or row.state != "running":
                raise TraceUnavailableError
            result = operation(row)
            storage.save(db)
            return result

        return await _run(update)

    async def cancelled(self) -> bool:
        """Check cancellation using a fresh transaction."""

        def read(db: Session) -> bool:
            row = storage.get(
                db, account_id=self.account_id, execution_id=UUID(self.execution_id)
            )
            if row is None:
                raise TraceUnavailableError
            return row.cancel_requested or row.state != "running"

        return await _run(read)

    async def claim(self, entry: CodeEntry | None) -> str:
        """Commit a dispatch reservation before handing control to the tool."""

        def reserve(row: models.MCPCodeExecution) -> str:
            if row.cancel_requested:
                raise TraceCancelledError
            receipt = ChildReceipt(
                id=str(uuid4()),
                sequence=len(row.children) + 1,
                tool_id=entry.id if entry else None,
                tool_name=entry.public_name if entry else None,
                server_id=entry.server_id if entry else None,
                started_at=datetime.now(UTC),
            )
            row.children = [*row.children, receipt.model_dump(mode="json")]
            row.usage = {"calls": len(row.children)}
            return receipt.id

        return await self._change(reserve)

    async def record(
        self,
        child_id: str,
        error: str | None = None,
        *,
        audit_id: str | None = None,
        approval_id: str | None = None,
        cost: float | None = None,
    ) -> None:
        """Preserve outcomes even if cancellation arrived mid-call."""

        def receipt(row: models.MCPCodeExecution) -> None:
            children = list(row.children)
            for i, item in enumerate(children):
                if item["id"] == child_id and item["state"] == "dispatched":
                    child = ChildReceipt.model_validate(item)
                    child.error = _error(error)
                    child.latency_ms = max(
                        0,
                        int(
                            (datetime.now(UTC) - child.started_at).total_seconds()
                            * 1000
                        ),
                    )
                    child.state = (
                        "denied"
                        if error == "denied"
                        else ("failed" if error else "completed")
                    )
                    child.policy = (
                        "denied"
                        if error == "denied"
                        else ("unknown" if error else "allowed")
                    )
                    child.audit_id = audit_id
                    child.approval_id = approval_id
                    child.cost = cost
                    children[i] = child.model_dump(mode="json")
                    row.children = children
                    return
            raise TraceUnavailableError

        await self._change(receipt)

    async def finish(self, error: str | None, usage: dict[str, int]) -> str:
        """Seal a trace exactly once, respecting an earlier cancellation."""

        def close(row: models.MCPCodeExecution) -> str:
            row.usage = {**usage, "calls": len(row.children)}
            return _complete(row, error)

        return await self._change(close)


async def begin(
    caller: UserContext,
    source: str,
    limits: dict[str, int],
    request_id: str | None = None,
) -> Trace:
    """Persist only a digest of source before launching the worker."""
    if not caller.user_id and not (caller.api_key_id and caller.managed_agent_id):
        raise TraceUnavailableError
    try:
        execution_id = uuid4()
        if request_id:
            try:
                requested = UUID(request_id)
            except ValueError:
                requested = None
            if requested and requested.version == 4:
                execution_id = requested
        trace = Trace(UUID(str(caller.account_id)), str(execution_id))
    except ValueError:
        raise TraceUnavailableError from None
    row = models.MCPCodeExecution(
        id=UUID(trace.execution_id),
        account_id=trace.account_id,
        identity=_identity(caller),
        source_digest=sha256(source.encode()).hexdigest(),
        mode="read",
        state="running",
        started_at=datetime.now(UTC),
        limits=limits,
        usage={"calls": 0},
        cancel_requested=False,
        children=[],
    )
    await _run(lambda db: storage.create(db, row))
    return trace


async def status(
    caller: UserContext, execution_id: UUID, *, cancel: bool = False
) -> ExecutionStatus | None:
    """Control is independent of admission so the kill switch leaves it usable."""

    def inspect(db: Session) -> ExecutionStatus | None:
        row = storage.get(
            db,
            account_id=UUID(str(caller.account_id)),
            execution_id=execution_id,
            lock=True,
        )
        if row is None or not _authorized(row.identity, caller):
            return None
        if row.state == "running":
            # A gateway crash can leave no worker to seal the row. The read
            # sandbox has a 15-second deadline. Allow extra time for teardown.
            started = row.started_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=UTC)
            if datetime.now(UTC) - started > timedelta(minutes=2):
                _complete(row, "unavailable")
            elif cancel:
                row.cancel_requested = True
        result = ExecutionStatus.model_validate(row)
        storage.save(db)
        return result

    return await _run(inspect)

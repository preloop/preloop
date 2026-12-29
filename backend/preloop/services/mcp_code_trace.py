"""Durable Code Mode receipts and single-use, ordered write approvals."""

import json

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import mcp_code_execution as storage
from preloop.services.db_executor import run_db_async
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_code_catalog import CodeEntry
from preloop.services.mcp_code_policy import CodePolicy

if TYPE_CHECKING:
    from preloop.services.mcp_code_changes import FrozenCall

T = TypeVar("T")
_ERRORS = {
    "expired",
    "invalid_input",
    "interactive_required",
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


class TraceConflictError(Exception):
    """The request or decision conflicts with the durable record."""


class TraceExpiredError(Exception):
    """The window for dispatch closed."""


class Approval(BaseModel):
    """Human-only review projection."""

    digest: str
    actor: str
    expires_at: datetime
    state: str
    calls: list[dict[str, Any]]


class _Review(Approval):
    """Encrypted record with canonical calls including the upstream binding."""

    frozen: list[str]
    dispatch_deadline: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None


_REVIEWS = TypeAdapter(list[_Review])


def _reviews(row: models.MCPCodeExecution) -> list[_Review]:
    return _REVIEWS.validate_json(row.reviews) if row.reviews else []


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ChildReceipt(BaseModel):
    """Gateway-assigned operation metadata only."""

    id: str
    sequence: int
    schema_digest: str | None = None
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
    preview: dict[str, Any] | None = None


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
    approval: Approval | None = None
    policy_reason: str | None = None


def _identity(caller: UserContext) -> dict[str, str | None]:
    fields = (
        "user_id",
        "api_key_id",
        "managed_agent_id",
        "oauth_client_id",
        "oauth_token_id",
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


def _human(caller: UserContext) -> bool:
    return bool(
        caller.user_id
        and not any(
            (
                caller.api_key_id,
                caller.oauth_client_id,
                caller.oauth_token_id,
                caller.managed_agent_id,
                caller.runtime_principal_id,
                caller.runtime_session_id,
                caller.flow_execution_id,
                caller.builtin_agent,
            )
        )
    )


def _policy_changed(row: models.MCPCodeExecution) -> bool:
    """An unbound, pre-migration trace is safe only under the legacy policy."""
    if row.policy_reason == "policy_changed":
        return True
    current = CodePolicy(str(row.account_id))
    if row.policy_id is None:
        return current.strict or current.reason is not None
    return current.policy_id != row.policy_id


def _project(
    row: models.MCPCodeExecution, caller: UserContext, *, duplicate: bool = False
) -> ExecutionStatus:
    # Duplicate execute responses go to the model even for a human JWT.
    human = not duplicate and _human(caller)
    changed = _policy_changed(row)
    if not human and (changed or row.model_withheld):
        return ExecutionStatus.model_validate(
            {
                "id": row.id,
                "state": "withheld",
                "mode": "withheld",
                "source_digest": "",
                "limits": {},
                "usage": {},
                "children": [],
                "error": None,
                "cancel_requested": False,
                "started_at": datetime.fromtimestamp(0, UTC),
                "finished_at": None,
            }
        )
    result = ExecutionStatus.model_validate(row)
    if human and not changed and row.reviews:
        reviews = _reviews(row)
        result.approval = Approval.model_validate(reviews[-1].model_dump())
        previews = {review.digest: iter(review.calls) for review in reviews}
        for child in result.children:
            if child.approval_id in previews:
                child.preview = next(previews[child.approval_id], None)
    return result


def _receipt_identity(identity: dict[str, str | None]) -> dict[str, str | None]:
    """Permit receipt recovery after OAuth rotation, never live dispatch."""
    if (
        identity.get("user_id")
        and identity.get("oauth_client_id")
        and identity.get("oauth_token_id")
        and not identity.get("api_key_id")
    ):
        return {
            key: value
            for key, value in identity.items()
            if key not in {"oauth_token_id", "requester_session_digest"}
        }
    return identity


def _authorized(owner: dict[str, str | None], caller: UserContext) -> bool:
    current = _identity(caller)
    if current["user_id"] != owner["user_id"]:
        return False
    # A human owner can review their own calls from the console. Machine
    # credentials never acquire that broader authority via a shared owner.
    if _human(caller):
        return True

    def principal(data: dict[str, str | None]) -> dict[str, str | None]:
        return {
            k: v
            for k, v in _receipt_identity(data).items()
            if v is not None and k not in {"requester_session_digest", "tool_set_slug"}
        }

    return principal(current) == principal(owner)


def _error(code: str | None) -> str | None:
    return code if code is None or code in _ERRORS else "tool_failed"


async def _run(operation: Callable[[Session], T]) -> T:
    try:
        return await run_db_async(operation)
    except (SQLAlchemyError, OSError, ValueError):
        raise TraceUnavailableError from None


def _complete(row: models.MCPCodeExecution, error: str | None) -> str:
    row.finished_at = datetime.now(UTC)
    row.error = "cancelled" if row.cancel_requested else _error(error)
    states = {c["state"] for c in row.children}
    if "planned" in states:
        row.error = row.error or "unavailable"
        row.children = [
            {**c, "state": "skipped", "error": row.error}
            if c["state"] == "planned"
            else c
            for c in row.children
        ]
        reviews = _reviews(row)
        if reviews[-1].state == "pending":
            reviews[-1].state = "expired" if row.error == "expired" else "cancelled"
            row.reviews = _REVIEWS.dump_json(reviews).decode()
    if "dispatched" in states or "unknown" in states:
        row.children = [
            {**c, "state": "unknown", "policy": "unknown"}
            if c["state"] == "dispatched"
            else c
            for c in row.children
        ]
        row.state = "unknown"
        row.error = row.error or "unavailable"
    elif row.error == "expired":
        row.state = "expired"
    elif row.error == "cancelled":
        row.state = "cancelled"
    elif row.error:
        row.state = "partial" if "completed" in states else "failed"
    else:
        row.state = "completed"
    return row.state


_ACTIVE = {"queued", "running", "awaiting_approval"}


def _deadline(row: models.MCPCodeExecution) -> datetime:
    started = row.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return started + timedelta(seconds=120 if row.mode == "read" else 100)


def _recover(row: models.MCPCodeExecution) -> None:
    """Never infer success or replay a lost worker from its persisted plan."""
    if row.state not in _ACTIVE:
        return
    if _policy_changed(row):
        row.model_withheld = True
        row.policy_reason = "policy_changed"
        # Preserve the receipt of a call already in flight. A pending review,
        # including one just approved, can be sealed without claiming any work.
        if any(c["state"] == "planned" for c in row.children) and not any(
            c["state"] == "dispatched" for c in row.children
        ):
            _complete(row, "denied")
            return
    now = datetime.now(UTC)
    if now >= _deadline(row) or (
        row.state == "awaiting_approval" and now >= _reviews(row)[-1].expires_at
    ):
        _complete(row, "expired" if row.mode != "read" else "unavailable")


def _ready(row: models.MCPCodeExecution, *, read: bool = False) -> None:
    if row.cancel_requested:
        raise TraceCancelledError
    allowed = {"completed", "planned"}
    if read and row.mode == "read":
        dispatched = sum(c["state"] == "dispatched" for c in row.children)
        if dispatched >= row.limits.get("parallel", 1) or (
            "calls" in row.limits and len(row.children) >= row.limits["calls"]
        ):
            raise TraceConflictError
        allowed.add("dispatched")
    if row.state != "running" or any(c["state"] not in allowed for c in row.children):
        raise TraceConflictError


@dataclass(frozen=True)
class Trace:
    """An in-process execution handle. The public ID conveys no authority."""

    account_id: UUID
    execution_id: str
    duplicate: ExecutionStatus | None = None

    async def _change(
        self,
        operation: Callable[[Session, models.MCPCodeExecution], T],
        *,
        closing: bool = False,
        recording: bool = False,
    ) -> T:
        def update(db: Session) -> T:
            row = storage.get(
                db,
                account_id=self.account_id,
                execution_id=UUID(self.execution_id),
                lock=True,
            )
            if row is None or self.duplicate is not None:
                raise TraceUnavailableError
            _recover(row)
            if row.policy_reason == "policy_changed" and not (closing or recording):
                storage.save(db)
                raise TraceConflictError
            if row.state not in _ACTIVE and not (closing and row.mode != "read"):
                storage.save(db)
                if row.state == "expired":
                    raise TraceExpiredError
                if row.cancel_requested:
                    raise TraceCancelledError
                raise TraceUnavailableError
            result = operation(db, row)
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
            return row.cancel_requested or row.state not in _ACTIVE

        return await _run(read)

    async def claim(self, entry: CodeEntry | None) -> str:
        """Commit a dispatch reservation before handing control to the tool."""

        def reserve(_db: Session, row: models.MCPCodeExecution) -> str:
            _ready(row, read=entry is not None and entry.effect == "read")
            if any(c["state"] == "planned" for c in row.children):
                raise TraceConflictError
            receipt = ChildReceipt(
                id=str(uuid4()),
                sequence=len(row.children) + 1,
                schema_digest=entry.schema_digest if entry else None,
                tool_id=entry.id if entry else None,
                tool_name=entry.public_name if entry else None,
                server_id=entry.server_id if entry else None,
                started_at=datetime.now(UTC),
            )
            row.children = [*row.children, receipt.model_dump(mode="json")]
            row.usage = {"calls": len(row.children)}
            return receipt.id

        return await self._change(reserve)

    async def propose(self, calls: list["FrozenCall"], *, ttl_seconds: int = 60) -> str:
        """Freeze ordered calls and reserve their child IDs before review."""

        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services.sensitive_data import placeholders

        caller = get_current_user_context()

        def hold(db: Session, row: models.MCPCodeExecution) -> str:
            _ready(row)
            if (
                not calls
                or row.mode not in {"interactive", "plan"}
                or len(row.children) + len(calls) > min(32, row.limits.get("calls", 32))
                or (row.mode == "interactive" and len(calls) != 1)
                or (row.mode == "plan" and row.reviews)
                or any(c["state"] == "planned" for c in row.children)
                or not 0 < ttl_seconds <= 60
            ):
                raise TraceConflictError
            now = datetime.now(UTC)
            dispatch_deadline = _deadline(row)
            expiry = min(dispatch_deadline, now + timedelta(seconds=ttl_seconds))
            frozen = [_canonical(call.model_dump(mode="json")) for call in calls]
            children = [
                ChildReceipt(
                    id=str(uuid4()),
                    sequence=len(row.children) + i + 1,
                    schema_digest=call.schema_digest,
                    tool_id=call.id,
                    tool_name=call.name,
                    server_id=call.server_id,
                    started_at=now,
                    state="planned",
                )
                for i, call in enumerate(calls)
            ]
            digest = sha256(
                _canonical(
                    [
                        str(row.account_id),
                        str(row.id),
                        row.identity,
                        row.source_digest,
                        row.policy_id,
                        row.mode,
                        row.limits,
                        expiry.isoformat(),
                        dispatch_deadline.isoformat(),
                        [child.id for child in children],
                        frozen,
                    ]
                ).encode()
            ).hexdigest()
            private = [call.arguments for call in calls if call.restorations]
            if private:
                placeholders.reserve(
                    db,
                    caller,
                    row.account_id,
                    private,
                    "code:" + digest,
                    expiry.timestamp(),
                )
            review = _Review(
                digest=digest,
                expires_at=expiry,
                dispatch_deadline=dispatch_deadline,
                state="pending",
                frozen=frozen,
                actor=row.identity["managed_agent_id"] or row.identity["user_id"] or "",
                calls=[call.preview() for call in calls],
            )
            row.reviews = _REVIEWS.dump_json([*_reviews(row), review]).decode()
            row.children = [
                *row.children,
                *(
                    {**child.model_dump(mode="json"), "approval_id": digest}
                    for child in children
                ),
            ]
            row.usage = {"calls": len(row.children)}
            row.state = "awaiting_approval"
            return digest

        return await self._change(hold)

    async def decision(self) -> str:
        """Poll only the current hold. No transaction spans a wait."""

        def poll(db: Session) -> str:
            row = storage.get(
                db,
                account_id=self.account_id,
                execution_id=UUID(self.execution_id),
                lock=True,
            )
            if row is None or not row.reviews:
                raise TraceUnavailableError
            if _policy_changed(row):
                _recover(row)
                storage.save(db)
                return "denied"
            if row.cancel_requested:
                return "cancelled"
            review = _reviews(row)[-1]
            now = datetime.now(UTC)
            if now >= _deadline(row) or (
                review.state == "pending" and now >= review.expires_at
            ):
                return "expired"
            return review.state

        return await _run(poll)

    async def claim_write(self, call: "FrozenCall", *, index: int, digest: str) -> str:
        """Commit exactly one approved reservation before network dispatch."""

        def reserve(_db: Session, row: models.MCPCodeExecution) -> str:
            _ready(row)
            reviews = _reviews(row)
            if not reviews:
                raise TraceConflictError
            review = reviews[-1]
            offset = len(row.children) - len(review.frozen) + index
            if (
                review.state != "approved"
                or review.decided_at is None
                or review.decided_at >= review.expires_at
                or review.digest != digest
                or not 0 <= index < len(review.frozen)
                or review.frozen[index] != _canonical(call.model_dump(mode="json"))
                or any(c["state"] != "completed" for c in row.children[:offset])
                or row.children[offset]["state"] != "planned"
                or row.children[offset]["approval_id"] != digest
            ):
                raise TraceConflictError
            # Older reviews bound only the decision expiry. Do not extend
            # their authority past the original signed window.
            if datetime.now(UTC) >= min(
                _deadline(row), review.dispatch_deadline or review.expires_at
            ):
                raise TraceExpiredError
            children = list(row.children)
            children[offset] = {
                **children[offset],
                "state": "dispatched",
                "started_at": datetime.now(UTC).isoformat(),
                "policy": "approved",
            }
            row.children = children
            return str(children[offset]["id"])

        return await self._change(reserve)

    async def record(
        self,
        child_id: str,
        error: str | None = None,
        *,
        audit_id: str | None = None,
        approval_id: str | None = None,
        cost: float | None = None,
        uncertain: bool = False,
    ) -> None:
        """Preserve outcomes even if cancellation arrived mid-call."""

        def receipt(_db: Session, row: models.MCPCodeExecution) -> None:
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
                    if uncertain:
                        child.state = "unknown"
                        child.error = child.error or "unavailable"
                    child.approval_id = child.approval_id or approval_id
                    child.cost = cost
                    children[i] = child.model_dump(mode="json")
                    row.children = children
                    return
            raise TraceUnavailableError

        await self._change(receipt, recording=True)

    async def finish(
        self,
        error: str | None,
        usage: dict[str, int],
        *,
        policy_reason: str | None = None,
        model_allowed: bool = True,
    ) -> str:
        """Seal a trace exactly once, respecting an earlier cancellation."""

        def close(_db: Session, row: models.MCPCodeExecution) -> str:
            if not model_allowed:
                row.model_withheld = True
            if row.state not in _ACTIVE:
                # A concurrent status/decision can seal an expired, denied or cancelled hold.
                return row.state
            if row.policy_reason != "policy_changed":
                row.policy_reason = policy_reason
                row.model_withheld = not model_allowed
            row.usage = {**usage, "calls": len(row.children)}
            return _complete(row, error)

        return await self._change(close, closing=True)


async def begin(
    caller: UserContext,
    source: str,
    limits: dict[str, int],
    request_id: str | None = None,
    *,
    mode: str = "read",
    policy_id: str | None = None,
    withhold: bool = False,
) -> Trace:
    """Persist only a digest of source before launching the worker."""
    if not caller.user_id and not (caller.api_key_id and caller.managed_agent_id):
        raise TraceUnavailableError
    try:
        requested = UUID(request_id) if request_id else None
    except ValueError:
        requested = None
    if requested is None or requested.version != 4:
        if mode != "read":
            raise TraceConflictError
        requested = uuid4()
    if mode not in {"read", "interactive", "plan"}:
        raise TraceConflictError
    try:
        trace = Trace(UUID(str(caller.account_id)), str(requested))
    except ValueError:
        raise TraceUnavailableError from None
    row = models.MCPCodeExecution(
        id=UUID(trace.execution_id),
        account_id=trace.account_id,
        identity=_identity(caller),
        source_digest=sha256(source.encode()).hexdigest(),
        mode=mode,
        policy_id=policy_id,
        model_withheld=withhold,
        state="queued",
        started_at=datetime.now(UTC),
        limits=limits,
        usage={"calls": 0},
        cancel_requested=False,
        children=[],
    )

    def admit(db: Session) -> Trace:
        created = storage.create(db, row)
        saved = storage.get(
            db,
            account_id=trace.account_id,
            execution_id=UUID(trace.execution_id),
            lock=True,
        )
        if saved is None or (
            not created
            and (
                _receipt_identity(saved.identity)
                != _receipt_identity(_identity(caller))
                or saved.mode != mode
                or saved.source_digest != sha256(source.encode()).hexdigest()
                or saved.limits != limits
            )
        ):
            raise TraceConflictError
        if not created:
            _recover(saved)
            duplicate = _project(saved, caller, duplicate=True)
            storage.save(db)
            return Trace(trace.account_id, trace.execution_id, duplicate)
        if saved.state != "queued" or saved.cancel_requested:
            raise TraceCancelledError
        saved.state = "running"
        storage.save(db)
        return trace

    return await _run(admit)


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
        _recover(row)
        if cancel and row.state in _ACTIVE:
            row.cancel_requested = True
            if row.state in {"queued", "awaiting_approval"}:
                _complete(row, "cancelled")
        result = _project(row, caller)
        storage.save(db)
        return result

    return await _run(inspect)


async def decide(
    caller: UserContext, execution_id: UUID, digest: str, approved: bool
) -> ExecutionStatus | None:
    """Accept one decision from the authenticated human owner for this hold."""
    if not _human(caller):
        return None

    def apply(db: Session) -> ExecutionStatus | None:
        row = storage.get(
            db,
            account_id=UUID(str(caller.account_id)),
            execution_id=execution_id,
            lock=True,
        )
        if row is None or not _authorized(row.identity, caller):
            return None
        _recover(row)
        reviews = _reviews(row)
        if (
            row.state != "awaiting_approval"
            or row.cancel_requested
            or not reviews
            or reviews[-1].digest != digest
            or reviews[-1].state != "pending"
        ):
            storage.save(db)
            raise TraceConflictError
        review = reviews[-1]
        decided_at = datetime.now(UTC)
        if decided_at >= min(review.expires_at, _deadline(row)):
            _complete(row, "expired")
            storage.save(db)
            raise TraceConflictError
        review.state = "approved" if approved else "denied"
        review.decided_at = decided_at
        review.decided_by = caller.user_id
        row.reviews = _REVIEWS.dump_json(reviews).decode()
        row.state = "running"
        if not approved:
            row.children = [
                {**child, "state": "denied", "policy": "denied", "error": "denied"}
                if child["state"] == "planned"
                else child
                for child in row.children
            ]
            _complete(row, "denied")
        result = _project(row, caller)
        storage.save(db)
        return result

    return await _run(apply)

"""One live mutation workflow. Only the gateway can authorize and dispatch."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import BaseModel

from preloop.services.mcp_code_catalog import CodeEntry
from preloop.services.mcp_code_worker import CodeWorkerError
from preloop.utils.redaction import redact_dict
from preloop.utils.reserved_arguments import argument_name_error
from preloop.utils.secret_scrubbing import scrub_secrets

if TYPE_CHECKING:
    from preloop.services.mcp_code_trace import Trace
    from preloop.services.mcp_code_policy import CodePolicy

Resolve = Callable[[str, dict[str, Any]], Awaitable[tuple[CodeEntry, str | None]]]
Dispatch = Callable[[CodeEntry, dict[str, Any], str], Awaitable[object]]
_REVIEW_SECONDS = 60


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class FrozenCall(BaseModel, frozen=True, extra="forbid"):
    """Concrete gateway route and detached JSON input covered by one decision."""

    id: str
    name: str
    server: str
    server_id: str
    effect: Literal["write"] = "write"
    upstream: str
    arguments: dict[str, Any]
    version_field: str
    schema_digest: str
    identity_revision: str | None = None
    restorations: tuple[str, ...] = ()

    @classmethod
    def from_entry(
        cls, entry: CodeEntry, arguments: dict[str, Any], version_field: str = "version"
    ) -> FrozenCall:
        """Freeze only writes with a concrete upstream concurrency condition."""
        if entry.effect != "write" or not entry.server_id or not entry.upstream:
            raise PermissionError
        UUID(entry.server_id)
        version = arguments.get(version_field)
        if not version_field or not (
            type(version) is int
            or (isinstance(version, str) and version.strip() not in ("", "*"))
        ):
            raise CodeWorkerError("invalid_call")
        encoded = _canonical(arguments)
        if (
            argument_name_error(arguments)
            or redact_dict(arguments) != arguments
            or scrub_secrets(encoded) != encoded
        ):
            raise PermissionError
        schema = [entry.name, entry.tool.parameters, entry.tool.output_schema]
        return cls(
            id=entry.id,
            name=entry.public_name,
            server=entry.server,
            server_id=entry.server_id,
            upstream=entry.upstream,
            identity_revision=entry.identity_revision,
            restorations=entry.restorations,
            arguments=json.loads(encoded),
            version_field=version_field,
            schema_digest=sha256(_canonical(schema).encode()).hexdigest(),
        )

    def preview(self) -> dict[str, Any]:
        """Return the reviewable inputs without internal routing metadata."""
        preview = self.model_dump(
            exclude={"schema_digest", "upstream", "identity_revision", "restorations"}
        ) | {"arguments": redact_dict(self.arguments)}
        if self.restorations:
            preview["restore_before_sending"] = list(self.restorations)
        return preview


class Changes:
    """Serialize a single worker's calls, including the entire approval hold.

    Resolve checks current policy, identity, access, schema and configuration. Dispatch
    uses normal gateway middleware and raises PermissionError only for a
    confirmed refusal before dispatch. All ambiguous write failures stop here.
    """

    def __init__(
        self,
        trace: Trace,
        mode: str,
        resolve: Resolve,
        dispatch: Dispatch,
        max_calls: int = 32,
        policy: CodePolicy | None = None,
    ) -> None:
        if mode not in {"interactive", "plan"}:
            raise PermissionError
        self._trace = trace
        self._mode = mode
        self._resolve = resolve
        self._dispatch = dispatch
        self._limit = max_calls
        self._policy = policy
        self.calls = 0
        self._server: str | None = None
        self._plan: list[FrozenCall] = []
        self._closed = False
        self._lock = asyncio.Lock()

    async def call(self, tool_id: str, args: dict[str, Any]) -> object:
        """Return only real read or individually approved write results."""
        return await self._operation(tool_id, args, proposal=False)

    async def propose(self, tool_id: str, args: dict[str, Any]) -> None:
        """Append a plan row. Never synthesize a write result."""
        await self._operation(tool_id, args, proposal=True)

    async def _operation(
        self, tool_id: str, args: dict[str, Any], *, proposal: bool
    ) -> object:
        async with self._lock:
            if self._closed:
                raise PermissionError
            # Any exception or cancellation permanently closes this continuation.
            self._closed = True
            if self.calls >= self._limit:
                raise CodeWorkerError("call_limit")
            self.calls += 1
            entry, field = await self._resolve(tool_id, args)
            if entry.id != tool_id or not entry.server_id:
                raise PermissionError
            if self._server is None:
                self._server = entry.server_id
            if self._server != entry.server_id and not (
                self._policy and self._policy.strict
            ):
                raise PermissionError
            if entry.effect == "read" and not proposal:
                child = await self._trace.claim(entry)
                result = await self._send(entry, args, child)
            elif entry.effect == "write" and field:
                if self._mode == "plan" and not proposal:
                    raise CodeWorkerError("interactive_required")
                if proposal and self._mode != "plan":
                    raise CodeWorkerError("invalid_call")
                call = FrozenCall.from_entry(entry, args, field)
                if proposal:
                    self._plan.append(call)
                    result = None
                else:
                    result = await self._review([call])
            else:
                raise PermissionError
            self._closed = False
            return result

    async def apply(self) -> None:
        """Seal the worker after successful completion and apply a plan once."""
        async with self._lock:
            if self._closed:
                raise PermissionError
            self._closed = True
            if self._plan:
                await self._review(self._plan)

    async def _review(self, calls: list[FrozenCall]) -> object:
        from preloop.services import mcp_code_trace as traces

        # A later read can change which destinations may see earlier proposals.
        if self._policy and self._policy.strict:
            self._policy.check_batch([await self._revalidate(call) for call in calls])
        digest = await self._trace.propose(calls, ttl_seconds=_REVIEW_SECONDS)
        # The locked decision timestamp determines timeliness. A final poll
        # can land after the review window within the gateway's workflow limit.
        while (decision := await self._trace.decision()) == "pending":
            await asyncio.sleep(0.5)
        if decision == "cancelled":
            raise traces.TraceCancelledError
        if decision == "expired":
            raise CodeWorkerError("expired")
        if decision != "approved":
            raise PermissionError

        from preloop.services.sensitive_data.placeholders import approved_code_review

        token = approved_code_review.set("code:" + digest)
        try:
            return await self._apply_review(calls, digest)
        finally:
            approved_code_review.reset(token)

    async def _apply_review(self, calls: list[FrozenCall], digest: str) -> object:
        from preloop.services import mcp_code_trace as traces

        # A known denial anywhere blocks the whole batch. Never reuse
        # preflight results for dispatch because permissions can still change.
        if len(calls) > 1:
            checked = [await self._revalidate(call) for call in calls]
            if self._policy:
                self._policy.check_batch(checked)

        result = None
        for index, call in enumerate(calls):
            entry, args = await self._revalidate(call)
            try:
                child = await self._trace.claim_write(call, index=index, digest=digest)
            except traces.TraceConflictError:
                raise PermissionError from None
            except traces.TraceExpiredError:
                raise CodeWorkerError("expired") from None
            result = await self._send(entry, args, child)
        return result

    async def _revalidate(self, call: FrozenCall) -> tuple[CodeEntry, dict[str, Any]]:
        """Resolve fresh policy against a detached copy of the exact approved input."""
        original = _canonical(call.arguments)
        args = json.loads(original)
        entry, field = await self._resolve(call.id, args)
        if (
            not field
            or _canonical(args) != original
            or FrozenCall.from_entry(entry, args, field) != call
        ):
            raise PermissionError
        return entry, args

    async def _send(self, entry: CodeEntry, args: dict[str, Any], child: str) -> object:
        error: str | None = "tool_failed"
        try:
            value = await self._dispatch(entry, args, child)
            error = None
            return value
        except PermissionError:
            error = "denied"
            raise
        finally:
            await self._trace.record(
                child,
                error,
                audit_id=child,
                uncertain=entry.effect == "write" and error == "tool_failed",
            )

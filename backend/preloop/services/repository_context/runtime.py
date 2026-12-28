"""One private in-memory source session per execution. No inference or publication."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal, Protocol

from pydantic import Field

from preloop.services.review_context import ContextPin
from preloop.services.review_context_sources import PreparedSource

from . import (
    LEASE_SECONDS,
    MAX_BYTES,
    MAX_CALLS,
    MAX_FILES,
    MAX_RESULT,
    FilePath,
    Line,
    Record,
    contains,
)
from .authority import Authority, Digest

Delivery = Callable[[bytes], bytes]


class Adapter(Protocol):
    """Controller provider that returns exactly the approved objects in order."""

    async def prepare(self, authority: Authority) -> tuple[PreparedSource, ...]: ...


class ToolCall(Record):
    """The entire agent-facing interface. No repository IDs, refs or credentials."""

    tool: Literal["list", "search", "read_range"]
    alias: str = Field(max_length=32)
    path: FilePath | None = None
    start: Line | None = None
    end: Line | None = None
    query: str | None = Field(default=None, min_length=1, max_length=128)


class Read(Record):
    alias: str
    path: FilePath
    start: Line
    end: Line
    sha256: Digest


class Receipt(Record):
    """Controller record. Availability and delivered lines are separate facts."""

    binding: Digest
    manifests: tuple[Digest, ...]
    reads: tuple[Read, ...]


def signature(key: bytes, receipt: Receipt) -> bytes:
    """Authenticate private evidence independently of any agent result."""
    if len(key) < 32:
        raise ValueError("A controller receipt key is required")
    return hmac.digest(
        key, b"repository-context/v1\0" + receipt.model_dump_json().encode(), "sha256"
    )


def verify(authority: Authority, receipt: Receipt, seal: bytes, key: bytes) -> None:
    """Recheck the original authority immediately before delivery or refinalization."""
    authority.check()
    if (
        receipt.binding != authority.binding.digest()
        or not hmac.compare_digest(signature(key, receipt), seal)
        or len(receipt.manifests)
        != len(authority.binding.policy.selection.repositories)
    ):
        raise PermissionError("Missing or stale repository evidence. Start a new run.")


class Session:
    """Serialized controller tool handlers. Only the trusted transport acknowledges bytes."""

    def __init__(
        self, authority: Authority, prepared: tuple[PreparedSource, ...]
    ) -> None:
        self.authority = authority
        self.sources = authority.binding.policy.selection.proposal.sources
        self.files: dict[str, dict[str, list[bytes]]] = {}
        self.reads: list[Read] = []
        self.remaining = MAX_BYTES
        self.calls = MAX_CALLS
        self.closed = False
        self.busy = False
        self.deadline = time.monotonic() + 900
        self.renew_at = 0.0
        self.manifests = tuple(item.manifest_sha256 for item in prepared)
        total = 0
        for source, item in zip(self.sources, prepared, strict=True):
            if (
                item.commit != source.commit
                or not item.files
                or len(item.files) > MAX_FILES
            ):
                raise ValueError("Missing or changed source commit")
            files = {}
            for path, data in item.files.items():
                ContextPin.validate_path(path)
                if (
                    len(path) > 240
                    or not 0 < len(data) <= 32768
                    or b"\0" in data
                    or data.startswith(b"version https://git-lfs.")
                    or not data.decode().strip()
                ):
                    raise ValueError("Expected bounded source text")
                total += len(data)
                if total > MAX_BYTES or not any(
                    contains(r, path) for r in source.roots
                ):
                    raise ValueError("Source exceeds approved scope or size")
                files[path] = data.splitlines(keepends=True)
            if not all(any(contains(root, p) for p in files) for root in source.roots):
                raise ValueError("Missing source root")
            for read in source.required:
                lines = files.get(read.path, [])
                if (
                    not lines
                    or len(lines) < (read.end or 1)
                    or any(
                        len(line) > MAX_RESULT
                        for line in lines[(read.start or 1) - 1 : read.end]
                    )
                ):
                    raise ValueError(
                        "Choose a readable file and an existing line range"
                    )
            self.files[source.alias] = files
        self._check()

    def _check(self) -> None:
        now = time.monotonic()
        if self.closed or self.authority.revoked or now >= self.deadline:
            raise PermissionError("Repository context closed")
        if now >= self.renew_at:
            self.authority.check()
            self.renew_at = now + LEASE_SECONDS
            if time.monotonic() >= self.renew_at:
                raise PermissionError("Repository authorization timed out")

    def discovery(self) -> list[dict[str, object]]:
        """Advertise only aliases, roots and required paths to the bound agent."""
        self._check()
        return [
            s.model_dump(mode="json", include={"alias", "roots", "required"})
            for s in self.sources
        ]

    def _result(self, call: ToolCall) -> tuple[bytes, Read | None]:
        files = self.files.get(call.alias)
        if files is None:
            raise ValueError("Unknown source alias")
        if call.tool == "read_range":
            if not call.path or call.path not in files or call.query is not None:
                raise ValueError("Select a listed source file")
            lines = files[call.path]
            start, end = call.start or 1, call.end or len(lines)
            if not 1 <= start <= end <= len(lines):
                raise ValueError("Select an existing line range")
            data = b"".join(lines[start - 1 : end])
            return data, Read(
                alias=call.alias,
                path=call.path,
                start=start,
                end=end,
                sha256=hashlib.sha256(data).hexdigest(),
            )
        if (
            call.path
            or call.start
            or call.end
            or (call.tool == "search") != bool(call.query)
        ):
            raise ValueError("Use list or supply a literal search term")
        if not call.query:
            return json.dumps(
                {path: len(lines) for path, lines in files.items()}
            ).encode(), None
        matches = []
        for path, lines in files.items():
            for n, line in enumerate(lines, start=1):
                if call.query.encode() in line:
                    matches.append((path, n))
                    if len(matches) > 32:
                        raise ValueError("Narrow the search")
        return json.dumps(matches).encode(), None

    def call(self, request: ToolCall, deliver: Delivery) -> None:
        """A clipped response or failed transport never earns inspection credit."""
        self._check()
        if self.busy or self.calls <= 0:
            raise PermissionError("Repository tool limit reached")
        self.calls -= 1
        data, read = self._result(ToolCall.model_validate(request))
        if not data or len(data) > min(MAX_RESULT, self.remaining):
            raise ValueError("Request a smaller range or reduce total source bytes")
        self.remaining -= len(data)
        self.busy = True
        try:
            self.authority.check()
            self._check()
            received = deliver(data)
            self._check()
            if received != hashlib.sha256(data).digest():
                raise ValueError("Incomplete delivery. Read a smaller range.")
            if read:
                self.reads.append(read)
        finally:
            self.busy = False

    def finish(self, key: bytes) -> tuple[Receipt, bytes]:
        """Seal only complete evidence. Existing primary checks still apply."""
        self._check()
        self.authority.check()
        if self.busy:
            raise PermissionError("Await pending source delivery")
        for source in self.sources:
            for obligation in source.required:
                end = obligation.end or len(self.files[source.alias][obligation.path])
                cursor = obligation.start or 1
                for read in sorted(self.reads, key=lambda r: r.start):
                    if (read.alias, read.path) == (
                        source.alias,
                        obligation.path,
                    ) and read.start <= cursor:
                        cursor = max(cursor, read.end + 1)
                if cursor <= end:
                    raise ValueError(
                        f"Read {source.alias}/{obligation.path} lines {cursor}-{end}"
                    )
        receipt = Receipt(
            binding=self.authority.binding.digest(),
            manifests=self.manifests,
            reads=tuple(self.reads),
        )
        self.close()
        return receipt, signature(key, receipt)

    def close(self) -> None:
        """Discard plaintext on success, cancellation and errors."""
        self.closed = True
        self.files.clear()


@asynccontextmanager
async def open_session(
    authority: Authority, adapter: Adapter
) -> AsyncIterator[Session]:
    """Fail before any agent call if any source is unavailable."""
    authority.check()
    session = Session(authority, await adapter.prepare(authority))
    try:
        yield session
    finally:
        session.close()

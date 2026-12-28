"""One bounded Git protocol v2 fetch over the controller's HTTPS transport."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import httpx

from preloop.services.review_context_sources import _git
from preloop.services.trusted_publisher import PublicationLease

MAX_WIRE_BYTES = 64 * 1024 * 1024
_MAX_PACKETS = 64_000
_ORIGIN = re.compile(
    r"https://github\.com/[A-Za-z0-9-]{1,39}/([A-Za-z0-9_.-]{1,100})\.git"
)
_INVALID = "Invalid or incomplete dependency pack"


def _packet(line: str, *, newline: bool = True) -> bytes:
    """Encode an ASCII Git pkt-line, including its length and LF."""
    payload = line.encode("ascii") + (b"\n" if newline else b"")
    return f"{len(payload) + 4:04x}".encode("ascii") + payload


def _roots(commit: str, merge_base: str | None) -> tuple[str, ...]:
    roots = (
        (commit,)
        if merge_base is None or merge_base == commit
        else (commit, merge_base)
    )
    if any(
        not isinstance(oid, str)
        or not re.fullmatch("[0-9a-f]{40}", oid)
        or oid == "0" * 40
        for oid in roots
    ):
        raise ValueError("Invalid dependency fetch scope")
    return roots


def _pack_chunks(body: bytearray, roots: tuple[str, ...]) -> Iterator[memoryview]:
    """Accept exactly the requested shallow roots, in either server order."""
    prefix = _packet("shallow-info")
    if not body.startswith(prefix):
        raise ValueError(_INVALID)
    offset = len(prefix)
    pending = {_packet(f"shallow {oid}", newline=False) for oid in roots}
    while pending:
        for line in pending:
            if body.startswith(line, offset):
                offset += len(line)
                pending.remove(line)
                break
        else:
            raise ValueError(_INVALID)
    marker = b"0001" + _packet("packfile")
    if not body.startswith(marker, offset):
        raise ValueError(_INVALID)
    offset += len(marker)
    data = memoryview(body)
    for _ in range(_MAX_PACKETS):
        header = data[offset : offset + 4]
        if not re.fullmatch(rb"[0-9a-f]{4}", header):
            raise ValueError(_INVALID)
        size = int(bytes(header), 16)
        if size == 0 and offset + 4 == len(body):
            return
        if not 5 < size <= 65520 or offset + size > len(body) or body[offset + 4] != 1:
            raise ValueError(_INVALID)
        yield data[offset + 5 : offset + size]
        offset += size
    raise ValueError(_INVALID)


async def fetch_github_pack(
    lease: PublicationLease,
    commit: str,
    *,
    client: httpx.AsyncClient,
    merge_base: str | None = None,
) -> bytearray:
    """Ask the exact leased repository for the head and optional verified merge base.

    The token stays in HTTPS authorization. Offline Git receives only pack
    bytes in an empty scratch repository, with no configured remotes. The
    caller owns the deadline, lease revocation and isolated storage limits.
    """
    roots = _roots(commit, merge_base)
    origin = _ORIGIN.fullmatch(lease.repository_url)
    if (
        not origin
        or origin[1] in {".", ".."}
        or not lease.token
        or lease.expires_at.tzinfo is None
        or lease.expires_at <= datetime.now(timezone.utc)
    ):
        raise ValueError("Invalid dependency fetch scope")
    request = (
        _packet("command=fetch")
        + b"0001"
        + _packet("no-progress")
        + _packet("deepen 1")
        + b"".join(_packet(f"want {oid}") for oid in roots)
        + _packet("done")
        + b"0000"
    )
    body = bytearray()
    try:
        async with client.stream(
            "POST",
            lease.repository_url + "/git-upload-pack",
            headers={
                "Git-Protocol": "version=2",
                "Content-Type": "application/x-git-upload-pack-request",
                "Accept": "application/x-git-upload-pack-result",
                "Accept-Encoding": "identity",
            },
            auth=httpx.BasicAuth("x-access-token", lease.token),
            content=request,
            follow_redirects=False,
            timeout=30,
        ) as response:
            if (
                response.status_code != 200
                or response.headers.get("content-type")
                != "application/x-git-upload-pack-result"
                or response.headers.get("content-encoding", "identity") != "identity"
            ):
                raise ValueError("Dependency provider refused shallow fetch")
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > MAX_WIRE_BYTES:
                    raise ValueError("Dependency transfer exceeds limit")
                body.extend(chunk)
    except httpx.HTTPError:
        raise ValueError("Dependency provider unavailable") from None

    return body


async def import_pack(
    body: bytearray, commit: str, scratch: Path, *, merge_base: str | None = None
) -> None:
    """Verify packs in offline Git only after the network lease is revoked."""
    if scratch.is_symlink() or any(scratch.iterdir()) or len(body) > MAX_WIRE_BYTES:
        raise ValueError("Invalid dependency object storage")
    async with _git(scratch, "init", "--bare", "--quiet", "--template="):
        pass
    async with _git(
        scratch,
        "index-pack",
        "--stdin",
        "--fsck-objects",
        "--threads=1",
        f"--max-input-size={MAX_WIRE_BYTES}",
    ) as process:
        assert process.stdin is not None
        try:
            for data in _pack_chunks(body, _roots(commit, merge_base)):
                process.stdin.write(data)
                await process.stdin.drain()
            process.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            raise ValueError(_INVALID) from None

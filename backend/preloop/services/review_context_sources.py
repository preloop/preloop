"""Read admitted objects from disposable controller Git storage before setup."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from preloop.services.review_context import ContextPin
from preloop.services.review_diff import DIFF_OPTIONS

MAX_PATCH_BYTES = 98304
_SHA = re.compile("[0-9a-f]{40}")


@dataclass(frozen=True)
class PreparedSource:
    """Complete, bounded selected files of a verified commit."""

    commit: str
    tree: str
    files: Mapping[str, bytes] = field(repr=False)

    @property
    def manifest_sha256(self) -> str:
        entries = [
            (path, len(data), hashlib.sha256(data).hexdigest())
            for path, data in sorted(self.files.items())
        ]
        return hashlib.sha256(
            json.dumps(entries, separators=(",", ":")).encode()
        ).hexdigest()


# A fresh interpreter applies process limits before exec. Avoid preexec_fn in
# threaded workers and never inherit application secrets or a repository PATH.
_LIMITED_GIT = """
import os, resource, sys
def cap(kind, ceiling):
    soft, hard = resource.getrlimit(kind)
    limit = min(value for value in (soft, hard, ceiling) if value != resource.RLIM_INFINITY)
    resource.setrlimit(kind, (limit, limit))
cap(resource.RLIMIT_CORE, 0)
cap(resource.RLIMIT_CPU, 25)
cap(resource.RLIMIT_FSIZE, 72 * 1024 * 1024)
cap(resource.RLIMIT_NOFILE, 64)
if sys.platform == 'linux':
    cap(resource.RLIMIT_AS, 512 * 1024 * 1024)
os.execvp("git", ["git", *sys.argv[1:]])
"""


@asynccontextmanager
async def _git(
    repository: Path, *args: str
) -> AsyncIterator[asyncio.subprocess.Process]:
    """No discovery of parent repositories, replacement refs or network fallback."""
    git_dir = repository / ".git" if (repository / ".git").is_dir() else repository
    objects = git_dir / "objects"
    if (
        repository.is_symlink()
        or git_dir.is_symlink()
        or objects.is_symlink()
        or (objects / "info").is_symlink()
        or (objects / "pack").is_symlink()
        or (objects / "info" / "alternates").exists()
        or (git_dir / "commondir").exists()
    ):
        raise ValueError("Isolated Git object storage required")
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-S",
            "-c",
            _LIMITED_GIT,
            "--no-replace-objects",
            "--literal-pathspecs",
            "-c",
            "protocol.allow=never",
            "-c",
            "core.quotePath=true",
            "-c",
            "core.attributesFile=/dev/null",
            "-c",
            "credential.helper=",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.packedGitLimit=64m",
            "-c",
            "core.packedGitWindowSize=16m",
            f"--git-dir={git_dir.absolute()}",
            *args,
            cwd=git_dir,
            env={
                "LC_ALL": "C",
                "TMPDIR": str(git_dir.absolute()),
                "GIT_ATTR_NOSYSTEM": "1",
                "GIT_ALLOC_LIMIT": "96m",
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
            },
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=4096,
        )
        try:
            async with asyncio.timeout(30):
                yield process
                if await process.wait() != 0:
                    raise ValueError("Dependency object unavailable")
        finally:
            if process.returncode is None:
                process.kill()
                await process.communicate()
    except (
        OSError,
        TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        raise ValueError("Dependency object unavailable or exceeds limit") from None


async def _record(repository: Path, *args: str) -> bytes:
    """Read one bounded line or tree record."""
    async with _git(repository, *args) as process:
        assert process.stdout is not None
        try:
            return await process.stdout.readexactly(512)
        except asyncio.IncompleteReadError as exc:
            return exc.partial


async def _check_commit(repository: Path, commit: str) -> None:
    if (
        not _SHA.fullmatch(commit)
        or await _record(repository, "cat-file", "-t", commit) != b"commit\n"
    ):
        raise ValueError("Invalid primary head or dependency commit")


async def verify_pin(repository: Path, head: str, pin: ContextPin) -> None:
    """Verify one gitlink or plain lock file in the admitted primary tree.

    The only supported lock file contains one lowercase commit and a newline.
    No checkout, filters, submodule configuration or tree-supplied URLs are used.
    """
    await _check_commit(repository, head)
    entry = await _record(repository, "ls-tree", "-z", head, "--", pin.path)
    if not entry:
        raise ValueError("Required dependency pin missing")
    if pin.kind == "gitlink":
        expected = f"160000 commit {pin.commit}\t{pin.path}\0".encode()
        if entry != expected:
            raise ValueError("Dependency gitlink mismatch")
        return
    match = re.fullmatch(
        rb"100644 blob ([0-9a-f]{40})\t" + re.escape(pin.path.encode()) + b"\0", entry
    )
    if not match:
        raise ValueError("Expected regular dependency lock file")
    oid = match[1].decode()
    if (
        await _record(repository, "cat-file", "-s", oid) != b"41\n"
        or await _record(repository, "cat-file", "blob", oid)
        != f"{pin.commit}\n".encode()
    ):
        raise ValueError("Dependency lock mismatch")


async def primary_patch(root: Path, base: str, head: str) -> bytes:
    """Diff the independently leased startup merge base and admitted head.

    Pass the verified merge_base_sha, not a moving branch tip. A depth-one
    fetch has no ancestry proof. The controller must compare the length and
    SHA-256 to the startup diff receipt before delivering any patch bytes.
    """
    await _check_commit(root, base)
    await _check_commit(root, head)
    async with _git(root, "diff", *DIFF_OPTIONS, base, head, "--") as process:
        assert process.stdout is not None
        try:
            await process.stdout.readexactly(MAX_PATCH_BYTES + 1)
        except asyncio.IncompleteReadError as exc:
            return exc.partial
        raise ValueError("Primary patch exceeds limit")

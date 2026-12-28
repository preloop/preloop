"""One controller-only GitHub App adapter. No checkout, filters or scratch files."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import MappingProxyType
from typing import Any

import httpx
from sqlalchemy.orm import Session

from preloop.models import crud
from preloop.services.publication_credentials import (
    mint_repository_lease,
    revoke_repository_lease,
)
from preloop.services.review_context import ContextPin
from preloop.services.review_context_files import GitHubObjects
from preloop.services.review_context_sources import PreparedSource

from . import LEASE_SECONDS, MAX_BYTES, MAX_FILES, Repository, Source
from .authority import Authority
from .preview import resolve_projects


class Tree(GitHubObjects):
    """Walk only literal root paths and first-party tree entries."""

    async def root(self, commit: str) -> str:
        return self.oid((await self.get("commits", commit))["tree"]["sha"])

    async def entries(self, tree: str) -> list[dict[str, Any]]:
        value = await self.get("trees", tree)
        entries = value.get("tree")
        if value.get("truncated") is not False or not isinstance(entries, list):
            raise ValueError("Incomplete source tree")
        return entries

    async def lookup(self, root: str, path: str) -> dict[str, Any]:
        current = root
        parts = path.split("/")
        for i, part in enumerate(parts):
            (item,) = [
                entry for entry in await self.entries(current) if entry["path"] == part
            ]
            current = self.oid(item["sha"])
            if i < len(parts) - 1 and (item["type"], item["mode"]) != (
                "tree",
                "040000",
            ):
                raise ValueError("Expected directory in source path")
        return item

    async def verify_pin(self, root: str, source: Source) -> None:
        """Match the same exact gitlink and one-line lock formats as verify_pin."""
        if source.path is None:
            return
        entry = await self.lookup(root, source.path)
        kind = (entry["type"], entry["mode"])
        if source.kind == "gitlink":
            if kind != ("commit", "160000") or entry["sha"] != source.commit:
                raise ValueError("Primary gitlink changed. Approve the new commit.")
        elif (
            kind != ("blob", "100644")
            or await self.text(entry["sha"]) != (source.commit + "\n").encode()
        ):
            raise ValueError("Expected the approved SHA followed by one newline")

    async def select(self, source: Source) -> PreparedSource:
        """Reject unsafe or oversized directories as a unit, never silently clip."""
        root = await self.root(source.commit)
        files: dict[str, bytes] = {}
        remaining = MAX_BYTES
        pending = [(path, await self.lookup(root, path)) for path in source.roots]
        visited = 0
        while pending:
            path, entry = pending.pop()
            visited += 1
            if len(path) > 240 or visited > 128:
                raise ValueError("Select smaller source roots")
            ContextPin.validate_path(path)
            kind = (entry["type"], entry["mode"])
            if kind == ("tree", "040000"):
                children = await self.entries(entry["sha"])
                if not children or visited + len(children) + len(pending) > 128:
                    raise ValueError("Select a smaller non-empty directory")
                for child in children:
                    if "/" in child["path"]:
                        raise ValueError("Invalid tree name")
                    pending.append((path + "/" + child["path"], child))
            elif kind in {("blob", "100644"), ("blob", "100755")}:
                if len(files) >= MAX_FILES or path in files:
                    raise ValueError("Too many files or duplicate source entry")
                files[path] = await self.text(entry["sha"])
                remaining -= len(files[path])
                if remaining < 0:
                    raise ValueError("Select fewer source bytes")
            else:
                raise ValueError("Links and nested repositories are unavailable")
        return PreparedSource(source.commit, root, MappingProxyType(files))


class GitHubAdapter:
    """Sequential reads under distinct repository-specific read credentials."""

    def __init__(self, db: Session, client: httpx.AsyncClient) -> None:
        self.db = db
        self.client = client

    @asynccontextmanager
    async def lease(
        self, authority: Authority, repository: Repository
    ) -> AsyncIterator[Tree]:
        authority.check()
        policy = authority.binding.policy
        selection = policy.selection
        if (
            repository not in (selection.primary, *selection.repositories)
            or resolve_projects(self.db, policy.account_id, selection.proposal)
            != selection
        ):
            raise PermissionError("Repository access changed")
        tracker = crud.crud_tracker.get_by_id_and_account(
            self.db, id=str(repository.tracker_id), account_id=str(policy.account_id)
        )
        if not tracker or not tracker.is_active:
            raise PermissionError("Tracker unavailable")
        url = f"https://github.com/{repository.slug}.git"
        credential = await mint_repository_lease(
            tracker,
            url,
            repository_id=int(repository.repository_id),
            write=False,
            client=self.client,
        )
        try:
            if credential.repository_url != url:
                raise PermissionError("Unexpected repository lease")
            authority.check()
            tree = Tree(self.client, repository.repository_id, credential.token)
            try:
                async with asyncio.timeout(LEASE_SECONDS):
                    yield tree
            finally:
                tree.close()
        finally:
            await asyncio.shield(revoke_repository_lease(credential, self.client))

    async def prepare(self, authority: Authority) -> tuple[PreparedSource, ...]:
        """Validate all primary pins before leasing any dependency."""
        selection = authority.binding.policy.selection
        sources = selection.proposal.sources
        prepared = []
        async with asyncio.timeout(60):
            async with self.lease(authority, selection.primary) as primary:
                root = await primary.root(authority.binding.head)
                for source in sources:
                    await primary.verify_pin(root, source)
            for repo, source in zip(selection.repositories, sources, strict=True):
                async with self.lease(authority, repo) as tree:
                    prepared.append(await tree.select(source))
            authority.check()
        return tuple(prepared)

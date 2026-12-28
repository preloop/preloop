"""Private staging for separately leased, explicitly approved review sources."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from preloop.models import crud
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services.publication_credentials import (
    mint_repository_lease,
    revoke_repository_lease,
)
from preloop.services.review_context import ContextSnapshot, ContextSource
from preloop.services.review_context_fetch import fetch_github_pack, import_pack
from preloop.services.review_context_grants import authorize_context_execution
from preloop.services.review_context_sources import (
    PreparedSource,
    primary_patch,
    verify_pin,
)

FETCH_TIMEOUT_SECONDS = 60


def _recheck(db: Session, execution_id: UUID, approved: ContextSnapshot) -> None:
    """A flow edit alone is never permission to stage a second project."""
    if (
        authorize_context_execution(
            db,
            execution_id=execution_id,
            account_id=approved.primary.account_id,
            phase="live",
        )
        != approved
    ):
        raise PermissionError("Dependency authorization changed")


async def _fetch(
    db: Session,
    execution_id: UUID,
    approved: ContextSnapshot,
    source: ContextSource | EventReviewBinding,
    client: httpx.AsyncClient,
    merge_base: str | None = None,
) -> PreparedSource | bytearray:
    """Release every single-repository lease before using the data."""
    primary = approved.primary
    commit = source.pin.commit if isinstance(source, ContextSource) else source.head_sha
    _recheck(db, execution_id, approved)
    tracker = crud.crud_tracker.get_by_id_and_account(
        db, id=str(source.tracker_id), account_id=str(primary.account_id)
    )
    if (
        tracker is None
        or not tracker.is_active
        or tracker.oauth_installation is None
        or tracker.oauth_installation.suspended_at is not None
        or str(tracker.oauth_installation.external_id) != source.installation_id
    ):
        raise ValueError("Dependency tracker unavailable")
    url = f"https://github.com/{source.repository_slug}.git"
    lease = await mint_repository_lease(
        tracker,
        url,
        repository_id=int(source.repository_identifier),
        write=False,
        client=client,
    )
    try:
        if lease.repository_url != url:
            raise ValueError("Dependency lease invalid")
        try:
            async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
                if isinstance(source, ContextSource):
                    from preloop.services.review_context_files import selected_files

                    return await selected_files(client, source, lease.token)
                return await fetch_github_pack(
                    lease, commit, client=client, merge_base=merge_base
                )
        except TimeoutError:
            raise ValueError("Dependency source fetch timed out") from None
        except (OSError, ValueError, httpx.HTTPError):
            raise ValueError("Dependency source fetch failed") from None
    finally:
        await revoke_repository_lease(lease, client)


async def prepare_context(
    db: Session,
    *,
    execution_id: UUID,
    approved: ContextSnapshot,
    staging_parent: Path,
    client: httpx.AsyncClient,
    verified_diff: dict[str, Any],
) -> tuple[bytes, tuple[PreparedSource, ...]]:
    """Prepare a complete ordered set or fail without exposing partial sources.

    Require a live, bound event execution with a matching administrator grant.
    Never infer an actor from flow ownership or a trigger. The caller supplies
    the exact approved snapshot and isolated scratch storage. No source URL,
    credentials or command comes from the primary.
    Recheck current policy before each mint and before returning the result.
    """
    from preloop.services.event_review import (
        native_review_recovery_matches,
        read_pull_request_for_event,
    )

    primary = approved.primary
    _recheck(db, execution_id, approved)
    owner = crud.crud_tracker.get_by_id_and_account(
        db, id=str(primary.tracker_id), account_id=str(primary.account_id)
    )
    if owner is None:
        raise PermissionError("Primary review tracker unavailable")
    crud.crud_ci_execution.release_read(db)
    pull = await read_pull_request_for_event(
        owner, primary.repository_identifier, primary.pr_number
    )
    if not native_review_recovery_matches(primary, pull):
        raise PermissionError("Primary review candidate changed")

    # Verify the pin origins on a fresh, separately leased primary snapshot.
    # An agent checkout or a user-supplied path cannot supply this evidence.
    base = verified_diff.get("merge_base_sha")
    if not isinstance(base, str):
        raise ValueError("Missing canonical patch identity")
    pack = await _fetch(db, execution_id, approved, primary, client, base)
    if not isinstance(pack, bytearray):
        raise ValueError("Invalid primary snapshot")
    with tempfile.TemporaryDirectory(dir=staging_parent) as scratch:
        repository = Path(scratch)
        await import_pack(pack, primary.head_sha, repository, merge_base=base)
        del pack
        for source in approved.sources:
            await verify_pin(repository, primary.head_sha, source.pin)
        patch = await primary_patch(repository, base, primary.head_sha)
        if (
            not patch
            or len(patch) != verified_diff["bytes"]
            or hashlib.sha256(patch).hexdigest() != verified_diff["sha256"]
        ):
            raise ValueError("Canonical primary diff mismatch")
    prepared = []
    for source in approved.sources:
        result = await _fetch(db, execution_id, approved, source, client)
        if not isinstance(result, PreparedSource):
            raise ValueError("Invalid selected files")
        prepared.append(result)
    _recheck(db, execution_id, approved)
    return patch, tuple(prepared)

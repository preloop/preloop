"""Suggest a repository's test command from the files in its root directory.

One directory listing is read from the code tracker. File contents are never
read, nothing is stored, and a person confirms or edits the command before a
flow uses it.
"""

import asyncio
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import crud_project, flow_creation
from preloop.models.crud.tracker import visible_project
from preloop.models.db.session import release_transaction
from preloop.services.flow_feedback_provider import feedback_tracker_options
from preloop.services.managed_credentials import tracker_credential_source
from preloop.services.project_repository import REPOSITORY_METADATA_LOOKUP
from preloop.services.rate_limit import enforce_async
from preloop.services.repository_binding import (
    RepositoryBindingError,
    resolve_repository_binding,
    trigger_needs_binding,
)
from preloop.sync.exceptions import TrackerError
from preloop.sync.trackers import create_tracker_client

logger = logging.getLogger(__name__)

READ_TIMEOUT_SECONDS = 10

#: Root file and the command its ecosystem runs tests with, most specific
#: first: a lock file names the package manager, ``package.json`` does not.
_COMMANDS = (
    ("pnpm-lock.yaml", "pnpm install --frozen-lockfile && pnpm test"),
    ("yarn.lock", "yarn install --frozen-lockfile && yarn test"),
    ("package-lock.json", "npm ci && npm test"),
    ("package.json", "npm install && npm test"),
    ("go.mod", "go test ./..."),
    ("Cargo.toml", "cargo test"),
    ("gradlew", "./gradlew test"),
    ("mvnw", "./mvnw -B test"),
    ("pom.xml", "mvn -B test"),
    ("tox.ini", "tox"),
    ("pytest.ini", "python -m pytest"),
    ("pyproject.toml", "python -m pytest"),
    ("setup.py", "python -m pytest"),
    ("composer.json", "composer install && composer test"),
    ("Gemfile", "bundle install && bundle exec rake test"),
    ("Makefile", "make test"),
)


def command_for(names: Iterable[str]) -> tuple[str, str] | None:
    """The suggested command for a root directory.

    Args:
        names: File names in the repository root.

    Returns:
        The command and the file it was derived from, or None.
    """
    present = set(names)
    for name, command in _COMMANDS:
        if name in present:
            return command, name
    if any(name.endswith((".sln", ".slnx")) for name in present):
        return "dotnet test", next(
            name for name in sorted(present) if name.endswith((".sln", ".slnx"))
        )
    return None


def target_repository(
    db: Session, user: models.User, draft: schemas.FlowCreate
) -> models.Project | None:
    """The first repository a draft works on, if this user may use it.

    Args:
        db: Database session.
        user: The person creating the flow.
        draft: A draft that passed the creation prerequisites.

    Returns:
        The synced repository, or None when the draft does not name one.
    """
    clone = draft.git_clone_config
    if not clone or not clone.enabled:
        return None
    for row in clone.repositories:
        if row.project_id:
            return visible_project(db, user.account_id, row.tracker_id, row.project_id)
    if clone.repositories or not draft.trigger_project_ids:
        return None
    try:
        tracker_id = UUID(draft.trigger_event_source or "")
    except ValueError:
        return None
    rows = flow_creation.projects(
        db,
        user,
        tracker_id,
        draft.trigger_organization_id,
        ids=draft.trigger_project_ids,
    )
    if isinstance(rows, int) or not rows:
        return None
    project = rows[0]
    try:
        applied = resolve_repository_binding(
            db,
            account_id=str(user.account_id),
            git_clone_config=clone.model_dump(mode="json"),
            trigger_tracker_id=str(tracker_id),
            trigger_source=None,
            trigger_project_id=str(project.id),
        )
    except RepositoryBindingError:
        return None
    if applied is None:
        # An issue project without a binding has no repository to read.
        issues_only = trigger_needs_binding(project.organization.tracker.tracker_type)
        return None if issues_only else project
    return crud_project.get(
        db, id=UUID(applied.project_id), account_id=str(user.account_id)
    )


def _listing_path(provider: str, repository: models.Project) -> str | None:
    """API path that lists the repository's root directory."""
    slug = repository.slug or ""
    if "/" not in slug:
        return None
    if provider == "github":
        return f"/repos/{quote(slug, safe='/')}/contents/"
    if provider == "gitlab":
        return f"/projects/{quote(slug, safe='')}/repository/tree?per_page=100"
    metadata = repository.meta_data if isinstance(repository.meta_data, dict) else {}
    branch = metadata.get("default_branch")
    if provider != "bitbucket" or not branch:
        return None
    return (
        f"/repositories/{quote(slug, safe='/')}/src/"
        f"{quote(str(branch), safe='')}/?pagelen=100"
    )


def _names(body: Any) -> list[str]:
    """Names in a root listing from any of the supported providers."""
    rows = body.get("values") if isinstance(body, Mapping) else body
    return [
        str(row.get("name") or row.get("path") or "")
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, Mapping)
    ]


@dataclass(frozen=True)
class RootListing:
    """Everything the provider read needs, detached from the database."""

    repository: str
    path: str | None = None
    client_args: tuple[Any, ...] = ()
    credential_source: Any = None


def prepare(db: Session, repository: models.Project) -> RootListing:
    """Load the tracker's address and credentials, then end the transaction.

    This blocks on the database, so call it from a worker thread.

    Args:
        db: Database session. Its transaction ends before this returns.
        repository: The synced repository.

    Returns:
        The listing to read; ``path`` is None when it cannot be read.
    """
    tracker = repository.organization.tracker
    listing = RootListing(repository=repository.slug or repository.name)
    path = _listing_path(str(tracker.tracker_type).lower(), repository)
    if path is not None:
        try:
            listing = RootListing(
                repository=listing.repository,
                path=path,
                client_args=(
                    tracker.tracker_type,
                    str(tracker.id),
                    tracker.resolved_api_key,
                    feedback_tracker_options(db, tracker),
                ),
                credential_source=tracker_credential_source(tracker),
            )
        except (TrackerError, ValueError) as error:
            logger.info("No check suggestion: %s", type(error).__name__)
    release_transaction(db)
    return listing


async def suggest(listing: RootListing, account_id: str) -> dict[str, str | None]:
    """Read the root directory once and suggest a command.

    Runs on the event loop and takes no session, so it cannot block the loop
    on the database.

    Args:
        listing: What :func:`prepare` loaded.
        account_id: Account charged for the provider read.

    Returns:
        ``repository``, ``command`` and ``detected_from``; the last two are
        None when nothing was recognized or the listing could not be read.
    """
    result: dict[str, str | None] = {
        "repository": listing.repository,
        "command": None,
        "detected_from": None,
    }
    if listing.path is None:
        return result
    await enforce_async(REPOSITORY_METADATA_LOOKUP, account_id)
    try:
        async with asyncio.timeout(READ_TIMEOUT_SECONDS):
            client = await create_tracker_client(
                *listing.client_args, credential_source=listing.credential_source
            )
            if client is None or not hasattr(client, "conditional_get"):
                return result
            response = await client.conditional_get(listing.path, None)
    except (TrackerError, TimeoutError, ValueError) as error:
        logger.info("No check suggestion: %s", type(error).__name__)
        return result
    found = command_for(_names(response.body))
    if found:
        result["command"], result["detected_from"] = found
    return result

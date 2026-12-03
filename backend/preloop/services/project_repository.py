"""Live repository metadata for a single GitHub App project."""

import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.common import project_scope_denial
from preloop.models import models
from preloop.models.crud.project import repository_host
from preloop.services.rate_limit import Rule, enforce_async
from preloop.sync.exceptions import (
    TrackerAuthenticationError,
    TrackerConnectionError,
    TrackerPermissionError,
    TrackerResponseError,
)
from preloop.sync.trackers.github import GitHubTracker

REPOSITORY_METADATA_LOOKUP = Rule("projects.repository_metadata_lookup", 60, 60)


@dataclass(frozen=True)
class GitHubAppRepository:
    """The local binding needed to look up one GitHub repository."""

    organization_id: UUID
    tracker_id: UUID
    host: str
    installation_id: int
    owner_id: str
    repository_id: str


def repository_error(status: int, code: str, message: str) -> HTTPException:
    """Construct a structured project repository error safe to return to callers."""
    return HTTPException(status, detail={"code": code, "message": message})


def github_app_repository(
    db: Session,
    organization: models.Organization,
    identifier: str,
) -> GitHubAppRepository:
    """Resolve the GitHub App binding and enforce the tracker's scope.

    Args:
        db: Database session.
        organization: Organization already scoped to the caller's account.
        identifier: Immutable provider repository ID stored on the project.

    Returns:
        Binding snapshot that can be used after ending the DB transaction.

    Raises:
        HTTPException: The tracker is unsupported, inactive, or out of scope.
    """
    tracker = organization.tracker
    if (
        tracker is None
        or tracker.tracker_type != "github"
        or tracker.auth_type not in ("github_app", "oauth_app")
        or repository_host(tracker) != "github.com"
    ):
        raise repository_error(
            400,
            "unsupported_tracker",
            "Repository metadata refresh is not supported for this tracker.",
        )
    installation = tracker.oauth_installation
    if (
        not tracker.is_active
        or tracker.is_deleted
        or installation is None
        or installation.provider != "github"
        or installation.account_id != tracker.account_id
        or str(installation.target_id) != organization.identifier
        or installation.is_suspended
    ):
        raise repository_error(
            409,
            "installation_unavailable",
            "The tracker's GitHub App installation is unavailable.",
        )
    denial = project_scope_denial(
        db, tracker, organization, models.Project(identifier=identifier)
    )
    if denial:
        raise repository_error(403, "repository_out_of_scope", denial)
    return GitHubAppRepository(
        organization_id=organization.id,
        tracker_id=tracker.id,
        host="github.com",
        installation_id=installation.external_id,
        owner_id=organization.identifier,
        repository_id=identifier,
    )


async def lookup_repository_project(
    target: GitHubAppRepository, account_id: str
) -> dict[str, Any]:
    """Fetch one GitHub repository and return the scanner's project values.

    Args:
        target: The project's GitHub App binding.
        account_id: Account to charge for the provider lookup.

    Returns:
        Project fields transformed by the GitHub tracker.

    Raises:
        HTTPException: The lookup is rate limited or GitHub cannot verify metadata.
    """
    await enforce_async(REPOSITORY_METADATA_LOOKUP, account_id)
    client = GitHubTracker(
        str(target.tracker_id),
        "",
        {},
        auth_type="github_app",
        github_installation_id=target.installation_id,
    )
    try:
        async with asyncio.timeout(15):
            project = await client.get_installation_project(
                target.owner_id, target.repository_id
            )
    except ValueError as exc:
        raise repository_error(
            422, "invalid_repository_id", "A numeric GitHub repository ID is required."
        ) from exc
    except TrackerAuthenticationError as exc:
        raise repository_error(
            502,
            "installation_authentication_failed",
            "Could not authenticate through the tracker's GitHub App installation.",
        ) from exc
    except (TrackerResponseError, TrackerConnectionError, TimeoutError) as exc:
        if isinstance(exc, TrackerResponseError):
            if exc.status_code == 429 or exc.retry_after is not None:
                raise repository_error(
                    503, "github_rate_limited", "GitHub rate limited the lookup."
                ) from exc
            if isinstance(exc, TrackerPermissionError) or exc.status_code in (403, 404):
                raise repository_error(
                    422,
                    "repository_inaccessible",
                    "The repository could not be verified through this installation "
                    "for the project's organization.",
                ) from exc
        raise repository_error(
            502, "github_lookup_failed", "GitHub did not return repository metadata."
        ) from exc
    return client.transform_project(project, str(target.organization_id))

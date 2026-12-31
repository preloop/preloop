"""Factory for creating tracker clients."""

import asyncio
import logging
from typing import Any, Dict, Optional, Type

from preloop.services.managed_credentials import (
    CredentialSource,
    is_managed_auth_type,
)

from .azure_devops import AzureDevOpsTracker
from .base import BaseTracker
from .bitbucket import BitbucketTracker
from .bitbucket_dc import BitbucketDCTracker
from .github import GitHubTracker
from .gitlab import GitLabTracker
from .jira import JiraTracker
from .linear import LinearTracker

logger = logging.getLogger(__name__)

# Tracker types whose client accepts a managed ``credential_source``.
MANAGED_TRACKER_TYPES = frozenset({"bitbucket", "jira"})

# Tracker type to client class. create_tracker_client builds instances; this
# map answers class-level questions (hosts_repositories, hosts_issues) without
# credentials or network access. A new provider registers here once.
TRACKER_CLASSES: Dict[str, Type[BaseTracker]] = {
    "github": GitHubTracker,
    "gitlab": GitLabTracker,
    "jira": JiraTracker,
    "linear": LinearTracker,
    "bitbucket": BitbucketTracker,
    "bitbucket_dc": BitbucketDCTracker,
    "azure_devops": AzureDevOpsTracker,
}


def tracker_class_for_type(tracker_type: Optional[str]) -> Optional[Type[BaseTracker]]:
    """Return the client class for ``tracker_type``, or None if unsupported.

    Args:
        tracker_type: Tracker type string, case-insensitive.

    Returns:
        The ``BaseTracker`` subclass implementing that provider.
    """
    return TRACKER_CLASSES.get((tracker_type or "").lower())


def tracker_hosts_repositories(tracker_type: Optional[str]) -> bool:
    """Whether trackers of ``tracker_type`` host git repositories.

    Args:
        tracker_type: Tracker type string, case-insensitive.

    Returns:
        True for code hosts that declare ``hosts_repositories``, False for
        issue-only trackers, providers not yet wired for clone, or unknown
        types.
    """
    tracker_class = tracker_class_for_type(tracker_type)
    return bool(tracker_class and tracker_class.hosts_repositories)


def tracker_hosts_issues(tracker_type: Optional[str]) -> bool:
    """Whether trackers of ``tracker_type`` are issue-only triggers.

    Args:
        tracker_type: Tracker type string, case-insensitive.

    Returns:
        True for issue trackers (Jira) that may need a repository binding.
        Independent of ``hosts_repositories`` so a registered code host that
        has not set that flag is not treated as issue-only.
    """
    tracker_class = tracker_class_for_type(tracker_type)
    return bool(tracker_class and tracker_class.hosts_issues)


async def create_tracker_client(
    tracker_type: str,
    tracker_id: str,
    api_key: str,
    connection_details: Dict[str, Any],
    *,
    credential_source: Optional[CredentialSource] = None,
    raise_on_error: bool = False,
    request_timeout: Optional[float] = None,
) -> Optional[BaseTracker]:
    """Create a tracker client.

    Args:
        tracker_type: Type of tracker ("github", "jira", "gitlab", "bitbucket").
        tracker_id: ID of the tracker in the database (UUID string).
        api_key: API key or token for the tracker.
        connection_details: Connection details for the tracker.
            For GitHub App OAuth, include:
            - auth_type: "github_app" or "oauth_app"
            - github_installation_id: The GitHub App installation ID
            For a managed grant, ``auth_type`` is ``managed_oauth`` and
            ``credential_source`` is required.
        credential_source: Managed grants only: the bound resolver built by
            ``preloop.services.managed_credentials.tracker_credential_source``.

        raise_on_error: Preserve initialization errors for interactive validation.
        request_timeout: Bound synchronous client initialization and socket I/O.

    Returns:
        A tracker client or None if the tracker type is not supported, or when
        a managed tracker was requested without a credential source (a managed
        tracker never degrades to an anonymous or stale-token client).
    """
    try:
        managed = credential_source is not None or is_managed_auth_type(
            (connection_details or {}).get("auth_type")
        )
        if managed and credential_source is None:
            raise ValueError(
                "A managed tracker requires a provider credential resolver; "
                "refusing to build an unauthenticated client."
            )
        if managed and tracker_type not in MANAGED_TRACKER_TYPES:
            raise ValueError(
                f"Managed grants are not supported for tracker type {tracker_type}"
            )
        if tracker_type == "linear":
            return LinearTracker(tracker_id, api_key, connection_details)
        if tracker_type == "github":
            # Check if this is a GitHub App OAuth tracker
            auth_type = connection_details.get("auth_type", "api_token")
            github_installation_id = connection_details.get("github_installation_id")

            # If no api_key but we have installation_id, use github_app auth
            if not api_key and github_installation_id:
                auth_type = "github_app"
                logger.info(
                    f"Creating GitHub tracker with GitHub App OAuth "
                    f"(installation_id: {github_installation_id})"
                )

            # Validate: if api_token auth but no api_key, that's an error
            if auth_type == "api_token" and not api_key:
                logger.error(
                    "GitHub tracker configured for api_token auth but no API key provided. "
                    "Check tracker configuration or use GitHub App OAuth."
                )
                raise ValueError(
                    "GitHub API token is required for api_token authentication. "
                    "Configure an API token or use GitHub App OAuth."
                )

            # Validate: if github_app/oauth_app auth but no installation_id, that's an error
            if auth_type in ("github_app", "oauth_app") and not github_installation_id:
                logger.error(
                    f"GitHub tracker configured for {auth_type} auth but no installation ID provided. "
                    "Check tracker configuration - github_installation_id is required."
                )
                raise ValueError(
                    f"GitHub installation ID is required for {auth_type} authentication. "
                    "Configure the GitHub App installation or use api_token authentication."
                )

            return GitHubTracker(
                tracker_id=tracker_id,
                api_key=api_key or "",
                connection_details=connection_details,
                auth_type=auth_type,
                github_installation_id=github_installation_id,
            )
        elif tracker_type == "gitlab":
            if request_timeout is None:
                return GitLabTracker(tracker_id, api_key, connection_details)
            return await asyncio.to_thread(
                GitLabTracker,
                tracker_id,
                api_key,
                connection_details,
                request_timeout=request_timeout,
            )
        elif tracker_type == "jira":
            if credential_source is not None:
                return JiraTracker(
                    tracker_id,
                    "",
                    connection_details,
                    credential_source=credential_source,
                )
            if request_timeout is None:
                return JiraTracker(tracker_id, api_key, connection_details)
            return await asyncio.to_thread(
                JiraTracker,
                tracker_id,
                api_key,
                connection_details,
                request_timeout=request_timeout,
            )
        elif tracker_type == "bitbucket_dc":
            return BitbucketDCTracker(tracker_id, api_key, connection_details)
        elif tracker_type == "azure_devops":
            return AzureDevOpsTracker(tracker_id, api_key, connection_details)
        elif tracker_type == "bitbucket":
            return BitbucketTracker(
                tracker_id,
                "" if credential_source is not None else api_key,
                connection_details,
                credential_source=credential_source,
            )
        else:
            logger.warning(f"Unsupported tracker type: {tracker_type}")
            return None
    except Exception as e:
        if raise_on_error:
            raise
        logger.error(f"Failed to create tracker client: {type(e).__name__}")
        return None

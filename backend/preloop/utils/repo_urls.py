"""Helpers for safe repository URL handling.

Credential handling deliberately lives in ``preloop.utils.git_credentials``:
URLs here are only ever parsed or sanitized, never given a secret.
"""

from __future__ import annotations

from typing import Optional
from urllib.parse import urlparse


def tracker_host_kind(url: str) -> Optional[str]:
    """Return ``github``/``gitlab``/``bitbucket``/``azure_devops`` by hostname.

    Matches exact hostnames (and subdomains), never substrings.
    """

    try:
        parsed = urlparse(url)
    except ValueError:
        return None

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        return None

    if hostname == "github.com" or hostname.endswith(".github.com"):
        return "github"

    if hostname == "gitlab.com" or hostname.endswith(".gitlab.com"):
        return "gitlab"

    if any(part == "gitlab" for part in hostname.split(".")):
        return "gitlab"

    if hostname == "bitbucket.org" or hostname.endswith(".bitbucket.org"):
        return "bitbucket"

    # Azure DevOps Services. Legacy ``{org}.visualstudio.com`` hosts are
    # recognised so callers can refuse them with a clear message.
    if hostname == "dev.azure.com" or hostname.endswith(".visualstudio.com"):
        return "azure_devops"

    return None


# NOTE: ``inject_oauth_token`` used to live here. It embedded a tracker token
# in the clone URL, which made the secret part of the repository's ``origin``
# remote and leaked it into flow execution logs via ``git remote -v``
# (issue #173). It has been removed rather than deprecated so it cannot be
# reintroduced by autocomplete. Use ``preloop.utils.git_credentials`` instead,
# which supplies the token through a git credential helper and leaves the
# remote URL clean.


def repo_url_log_location(repo_url: str) -> str:
    """Return hostname and path for logging without userinfo or credentials."""

    parsed = urlparse(repo_url)
    hostname = parsed.hostname or "unknown"
    path = parsed.path or ""
    if parsed.port is not None:
        return f"{hostname}:{parsed.port}{path}"
    return f"{hostname}{path}"


def tracker_clone_url(tracker: Any, slug: str) -> Optional[str]:
    """Build the credential-free clone URL of a synced project.

    Args:
        tracker: Tracker row that owns the project.
        slug: The project's repository path.

    Returns:
        The HTTP(S) clone URL, or None when the tracker type cannot be cloned
        or the tracker or slug lacks what its URL needs.
    """
    tracker_type = str(tracker.tracker_type or "").lower()
    path = slug if slug.endswith(".git") else f"{slug}.git"
    if tracker_type == "gitlab":
        if not tracker.url:
            return None
        # Keep the instance's scheme and port. No scheme means HTTPS.
        parsed = urlparse(
            tracker.url if "://" in tracker.url else f"https://{tracker.url}"
        )
        return f"{parsed.scheme}://{parsed.netloc}/{path}"
    if tracker_type == "github":
        return f"https://github.com/{path}"
    if tracker_type == "bitbucket":
        return f"https://bitbucket.org/{path}"
    if tracker_type == "azure_devops":
        from preloop.utils.azure_devops import clone_url

        parts = slug.split("/")
        return clone_url(*parts) if len(parts) == 3 and all(parts) else None
    return None

"""Project identity aliases shared by discovery and API scope filtering."""

from urllib.parse import urlsplit

from preloop.models import models


def organization_scope_identifier(tracker_type: str, identifier: str) -> str:
    """Normalize Jira site hostnames for scope comparisons."""
    return identifier.casefold() if tracker_type == "jira" else identifier


def project_scope_identifiers(
    tracker_type: str, identifier: str, *, jira_key: str | None = None
) -> set[str]:
    """Return stable identity and the supported legacy Jira project key."""
    identifiers = {str(identifier)}
    if tracker_type == "jira" and jira_key:
        identifiers.add(str(jira_key))
    return identifiers


def jira_scope_site(tracker: models.Tracker) -> str | None:
    """Return the Jira site a project inclusion can implicitly select."""
    if tracker.tracker_type != "jira":
        return None
    details = tracker.connection_details or {}
    url = (
        details.get("site_url")
        or details.get("jira_url")
        or tracker.url
        or details.get("url")
    )
    if not isinstance(url, str):
        return None
    try:
        return urlsplit(url).netloc.casefold() or None
    except ValueError:
        return None

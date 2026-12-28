"""Repository-scoped GitHub App leases for isolated clone/publication.

No stored tracker PAT is accepted: unlike installation tokens, its permissions
cannot be reduced before it crosses into an agent runtime.
"""

from __future__ import annotations

import base64
import binascii
import time
from datetime import datetime
from urllib.parse import urlsplit

import httpx
import jwt

from preloop.config import settings
from preloop.models import models
from preloop.services.trusted_publisher import PublicationError, PublicationLease


def validate_publication_tracker(
    tracker: models.Tracker, *, allow_legacy_oauth_app: bool = False
) -> None:
    """Reject unsupported credentials before starting an isolated flow."""
    installation = getattr(tracker, "oauth_installation", None)
    if (
        str(tracker.tracker_type or "").lower() != "github"
        or not (
            str(tracker.auth_type or "").lower() == "github_app"
            or (
                allow_legacy_oauth_app
                and str(tracker.auth_type or "").lower() == "oauth_app"
                and getattr(installation, "provider", None) == "github"
            )
        )
        or not getattr(installation, "external_id", None)
    ):
        raise PublicationError(
            "Isolated publication requires a GitHub App installation; PAT, GitLab and Bitbucket credentials cannot yet be safely downscoped to one repository. Use an App tracker or explicitly retain legacy publication mode."
        )
    if not settings.github_app.app_id or not settings.github_app.private_key:
        raise PublicationError(
            "Isolated publication requires the GitHub App signing configuration on the trusted control plane"
        )


#: Permission sets of the lease the control plane uses to post a finished
#: read-only review itself. None of them carries ``contents``: the token can
#: neither push nor merge. It never leaves the control plane.
REVIEW_PUBLISH_PROFILES: dict[str, dict[str, str]] = {
    "review_and_status": {"pull_requests": "write", "statuses": "write"},
    "review": {"pull_requests": "write"},
    "status": {"statuses": "write"},
}


class LeaseRefusedError(PublicationError):
    """GitHub answered the lease request with an HTTP error status.

    Attributes:
        status_code: The HTTP status GitHub returned.
    """

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


async def mint_repository_lease(
    tracker: models.Tracker,
    repository_url: str,
    *,
    write: bool | None = None,
    client: httpx.AsyncClient,
    allow_legacy_oauth_app: bool = False,
    profile: str | None = None,
    repository_id: int | None = None,
) -> PublicationLease:
    """Ask GitHub to enforce exact repository and permissions.

    Args:
        tracker: GitHub App tracker that owns the repository.
        repository_url: Canonical ``https://github.com/owner/repo.git`` URL.
        write: Clone/publication lease: ``contents: read`` when False,
            ``contents: write`` plus ``pull_requests: write`` when True.
        client: HTTP client used for issuance and rejected-token cleanup.
        repository_id: Require this immutable provider ID for an App read lease.
            The provider response must also match the canonical repository slug.
        allow_legacy_oauth_app: Accept a legacy OAuth App installation.
        profile: A key of :data:`REVIEW_PUBLISH_PROFILES`, instead of
            ``write``, for the control plane's own review publication.

    Returns:
        The lease, after GitHub's reported repository and permissions matched
        the request exactly (plus the implicit ``metadata: read``).

    Raises:
        PublicationError: The request is invalid, GitHub refused it, or
            GitHub returned any other repository or permission set.
    """
    if repository_id is not None and (
        write is not False
        or allow_legacy_oauth_app
        or type(repository_id) is not int
        or repository_id <= 0
    ):
        raise PublicationError("Repository ID pinning requires an App read lease")
    if (write is None) == (profile is None) or (
        profile is not None
        and (profile not in REVIEW_PUBLISH_PROFILES or allow_legacy_oauth_app)
    ):
        raise PublicationError("Invalid GitHub App lease request")
    validate_publication_tracker(tracker, allow_legacy_oauth_app=allow_legacy_oauth_app)
    parsed = urlsplit(repository_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise PublicationError(
            "GitHub App leases require a canonical GitHub repository URL"
        )
    project = parsed.path.strip("/").removesuffix(".git")
    if len(project.split("/")) != 2:
        raise PublicationError("Invalid GitHub repository binding")
    key = settings.github_app.private_key
    if not key.startswith("-----BEGIN"):
        try:
            key = base64.b64decode(key, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise PublicationError("Invalid GitHub App signing configuration") from exc
    now = int(time.time())
    try:
        app_jwt = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": settings.github_app.app_id},
            key,
            algorithm="RS256",
        )
    except (ValueError, jwt.PyJWTError) as exc:
        raise PublicationError("GitHub App signing failed") from exc
    if profile is not None:
        permissions = dict(REVIEW_PUBLISH_PROFILES[profile])
    else:
        permissions = {"contents": "write" if write else "read"}
        if write:
            permissions["pull_requests"] = "write"
    installation = tracker.oauth_installation
    if installation is None:
        raise PublicationError("GitHub App installation unavailable")
    installation_id = str(installation.external_id)
    if not installation_id.isdecimal():
        raise PublicationError("Invalid GitHub App installation identifier")
    requested: dict[str, list[str] | list[int]] = (
        {"repositories": [project.split("/")[1]]}
        if repository_id is None
        else {"repository_ids": [repository_id]}
    )
    issued_token: str | None = None
    try:
        response = await client.post(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
            },
            json={**requested, "permissions": permissions},
            timeout=30,
            follow_redirects=False,
        )
        response.raise_for_status()
        data = response.json()
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("token"), str)
            or not data["token"]
        ):
            raise PublicationError("GitHub did not return a valid lease")
        issued_token = data["token"]
        repositories = data.get("repositories", [])
        returned = data.get("permissions")
        # GitHub implicitly grants metadata:read. No other additional scope,
        # including read access to issues/checks, is part of this capability.
        allowed = {**permissions, "metadata": "read"}
        valid_permissions = isinstance(returned, dict) and (
            all(returned.get(key) == value for key, value in permissions.items())
            and all(allowed.get(key) == value for key, value in returned.items())
        )
        if (
            not isinstance(repositories, list)
            or len(repositories) != 1
            or not isinstance(repositories[0], dict)
            or (
                repository_id is not None
                and (
                    type(repositories[0].get("id")) is not int
                    or repositories[0]["id"] != repository_id
                )
            )
            or repositories[0].get("full_name") != project
            or not valid_permissions
        ):
            raise PublicationError(
                "GitHub did not return the requested repository/permission scope"
            )
        if not isinstance(data.get("expires_at"), str):
            raise PublicationError("GitHub did not return a lease expiry")
        lease = PublicationLease(
            token=data["token"],
            repository_url=repository_url,
            expires_at=datetime.fromisoformat(
                data["expires_at"].replace("Z", "+00:00")
            ),
        )
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        if repository_id is not None and issued_token:
            await _revoke_token(issued_token, client)
        if isinstance(exc, PublicationError):
            raise
        if isinstance(exc, httpx.HTTPStatusError):
            raise LeaseRefusedError(
                "Could not issue a scoped GitHub App credential",
                exc.response.status_code,
            ) from exc
        raise PublicationError(
            "Could not issue a scoped GitHub App credential"
        ) from exc
    return lease


async def revoke_repository_lease(
    lease: PublicationLease, client: httpx.AsyncClient
) -> None:
    """Revoke the publisher credential on success or failure; expiry is fallback."""
    await _revoke_token(lease.token, client)


async def _revoke_token(token: str, client: httpx.AsyncClient) -> None:
    """Also revoke an issued token when the response failed scope validation."""
    try:
        response = await client.delete(
            "https://api.github.com/installation/token",
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
            follow_redirects=False,
        )
        # The helper and controller both revoke independently. GitHub returns
        # 401 when the known token was already revoked/expired, which proves it
        # is unusable. Authorization/server errors still fail closed.
        if response.status_code != 401:
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise PublicationError(
            "Publisher token revocation failed; token will expire at its issued deadline"
        ) from exc

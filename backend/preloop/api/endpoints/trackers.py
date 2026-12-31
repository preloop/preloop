"""Trackers router for registering and managing issue trackers."""

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import jwt
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from pydantic import UUID4, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.api.common import get_tracker_client
from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_managed_oauth,
    crud_oauth_app_installation,
    crud_organization,
    crud_tool_configuration,
    crud_tracker,
    crud_tracker_scope_rule,
)
from preloop.models.crud.tracker import (
    scope_summary,
    tracker_context,
    tracker_work,
    visible_project,
)
from preloop.models.crud.tracker_hook_receipt import (
    MissingHookTarget,
    claim_missing_hook,
    missing_hook_projects,
    record_subscription,
)
from preloop.models.db.session import get_db_session
from preloop.plugins.base import get_plugin_manager
from preloop.schemas.auth import AuthUserResponse
from preloop.schemas.tracker import (
    BitbucketDCConnectionDetails,
    JiraManualWebhook,
    ProjectIdentifier,
    TrackerResponse,
    TrackerSyncResponse,
    TrackerTestRequest,
    TrackerTestResponse,
    TrackerUpdate,
    classify_token_expiry,
)  # Corrected import location
from preloop.services.dynamic_mcp_server import get_tracker_types, has_tracker
from preloop.services.managed_credentials import (
    MANAGED_AUTH_TYPE,
    is_managed_tracker,
    managed_feature_flag,
    tracker_credential_source,
)
from preloop.services.rate_limit import enforce_async
from preloop.services.tracker_hooks import reconcile_project
from preloop.services.tracker_preview import (
    PresetDraft,
    PresetPreview,
    TrackerDraft,
    TrackerPreview,
    hook_revision,
    preset_preview,
    tracker_preview,
)
from preloop.services.tracker_probe import (
    PROBE_BUSY_RETRY_AFTER_S,
    PROBE_DEADLINE_S,
    TRACKER_CONNECTION_TEST,
    TrackerProbeBusyError,
    TrackerProbeError,
    TrackerTargetRefusedError,
    run_tracker_probe,
)
from preloop.services.tracker_tool_unlock import (
    enabled_map_from_configs,
    unlocked_tool_names_after_tracker,
)
from preloop.services.work_selection import SELECTION_TTL, holds_permission
from preloop.sync.exceptions import (
    TrackerAuthenticationError,
    TrackerConnectionError,
    TrackerPermissionError,
)
from preloop.sync.services.event_bus import event_bus_service
from preloop.sync.trackers import create_tracker_client
from preloop.sync.trackers.jira import (
    MANUAL_JIRA_WEBHOOK_EVENTS,
    WEBHOOK_STATUS_MANUAL_REQUIRED,
)
from preloop.utils.audit import log_config_change
from preloop.utils.azure_devops import (
    AZURE_DEVOPS_BASE_URL,
    AzureDevOpsConfigError,
    validate_azure_devops_config,
)
from preloop.utils.azure_devops_work_items import carry_derived_details
from preloop.utils.bitbucket import BitbucketConfigError, validate_bitbucket_config
from preloop.utils.bitbucket_dc import (
    BitbucketDCConfigError,
    validate_bitbucket_dc_config,
)
from preloop.utils.email import send_tracker_registered_email
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

Tracker = models.Tracker
TrackerType = models.TrackerType
TrackerScopeRule = models.TrackerScopeRule

logger = logging.getLogger(__name__)
router = APIRouter()

# Auth types that authenticate through an OAuth App installation instead of a
# stored API token.
OAUTH_AUTH_TYPES = ("github_app", "oauth_app")

MANAGED_TRACKER_CREATE_DETAIL = (
    "Managed Bitbucket Cloud connections are created through the browser "
    "consent flow (Connect Bitbucket), not by pasting a token."
)
MANAGED_TRACKER_TOKEN_DETAIL = (
    "This tracker authenticates through a managed Bitbucket Cloud connection. "
    "It has no pasted token to replace: reconnect or disconnect it instead."
)

# Connection details a managed Jira grant owns; only the provider plugin's
# binding endpoint changes them.
MANAGED_JIRA_PINNED_KEYS = ("cloud_id", "site_url", "site_name")
MANAGED_METADATA_KEYS = (
    "managed_oauth",
    "managed_state",
    "reconnect_reason",
    "actor",
    "provider",
)
MANAGED_JIRA_SITE_DETAIL = (
    "A managed Jira connection is bound to its Atlassian site. Choose a "
    "different site from the tracker page (Connect Jira), not by editing it."
)
_JIRA_TOKEN_PRESERVED_KEYS = ("cloud_id", "webhook_status", "manual_webhook")

PROBE_TIMEOUT_DETAIL = (
    f"The tracker did not respond within {int(PROBE_DEADLINE_S)} seconds. "
    "Check the URL and try again."
)
PROBE_BUSY_DETAIL = (
    "Too many tracker connection tests are running. Try again in a few seconds."
)
PROBE_RATE_LIMITED_DETAIL = (
    "Too many tracker connection tests. Wait a minute and try again."
)


def _probe_http_error(error: TrackerProbeError) -> HTTPException:
    """Map a connection-test refusal to a plain HTTP error.

    Args:
        error: Raised by :func:`run_tracker_probe`.

    Returns:
        503 with ``Retry-After`` when every slot is busy, 400 for a refused
        URL or a tracker that did not answer in time.
    """
    if isinstance(error, TrackerProbeBusyError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=PROBE_BUSY_DETAIL,
            headers={"Retry-After": str(PROBE_BUSY_RETRY_AFTER_S)},
        )
    if isinstance(error, TrackerTargetRefusedError):
        reason = error.strerror or "address not allowed"
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"This tracker URL is not allowed: {reason}.",
        )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=PROBE_TIMEOUT_DETAIL
    )


def _effective_url(details: Dict[str, Any]) -> Optional[str]:
    """The URL the client will use after ``connection_details`` are merged.

    Args:
        details: The merged connection details passed to the client.

    Returns:
        The effective ``url`` as a string, or None when absent.
    """
    value = details.get("url")
    return str(value) if value else None


def _probe_isolated(saved_tracker: Any, credential_source: Any) -> bool:
    """Whether a connection test may run on a private probe loop.

    Decided from server-side state only, never from request fields: managed
    grants and saved GitHub App / OAuth trackers resolve credentials through
    services bound to the API loop, so they stay on it. Everything else is
    isolated under the address guard.

    Args:
        saved_tracker: The caller's saved tracker row, or None.
        credential_source: The managed credential source, if any.

    Returns:
        False only for managed grants and saved OAuth trackers.
    """
    if credential_source is not None:
        return False
    stored_auth = getattr(saved_tracker, "auth_type", None)
    return stored_auth not in OAUTH_AUTH_TYPES


async def _limit_connection_tests(current_user: AuthUserResponse) -> None:
    """Charge one tracker connection test to the caller's per-user budget.

    Raises:
        RateLimitExceeded: 429 with ``Retry-After`` when over budget.
    """
    identity = getattr(current_user, "id", None) or getattr(
        current_user, "username", None
    )
    await enforce_async(
        TRACKER_CONNECTION_TEST,
        str(identity) if identity else None,
        detail=PROBE_RATE_LIMITED_DETAIL,
    )


def _jira_cloud_id_from_client(client: Any) -> Optional[str]:
    """Cloud id learned while testing a pasted token, if it is a real string.

    Async mocks grow attributes on access, so only a string is stored.
    """
    cloud_id = getattr(client, "cloud_id", None)
    if isinstance(cloud_id, str) and cloud_id.strip():
        return cloud_id.strip()
    return None


def _merge_jira_token_details(
    previous: Dict[str, Any],
    incoming: Dict[str, Any],
    *,
    reset_binding: bool,
) -> Dict[str, Any]:
    """Keep a scoped token's cloud id across a username edit.

    A new token or a new site URL drops the binding so the next request
    probes the site again. A pasted token is never copied into the details.
    """
    merged = dict(incoming)
    merged.pop("api_key", None)
    merged.pop("token", None)
    if reset_binding:
        for key in _JIRA_TOKEN_PRESERVED_KEYS:
            merged.pop(key, None)
        return merged
    for key in _JIRA_TOKEN_PRESERVED_KEYS:
        if key in previous and key not in merged:
            merged[key] = previous[key]
    return merged


def _reject_pasted_jira_gateway(*urls: object) -> None:
    """Refuse a Jira site URL that is the Atlassian API gateway."""
    from preloop.sync.trackers.jira import pasted_gateway_site_detail

    for url in urls:
        detail = pasted_gateway_site_detail(url)
        if detail:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _jira_manual_webhook(
    db: Session, tracker: Tracker, *, include_secret: bool
) -> Optional[JiraManualWebhook]:
    """Detail-only instructions for a webhook an admin must create.

    The organization signing secret is included only when ``include_secret``
    is true. Viewers still receive the callback URL and the event list.
    """
    details = tracker.connection_details or {}
    if details.get("webhook_status") != WEBHOOK_STATUS_MANUAL_REQUIRED:
        return None
    if tracker.tracker_type != TrackerType.JIRA.value:
        return None
    manual = details.get("manual_webhook")
    if not isinstance(manual, dict):
        manual = {}
    orgs = crud_organization.get_for_tracker(db, tracker_id=str(tracker.id))
    wanted = str(manual.get("organization_id") or "")
    org = next((item for item in orgs if str(item.id) == wanted), None)
    if org is None and orgs:
        org = orgs[0]
    if org is None or not org.webhook_secret:
        return None
    base = (os.getenv("PRELOOP_URL") or "").strip().rstrip("/")
    if base:
        url = f"{base}/api/v1/private/webhooks/jira/{org.id}"
    else:
        url = str(manual.get("url") or "")
    if not url:
        return None
    events = manual.get("events")
    if not isinstance(events, list) or not events:
        events = list(MANUAL_JIRA_WEBHOOK_EVENTS)
    return JiraManualWebhook(
        organization_id=str(org.id),
        url=url,
        secret=org.webhook_secret if include_secret else None,
        events=[str(event) for event in events],
    )


# OAuthAppInstallation.external_id is a BigInteger, so an id outside the signed
# 64-bit range can never match a stored installation.
_BIGINT_MAX = 2**63 - 1


def _connection_details_from_body(data: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve tracker connection details from a registration body.

    Registration historically read ``config``. The console now also sends
    ``connection_details``, which is what updates persist. Both keys are
    accepted during the deprecation window. A null ``connection_details``
    is absent and falls back to ``config``, matching tracker updates.
    When ``connection_details`` is an object, that object wins.

    Args:
        data: Parsed JSON body.

    Returns:
        The connection details mapping. Missing keys yield an empty dict.

    Raises:
        HTTPException: If the chosen value is present and not an object.
    """
    if "connection_details" in data and data["connection_details"] is not None:
        details = data["connection_details"]
        if not isinstance(details, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="connection_details must be an object",
            )
        return details
    config = data.get("config")
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="config must be an object (deprecated; send connection_details)",
        )
    logger.info("Tracker payload used deprecated 'config'; send 'connection_details'")
    return config


def _invalid_installation_id() -> HTTPException:
    """Build the bounded 400 shared by every malformed installation id."""
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            "github_installation_id must be the numeric installation ID "
            "returned by the GitHub App installation"
        ),
    )


def _installation_id_from_body(value: Any) -> int:
    """Normalise a ``github_installation_id`` request value to an int.

    The console carries the id as a string because it is read from the OAuth
    callback URL query string, while ``OAuthAppInstallation.external_id`` is a
    ``BigInteger``. Querying the column with the raw string makes PostgreSQL
    evaluate ``bigint = character varying`` and fail with an operator error, so
    the value is coerced here, at the request boundary, and a malformed value
    is rejected before it ever reaches the database.

    Args:
        value: The raw ``github_installation_id`` value from the request body.

    Returns:
        The installation id as a positive int.

    Raises:
        HTTPException: 400 if the value is not a positive integer.
    """
    # bool is an int subclass but is never a valid installation id.
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise _invalid_installation_id()
    if isinstance(value, str) and (not value.isascii() or not value.isdecimal()):
        raise _invalid_installation_id()
    try:
        installation_id = int(value)
    except ValueError:
        raise _invalid_installation_id() from None
    if not 0 < installation_id <= _BIGINT_MAX:
        raise _invalid_installation_id()
    return installation_id


def _apply_tracker_auth(
    tracker: Tracker, request_data: TrackerTestRequest
) -> Dict[str, Any]:
    """Resolve the credentials an existing tracker uses for a test request.

    The add/edit modal sends ``api_key: "unchanged"`` together with the tracker
    id. For API-token trackers the stored token is substituted. For OAuth App
    trackers there is no token: the client must be built the same way the
    scanner and ``get_tracker_client`` build it, with ``auth_type`` and the
    provider installation id so the factory uses installation tokens.

    Args:
        tracker: The persisted tracker the request refers to.
        request_data: The incoming test request; ``api_key`` is updated in place.

    Returns:
        Extra ``connection_details`` entries carrying the installation binding
        (empty for API-token trackers).

    Raises:
        HTTPException: If an OAuth App tracker lost its installation binding.
    """
    if (
        "linear" in {tracker.tracker_type, request_data.tracker_type.value}
        and tracker.tracker_type != request_data.tracker_type.value
    ):
        raise HTTPException(400, "Tracker type cannot change during discovery")
    if (
        tracker.tracker_type == TrackerType.BITBUCKET_DC.value
        or request_data.tracker_type == TrackerType.BITBUCKET_DC
    ):
        if tracker.tracker_type != request_data.tracker_type.value:
            raise HTTPException(
                status_code=400, detail="Tracker type cannot change during discovery"
            )
        stored = (tracker.connection_details or {}).get("instance_url") or tracker.url
        requested = (request_data.connection_details or {}).get(
            "instance_url"
        ) or request_data.url
        if str(stored).rstrip("/") != str(requested).rstrip("/"):
            raise HTTPException(
                status_code=400,
                detail="Stored credentials are bound to the Data Center instance",
            )
    if is_managed_tracker(tracker):
        # No token exists for a managed grant; the client resolves one per
        # request through the provider plugin bound to this tracker.
        request_data.api_key = ""
        details: Dict[str, Any] = {"auth_type": MANAGED_AUTH_TYPE}
        if tracker.tracker_type == TrackerType.JIRA.value:
            # The Atlassian site binding is owned by the provider plugin; a
            # request cannot point the grant at another site or origin.
            stored = tracker.connection_details or {}
            details.update(
                {
                    key: stored[key]
                    for key in MANAGED_JIRA_PINNED_KEYS
                    if stored.get(key) is not None
                }
            )
            details["username"] = ""
        return details
    if tracker.auth_type in OAUTH_AUTH_TYPES:
        installation = tracker.oauth_installation
        if installation is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Tracker is bound to an OAuth App installation that no "
                    "longer exists. Delete and re-create the tracker."
                ),
            )
        # Installation tokens are minted from the installation id; there is no
        # API key to send.
        request_data.api_key = ""
        return {
            "auth_type": tracker.auth_type,
            "github_installation_id": installation.external_id,
        }
    if request_data.api_key == "unchanged":
        request_data.api_key = tracker.resolved_api_key
    return {}


def _bitbucket_dc_details(
    *,
    api_key: str,
    auth_type: str,
    url: Optional[str],
    details: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Validate DC deployment policy before credentials reach any transport."""
    config = dict(details or {})
    instance_url = config.get("instance_url") or url
    if url and instance_url and str(url).rstrip("/") != str(instance_url).rstrip("/"):
        raise HTTPException(
            status_code=400, detail="Instance URL must match tracker URL"
        )
    config["instance_url"] = instance_url
    try:
        config = BitbucketDCConnectionDetails.model_validate(config).model_dump(
            exclude_none=True
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid Data Center connection details; use instance_url, version, project_key, repository_id, repository_slug and username only",
        ) from exc
    try:
        config = validate_bitbucket_dc_config(
            api_key=api_key, auth_type=auth_type, connection_details=config
        )
    except BitbucketDCConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return config


def _azure_devops_details(
    *, api_key: Optional[str], url: Optional[str], details: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Validate an Azure DevOps configuration before any network call.

    Args:
        api_key: The personal access token.
        url: The requested tracker URL; only ``https://dev.azure.com``.
        details: The requested connection details.

    Returns:
        Normalized connection details.

    Raises:
        HTTPException: 400 for an unusable or unsupported configuration.
    """
    try:
        return validate_azure_devops_config(
            api_key=api_key,
            auth_type="api_token",
            connection_details=details,
            url=url,
        )
    except AzureDevOpsConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _bitbucket_auth_details(
    tracker_type: TrackerType,
    request_data: TrackerTestRequest,
    tracker: Optional[Tracker],
) -> Dict[str, Any]:
    """Validate a Bitbucket test request and return its auth details.

    Args:
        tracker_type: The requested tracker type.
        request_data: The test request, with the stored token already
            substituted for ``"unchanged"``.
        tracker: The persisted tracker when editing, else None.

    Returns:
        ``{"auth_type": ...}`` for Bitbucket, empty for other types.

    Raises:
        HTTPException: 400 when the Bitbucket configuration is invalid.
    """
    if tracker_type == TrackerType.BITBUCKET_DC:
        auth_type = (
            tracker.auth_type if tracker else (request_data.auth_type or "api_token")
        )
        request_data.connection_details = _bitbucket_dc_details(
            api_key=request_data.api_key,
            auth_type=auth_type,
            url=str(request_data.url) if request_data.url else None,
            details=request_data.connection_details,
        )
        return {"auth_type": auth_type}
    if tracker_type == TrackerType.AZURE_DEVOPS:
        request_data.connection_details = _azure_devops_details(
            api_key=request_data.api_key,
            url=str(request_data.url) if request_data.url else None,
            details=request_data.connection_details,
        )
        request_data.url = AZURE_DEVOPS_BASE_URL
        return {"auth_type": "api_token"}
    if tracker_type != TrackerType.BITBUCKET:
        return {}
    auth_type = (
        tracker.auth_type
        if tracker is not None
        else (request_data.auth_type or "api_token")
    )
    if tracker is None and auth_type == MANAGED_AUTH_TYPE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=MANAGED_TRACKER_CREATE_DETAIL,
        )
    if tracker is not None and is_managed_tracker(tracker):
        if not str(
            (request_data.connection_details or {}).get("workspace") or ""
        ).strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Bitbucket tracker requires 'workspace' in connection_details.",
            )
        return {"auth_type": MANAGED_AUTH_TYPE}
    try:
        validate_bitbucket_config(
            api_key=request_data.api_key,
            auth_type=auth_type,
            connection_details=request_data.connection_details,
        )
    except BitbucketConfigError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return {"auth_type": auth_type}


def _merge_managed_jira_details(
    previous: Dict[str, Any], requested: Dict[str, Any]
) -> Dict[str, Any]:
    """Merge a console edit into a managed Jira tracker's details.

    The site binding (``cloud_id``, ``site_url``, ``site_name``) and the
    managed metadata are owned by the provider plugin: an edit may change
    other fields (scope, repository binding) but never rebinds the site,
    and never stores a username or token.

    Raises:
        HTTPException: 400 when the edit names a different site.
    """
    for key in ("cloud_id", "site_url"):
        if key in requested and str(requested[key] or "").rstrip("/") != str(
            previous.get(key) or ""
        ).rstrip("/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=MANAGED_JIRA_SITE_DETAIL,
            )
    merged = dict(requested)
    for key in MANAGED_JIRA_PINNED_KEYS + MANAGED_METADATA_KEYS:
        if key in previous:
            merged[key] = previous[key]
        else:
            merged.pop(key, None)
    merged["auth_type"] = MANAGED_AUTH_TYPE
    for key in ("username", "email", "api_key", "token", "token_expires_at"):
        merged.pop(key, None)
    return merged


def _unique_tracker_name(db: Session, *, base_name: str, account_id: str) -> str:
    """Return a tracker name that is unique within the account."""
    candidate = base_name
    suffix = 2
    while crud_tracker.get_by_name(
        db, name=candidate, account_id=account_id, include_deleted=False
    ):
        candidate = f"{base_name} ({suffix})"
        suffix += 1
    return candidate


class TrackerRegistrationBody(BaseModel):
    """Document the JSON parsed by register_tracker, including legacy config."""

    name: str
    type: str
    url: str | None = None
    auth_type: str = "api_token"
    api_key: str | None = Field(
        None,
        description="Required for API tokens",
        json_schema_extra={"writeOnly": True},
    )
    github_installation_id: int | str | None = Field(
        None, description="Required for GitHub App and OAuth App connections"
    )
    connection_details: dict[str, Any] | None = None
    config: dict[str, Any] | None = None
    scope_rules: list[dict[str, Any]] | None = None
    repository_hooks: bool = False


class TrackerCreateResponse(BaseModel):
    """Response model for tracker creation."""

    id: str
    warnings: Optional[List[str]] = None
    unlocked_tool_names: List[str] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


@router.post(
    "/trackers",
    status_code=status.HTTP_201_CREATED,
    response_model=TrackerCreateResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": TrackerRegistrationBody.model_json_schema()
                }
            },
        }
    },
)
@require_permission("create_trackers")
async def register_tracker(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> TrackerCreateResponse:
    """Register a new issue tracker.

    Args:
        tracker_data: Tracker registration data.
        background_tasks: Background tasks for sending emails.
        current_user: The current authenticated user.

    Returns:
        The registered tracker ID.

    Raises:
        HTTPException: If registration fails.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "create_trackers")
    )
    # Parse request body manually
    try:
        data = await request.json()

        # Extract fields from the raw data
        name = data.get("name")
        tracker_type_str = data.get("type")
        url_str = data.get("url")
        api_key = data.get("api_key")
        config = _connection_details_from_body(data)
        scope_rules_data = data.get("scope_rules") or []
        auth_type = data.get("auth_type", "api_token")
        github_installation_id = data.get("github_installation_id")

        # Validate required fields based on auth type
        if not name or not tracker_type_str:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing required fields: name, type",
            )

        # A managed grant is created by the provider's consent completion
        # endpoint; registering one here would need a token that must never be
        # pasted, and a pasted token is never silently converted either.
        if auth_type == MANAGED_AUTH_TYPE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=MANAGED_TRACKER_CREATE_DETAIL,
            )

        # For github_app auth, api_key is not required
        if auth_type == "api_token" and not api_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing required field: api_key (required for API token authentication)",
            )

        # For OAuth auth types, github_installation_id is required
        if auth_type in ("github_app", "oauth_app") and github_installation_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing required field: github_installation_id (required for OAuth authentication)",
            )

        # The console sends the id as a string (it comes from the OAuth
        # callback URL) and the installation column is a BIGINT, so normalise
        # it before it reaches the installation query.
        if auth_type in ("github_app", "oauth_app"):
            github_installation_id = _installation_id_from_body(github_installation_id)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error parsing request data: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tracker request format.",
        )

    # Convert tracker_type string to enum
    try:
        tracker_type = TrackerType(tracker_type_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tracker type. Select a supported tracker.",
        )

    if tracker_type == TrackerType.LINEAR:
        if auth_type != "api_token" or not api_key:
            raise HTTPException(400, "Linear requires a dedicated API key")
        url_str, config = "https://linear.app", {}

    # For Jira, ensure username is present in config
    if tracker_type == TrackerType.JIRA and (not config or "username" not in config):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Jira tracker requires 'username' in connection_details",
        )
    if tracker_type == TrackerType.JIRA:
        _reject_pasted_jira_gateway(
            url_str,
            (config or {}).get("url"),
            (config or {}).get("jira_url"),
            (config or {}).get("site_url"),
        )

    # Bitbucket: reject app passwords and incomplete configs before any
    # network call. create_tracker_client swallows errors, so validate here.
    extra_connection_details: Dict[str, Any] = {}
    if tracker_type == TrackerType.BITBUCKET_DC:
        config = _bitbucket_dc_details(
            api_key=api_key, auth_type=auth_type, url=url_str, details=config
        )
        url_str = config["instance_url"]
        extra_connection_details["auth_type"] = auth_type
    if tracker_type == TrackerType.AZURE_DEVOPS:
        config = _azure_devops_details(api_key=api_key, url=url_str, details=config)
        url_str = AZURE_DEVOPS_BASE_URL
        auth_type = "api_token"
        extra_connection_details["auth_type"] = auth_type
    if tracker_type == TrackerType.BITBUCKET:
        try:
            validate_bitbucket_config(
                api_key=api_key, auth_type=auth_type, connection_details=config
            )
        except BitbucketConfigError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        extra_connection_details["auth_type"] = auth_type

    # Create a tracker client to test the connection
    # For github_app auth, we need to resolve the installation_id to the actual GitHub installation ID
    resolved_github_installation_id = None
    permission_warnings = []
    installation: Optional[models.OAuthAppInstallation] = (
        None  # Set for OAuth auth types
    )

    await _limit_connection_tests(current_user)
    if auth_type in ("github_app", "oauth_app"):
        # OAuth auth types are only supported for GitHub trackers
        if tracker_type != TrackerType.GITHUB:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"OAuth authentication is only supported for GitHub trackers, not {tracker_type.value}",
            )

        # Look up the OAuth App installation to get the actual installation ID
        # Rollback expires ORM attributes; retain the scope for error logging.
        installation_account_id = current_user.account_id

        def lookup_installation() -> Optional[models.OAuthAppInstallation]:
            try:
                return crud_oauth_app_installation.get_by_provider_and_external_id(
                    db,
                    provider="github",
                    external_id=github_installation_id,
                    account_id=installation_account_id,
                )
            except SQLAlchemyError:
                # The session is unusable after a driver error. Reset it and
                # answer without echoing driver text back to the console.
                try:
                    db.rollback()
                except SQLAlchemyError:
                    logger.error("Failed to roll back installation lookup")
                logger.error(
                    "Failed to look up the GitHub App installation for account %s",
                    installation_account_id,
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=(
                        "Could not verify the GitHub App installation. "
                        "Please try again."
                    ),
                )

        installation = await run_db_off_loop(lookup_installation)

        if not installation:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="OAuth App installation not found",
            )

        resolved_github_installation_id = installation.external_id

    async def probe_connection() -> Any:
        """Build the client and test it; runs inside the probe bounds."""
        nonlocal config, permission_warnings
        if auth_type in ("github_app", "oauth_app"):
            # For github_app auth, create client with installation token support
            from preloop.sync.trackers.github import GitHubTracker

            client: Any = GitHubTracker(
                tracker_id="test-connection",
                api_key="",  # Not needed for github_app auth
                connection_details={
                    "url": str(url_str) if url_str else None,
                    **(config or {}),
                },
                auth_type="github_app",
                github_installation_id=resolved_github_installation_id,
            )
        else:
            # Create the client for api_token auth
            client = await create_tracker_client(
                tracker_type=tracker_type.value,
                tracker_id="test-connection",
                api_key=api_key,
                connection_details={
                    "url": str(url_str) if url_str else None,
                    **(config or {}),
                    **extra_connection_details,
                },
            )
            if client is None:
                raise ValueError(
                    f"Could not create a client for tracker type {tracker_type.value}"
                )

        # Test the connection
        connection_result = await client.test_connection()

        if not connection_result.connected:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to connect to tracker: {connection_result.message}",
            )

        if tracker_type == TrackerType.BITBUCKET_DC:
            # Persist the immutable ID learned from the server, so a later
            # slug rename cannot silently bind this PAT tracker to a new repo.
            resolved = getattr(client, "connection_details", None)
            if isinstance(resolved, dict):
                config = _bitbucket_dc_details(
                    api_key=api_key,
                    auth_type=auth_type,
                    url=url_str,
                    details={
                        key: value
                        for key, value in resolved.items()
                        if key in BitbucketDCConnectionDetails.model_fields
                    },
                )

        # For GitHub trackers with api_token auth, validate token permissions and warn about missing scopes
        if (
            tracker_type == TrackerType.GITHUB
            and auth_type == "api_token"
            and hasattr(client, "validate_token_permissions")
        ):
            # Extract organization identifiers from scope rules to check admin access
            org_identifiers = []
            for rule in scope_rules_data:
                if (
                    rule.get("scope_type") == "ORGANIZATION"
                    and rule.get("rule_type") == "INCLUDE"
                ):
                    identifier = rule.get("identifier")
                    if identifier:  # Only append valid identifiers
                        org_identifiers.append(identifier)

            # First, validate basic token permissions (scopes) without org-specific checks
            permission_result = await client.validate_token_permissions(None)

            if not permission_result["valid"]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"GitHub token validation failed: {', '.join(permission_result['errors'])}",
                )

            # Collect basic scope warnings
            permission_warnings = permission_result.get("warnings", [])

            # Now validate admin access for each organization in scope rules
            for org_id in org_identifiers:
                org_result = await client.validate_token_permissions(org_id)
                # Add org-specific warnings (skip duplicate scope warnings)
                for warning in org_result.get("warnings", []):
                    if warning not in permission_warnings:
                        permission_warnings.append(warning)
                # Add any org-specific errors as warnings (don't fail registration)
                for error in org_result.get("errors", []):
                    if error not in permission_warnings:
                        permission_warnings.append(error)

            if permission_warnings:
                logger.warning(
                    f"GitHub token permission warnings for tracker '{name}': {permission_warnings}"
                )
        return client

    try:
        client = await run_tracker_probe(
            probe_connection,
            url=_effective_url(
                {"url": str(url_str) if url_str else None, **(config or {})}
            ),
            # The GitHub App token service is bound to the API loop.
            isolate=auth_type not in OAUTH_AUTH_TYPES,
        )
    except TrackerProbeError as e:
        raise _probe_http_error(e)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error testing tracker connection: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to connect to tracker: {str(e)}",
        )

    # Create a new tracker in the database
    try:
        # Find current user's account using CRUD layer
        account = crud_account.get(db, id=current_user.account_id)
        if not account:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account not found",
            )

        # OAuth tracker registrations may reuse a default display name; pick a
        # unique variant instead of failing when names collide.
        if auth_type in ("github_app", "oauth_app"):
            unique_name = _unique_tracker_name(
                db, base_name=name, account_id=str(account.id)
            )
            if unique_name != name:
                logger.info(
                    "Renamed tracker from '%s' to '%s' for account %s",
                    name,
                    unique_name,
                    account.id,
                )
                name = unique_name
        else:
            existing_tracker = crud_tracker.get_by_name(
                db, name=name, account_id=account.id, include_deleted=False
            )
            if existing_tracker:
                logger.warning(
                    f"Tracker with name '{name}' already exists for account {account.id}"
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"A tracker with name '{name}' already exists for your account"
                    ),
                )

        # Log information before attempting to create the tracker
        logger.info(
            f"Creating new tracker: name='{name}', "
            f"type={tracker_type.value}, account_id={account.id}"
        )

        # Capture tracker gate state before insert so we can report newly
        # unlocked builtins (context-tax review prompt on the frontend).
        had_tracker = has_tracker(account, db)
        types_before = get_tracker_types(account, db)
        tool_configs = crud_tool_configuration.get_multi_by_account(
            db, account_id=str(account.id), limit=None
        )
        enabled_by_name = enabled_map_from_configs(tool_configs)

        # Validate scope rules before creating the tracker
        if scope_rules_data:
            is_valid, error_message = crud_tracker_scope_rule.validate_scope_rules(
                scope_rules_data
            )
            if not is_valid:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid scope rules: {error_message}",
                )

        # Create the tracker with the account reference and project selection fields
        scope_rules = []
        for rule in scope_rules_data:
            if hasattr(rule.get("scope_type"), "value"):
                rule["scope_type"] = rule["scope_type"].value
            if hasattr(rule.get("rule_type"), "value"):
                rule["rule_type"] = rule["rule_type"].value
            scope_rules.append(TrackerScopeRule(**rule))

        # For OAuth auth types, use the internal installation UUID
        # (installation is looked up earlier in the flow)
        oauth_installation_uuid = None
        if auth_type in ("github_app", "oauth_app") and installation:
            oauth_installation_uuid = installation.id

        # A scoped token's cloud id is learned during test_connection. Keep
        # the site URL as the tracker URL; links and the organization name
        # stay on that host. Never copy the token into connection_details.
        if tracker_type == TrackerType.JIRA:
            cloud_id = _jira_cloud_id_from_client(client)
            if cloud_id:
                config = dict(config or {})
                config["cloud_id"] = cloud_id
                config.pop("api_key", None)
                config.pop("token", None)

        # Persist via CRUD so credentials are encrypted at rest (never write
        # plaintext api_key columns from the endpoint).
        new_tracker = crud_tracker.create(
            db,
            obj_in={
                "name": name,
                "tracker_type": tracker_type.value,
                "url": str(url_str) if url_str else None,
                "api_key": api_key or None,
                "connection_details": config or {},
                "account_id": account.id,
                "is_active": True,
                "meta_data": {"repository_hooks": True}
                if data.get("repository_hooks") is True
                else {},
                "auth_type": auth_type,
                "oauth_installation_id": oauth_installation_uuid,
            },
        )
        if scope_rules:
            new_tracker.scope_rules = scope_rules
            db.commit()
            db.refresh(new_tracker)

        # Connecting a tracker does not create a Delivery Report flow. A user
        # adds the preset, or an operator enables it for the account.

        log_config_change(
            db,
            user=current_user,
            config_type="tracker",
            action="created",
            new_value={
                "id": str(new_tracker.id),
                "name": new_tracker.name,
                "type": new_tracker.tracker_type,
            },
        )

        # Send email notification
        if current_user.email and current_user.email_verified:
            background_tasks.add_task(
                send_tracker_registered_email,
                user_email=current_user.email,
                tracker_name=new_tracker.name,
                tracker_type=new_tracker.tracker_type,
            )

        # Send NATS event
        await event_bus_service.publish_task(
            "poll_tracker_on_demand", str(new_tracker.id)
        )

        types_after = get_tracker_types(account, db)
        unlocked = unlocked_tool_names_after_tracker(
            had_tracker=had_tracker,
            types_before=types_before,
            types_after=types_after,
            enabled_by_name=enabled_by_name,
        )

        return TrackerCreateResponse(
            id=str(new_tracker.id),
            warnings=permission_warnings or None,
            unlocked_tool_names=unlocked,
        )

    except IntegrityError as e:
        db.rollback()
        error_msg = str(e)
        constraint_info = ""
        if "unique constraint" in error_msg.lower():
            if "name" in error_msg.lower() and "account_id" in error_msg.lower():
                constraint_info = (
                    "A tracker with this name already exists for your account."
                )
            elif (
                "url" in error_msg.lower()
            ):  # Assuming URL might be unique per account too
                constraint_info = (
                    "A tracker with this URL already exists for your account."
                )
            else:
                constraint_info = (
                    "A duplicate entry exists (e.g., identifier conflict)."
                )
        logger.error("IntegrityError during tracker registration")
        detail_msg = f"Database constraint violation: {constraint_info or error_msg}"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail_msg,
        )
    except Exception as e:
        db.rollback()
        logger.error(
            f"Error registering tracker: {type(e).__name__}"
        )  # Use logger.exception for stack trace
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error registering tracker: {str(e)}",
        )


def _managed_states(
    db: Session, account_id: UUID, trackers: list[Any]
) -> dict[UUID, str]:
    """Project saved grants once per page independently of sync validation."""
    managed = [tracker for tracker in trackers if is_managed_tracker(tracker)]
    if not managed:
        return {}
    grants = crud_managed_oauth.grant_statuses(
        db, account_id=account_id, tracker_ids=[tracker.id for tracker in managed]
    )
    features = get_plugin_manager().get_enabled_features().get("features", {})
    states = {}
    for tracker in managed:
        provider = tracker.tracker_type
        grant = grants.get(tracker.id)
        if isinstance(tracker, models.Tracker):
            details = tracker.connection_details or {}
            bound = details.get("cloud_id" if provider == "jira" else "workspace")
            disconnected = details.get("managed_state") == "disconnected"
        else:
            bound = tracker.managed_bound
            disconnected = tracker.managed_disconnected
        if not features.get(managed_feature_flag(provider), False):
            state = "unavailable"
        elif grant == "active":
            state = (
                "connected"
                if bound
                else ("site_required" if provider == "jira" else "workspace_required")
            )
        elif grant != "invalidated" and disconnected:
            state = "disconnected"
        else:
            state = "reconnect_required"
        states[tracker.id] = state
    return states


def _tracker_responses(db: Session, trackers: List[Tracker]) -> List[TrackerResponse]:
    """Project authorization separately from validation without provider requests."""
    states = _managed_states(db, trackers[0].account_id, trackers) if trackers else {}
    result = []
    for tracker in trackers:
        payload = TrackerResponse.model_validate(tracker)
        if tracker.id in states:
            payload.authorization_state = states[tracker.id]
        result.append(payload)
    return result


@router.get("/trackers", response_model=List[TrackerResponse])
@require_permission("view_trackers")
def list_trackers(
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[TrackerResponse]:
    """List all non-deleted trackers for the current user."""
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    # Use CRUD layer to get trackers
    trackers = crud_tracker.get_for_account(db, account_id=account.id)
    return _tracker_responses(db, trackers)


@router.get("/trackers/{tracker_id}", response_model=TrackerResponse)
@require_permission("view_trackers")
def get_tracker(
    tracker_id: UUID4,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Tracker | TrackerResponse:
    """Get a non-deleted tracker by ID, ensuring it belongs to the current user."""
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    # Use CRUD layer to get tracker
    tracker = crud_tracker.get_by_id_and_account(
        db, id=str(tracker_id), account_id=account.id, include_deleted=False
    )

    if not tracker:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tracker not found or access denied",
        )

    manual = _jira_manual_webhook(
        db,
        tracker,
        include_secret=has_permission(current_user, "manage_trackers", db),
    )
    payload = _tracker_responses(db, [tracker])[0]
    payload.jira_manual_webhook = manual
    return payload


@router.put("/trackers/{tracker_id}", response_model=TrackerResponse)
@require_permission("edit_trackers")
async def update_tracker(
    tracker_id: UUID4,
    tracker_update: TrackerUpdate,  # Use new update schema
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Tracker:
    """Update an existing tracker."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "edit_trackers")
    )
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    # Use CRUD layer to get tracker
    tracker = crud_tracker.get_by_id_and_account(
        db, id=str(tracker_id), account_id=account.id, include_deleted=False
    )

    if not tracker:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tracker not found or access denied",
        )
    update_data = tracker_update.model_dump(exclude_unset=True)
    if tracker.tracker_type == "linear":
        update_data["url"] = "https://linear.app"
        update_data["connection_details"] = {}
        if "linear_webhook_secret" in update_data:
            update_data["jira_webhook_secret"] = update_data.pop(
                "linear_webhook_secret"
            )
    elif "linear_webhook_secret" in update_data:
        raise HTTPException(400, "Expected a Linear tracker")
    if (update_data.get("meta_data") or {}).get("repository_hooks") is True:
        update_data["meta_data"] = {
            **(tracker.meta_data or {}),
            "repository_hooks": True,
        }

    # Validate before scope or credential mutations; do not send a stored PAT
    # to a changed destination merely because its instance is also approved.
    if tracker.tracker_type == TrackerType.BITBUCKET_DC.value:
        config = _bitbucket_dc_details(
            api_key=(
                tracker.resolved_api_key
                if update_data.get("api_key") in (None, "unchanged")
                else update_data["api_key"]
            ),
            auth_type=tracker.auth_type,
            url=str(update_data.get("url") or tracker.url or ""),
            details=update_data.get("connection_details", tracker.connection_details),
        )
        previous = (tracker.connection_details or {}).get("instance_url") or tracker.url
        if str(config["instance_url"]).rstrip("/") != str(previous).rstrip("/"):
            raise HTTPException(
                status_code=400,
                detail="Create a new tracker to change the Data Center instance",
            )
        update_data["connection_details"] = config

    # Handle scope_rules separately
    if "scope_rules" in update_data:
        # Validate new scope rules before updating
        new_scope_rules_data = update_data.pop("scope_rules")
        if new_scope_rules_data is not None:
            is_valid, error_message = crud_tracker_scope_rule.validate_scope_rules(
                new_scope_rules_data
            )
            if not is_valid:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid scope rules: {error_message}",
                )

        # Delete existing scope rules using CRUD layer
        crud_tracker.delete_scope_rules(db, tracker_id=tracker.id)

        # Create new scope rules from the payload
        if new_scope_rules_data is not None:
            new_scope_rules = []
            for rule_data in new_scope_rules_data:
                if hasattr(rule_data.get("scope_type"), "value"):
                    rule_data["scope_type"] = rule_data["scope_type"].value
                if hasattr(rule_data.get("rule_type"), "value"):
                    rule_data["rule_type"] = rule_data["rule_type"].value
                new_scope_rules.append(TrackerScopeRule(**rule_data))
            tracker.scope_rules = new_scope_rules

    if update_data.get("api_key") == "unchanged":
        del update_data["api_key"]

    if is_managed_tracker(tracker):
        # A managed grant has no pasted token and keeps its managed identity:
        # editing scope or metadata never converts it, and a token cannot be
        # pasted over it. Reconnect/disconnect belong to the provider endpoints.
        if update_data.get("api_key"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=MANAGED_TRACKER_TOKEN_DETAIL,
            )
        details = update_data.get("connection_details")
        if tracker.tracker_type == TrackerType.JIRA.value:
            # The row URL is the grant's canonical instance; the provider
            # plugin owns it (reconnect checks it), the site lives in details.
            update_data.pop("url", None)
        if details is not None and tracker.tracker_type == TrackerType.JIRA.value:
            update_data["connection_details"] = _merge_managed_jira_details(
                dict(tracker.connection_details or {}), dict(details)
            )
            details = None
        if details is not None:
            previous = dict(tracker.connection_details or {})
            merged = dict(details)
            # Managed metadata (actor, state, token kind) is owned by the
            # provider service; keep it across console edits of other fields.
            for key in (
                "managed_oauth",
                "managed_state",
                "reconnect_reason",
                "actor",
                "token_kind",
                "provider",
            ):
                if key in previous and key not in merged:
                    merged[key] = previous[key]
            merged["auth_type"] = (
                previous.get("auth_type") or merged.get("auth_type") or "oauth_token"
            )
            merged.pop("token_expires_at", None)
            merged.pop("email", None)
            if (merged.get("api_url") or "").rstrip("/") not in (
                "",
                "https://api.bitbucket.org/2.0",
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Managed Bitbucket connections are pinned to the Bitbucket Cloud API origin.",
                )
            if not str(merged.get("workspace") or "").strip():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Bitbucket tracker requires 'workspace' in connection_details.",
                )
            update_data["connection_details"] = merged
    elif tracker.tracker_type == TrackerType.AZURE_DEVOPS.value and (
        "api_key" in update_data
        or "connection_details" in update_data
        or "url" in update_data
    ):
        api_key = update_data.get("api_key")
        token_changed = api_key not in (None, "unchanged")
        update_data["connection_details"] = carry_derived_details(
            tracker.connection_details,
            _azure_devops_details(
                api_key=tracker.resolved_api_key if not token_changed else api_key,
                url=str(update_data.get("url") or tracker.url or ""),
                details=(
                    update_data.get("connection_details")
                    if update_data.get("connection_details") is not None
                    else tracker.connection_details
                ),
            ),
            token_changed=token_changed,
        )
        update_data["url"] = AZURE_DEVOPS_BASE_URL
    elif tracker.tracker_type == TrackerType.BITBUCKET.value and (
        "api_key" in update_data or "connection_details" in update_data
    ):
        try:
            validate_bitbucket_config(
                api_key=update_data.get("api_key") or tracker.resolved_api_key,
                auth_type=tracker.auth_type,
                connection_details=(
                    update_data.get("connection_details")
                    if update_data.get("connection_details") is not None
                    else tracker.connection_details
                ),
            )
        except BitbucketConfigError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    if (
        not is_managed_tracker(tracker)
        and tracker.tracker_type == TrackerType.JIRA.value
    ):
        requested_url = update_data.get("url")
        incoming_details = update_data.get("connection_details")
        detail_urls: tuple[object, ...] = ()
        if isinstance(incoming_details, dict):
            detail_urls = tuple(
                incoming_details.get(key) for key in ("url", "jira_url", "site_url")
            )
        _reject_pasted_jira_gateway(requested_url, *detail_urls)
        url_changed = requested_url is not None and str(requested_url).rstrip(
            "/"
        ) != str(tracker.url or "").rstrip("/")
        token_changed = "api_key" in update_data
        incoming = update_data.get("connection_details")
        if isinstance(incoming, dict) or url_changed or token_changed:
            if not isinstance(incoming, dict):
                incoming = {
                    key: value
                    for key, value in dict(tracker.connection_details or {}).items()
                    if key not in _JIRA_TOKEN_PRESERVED_KEYS
                }
            update_data["connection_details"] = _merge_jira_token_details(
                dict(tracker.connection_details or {}),
                dict(incoming),
                reset_binding=url_changed or token_changed,
            )

    # Special handling if api_key is updated - revalidate connection.
    api_key_updated = "api_key" in update_data
    if api_key_updated:
        update_data["is_valid"] = False
        update_data["last_validation"] = None
        update_data["validation_message"] = "API key updated, revalidation needed."
        logger.info(
            "API key updated for tracker %s, marked for revalidation.", tracker.id
        )

    try:
        logger.info("Updating tracker %s fields: %s", tracker_id, sorted(update_data))
        # Route through CRUD so credential fields encrypt via Secret Service.
        tracker = crud_tracker.update(db, db_obj=tracker, obj_in=update_data)

        log_config_change(
            db,
            user=current_user,
            config_type="tracker",
            action="updated",
            new_value={
                "id": str(tracker.id),
                "name": tracker.name,
                "type": tracker.tracker_type,
            },
        )

        # Send NATS event (convert UUID to string for JSON serialization)
        await event_bus_service.publish_task("poll_tracker_on_demand", str(tracker.id))

        return tracker
    except IntegrityError as e:
        db.rollback()
        logger.error(
            f"IntegrityError updating tracker {tracker_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Update failed due to database constraint.",
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating tracker {tracker_id}: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error updating tracker.",
        )


@router.post(
    "/trackers/{tracker_id}/sync",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TrackerSyncResponse,
    responses={503: {"description": "Sync could not be queued"}},
)
@require_permission("edit_trackers")
async def sync_tracker(
    tracker_id: UUID4,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> TrackerSyncResponse:
    """Queue a background sync for an existing tracker."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "edit_trackers")
    )
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    tracker = crud_tracker.get_by_id_and_account(
        db, id=str(tracker_id), account_id=account.id, include_deleted=False
    )
    if not tracker:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tracker not found or access denied",
        )

    task_id = uuid4()
    try:
        ack = await event_bus_service.publish_task(
            "poll_tracker_on_demand", str(tracker.id), task_id=str(task_id)
        )
    except Exception as exc:
        logger.error(
            "Failed to queue tracker sync: task_id=%s error_type=%s",
            task_id,
            type(exc).__name__,
        )
        ack = None
    if ack is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sync could not be queued. Please retry.",
        )
    return TrackerSyncResponse(tracker_id=tracker.id, task_id=task_id)


@router.delete("/trackers/{tracker_id}", status_code=status.HTTP_200_OK)
@require_permission("delete_trackers")
async def delete_tracker(
    tracker_id: UUID4,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    hard_delete: bool = False,
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Delete a tracker by ID (soft delete by default, hard delete if specified)."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "delete_trackers")
    )
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    # Use CRUD layer to get tracker, including potentially soft-deleted ones if hard_delete is true
    tracker = crud_tracker.get_by_id_and_account(
        db, id=str(tracker_id), account_id=account.id, include_deleted=hard_delete
    )

    if not tracker:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tracker not found or access denied",
        )

    if hard_delete:
        logger.warning(
            f"Performing hard delete for tracker ID: {tracker.id} for user: {current_user.username}"
        )
        # TODO: Consider implications - delete related orgs/projects/issues?
        # Cascade might handle this, but needs verification.
        db.delete(tracker)
        message = "Tracker hard deleted successfully"
    else:
        if tracker.is_deleted:
            # Already soft-deleted, maybe return 200 OK or 404? Let's return OK.
            message = "Tracker already soft deleted"
        else:
            logger.info(
                f"Performing soft delete for tracker ID: {tracker.id} for user: {current_user.username}"
            )
            tracker.is_deleted = True
            tracker.is_active = False  # Also mark as inactive
            db.add(tracker)
            message = "Tracker soft deleted successfully"

    try:
        tracker_name = tracker.name  # capture before potential flush
        db.commit()

        log_config_change(
            db,
            user=current_user,
            config_type="tracker",
            action="deleted",
            old_value={"id": str(tracker_id), "name": tracker_name},
        )

        # Trigger webhook cleanup task
        logger.info(f"Scheduling webhook cleanup for deleted tracker {tracker_id}")
        await event_bus_service.publish_task(
            "cleanup_tracker_webhooks", str(tracker_id)
        )

        return {"message": message}
    except Exception as e:
        db.rollback()
        logger.error(
            f"Error during tracker deletion (ID: {tracker_id}): {type(e).__name__}"
        )  # Use logger.exception for stack trace
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error deleting tracker.",
        )


@router.post("/trackers/test-and-list-orgs", response_model=TrackerTestResponse)
@require_permission("manage_trackers")
async def test_connection_and_list_orgs(
    test_data: TrackerTestRequest,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> TrackerTestResponse:
    """
    Tests connection to a tracker and lists accessible organizations/groups.
    This endpoint does not fetch the projects within each organization.
    """
    logger.info(
        f"User {current_user.username} testing tracker connection for type {test_data.tracker_type.value}"
    )
    await _limit_connection_tests(current_user)
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    auth_details: Dict[str, Any] = {}
    if test_data.tracker_id:
        # Use CRUD layer to get tracker
        tracker = crud_tracker.get_by_id_and_account(
            db, id=test_data.tracker_id, account_id=account.id, include_deleted=False
        )
        if not tracker:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tracker not found or access denied",
            )
        auth_details = _apply_tracker_auth(tracker, test_data)
    try:
        auth_details.update(
            _bitbucket_auth_details(
                test_data.tracker_type,
                test_data,
                tracker if test_data.tracker_id else None,
            )
        )
    except HTTPException as e:
        return TrackerTestResponse(success=False, message=str(e.detail), orgs=[])
    test_url = str(test_data.url) if test_data.url else None
    test_details = {
        "url": test_url,
        **(test_data.connection_details or {}),
        **auth_details,
    }
    test_credential_source = (
        tracker_credential_source(tracker) if test_data.tracker_id else None
    )
    username = current_user.username
    user_id = current_user.id

    async def probe_connection() -> TrackerTestResponse:
        """Build the client and list organizations inside the probe bounds."""
        client = await create_tracker_client(
            tracker_type=test_data.tracker_type.value,
            tracker_id="test-connection",
            raise_on_error=True,
            api_key=test_data.api_key,
            connection_details=test_details,
            credential_source=test_credential_source,
        )
        if not client:
            raise ValueError(
                f"Could not create client for type {test_data.tracker_type.value}"
            )

        connection_result = await client.test_connection()
        if not connection_result.connected:
            logger.warning("Tracker connection test failed: user_id=%s", user_id)
            return TrackerTestResponse(
                success=False, message=connection_result.message, orgs=[]
            )

        logger.info(f"Connection test successful for user {username}")

        orgs = await client.get_organizations()
        if len(orgs) == 1:
            projects = await client.get_projects(orgs[0]["id"])
            orgs[0]["children"] = [
                ProjectIdentifier(
                    id=p["id"],
                    name=p["name"],
                    identifier=p["id"],
                    key=p.get("key"),
                    type="project",
                    group=p.get("group"),
                    can_register_hook=p.get("can_register_hook"),
                    can_post_review=p.get("can_post_review"),
                )
                for p in projects
            ]
        return TrackerTestResponse(
            success=True,
            message=(
                connection_result.message
                if test_data.tracker_type == TrackerType.BITBUCKET_DC
                else "Connection successful!"
            ),
            orgs=orgs,
        )

    try:
        return await run_tracker_probe(
            probe_connection,
            url=_effective_url(test_details),
            isolate=_probe_isolated(
                tracker if test_data.tracker_id else None, test_credential_source
            ),
        )
    except TrackerProbeError as e:
        logger.warning(
            "Tracker connection test refused: user_id=%s tracker_type=%s reason=%s",
            user_id,
            test_data.tracker_type.value,
            type(e).__name__,
        )
        raise _probe_http_error(e)
    except (
        TrackerAuthenticationError,
        TrackerConnectionError,
        TrackerPermissionError,
    ) as e:
        logger.warning(
            "Tracker validation failed: user_id=%s tracker_type=%s error_type=%s",
            current_user.id,
            test_data.tracker_type.value,
            type(e).__name__,
        )
        if isinstance(e, TrackerPermissionError):
            message = (
                "GitLab denied access. Check the token's api scope and group permissions."
                if test_data.tracker_type == TrackerType.GITLAB
                else "Access denied. Check your tracker credentials and permissions."
            )
        elif isinstance(e, TrackerAuthenticationError):
            message = (
                "GitLab rejected the access token. It may be expired, revoked, or invalid. "
                "Enter a new token with the api scope and access to the selected group."
                if test_data.tracker_type == TrackerType.GITLAB
                else "Authentication failed. Check your tracker credentials and try again."
            )
        else:
            message = "Could not connect to the tracker. Check the URL and try again."
        return TrackerTestResponse(success=False, message=message, orgs=[])
    except Exception as e:
        logger.error(
            f"Error during tracker org list for user {current_user.username}: {type(e).__name__}"
        )
        return TrackerTestResponse(
            success=False, message=f"An unexpected error occurred: {e}", orgs=[]
        )


@router.post("/trackers/list-projects-for-org", response_model=List[ProjectIdentifier])
@require_permission("manage_trackers")
async def list_projects_for_org(
    project_data: TrackerTestRequest,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[ProjectIdentifier]:
    """
    Lists projects for a specific organization/group within a tracker.
    """
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User account not found"
        )

    logger.info(
        f"User {current_user.username} listing projects for org {project_data.organization_identifier} "
        f"in tracker type {project_data.tracker_type.value}"
    )
    await _limit_connection_tests(current_user)
    auth_details: Dict[str, Any] = {}
    if project_data.tracker_id:
        # Use CRUD layer to get tracker
        tracker = crud_tracker.get_by_id_and_account(
            db, id=project_data.tracker_id, account_id=account.id, include_deleted=False
        )
        if not tracker:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tracker not found or access denied",
            )
        auth_details = _apply_tracker_auth(tracker, project_data)
    auth_details.update(
        _bitbucket_auth_details(
            project_data.tracker_type,
            project_data,
            tracker if project_data.tracker_id else None,
        )
    )
    saved_tracker = tracker if project_data.tracker_id else None
    credential_source = (
        tracker_credential_source(tracker) if project_data.tracker_id else None
    )
    username = current_user.username
    # Everything needed from the database is resolved above. Release the pooled
    # connection before the (slow, possibly failing) provider round trip so a
    # misbehaving client cannot exhaust the pool (preloop#1762).
    db.close()
    if project_data.url and not project_data.url.endswith("/"):
        project_data.url = project_data.url + "/"
    list_url = str(project_data.url) if project_data.url else None
    list_details = {
        "url": list_url,
        **(project_data.connection_details or {}),
        **auth_details,
    }

    async def probe_projects() -> List[ProjectIdentifier]:
        """Build the client and list projects inside the probe bounds."""
        # create_tracker_client swallows configuration errors and returns
        # None, which is the 400 below.
        client = await create_tracker_client(
            tracker_type=project_data.tracker_type.value,
            tracker_id="list-projects",
            api_key=project_data.api_key,
            connection_details=list_details,
            credential_source=credential_source,
        )
        if not client:
            raise HTTPException(
                status_code=400, detail="Could not create tracker client"
            )
        return await client.get_projects(project_data.organization_identifier)

    try:
        return await run_tracker_probe(
            probe_projects,
            url=_effective_url(list_details),
            isolate=_probe_isolated(saved_tracker, credential_source),
        )
    except TrackerProbeError as e:
        raise _probe_http_error(e)
    except HTTPException:
        raise
    except Exception as e:
        # Only the provider round trip maps to a gateway failure.
        logger.error(
            f"Error listing projects for org for user {username}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The tracker could not list projects: {_first_line(e)}",
        )


def _first_line(error: Exception) -> str:
    """A short, single-line error reason for API responses."""
    return (str(error).splitlines() or [type(error).__name__])[0][:200]


@router.post("/work/trackers/preview")
@require_permission("view_trackers")
def preview_tracker_scope(
    draft: TrackerDraft,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> TrackerPreview:
    """Compare proposed and saved project rules without contacting the provider."""
    ensure_permission_in_oss(db, current_user, "view_trackers")
    return tracker_preview(db, current_user, draft)


@router.post("/work/trackers/preset-preview")
@require_permission("execute_flows")
def preview_tracker_preset(
    draft: PresetDraft,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> PresetPreview:
    """Evaluate the bound preset without creating a flow, key or execution."""
    ensure_permission_in_oss(db, current_user, "execute_flows")
    return preset_preview(db, current_user, draft)


@router.get("/work/trackers")
@require_permission("view_trackers")
def tracker_inventory(
    tracker_id: UUID | None = None,
    projects: bool = False,
    preferred: str = "",
    provider: str = "",
    search: str = "",
    state: str = "",
    since: datetime | None = None,
    sort: str = "name",
    count: bool = False,
    hook_preview: bool = False,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=50),
    db: Session = Depends(get_db_session),
    current_user: AuthUserResponse = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Read the scoped list or its count without credential-bearing fields.

    Use hook_preview with a single tracker's pending project count for a
    short-lived continuation. No hook is attempted during this read.
    """
    if hook_preview:
        if not (tracker_id and projects and count and state == "pending") or (
            search or since or preferred or provider
        ):
            raise HTTPException(422, "Preview missing hooks for one tracker.")
        batch = _missing_hook_batch(db, current_user, tracker_id)
        return {
            "tracker_id": tracker_id,
            "tracker_type": batch.tracker.tracker_type,
            "name": batch.tracker.name,
            "matched": batch.count,
            "continuation": batch.continuation,
        }
    result = tracker_work(
        db,
        current_user.account_id,
        tracker_id=tracker_id,
        projects=projects,
        preferred=preferred,
        search=search,
        state=state,
        since=since,
        count=count,
        cursor=cursor,
        limit=limit,
        sort=sort,
        provider=provider,
    )
    if count:
        return result
    items = []
    states = (
        {}
        if projects
        else _managed_states(db, current_user.account_id, result["items"])
    )
    hide_counts = projects and not has_permission(current_user, "view_issues", db)
    for row in result["items"]:
        item = dict(row._mapping)
        url = item.pop("url", None)
        if url:
            try:
                item["host"] = urlsplit(url).hostname
            except ValueError:
                item["host"] = None
        if not projects:
            item.pop("managed_bound", None)
            item.pop("managed_disconnected", None)
            if row.id in states:
                item["authorization_state"] = states[row.id]
                item.pop("token_expires_at", None)
            expiry = classify_token_expiry(item.get("token_expires_at"))
            if expiry:
                item["token_expiry_status"] = expiry
        if hide_counts:
            item.pop("open_issues", None)
        items.append(item)
    result["items"] = items
    if tracker_id and not projects:
        if not items:
            raise HTTPException(404, "Tracker unavailable.")
        items[0]["scope"] = scope_summary(db, current_user.account_id, tracker_id)
        if has_permission(current_user, "view_flows", db):
            items[0].update(tracker_context(db, current_user.account_id, tracker_id))
    return result


def _check_hook(
    db: Session,
    current_user: AuthUserResponse,
    tracker_id: UUID,
    project: models.Project,
) -> str:
    """Reconcile one visible repository and record only its subscription.

    Args:
        db: Database session.
        current_user: Caller, already checked for ``edit_trackers``.
        tracker_id: Tracker that owns the repository.
        project: Visible repository of that tracker.

    Returns:
        The recorded subscription state. Registration never proves delivery.
    """
    from preloop.tools.utils import run_async

    provider = project.organization.tracker.tracker_type
    if provider in {"bitbucket_dc", "azure_devops"}:
        from .azure_devops_webhooks import (
            AzureDevOpsWebhookRegisterRequest,
            register_azure_devops_webhook,
        )
        from .bitbucket_dc_webhooks import (
            BitbucketDCWebhookRegisterRequest,
            register_bitbucket_dc_webhook,
        )

        try:
            if provider == "azure_devops":
                register_azure_devops_webhook(
                    tracker_id=tracker_id,
                    body=AzureDevOpsWebhookRegisterRequest(repository=project.slug),
                    db=db,
                    current_user=current_user,
                )
            else:
                register_bitbucket_dc_webhook(
                    tracker_id=tracker_id,
                    body=BitbucketDCWebhookRegisterRequest(repository=project.slug),
                    db=db,
                    current_user=current_user,
                )
            status = "registered"
        except HTTPException as exc:
            if exc.status_code not in (403, 409):
                raise
            status = "manual"
        record_subscription(db, tracker_id, project.id, status)
        return status
    client = run_async(
        get_tracker_client(project.organization_id, project.id, db, current_user)
    )
    state: str = run_async(reconcile_project(db, client, project))
    return state


@router.post("/work/trackers/{tracker_id}/hooks/{project_id}")
@require_permission("edit_trackers")
def check_project_hook(
    tracker_id: UUID,
    project_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: AuthUserResponse = Depends(get_current_active_user),
) -> dict[str, str]:
    """Reconcile a single visible target. Registration never proves delivery."""
    ensure_permission_in_oss(db, current_user, "edit_trackers")
    project = visible_project(db, current_user.account_id, tracker_id, project_id)
    if not project:
        raise HTTPException(404, "Project unavailable.")
    return {"subscription": _check_hook(db, current_user, tracker_id, project)}


MISSING_HOOK_BATCH = 10


class MissingHookCheck(BaseModel, extra="forbid"):
    """Consent from the pending count or the last completed batch."""

    continuation: str = Field(min_length=1, max_length=1024)


@dataclass(frozen=True)
class _HookBatch:
    tracker: models.Tracker
    count: int
    targets: list[MissingHookTarget]
    continuation: str | None


def _missing_hook_batch(
    db: Session,
    user: AuthUserResponse,
    tracker_id: UUID,
    continuation: str | None = None,
) -> _HookBatch:
    """Bind the pending count and each continuation to one authorized snapshot.

    Args:
        db: Database session.
        user: Current account member.
        tracker_id: Tracker being reviewed.
        continuation: Signed scope of all unprocessed targets, absent at preview.

    Returns:
        The first ten frozen identities and a signed digest. At preview the
        digest covers all rows. At apply it covers only the untouched suffix
        of the very same read, before any provider calls.

    Raises:
        HTTPException: Access, grant, expiry or membership check failed.
    """
    if not all(
        holds_permission(db, user, p) for p in ("view_trackers", "edit_trackers")
    ):
        raise HTTPException(403, "Tracker access required.")
    tracker = crud_tracker.get_by_id_and_account(
        db,
        id=str(tracker_id),
        account_id=str(user.account_id),
        include_deleted=False,
    )
    if not tracker:
        raise HTTPException(404, "Tracker unavailable.")
    audience = "missing-hooks/" + hook_revision(db, tracker, user.account_id, user.id)
    after = None
    expires = int((datetime.now(UTC) + SELECTION_TTL).timestamp())
    if continuation:
        try:
            claims = jwt.decode(
                continuation,
                settings.security.secret_key,
                algorithms=["HS256"],
                audience=audience,
                options={"require": ["aud", "exp", "scope", "after"]},
            )
            after = UUID(claims["after"]) if claims["after"] else None
            expires = claims["exp"]
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise HTTPException(409, "Review missing hooks again.") from exc

    targets: list[MissingHookTarget] = []
    whole, remaining = hashlib.sha256(), hashlib.sha256()
    count = 0
    for target in missing_hook_projects(db, user.account_id, tracker_id, after=after):
        # These adapters fall back to a configured default without an address.
        if tracker.tracker_type in {"bitbucket_dc", "azure_devops"} and not target.slug:
            raise HTTPException(409, "Missing repository address.")
        row = json.dumps(target, default=str).encode()
        whole.update(row)
        count += 1
        if count <= MISSING_HOOK_BATCH:
            targets.append(target)
        else:
            remaining.update(row)
    if continuation and claims["scope"] != whole.hexdigest():
        raise HTTPException(
            409, "The repositories changed. Review missing hooks again."
        )
    token = None
    if count and (not continuation or count > len(targets)):
        token = jwt.encode(
            {
                "aud": audience,
                "exp": expires,
                "after": str(targets[-1].id) if continuation else "",
                "scope": (remaining if continuation else whole).hexdigest(),
            },
            settings.security.secret_key,
            algorithm="HS256",
        )
    return _HookBatch(tracker, count, targets, token)


@router.post("/work/trackers/{tracker_id}/hooks")
@require_permission("edit_trackers")
def check_missing_hooks(
    tracker_id: UUID,
    body: MissingHookCheck,
    db: Session = Depends(get_db_session),
    current_user: AuthUserResponse = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Attempt registration for up to ten repositories in the confirmed scope.

    Only a pending count preview or the last successful batch can authorize
    the next page. A changed scope or uncertain result ends this pass.
    Registration alone never verifies delivery.
    """
    ensure_permission_in_oss(db, current_user, "edit_trackers")
    batch = _missing_hook_batch(db, current_user, tracker_id, body.continuation)
    tracker_revision = batch.tracker.last_updated
    outcomes: dict[str, int] = {}
    failed = changed = False
    for target in batch.targets:
        try:
            project = claim_missing_hook(
                db, current_user.account_id, tracker_id, target, tracker_revision
            )
            if project is None:
                changed = True
                break
            state = _check_hook(db, current_user, tracker_id, project)
        except Exception as exc:  # Never retry a provider request of unknown outcome.
            logger.warning(
                "Missing hook check stopped for tracker %s: %s",
                tracker_id,
                type(exc).__name__,
            )
            failed = True
            break
        outcomes[state] = outcomes.get(state, 0) + 1
    checked = sum(outcomes.values())
    return {
        "checked": checked,
        "outcomes": outcomes,
        "continuation": None if failed or changed else batch.continuation,
        "remaining": batch.count - checked,
        "failed": failed or changed,
        **({"changed": True} if changed else {}),
    }


@router.get(
    "/work/installations/{installation_id}/projects",
    response_model=list[ProjectIdentifier],
)
@require_permission("manage_trackers")
def installation_projects(
    installation_id: int,
    db: Session = Depends(get_db_session),
    current_user: AuthUserResponse = Depends(get_current_active_user),
) -> list[ProjectIdentifier]:
    """Preview repositories for the selected, account-bound GitHub installation."""
    from anyio import from_thread

    from preloop.sync.exceptions import TrackerError
    from preloop.sync.trackers.github import GitHubTracker

    from_thread.run(_limit_connection_tests, current_user)
    installation = crud_oauth_app_installation.get_by_provider_and_external_id(
        db,
        provider="github",
        external_id=installation_id,
        account_id=current_user.account_id,
    )
    if not installation or installation.is_suspended:
        raise HTTPException(404, "Installation unavailable.")
    client = GitHubTracker(
        tracker_id="scope-preview",
        api_key="",
        connection_details={},
        auth_type="github_app",
        github_installation_id=installation.external_id,
    )
    try:
        projects = from_thread.run(client.get_projects, str(installation.target_id))
    except TrackerError as exc:
        raise HTTPException(502, "Check this installation and retry.") from exc
    return [
        ProjectIdentifier(
            id=str(p["id"]),
            identifier=str(p["id"]),
            name=p["name"],
            can_post_review=(installation.permissions or {}).get("pull_requests")
            == "write",
        )
        for p in projects
    ]

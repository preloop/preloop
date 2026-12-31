"""Common utility functions for the Preloop API."""

import logging
import os
from functools import cache
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

import yaml
from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    CRUDOrganization,
    CRUDProject,
    crud_account,
    crud_tracker_scope_rule,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.issue_compliance import CompliancePromptMetadata
from preloop.services.managed_credentials import tracker_credential_source
from preloop.sync.exceptions import (
    TrackerAuthenticationError,
    TrackerError,
    TrackerPermissionError,
)
from preloop.sync.trackers import create_tracker_client
from preloop.sync.trackers.base import BaseTracker
from preloop.utils.tracker_scope import (
    jira_scope_site,
    organization_scope_identifier,
    project_scope_identifiers,
)

logger = logging.getLogger(__name__)

Account = models.Account
User = models.User
Organization = models.Organization
Project = models.Project

# Initialize CRUD operations
crud_organization = CRUDOrganization(Organization)
crud_project = CRUDProject(Project)


def tracker_request_http_error(
    error: TrackerError, *, tracker_type: str
) -> HTTPException:
    """Translate tracker failures without exposing provider bodies or secrets.

    Args:
        error: Typed failure from client construction or a provider request.
        tracker_type: Provider whose connection needs attention.

    Returns:
        An actionable 4xx for credentials or permissions, otherwise a 502.
    """
    if isinstance(error, TrackerAuthenticationError):
        detail = (
            "GitLab rejected the access token. Edit the tracker and enter a valid "
            "personal, group, or project access token with the api scope."
            if tracker_type == "gitlab"
            else "Tracker authentication failed. Edit the tracker and reconnect "
            "or replace its credentials."
        )
        # The user's Preloop session is valid; the saved provider token is not.
        return HTTPException(status_code=400, detail=detail)
    if isinstance(error, TrackerPermissionError):
        detail = (
            "GitLab denied access. Check the token's api scope and access to "
            "the selected group and project."
            if tracker_type == "gitlab"
            else "Tracker access denied. Check the saved credentials' permissions "
            "for this project."
        )
        return HTTPException(status_code=403, detail=detail)
    return HTTPException(status_code=502, detail="Tracker request failed")


def azure_devops_repo_full_name(config: Dict[str, Any], project: Any) -> str:
    """Return a project's ``org/project/repo`` if it is inside the binding.

    Args:
        config: The tracker's connection details (``organization`` and the
            optional ``project`` / ``repository`` binding).
        project: The Preloop project row.

    Returns:
        The repository full name.

    Raises:
        HTTPException: 403 when the repository is outside the tracker's
            organization, bound project or bound repository.
    """
    full_name = (project.meta_data or {}).get("full_name") or project.slug
    parts = str(full_name or "").split("/")
    bound_project = config.get("project")
    bound_repository = config.get("repository")
    if (
        len(parts) != 3
        or parts[0].casefold() != str(config.get("organization") or "").casefold()
        or (bound_project and parts[1].casefold() != str(bound_project).casefold())
        or (
            bound_repository and parts[2].casefold() != str(bound_repository).casefold()
        )
    ):
        raise HTTPException(
            403, "Repository is outside the Azure DevOps tracker binding"
        )
    return str(full_name)


def project_scope_denial(
    db: Session,
    tracker: Any,
    organization: Any,
    project: Any,
    scope_rules: Optional[List[Any]] = None,
) -> Optional[str]:
    """Say why a project is outside its tracker's scope, or None when inside.

    The organization must be in scope and project exclusions take precedence.
    A Jira project inclusion implies its site. When project-level includes
    exist, the project must be one of them.

    Args:
        db: Database session.
        tracker: The project's tracker.
        organization: The project's organization.
        project: The project to check.
        scope_rules: The tracker's scope rules when the caller already has
            them (checking many projects); read from the database otherwise.

    Returns:
        The access-denied detail, or None when the project is in scope.
    """
    if scope_rules is None:
        scope_rules = crud_tracker_scope_rule.get_by_tracker(
            db, tracker_id=tracker.id, account_id=tracker.account_id
        )
    org_identifier = organization_scope_identifier(
        tracker.tracker_type, organization.identifier
    )
    scope_identifiers = project_scope_identifiers(
        tracker.tracker_type,
        project.identifier,
        jira_key=project.slug if tracker.tracker_type == "jira" else None,
    )
    org_rules = {
        rule.rule_type
        for rule in scope_rules
        if rule.scope_type == "ORGANIZATION"
        and organization_scope_identifier(tracker.tracker_type, rule.identifier)
        == org_identifier
    }
    project_rules = [rule for rule in scope_rules if rule.scope_type == "PROJECT"]
    includes = [rule for rule in project_rules if rule.rule_type == "INCLUDE"]
    if "EXCLUDE" in org_rules:
        return "Access denied: Organization is explicitly excluded."
    implied_site = bool(includes) and org_identifier == jira_scope_site(tracker)
    if not implied_site and "INCLUDE" not in org_rules:
        return "Access denied: Organization is not included in tracker scope."
    if any(
        rule.rule_type == "EXCLUDE" and rule.identifier in scope_identifiers
        for rule in project_rules
    ):
        return "Access denied: Project is explicitly excluded."
    if includes and not any(rule.identifier in scope_identifiers for rule in includes):
        return "Access denied: Project is not in the tracker's include list."
    return None


def resolve_tracker_project(
    organization_id: Union[str, UUID],
    project_id: Union[str, UUID],
    db: Session,
    account_id: Any,
) -> tuple[Any, Project]:
    """Resolve the organization and project a tracker call is addressed to.

    The one place that turns the two identifiers of a tracker call into
    rows, so that anything shown before such a call names the same project.

    Args:
        organization_id: The organization ID or identifier.
        project_id: The project ID, slug or identifier.
        db: Database session.
        account_id: The account both must belong to.

    Returns:
        The organization and the project inside it.

    Raises:
        HTTPException: If the organization or the project is not found.
    """
    # Check if organization_id is a UUID or an identifier
    if isinstance(organization_id, UUID) or (
        isinstance(organization_id, str) and len(organization_id) == 36
    ):
        organization = crud_organization.get(
            db, id=organization_id, account_id=account_id
        )
    else:
        organization = crud_organization.get_by_identifier(
            db, identifier=str(organization_id), account_id=account_id
        )

    if not organization:
        raise HTTPException(status_code=404, detail="Organization not found")

    # Resolve project
    project: Optional[Project] = None
    if isinstance(project_id, UUID) or (
        isinstance(project_id, str) and len(project_id) == 36
    ):
        project = crud_project.get(db, id=project_id, account_id=account_id)
        # Verify it belongs to the correct organization
        if project and project.organization_id != organization.id:
            logger.warning(
                f"Project ID {project_id} found but belongs to wrong org ({project.organization_id} != {organization.id})"
            )
            project = None  # Treat as not found in this context
    else:
        # Assume project_id is a slug or identifier if not a UUID
        project = crud_project.get_by_slug_or_identifier(
            db,
            organization_id=organization.id,
            slug_or_identifier=project_id,
            account_id=account_id,
        )

    if not project:
        # If project is still None after trying ID and slug/identifier
        raise HTTPException(
            status_code=404,
            detail=f"Project '{project_id}' not found within organization '{organization.identifier}'.",
        )
    return organization, project


async def get_tracker_client(
    organization_id: Union[str, UUID],
    project_id: Union[str, UUID],
    db: Session,
    current_user: User,
    *,
    request_timeout: Optional[float] = None,
) -> BaseTracker:
    """Get the appropriate tracker client for the given organization and project,
    ensuring the current user has access.

    Args:
        organization_id: The organization ID or identifier.
        project_id: The project ID or identifier.
        db: Database session.
        current_user: The authenticated user.
        request_timeout: Bound provider initialization for interactive lookups.

    Returns:
        A tracker client instance.

    Raises:
        HTTPException: If the organization or project is not found, if the user
            does not have access, or if a tracker client cannot be created.
    """
    organization, project = resolve_tracker_project(
        organization_id, project_id, db, current_user.account_id
    )

    # Get tracker details from the organization
    tracker = organization.tracker
    if not tracker:
        raise HTTPException(
            status_code=500, detail="Organization has no associated tracker."
        )

    # --- Authorization Check ---
    if tracker.account_id != current_user.account_id:
        logger.warning(
            f"Access denied: User {current_user.username} (Account ID: {current_user.account_id}) "
            f"attempted to access tracker {tracker.id} (Account ID: {tracker.account_id})."
        )
        raise HTTPException(
            status_code=403, detail="Forbidden: Access denied to this resource."
        )
    # --- End Authorization Check ---

    denial = project_scope_denial(db, tracker, organization, project)
    if denial:
        raise HTTPException(status_code=403, detail=denial)

    tracker_type = tracker.tracker_type

    # --- Assemble the full configuration ---
    # This will be passed as connection_details to the tracker client
    # Start with project-specific tracker settings from the database
    full_config: Dict[str, Any] = dict(project.tracker_settings or {})

    # Add URL and other connection details from the main tracker object
    # The token/api_key is passed separately to the factory
    if tracker.url:
        full_config["url"] = tracker.url

    # Merge any other connection details from the tracker model's JSON field
    if tracker.connection_details:
        for key, value in tracker.connection_details.items():
            # Avoid overwriting settings that might have been set at the project level
            if key not in full_config:
                full_config[key] = value

    # Ensure project-specific identifiers are included, checking settings/metadata/identifier
    if tracker_type == "linear":
        full_config = {"linear_project": project.identifier}
    elif tracker_type == "gitlab":
        if "project_id" not in full_config:
            # Check tracker_settings, then meta_data, then use project.identifier
            full_config["project_id"] = (
                (project.tracker_settings or {}).get("project_id")
                or (project.meta_data or {}).get("project_id")
                or project.identifier
            )
    elif tracker_type == "github":
        full_config["owner"] = organization.name
        full_config["repo"] = project.name
    elif tracker_type == "bitbucket":
        # Bitbucket PR calls address the repository as "workspace/repo".
        full_config["repo_full_name"] = (
            project.slug
            or (project.meta_data or {}).get("full_name")
            or f"{organization.identifier}/{project.name}"
        )
    elif tracker_type == "azure_devops":
        # The organization belongs to the tracker; project settings never
        # redirect the token. PR calls address "org/project/repo".
        full_config = dict(tracker.connection_details or {})
        full_config["repo_full_name"] = azure_devops_repo_full_name(
            full_config, project
        )
    elif tracker_type == "bitbucket_dc":
        # Deployment/credential identity belongs to the tracker, never to
        # project settings. Discovered metadata selects a repository within it.
        from preloop.utils.bitbucket_dc import (
            validate_project_key,
            validate_repository_id,
            validate_repository_slug,
        )

        full_config = dict(tracker.connection_details or {})
        meta = project.meta_data or {}
        try:
            key = validate_project_key(
                meta.get("project_key") or organization.identifier
            )
            slug = validate_repository_slug(meta.get("repository_slug"))
            repo_id = validate_repository_id(
                meta.get("repository_id") or project.identifier
            )
        except ValueError as exc:
            raise HTTPException(
                400, "Invalid discovered Data Center repository identity"
            ) from exc
        if (
            key.casefold() != str(organization.identifier).casefold()
            or (
                full_config.get("project_key")
                and key.casefold() != str(full_config["project_key"]).casefold()
            )
            or (
                full_config.get("repository_id") is not None
                and str(repo_id) != str(full_config["repository_id"])
            )
            or (
                not full_config.get("repository_id")
                and full_config.get("repository_slug")
                and slug != full_config["repository_slug"]
            )
            or (
                meta.get("instance_url")
                and meta["instance_url"] != full_config.get("instance_url")
            )
        ):
            raise HTTPException(
                403, "Discovered repository is outside the tracker binding"
            )
        full_config.update(project_key=key, repository_slug=slug, repository_id=repo_id)
    elif tracker_type == "jira":
        # Jira might need project_key in config for some operations, add if available
        if "project_key" not in full_config:
            full_config["project_key"] = (
                (project.tracker_settings or {}).get("project_key")
                or (project.meta_data or {}).get("project_key")
                or project.slug
                or project.identifier
            )

    # Add auth type to config for factory
    full_config["auth_type"] = tracker.auth_type

    # For GitHub App OAuth, add the installation ID
    if tracker.auth_type in ("github_app", "oauth_app") and tracker.oauth_installation:
        # Use the external_id which is the actual GitHub installation ID
        full_config["github_installation_id"] = tracker.oauth_installation.external_id
        logger.info(
            f"Using GitHub App OAuth with installation ID: {tracker.oauth_installation.external_id}"
        )

    logger.debug("Creating tracker client of type '%s'", tracker_type)

    try:
        tracker_id = str(tracker.id)
        api_key = tracker.resolved_api_key
        credential_source = tracker_credential_source(tracker)
        if request_timeout is not None:
            from preloop.models.db.session import release_transaction

            release_transaction(db)

        # Create the tracker client using the combined config. A managed grant
        # (auth_type managed_oauth) carries no stored key: the client resolves
        # a fresh credential through the provider plugin before each request,
        # after the account/project authorization checks above.
        tracker_client = await create_tracker_client(
            tracker_type=tracker_type,
            tracker_id=tracker_id,
            api_key=api_key,  # May be empty for OAuth
            connection_details=full_config,
            credential_source=credential_source,
            raise_on_error=True,
            **(
                {"request_timeout": request_timeout}
                if request_timeout is not None
                else {}
            ),
        )
        if not tracker_client:
            # Unsupported providers have no client even with raise_on_error.
            raise ValueError("Unsupported tracker type")

        return tracker_client
    except TrackerError as exc:
        if request_timeout is not None:
            raise
        logger.warning("Tracker client initialization failed: %s", type(exc).__name__)
        raise tracker_request_http_error(exc, tracker_type=tracker_type) from exc
    except ValueError as ve:  # Catch config and credential-resolution errors
        if request_timeout is not None:
            raise HTTPException(
                502, "Tracker configuration refused the lookup."
            ) from None
        logger.error(
            f"Configuration error creating tracker client: {type(ve).__name__}"
        )
        detail = (
            "Invalid GitLab tracker configuration. Edit the tracker, check its "
            "GitLab URL, and re-enter an access token with the api scope."
            if tracker_type == "gitlab"
            else "Invalid tracker configuration. Edit the tracker and check its "
            "URL and authentication settings."
        )
        raise HTTPException(status_code=400, detail=detail) from ve
    except Exception as e:
        if request_timeout is not None:
            raise
        logger.error(f"Error creating tracker client: {type(e).__name__}")
        raise HTTPException(
            status_code=500, detail="Error creating tracker client"
        ) from e


def get_compliance_prompts_from_config(
    config_path: str,
) -> List[CompliancePromptMetadata]:
    """Load and parse compliance prompts from a YAML file."""
    if not os.path.exists(config_path):
        logger.error(f"Compliance config file not found at: {config_path}")
        return []

    try:
        with open(config_path, "r") as f:
            config_data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        logger.error(f"Error parsing YAML file {config_path}: {type(e).__name__}")
        return []

    compliance_section = config_data.get("compliance", {})
    if not compliance_section:
        logger.warning(f"'compliance' section not found or empty in {config_path}")
        return []

    prompts_metadata = [
        CompliancePromptMetadata(
            id=prompt_id,
            name=prompt_data.get("name", "Unnamed Prompt"),
            short_name=prompt_data.get("short_name", "N/A"),
        )
        for prompt_id, prompt_data in compliance_section.items()
    ]

    return prompts_metadata


def load_compliance_prompts_config(config_path: str) -> Dict[str, Any]:
    """Load the full compliance prompts configuration from a YAML file."""
    if not os.path.exists(config_path):
        logger.error(f"Compliance config file not found at: {config_path}")
        return {}

    try:
        with open(config_path, "r") as f:
            config_data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        logger.error(f"Error parsing YAML file {config_path}: {type(e).__name__}")
        return {}

    return config_data.get("compliance", {})


def load_dependencies_prompts_config(config_path: str) -> Dict[str, Any]:
    """Load the full dependency detection prompts configuration from a YAML file."""
    if not os.path.exists(config_path):
        logger.error(f"Prompts config file not found at: {config_path}")
        return {}

    try:
        with open(config_path, "r") as f:
            config_data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        logger.error(f"Error parsing YAML file {config_path}: {type(e).__name__}")
        return {}

    return config_data.get("dependencies", {})


def load_duplicates_prompts_config(config_path: str) -> Dict[str, Any]:
    """Load the full duplicates prompts configuration from a YAML file."""
    if not os.path.exists(config_path):
        logger.error(f"Prompts config file not found at: {config_path}")
        return {}

    try:
        with open(config_path, "r") as f:
            config_data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        logger.error(f"Error parsing YAML file {config_path}: {type(e).__name__}")
        return {}

    return config_data.get("duplicates", {})


def get_accessible_projects(
    db: Session,
    current_user: User,
    project_ids: Optional[List[str]] = None,
) -> List[Project]:
    """Get the list of accessible projects for the given user and project IDs.

    Applies tracker scope rules, including the implicit site for Jira project
    inclusions.

    Args:
        db: Database session
        current_user: Current authenticated user
        project_ids: Optional list of project IDs to filter by. If None, returns
            all accessible projects for the user.

    Returns:
        List of Project objects that the user has access to and that match
        the tracker scope rules.
    """
    # Use CRUD layer to get projects accessible to user
    all_projects = crud_project.get_accessible_for_user(
        db, account_id=str(current_user.account_id), project_ids=project_ids
    )

    @cache
    def tracker_scope(
        tracker_id: UUID, tracker_type: str
    ) -> dict[tuple[str, str], set[str]]:
        """Read and index the scope once per tracker for this request."""
        rules = crud_tracker_scope_rule.get_by_tracker(
            db, tracker_id=str(tracker_id), account_id=current_user.account_id
        )
        indexed: dict[tuple[str, str], set[str]] = {}
        for rule in rules:
            identifier = (
                organization_scope_identifier(tracker_type, rule.identifier)
                if rule.scope_type == "ORGANIZATION"
                else rule.identifier
            )
            indexed.setdefault((rule.scope_type, rule.rule_type), set()).add(identifier)
        return indexed

    filtered_projects = []
    for project in all_projects:
        organization = project.organization
        tracker = organization.tracker
        scope = tracker_scope(tracker.id, tracker.tracker_type)
        organization_identifier = organization_scope_identifier(
            tracker.tracker_type, organization.identifier
        )
        project_includes = scope.get(("PROJECT", "INCLUDE"), set())
        organization_includes = scope.get(("ORGANIZATION", "INCLUDE"), set())
        if tracker.tracker_type == "jira":
            if organization_identifier in scope.get(("ORGANIZATION", "EXCLUDE"), set()):
                continue
            implied_site = bool(
                project_includes
            ) and organization_identifier == jira_scope_site(tracker)
        else:
            implied_site = False
        if not implied_site and organization_identifier not in organization_includes:
            continue
        identities = project_scope_identifiers(
            tracker.tracker_type, project.identifier, jira_key=project.slug
        )
        if identities.intersection(scope.get(("PROJECT", "EXCLUDE"), set())):
            continue
        if project_includes and not identities.intersection(project_includes):
            continue

        filtered_projects.append(project)

    return filtered_projects


def get_account_or_404(db: Session, current_user: User) -> Account:
    """Return the authenticated user's account or raise 404.

    Shared by endpoints that treat a missing account row as a not-found
    resource (e.g. cost analytics, usage import) rather than an auth error.

    Args:
        db: Database session.
        current_user: Authenticated user.

    Returns:
        The user's Account.

    Raises:
        HTTPException: 404 when the account row does not exist.
    """
    account = crud_account.get(db=db, id=current_user.account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return account


def get_account_for_user(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Account:
    """Get Account model for authenticated user.

    This consolidated function replaces duplicate get_account() helpers
    found across multiple endpoint files. It uses the CRUD layer instead
    of direct database queries.

    Note: This is a convenience dependency. Prefer using the User.account
    relationship when possible to avoid extra database queries.

    Args:
        current_user: Authenticated user from JWT token (User model)
        db: Database session

    Returns:
        Account instance for the authenticated user

    Raises:
        HTTPException: 401 if account not found for user
    """
    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found",
        )
    return account

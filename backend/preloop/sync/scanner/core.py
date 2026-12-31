"""
Core scanning functionality for preloop.sync.
"""

import datetime
from datetime import timedelta
import os
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin
from sqlalchemy.orm import Session

from preloop.utils.tracker_scope import (
    jira_scope_site,
    organization_scope_identifier,
    project_scope_identifiers,
)

from preloop.models.crud import (
    crud_account,
    crud_issue,
    crud_issue_embedding,
    crud_issue_relationship,
    crud_issue_set,
    crud_organization,
    crud_project,
    crud_comment,
    crud_tracker,
    crud_tracker_scope_rule,
    linear_issue,
)
from preloop.models.crud.project import (
    REPOSITORY_ID_TRACKER_TYPES,
    find_same_repository_projects,
    lock_repository_identity,
    repository_host,
    repository_metadata_values,
)
from preloop.models.db.session import release_transaction
from preloop.models.models.project import KEY_PREFIXES_RECORDED_KEY
from preloop.models.models import (
    Issue,
    Organization,
    Project,
    Tracker,
    TrackerScopeRule,
)

from ..config import logger

POLLING_THRESHOLD = timedelta(seconds=int(os.getenv("POLLING_THRESHOLD", 3600)))
RECHECK_PROJECT_WEBHOOK_INTERVAL = POLLING_THRESHOLD * 10


def _naive_utc(value: Any) -> Optional[datetime.datetime]:
    if isinstance(value, str):
        try:
            value = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime.datetime):
        return None
    if value.tzinfo is not None:
        value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return value


def provider_closed_at(issue_data: Dict[str, Any]) -> Optional[datetime.datetime]:
    """Normalize explicit tracker closure times from scans and webhooks to UTC."""
    fields = issue_data.get("fields")
    return _naive_utc(
        issue_data.get("closed_at")
        or issue_data.get("resolved_at")
        or (fields.get("resolutiondate") if isinstance(fields, dict) else None)
    )


def stamped_times_to_heal(
    current: Any, incoming: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Timestamp fields to rewrite when a stored provider time is impossible.

    A provider's update time never moves backwards. A stored
    ``last_updated_external`` later than the provider's own value is the sync
    clock an older transform wrote (the Jira sync did, 2026-10-21), so the
    provider's ``created_at`` and ``last_updated_external`` replace it, and
    ``updated_at`` too while it still carries the same stamp (a later local
    edit keeps its own time). Returns None when nothing needs healing.

    Args:
        current: Stored issue row.
        incoming: Transformed provider values.

    Returns:
        The timestamp values to write, or None.
    """
    provider = _naive_utc(incoming.get("last_updated_external"))
    stored = _naive_utc(getattr(current, "last_updated_external", None))
    local = _naive_utc(getattr(current, "updated_at", None))
    healed: Dict[str, Any] = {}
    if incoming.get("closed_at") and not getattr(current, "closed_at", None) and local:
        healed.update(closed_at=incoming["closed_at"], updated_at=local)
    if provider is None or stored is None:
        return healed or None
    if stored <= provider + datetime.timedelta(seconds=1):
        return healed or None
    healed["last_updated_external"] = provider
    if local is not None and abs(local - stored) <= datetime.timedelta(seconds=1):
        # ``updated_at`` still carries the stamp; a later local edit keeps its time.
        healed["updated_at"] = provider
    elif local is not None:
        # Written explicitly, or the column's onupdate would stamp the heal time.
        healed["updated_at"] = local
    created = _naive_utc(incoming.get("created_at"))
    if created is not None:
        healed["created_at"] = created
    return healed


class TrackerClient:
    """Client for interacting with trackers."""

    def __init__(
        self, tracker: Tracker, *, initialize_client: bool = True, client: Any = None
    ) -> None:
        """Initialize the tracker client."""
        self.tracker = tracker
        self.tracker_type = (
            tracker.tracker_type.value.lower()
            if hasattr(tracker.tracker_type, "value")
            else tracker.tracker_type.lower()
        )

        if client is not None:
            self.client = client
            return

        connection_details = (
            dict(tracker.connection_details) if tracker.connection_details else {}
        )
        if hasattr(tracker, "url") and tracker.url:
            connection_details["url"] = tracker.url

        if self.tracker_type == "linear":
            from ..trackers.linear import LinearTracker

            self.client = LinearTracker(
                tracker.id,
                tracker.resolved_api_key if initialize_client else "",
                connection_details,
            )
            return
        if not initialize_client:
            # Webhook payload transforms need identity and URL configuration,
            # never API credentials, OAuth installation lookup or network auth.
            from ..trackers.bitbucket import BitbucketTracker
            from ..trackers.github import GitHubTracker
            from ..trackers.gitlab import GitLabTracker
            from ..trackers.jira import JiraTracker

            if self.tracker_type == "github":
                self.client = GitHubTracker(tracker.id, "", connection_details)
            elif self.tracker_type == "bitbucket":
                self.client = BitbucketTracker(tracker.id, "", connection_details)
            elif self.tracker_type == "gitlab":
                self.client = GitLabTracker(
                    tracker.id, "", connection_details, initialize_client=False
                )
            elif self.tracker_type == "jira":
                self.client = JiraTracker(
                    tracker.id, "", connection_details, initialize_client=False
                )
            elif self.tracker_type == "azure_devops":
                from ..trackers.azure_devops import AzureDevOpsTracker

                self.client = AzureDevOpsTracker(tracker.id, "", connection_details)
            else:
                raise ValueError(f"Unsupported tracker type: {self.tracker_type}")
            return

        if self.tracker_type == "github":
            from ..trackers.github import GitHubTracker

            # Determine auth type and get installation ID if using GitHub App
            auth_type = getattr(tracker, "auth_type", "api_token") or "api_token"
            github_installation_id = None

            if auth_type == "github_app" or auth_type == "oauth_app":
                # Get the GitHub installation ID from the linked OAuthAppInstallation
                if (
                    hasattr(tracker, "oauth_installation")
                    and tracker.oauth_installation
                ):
                    github_installation_id = tracker.oauth_installation.external_id
                elif (
                    hasattr(tracker, "oauth_installation_id")
                    and tracker.oauth_installation_id
                ):
                    # Fallback: load the installation to get the GitHub installation ID
                    from preloop.models.models.github_app_installation import (
                        OAuthAppInstallation,
                    )
                    from preloop.models.db.session import get_db_session

                    db = next(get_db_session())
                    try:
                        installation = (
                            db.query(OAuthAppInstallation)
                            .filter(
                                OAuthAppInstallation.id == tracker.oauth_installation_id
                            )
                            .first()
                        )
                        if installation:
                            github_installation_id = installation.external_id
                    finally:
                        db.close()

            self.client = GitHubTracker(
                tracker.id,
                tracker.resolved_api_key,
                connection_details,
                auth_type=auth_type,
                github_installation_id=github_installation_id,
            )
        elif self.tracker_type == "gitlab":
            from ..trackers.gitlab import GitLabTracker

            self.client = GitLabTracker(
                tracker.id, tracker.resolved_api_key, connection_details
            )
        elif self.tracker_type == "jira":
            from preloop.services.managed_credentials import (
                is_managed_tracker,
                tracker_credential_source,
            )

            from ..trackers.jira import JiraTracker

            if is_managed_tracker(tracker):
                # Managed Atlassian grant: Bearer through the API gateway,
                # resolved before each request; no stored key exists.
                connection_details["auth_type"] = "managed_oauth"
                self.client = JiraTracker(
                    tracker.id,
                    "",
                    connection_details,
                    credential_source=tracker_credential_source(tracker),
                )
            else:
                self.client = JiraTracker(
                    tracker.id, tracker.resolved_api_key, connection_details
                )
        elif self.tracker_type == "azure_devops":
            from ..trackers.azure_devops import AzureDevOpsTracker

            self.client = AzureDevOpsTracker(
                tracker.id, tracker.resolved_api_key, connection_details
            )
        elif self.tracker_type == "bitbucket_dc":
            from ..trackers.bitbucket_dc import BitbucketDCTracker

            connection_details["auth_type"] = (
                getattr(tracker, "auth_type", None) or "api_token"
            )
            self.client = BitbucketDCTracker(
                tracker.id, tracker.resolved_api_key, connection_details
            )
        elif self.tracker_type == "bitbucket":
            from preloop.services.managed_credentials import (
                tracker_credential_source,
            )

            from ..trackers.bitbucket import BitbucketTracker

            connection_details["auth_type"] = (
                getattr(tracker, "auth_type", None) or "api_token"
            )
            # A managed grant resolves a fresh credential before each request
            # for the lifetime of this scanner client; there is no stored key.
            self.client = BitbucketTracker(
                tracker.id,
                tracker.resolved_api_key,
                connection_details,
                credential_source=tracker_credential_source(tracker),
            )
        else:
            raise ValueError(f"Unsupported tracker type: {self.tracker_type}")

    async def scan_organizations(self, db: Session) -> List[Organization]:
        """Scan and update organizations for this tracker."""
        # A tracker API call takes as long as the tracker takes. Anything this
        # session already read would otherwise stay locked for that whole time
        # (see release_transaction).
        release_transaction(db)
        org_data_list = await self.client.get_organizations()
        logger.info(
            f"Found {len(org_data_list)} organizations in tracker {self.tracker.id}"
        )

        orgs = []
        rules = crud_tracker_scope_rule.get_by_tracker(db, tracker_id=self.tracker.id)
        for org_data in org_data_list:
            if not self._organization_in_scope(str(org_data["id"]), rules):
                logger.info(
                    f"Skipping organization {org_data['name']} ({org_data['id']}) because it is not in the "
                    f"explicit inclusion list for tracker {self.tracker.id}."
                )
                continue
            org_create_data = self.client.transform_organization(org_data)
            # Add the tracker_id which is required for Organization model
            org_create_data["tracker_id"] = self.tracker.id
            org = crud_organization.get_by_identifier_and_tracker(
                db,
                identifier=org_create_data["identifier"],
                tracker_id=str(self.tracker.id),
            )
            if org:
                org = crud_organization.update(db, db_obj=org, obj_in=org_create_data)
            else:
                org = crud_organization.create(db, obj_in=org_create_data)
            orgs.append(org)
        return orgs

    def _organization_in_scope(
        self, identifier: str, rules: List[TrackerScopeRule]
    ) -> bool:
        """A project inclusion also selects the Jira tracker's single site."""
        site = organization_scope_identifier(self.tracker_type, identifier)
        site_rules = {
            rule.rule_type
            for rule in rules
            if rule.scope_type == "ORGANIZATION"
            and organization_scope_identifier(self.tracker_type, rule.identifier)
            == site
        }
        if self.tracker_type != "jira":
            return "INCLUDE" in site_rules
        return "EXCLUDE" not in site_rules and (
            "INCLUDE" in site_rules
            or (
                site == jira_scope_site(self.tracker)
                and any(
                    rule.scope_type == "PROJECT" and rule.rule_type == "INCLUDE"
                    for rule in rules
                )
            )
        )

    async def scan_projects(
        self, db: Session, organization: Organization
    ) -> List[Project]:
        """Scan and update projects for an organization."""
        logger.info(
            f"Scanning projects for organization {organization.id} ({organization.name})"
        )
        organization_identifier = organization.identifier
        # Read the identifier first: after the release the instance is expired,
        # and re-reading it would open the transaction we just ended.
        release_transaction(db)
        try:
            proj_data_list = await self.client.get_projects(organization_identifier)
        except Exception as e:
            if self.tracker_type == "linear":
                raise
            logger.error(
                f"Failed to get projects from tracker for org {organization.name}: {type(e).__name__}"
            )
            return []

        rules = crud_tracker_scope_rule.get_by_tracker(db, tracker_id=self.tracker.id)

        project_inclusions = {
            r.identifier
            for r in rules
            if r.scope_type == "PROJECT" and r.rule_type == "INCLUDE"
        }
        project_exclusions = {
            r.identifier
            for r in rules
            if r.scope_type == "PROJECT" and r.rule_type == "EXCLUDE"
        }
        if not self._organization_in_scope(organization_identifier, rules):
            logger.info(
                f"Skipping organization {organization.name} ({organization.identifier}) because it is not in the "
                f"explicit inclusion list for tracker {self.tracker.id}."
            )
            return []

        logger.info(
            f"Organization {organization.name} ({organization.identifier}) is included. Fetching and filtering projects."
        )

        processed_projects = []
        for proj_data in proj_data_list:
            try:
                proj_create_data = self.client.transform_project(
                    proj_data, organization.id
                )
                project_identifier = proj_create_data.get("identifier")
                project_name = proj_create_data.get("name", "N/A")

                if not project_identifier:
                    logger.warning(
                        f"Skipping project with missing identifier in org {organization.name}."
                    )
                    continue

                # Jira scope previously saved keys while persisted identity uses
                # numeric IDs. Match that legacy key only within this Jira
                # tracker's fetched project; exclusions always take precedence.
                scope_identifiers = project_scope_identifiers(
                    self.tracker.tracker_type,
                    project_identifier,
                    jira_key=proj_data.get("key"),
                )
                if scope_identifiers.intersection(project_exclusions):
                    logger.info(
                        f"Skipping project {project_name} ({project_identifier}) because it is in the exclusion list."
                    )
                    continue

                # Condition 3: Either there are no project_inclusions rules, OR the project's identifier is in project_inclusions.
                if project_inclusions and not scope_identifiers.intersection(
                    project_inclusions
                ):
                    logger.info(
                        f"Skipping project {project_name} ({project_identifier}) because it is not in the "
                        f"project inclusion list, and one is defined."
                    )
                    continue

                # If all checks pass, the project is included.
                logger.info(
                    f"Project {project_name} ({project_identifier}) passed filters. Processing."
                )
                org_tracker = organization.tracker
                if org_tracker.tracker_type in REPOSITORY_ID_TRACKER_TYPES:
                    # Serialize the read and write with registration, refresh,
                    # and transfer of the same repository.
                    lock_repository_identity(
                        db,
                        account_id=self.tracker.account_id,
                        host=repository_host(org_tracker),
                        identifier=str(project_identifier),
                    )
                existing_project = crud_project.get_by_slug_or_identifier(
                    db,
                    slug_or_identifier=project_identifier,
                    organization_id=organization.id,
                    account_id=self.tracker.account_id,
                )
                proj_create_data.update(
                    repository_metadata_values(
                        proj_create_data,
                        source_metadata=proj_data.get("meta_data"),
                        existing_metadata=(
                            existing_project.meta_data if existing_project else None
                        ),
                    )
                )
                if existing_project:
                    project = crud_project.update(
                        db, db_obj=existing_project, obj_in=proj_create_data
                    )
                else:
                    registered = find_same_repository_projects(
                        db,
                        organization=organization,
                        identifier=str(project_identifier),
                        account_id=self.tracker.account_id,
                    )
                    if registered:
                        # The repository moved here from another organization.
                        # Creating a second project would split its history
                        # and make webhook routing ambiguous; rebinding needs
                        # an authorised, explicit transfer (#1159).
                        logger.warning(
                            f"Repository {project_identifier} ({project_name}) is "
                            f"visible in organization {organization.id} but is "
                            f"registered as project {registered[0].id} in "
                            f"organization {registered[0].organization_id}. Not "
                            "creating a duplicate. Move it with POST "
                            f"/api/v1/projects/{registered[0].id}/transfer."
                        )
                        # Nothing to write: end the transaction so the
                        # repository lock is not held past this check.
                        release_transaction(db)
                        continue
                    project = crud_project.create(db, obj_in=proj_create_data)
                processed_projects.append(project)
                # The project resolved, so any unknown-project backoff/degraded
                # state recorded from webhooks is stale -- drop it.
                crud_tracker.clear_unknown_project(
                    db,
                    id=str(self.tracker.id),
                    project_identifier=str(project_identifier),
                )
            except Exception as e:
                logger.error(
                    f"Error processing project data for {proj_data.get('name', 'N/A')}: {type(e).__name__}"
                )

        return processed_projects

    async def scan_issues(
        self,
        db: Session,
        organization: Organization,
        project: Project,
        since: Optional[datetime.datetime] = None,
        force_update: bool = False,
    ) -> Tuple[List[Issue], int]:
        """Scan and update issues for a project."""
        if self.tracker_type == "bitbucket_dc":
            # Repository host without issue sync (Jira issues are synced
            # through the Jira tracker).
            return [], 0
        logger.info(
            f"Scanning issues for project {project.id} ({project.name}) since {since}"
        )
        organization_identifier = organization.identifier
        project_identifier = project.identifier
        # The log line above is the SELECT that used to leave this worker idle
        # in transaction for minutes while the tracker answered. Read what the
        # call needs, then let go of the locks before making it.
        release_transaction(db)
        started = datetime.datetime.now(datetime.timezone.utc)
        linear = self.tracker_type == "linear"
        if linear and not since and not force_update:
            checkpoint = (project.meta_data or {}).get("linear_since")
            if checkpoint:
                since = datetime.datetime.fromisoformat(checkpoint)
            release_transaction(db)
        issue_data_list = await self.client.get_issues(
            organization_id=organization_identifier,
            project_id=project_identifier,
            since=since,
        )

        issues_processed = []
        embedding_updates = 0
        for issue_data in issue_data_list:
            issue, updates = self.ingest_issue(
                db, project, issue_data, force_update, observed=started
            )
            issues_processed.append(issue)
            embedding_updates += updates

        if not (project.meta_data or {}).get(KEY_PREFIXES_RECORDED_KEY):
            # Once per project: lets bare-number lookups use exact keys even
            # for issues synced under a name the project no longer has.
            crud_issue.record_key_prefixes(db, project=project)
            db.commit()

        if linear:
            if force_update and since is None:
                linear_issue.mark_missing(
                    db, self.tracker.id, project.id, started.replace(tzinfo=None)
                )
            # Overlap the last minute for clock skew. Failed pages never advance it.
            watermark = started - datetime.timedelta(minutes=1)
            crud_project.update(
                db,
                db_obj=project,
                obj_in={
                    "meta_data": {
                        **(project.meta_data or {}),
                        "linear_since": watermark.isoformat(),
                    }
                },
            )
        return issues_processed, embedding_updates

    def ingest_issue(
        self,
        db: Session,
        project: Project,
        issue_data: Dict[str, Any],
        force_update: bool = False,
        *,
        observed: datetime.datetime | None = None,
    ) -> Tuple[Issue, int]:
        """Store one provider payload using the scanner's transforms and embeddings.

        Args:
            db: Database session.
            project: Already synced project that owns the issue.
            issue_data: Source payload in the same format as ``get_issues``.
            force_update: Rebuild embeddings even when content is unchanged.
            observed: Start of the provider read for Linear reconciliation.

        Returns:
            Stored issue and number of issue embeddings refreshed.
        """
        xformed_issue_data = self.client.transform_issue(issue_data, project)
        closed = provider_closed_at(issue_data)
        if closed is not None:
            xformed_issue_data["closed_at"] = closed
        comment_data = xformed_issue_data.pop("comments", [])
        dependencies = xformed_issue_data.pop("dependencies", [])

        linear = getattr(self, "tracker_type", None) == "linear"
        current_issue_model = (
            None
            if linear
            else crud_issue.get_by_external_id(
                db,
                external_id=xformed_issue_data["external_id"],
                project_id=project.id,
                account_id=self.tracker.account_id,
            )
        )

        issue_changed = False
        # Ensure incoming datetime is a datetime object
        if not isinstance(xformed_issue_data["updated_at"], datetime.datetime):
            xformed_issue_data["updated_at"] = datetime.datetime.fromisoformat(
                xformed_issue_data["updated_at"]
            )

        # Ensure incoming datetime is timezone-aware
        if xformed_issue_data["updated_at"].tzinfo is None:
            xformed_issue_data["updated_at"] = xformed_issue_data["updated_at"].replace(
                tzinfo=datetime.timezone.utc
            )

        if linear:
            for field in ("updated_at", "last_updated_external", "closed_at"):
                xformed_issue_data[field] = _naive_utc(xformed_issue_data[field])
            current_issue_model, issue_changed = linear_issue.store(
                db,
                xformed_issue_data,
                _naive_utc(observed)
                or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
            )
        elif current_issue_model:
            # Ensure database datetime is timezone-aware for comparison
            current_updated_at = current_issue_model.updated_at
            if not current_updated_at.tzinfo:
                current_updated_at = current_updated_at.replace(
                    tzinfo=datetime.timezone.utc
                )

            if current_updated_at < xformed_issue_data["updated_at"]:
                issue_changed = True
                current_issue_model = crud_issue.update(
                    db, db_obj=current_issue_model, obj_in=xformed_issue_data
                )
            elif healed := stamped_times_to_heal(
                current_issue_model, xformed_issue_data
            ):
                # An older sync stamped its own clock as the provider time;
                # the provider's earlier time replaces it (no content change).
                current_issue_model = crud_issue.heal_timestamps(
                    db, db_obj=current_issue_model, values=healed
                )
        else:
            issue_changed = True
            # A webhook may insert the same issue concurrently.
            current_issue_model, _ = crud_issue.upsert(db, obj_in=xformed_issue_data)

        # Process dependencies
        for dep in dependencies:
            target_key = dep.get("target_key")
            rel_type = dep.get("type")
            if not target_key or not rel_type:
                continue

            target_issue = crud_issue.get_by_key(
                db, key=target_key, account_id=self.tracker.account_id
            )

            if target_issue:
                _, created = crud_issue_relationship.create(
                    db,
                    source_issue_id=current_issue_model.id,
                    target_issue_id=target_issue.id,
                    type=rel_type,
                    reason="Relationship detected in tracker.",
                    confidence_score=1.0,
                    is_committed=False,
                    comes_from_tracker=True,
                )

                if created:
                    # Create an IssueSet for the pair to cache the relationship
                    issue_ids = sorted(
                        [str(current_issue_model.id), str(target_issue.id)]
                    )
                    crud_issue_set.create(
                        db,
                        obj_in={
                            "name": f"Tracked dependency: {current_issue_model.key} -> {target_issue.key}",
                            "issue_ids": issue_ids,
                            "ai_model_id": None,  # No AI model for tracked dependencies
                            "meta_data": {"source": "tracker"},
                        },
                    )

            else:
                # FIXME: On the first run, the dependencies are not always found because they may refer to issues that are not yet ingested.
                logger.warning(
                    f"Could not find target issue with key '{target_key}' for dependency of issue {current_issue_model.key}."
                )

        for single_comment_data in comment_data:
            xformed_comment_data = self.client.transform_comment(
                single_comment_data, current_issue_model.id
            )
            xformed_comment_data["tracker_id"] = self.tracker.id
            db_comment = crud_comment.get_by_external_id(
                db,
                external_id=xformed_comment_data["external_id"],
                issue_id=current_issue_model.id,
                account_id=self.tracker.account_id,
            )

            comment_changed = False
            if db_comment:
                # Ensure both datetimes are timezone-aware for comparison
                db_updated_at = db_comment.updated_at
                if not db_updated_at.tzinfo:
                    db_updated_at = db_updated_at.replace(tzinfo=datetime.timezone.utc)

                comment_updated_at = xformed_comment_data["updated_at"]
                if not comment_updated_at.tzinfo:
                    comment_updated_at = comment_updated_at.replace(
                        tzinfo=datetime.timezone.utc
                    )

                if db_updated_at < comment_updated_at:
                    comment_changed = True
                    crud_comment.update(
                        db, db_obj=db_comment, obj_in=xformed_comment_data
                    )
            else:
                comment_changed = True
                db_comment = crud_comment.create(db, obj_in=xformed_comment_data)

            if comment_changed or force_update:
                crud_issue_embedding.create_embeddings(
                    db=db,
                    issue_id=current_issue_model.id,
                    comment_id=db_comment.id,
                    force_update=force_update,
                )

        if issue_changed or force_update:
            crud_issue_embedding.create_embeddings(db, issue_id=current_issue_model.id)

        return current_issue_model, int(issue_changed or force_update)


def _scan_client_tracker_id(client: Any) -> Any:
    """Tracker id when the client has one.

    Spec mocks raise ``AttributeError`` for attributes they were not given,
    so this reads the instance dict instead of touching a missing attribute.
    """
    details = getattr(client, "__dict__", None)
    tracker = details.get("tracker") if isinstance(details, dict) else None
    if tracker is None:
        return None
    return getattr(tracker, "id", None)


async def _process_organization(
    db: Session,
    client: TrackerClient,
    org: Organization,
    since: datetime.datetime,
    force_update: bool,
) -> Tuple[Dict[str, Any]]:
    """Processes a single organization."""
    org_stats = {
        "organizations": {
            "processed": 0,
            "skipped_webhook": 0,
            "skipped_polling": 0,
            "errors": 0,
        },
        "projects": 0,
        "issues": 0,
        "embeddings_updated": 0,
        "errors": 0,
    }
    now = datetime.datetime.now(datetime.timezone.utc)
    projects = await client.scan_projects(db, org)
    org_stats["projects"] = len(projects)
    preloop_url_str = os.getenv("PRELOOP_URL")
    if not preloop_url_str:
        logger.warning(
            "PRELOOP_URL environment variable not set. Skipping webhook registration."
        )
    elif client.tracker_type not in ("bitbucket_dc", "azure_devops", "linear"):
        # Data Center hooks and Azure DevOps service hooks are registered
        # from the tracker page, with a per-tracker secret.
        try:
            webhook_target_path = (
                f"/api/v1/private/webhooks/{client.tracker_type}/{org.id}"
            )
            webhook_target_url = urljoin(preloop_url_str, webhook_target_path)
            current_secret_to_use = (
                org.webhook_secret
                or crud_organization.ensure_webhook_secret(db, organization_id=org.id)
            )

            if (
                client.tracker_type == "jira"
                and getattr(client.client, "managed", False) is True
            ):
                # Managed grant: one dynamic webhook for all bound projects,
                # registered or refreshed (30-day expiry) on every scan.
                try:
                    result = await client.client.sync_dynamic_webhooks(
                        db, projects, webhook_target_url
                    )
                    logger.info(
                        "Jira dynamic webhook %s for tracker %s",
                        result.get("action"),
                        client.tracker.id,
                    )
                except Exception as e:
                    logger.error(
                        "Error syncing Jira dynamic webhook for tracker %s: %s",
                        client.tracker.id,
                        type(e).__name__,
                    )
                    org_stats["organizations"]["errors"] += 1
                    org_stats["errors"] += 1
            elif client.tracker_type == "jira":
                if getattr(client.client, "webhook_status", None) == "manual_required":
                    logger.info(
                        "Jira webhook for tracker %s must be registered manually.",
                        _scan_client_tracker_id(client),
                    )
                else:
                    logger.info(
                        "Checking webhook registration for %s Jira projects",
                        len(projects),
                    )
                    for project in projects:
                        try:
                            is_registered = (
                                client.client.is_webhook_registered_for_project(
                                    project, webhook_target_url
                                )
                            )
                            logger.info(
                                "Webhook for project %s registered: %s",
                                project.identifier,
                                is_registered,
                            )
                            if not is_registered:
                                logger.info(
                                    "Registering webhook for project %s",
                                    project.identifier,
                                )
                                result = client.client.register_webhook(
                                    db=db,
                                    project=project,
                                    webhook_url=webhook_target_url,
                                    secret=current_secret_to_use,
                                )
                                logger.info(
                                    "Webhook registration completed for %s",
                                    project.identifier,
                                )
                                if (
                                    getattr(client.client, "webhook_status", None)
                                    == "manual_required"
                                ):
                                    logger.info(
                                        "Jira webhook for tracker %s must be "
                                        "registered manually.",
                                        _scan_client_tracker_id(client),
                                    )
                                    break
                        except Exception as e:
                            logger.error(
                                "Error registering webhook for Jira project %s: %s",
                                project.identifier,
                                type(e).__name__,
                            )
                            org_stats["organizations"]["errors"] += 1
                            org_stats["errors"] += 1
            elif (
                client.tracker_type in {"github", "gitlab", "bitbucket"}
                and (client.tracker.meta_data or {}).get("repository_hooks") is True
            ):
                from preloop.models.crud.tracker import visible_project_ids
                from preloop.services.tracker_hooks import reconcile_project

                selected = visible_project_ids(db, client.tracker.account_id, org.id)
                for project in projects:
                    if project.id in selected:
                        await reconcile_project(db, client.client, project)
            elif client.tracker_type == "github":
                try:
                    if not await client.client.is_webhook_registered_for_organization(
                        org, webhook_target_url
                    ):
                        await client.client.register_webhook(
                            db=db,
                            organization=org,
                            webhook_url=webhook_target_url,
                            secret=current_secret_to_use,
                        )
                except Exception as e:
                    logger.error(
                        f"Error registering webhook for GitHub organization {org.identifier}: {type(e).__name__}"
                    )
                    org_stats["organizations"]["errors"] += 1
                    org_stats["errors"] += 1
            elif client.tracker_type == "gitlab":
                try:
                    # Check if tracker is already marked as GitLab CE
                    tracker_meta = client.tracker.meta_data or {}
                    is_gitlab_ce = tracker_meta.get("gitlab_ce", False)

                    if is_gitlab_ce:
                        # Skip group webhook attempts for GitLab CE
                        logger.info(
                            f"Skipping group webhooks for GitLab CE tracker {client.tracker.id}"
                        )
                        result = "group_hooks_not_supported"
                    else:
                        # Registration already lists hooks. A separate probe retries
                        # unsupported endpoints and loses the reason for failure.
                        result = await client.client.register_group_webhook(
                            db=db,
                            organization=org,
                            webhook_url=webhook_target_url,
                            secret=current_secret_to_use,
                        )

                    if result == "group_hooks_not_supported":
                        # Mark tracker as GitLab CE if not already marked
                        if not is_gitlab_ce:
                            from preloop.models.crud import crud_tracker

                            logger.info(
                                f"Marking tracker {client.tracker.id} as GitLab CE"
                            )
                            updated_meta = dict(tracker_meta)
                            updated_meta["gitlab_ce"] = True
                            crud_tracker.update(
                                db,
                                db_obj=client.tracker,
                                obj_in={"meta_data": updated_meta},
                            )

                        logger.warning(
                            f"Group hooks are not supported for GitLab organization {org.identifier}."
                        )
                        for project in projects:
                            try:
                                registered = (
                                    await client.client.register_project_webhook(
                                        db=db,
                                        project=project,
                                        webhook_url=webhook_target_url,
                                        secret=current_secret_to_use,
                                        repair_existing=False,
                                    )
                                )
                            except Exception as exc:
                                registered = False
                                logger.error(
                                    "GitLab project hook error: %s", type(exc).__name__
                                )
                            if not registered:
                                logger.error(
                                    "GitLab webhook registration failed for project %s. "
                                    "Verify Maintainer access and token api scope, "
                                    "then retry with Check hooks on that project.",
                                    project.identifier,
                                )
                                org_stats["organizations"]["errors"] += 1
                                org_stats["errors"] += 1
                except Exception as exc:
                    result = False
                    logger.error("GitLab group hook error: %s", type(exc).__name__)
                if not result:
                    logger.error(
                        "GitLab webhook registration failed for group %s. "
                        "Verify Owner access and token api scope, then sync again.",
                        org.identifier,
                    )
                    org_stats["organizations"]["errors"] += 1
                    org_stats["errors"] += 1
            elif client.tracker_type == "bitbucket":
                # Bitbucket hooks are per repository; the workspace-level hook
                # API is not used so a repository access token also works.
                for project in projects:
                    try:
                        # register_webhook is idempotent and lists hooks
                        # itself; calling it unconditionally lets it collapse
                        # pre-existing same-URL duplicates and drift.
                        await client.client.register_webhook(
                            db=db,
                            project=project,
                            webhook_url=webhook_target_url,
                            secret=current_secret_to_use,
                        )
                    except Exception as e:
                        logger.error(
                            f"Error registering webhook for Bitbucket repository {project.identifier}: {type(e).__name__}"
                        )
                        org_stats["organizations"]["errors"] += 1
                        org_stats["errors"] += 1
            else:
                # Handle other tracker types here if necessary
                pass

        except Exception as e:
            logger.error(
                f"Error during webhook registration for org {org.id}: {type(e).__name__}"
            )
            org_stats["organizations"]["errors"] += 1
            org_stats["errors"] += 1

    # Polling logic
    for project in projects:
        issues, embeddings_updated = await client.scan_issues(
            db, org, project, since, force_update
        )
        org_stats["issues"] += len(issues)
        org_stats["embeddings_updated"] += embeddings_updated

    crud_organization.update(db, db_obj=org, obj_in={"last_polling_update": now})
    return org_stats


async def scan_tracker(
    db: Session,
    tracker: Tracker,
    force_update: bool = False,
    since: Optional[datetime.datetime] = None,
    verbose: bool = False,
    *,
    bypass_cooldown: bool = False,
    linear_team_id: str | None = None,
) -> Dict[str, Any]:
    """Scan a single tracker."""
    # Store tracker info before any operations that might fail
    tracker_id = tracker.id
    tracker_type = tracker.tracker_type

    logger.info(f"Scanning tracker {tracker_id} ({tracker_type})")
    stats = {
        "organizations": {
            "total": 0,
            "processed": 0,
            "skipped_webhook": 0,
            "skipped_polling": 0,
            "errors": 0,
        },
        "projects": 0,
        "issues": 0,
        "embeddings_updated": 0,
        "errors": 0,
    }
    if tracker.is_deleted:
        logger.info(f"Tracker {tracker_id} is deleted, skipping scan.")
        return stats
    try:
        client = TrackerClient(tracker)
        if tracker_type == "linear" and bypass_cooldown:
            # The scheduler will retry. Never park a webhook worker for quota.
            client.client.defer_retries = True
        organizations = await client.scan_organizations(db)
        if tracker_type == "linear" and linear_team_id:
            # Only narrow the already selected scope. Unknown teams fall back
            # to normal discovery, including when a team left the workspace.
            selected = [
                org for org in organizations if org.identifier == linear_team_id
            ]
            organizations = selected or organizations
        stats["organizations"]["total"] = len(organizations)

        for org in organizations:
            now = datetime.datetime.now(datetime.timezone.utc)
            if (
                org.last_webhook_update
                and (now - org.last_webhook_update) < POLLING_THRESHOLD
                and org.last_polling_update
                and (now - org.last_polling_update) < RECHECK_PROJECT_WEBHOOK_INTERVAL
                and not force_update
                and not bypass_cooldown
            ):
                stats["organizations"]["skipped_webhook"] += 1
                continue
            if (
                org.last_polling_update
                and (now - org.last_polling_update) < POLLING_THRESHOLD
                and not force_update
                and not bypass_cooldown
            ):
                stats["organizations"]["skipped_polling"] += 1
                continue
            org_stats = await _process_organization(
                db, client, org, since, force_update
            )
            stats["organizations"]["processed"] += 1
            stats["organizations"]["errors"] += org_stats.get("organizations", {}).get(
                "errors", 0
            )
            for key in stats:
                if not isinstance(stats[key], dict):
                    stats[key] += org_stats.get(key, 0)
    except Exception as e:
        # Rollback the session to clear any pending transactions
        db.rollback()
        logger.error(f"Failed to scan tracker {tracker_id}: {type(e).__name__}")
        stats["errors"] += 1

    if verbose:
        logger.info(f"Stats for tracker {tracker_id}: {stats}")
    return stats


async def scan_account(
    db: Session,
    account_id: str,
    force_update: bool = False,
    since: Optional[datetime.datetime] = None,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Scan all trackers for a given account."""
    account = crud_account.get(db, id=account_id)
    logger.info(f"Scanning account {account.id} ({account.organization_name})...")
    if not account:
        logger.error(f"Account with id {account_id} not found.")
        return {}

    total_stats = {
        "trackers": 0,
        "organizations": {
            "total": 0,
            "processed": 0,
            "skipped_webhook": 0,
            "skipped_polling": 0,
            "errors": 0,
        },
        "projects": 0,
        "issues": 0,
        "embeddings_updated": 0,
        "errors": 0,
    }
    for tracker in account.trackers:
        if tracker.is_active:
            total_stats["trackers"] += 1
            tracker_stats = await scan_tracker(
                db, tracker, force_update, since, verbose
            )
            for key in total_stats:
                if isinstance(total_stats[key], dict):
                    for subkey in total_stats[key]:
                        total_stats[key][subkey] += tracker_stats.get(key, {}).get(
                            subkey, 0
                        )
                else:
                    total_stats[key] += tracker_stats.get(key, 0)
    if verbose:
        logger.info(f"Stats for account {account_id}: {total_stats}")
    return total_stats


async def scan_all_accounts(
    db: Session, force_update: bool = False, verbose: bool = False
) -> Dict[str, Any]:
    """Scan all active accounts and their trackers."""
    accounts = crud_account.get_multi(db, skip=0, limit=1000)
    logger.info(f"Found {len(accounts)} accounts to scan.")
    overall_stats = {
        "accounts_scanned": 0,
        "accounts_with_errors": 0,
        "trackers_scanned": 0,
        "trackers_with_errors": 0,
        "organizations": {
            "total": 0,
            "processed": 0,
            "skipped_webhook": 0,
            "skipped_polling": 0,
            "errors": 0,
        },
        "projects": 0,
        "issues": 0,
        "embeddings_updated": 0,
        "duration_seconds": 0.0,
    }
    for account in accounts:
        if account.is_active:
            overall_stats["accounts_scanned"] += 1
            account_stats = await scan_account(
                db, account.id, force_update, verbose=verbose
            )
            if account_stats.get("errors", 0) > 0:
                overall_stats["accounts_with_errors"] += 1
            overall_stats["trackers_scanned"] += account_stats.get("trackers", 0)
            overall_stats["organizations"]["total"] += account_stats["organizations"][
                "total"
            ]
            overall_stats["organizations"]["processed"] += account_stats[
                "organizations"
            ]["processed"]
            overall_stats["organizations"]["skipped_webhook"] += account_stats[
                "organizations"
            ]["skipped_webhook"]
            overall_stats["organizations"]["skipped_polling"] += account_stats[
                "organizations"
            ]["skipped_polling"]
            overall_stats["organizations"]["errors"] += account_stats["organizations"][
                "errors"
            ]
            overall_stats["projects"] += account_stats["projects"]
            overall_stats["issues"] += account_stats["issues"]
            overall_stats["embeddings_updated"] += account_stats["embeddings_updated"]
            # Note: duration is not summed up from individual accounts.
            # This would require more complex logic to run scans in parallel and measure total time.

    logger.info(f"Finished scanning all accounts. Stats: {overall_stats}")
    return overall_stats

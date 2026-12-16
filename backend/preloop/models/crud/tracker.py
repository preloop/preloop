"""CRUD operations for Tracker model."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import String, and_, case, cast, exists, func, or_, select
from sqlalchemy.orm import Query, Session, joinedload
from sqlalchemy.orm.attributes import flag_modified

from preloop.models import models

from ..models.tracker import Tracker, TrackerType
from .base import CRUDBase

TRACKER_API_KEY_SECRET_KIND = "tracker_api_key"
TRACKER_WEBHOOK_SECRET_KIND = "tracker_webhook_secret"

# Key under Tracker.meta_data holding per-project unknown-project failure
# state: {"<project_identifier>": {"attempts": int, "last_attempt_at": iso,
# "first_seen_at": iso, "last_seen_at": iso, "degraded": bool}}.
UNKNOWN_PROJECTS_META_KEY = "unknown_projects"

# Backoff schedule for re-syncing a tracker after a webhook named a project we
# do not know about. Doubles per attempt: 5m, 10m, 20m, 40m, capped at 1h.
UNKNOWN_PROJECT_BASE_BACKOFF = timedelta(minutes=5)
UNKNOWN_PROJECT_MAX_BACKOFF = timedelta(hours=1)

# After this many failed sync attempts the project is considered degraded and
# we stop triggering syncs, surfacing it to the user instead.
UNKNOWN_PROJECT_ATTEMPTS_BEFORE_DEGRADED = 5


@dataclass(frozen=True)
class UnknownProjectState:
    """Outcome of recording a webhook for a project we cannot resolve.

    Attributes:
        should_sync: True when the caller should trigger a tracker sync now.
        attempts: Number of sync attempts made for this project so far.
        degraded: True once retries are exhausted and the project needs user
            attention (repo outside the integration's scope).
        retry_after_seconds: Backoff before the next attempt is due.
    """

    should_sync: bool
    attempts: int
    degraded: bool
    retry_after_seconds: int


def _parse_timestamp(raw: Any) -> Optional[datetime]:
    """Parse an ISO timestamp from meta_data, tolerating junk/naive values."""
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def store_tracker_secret(
    db: Session,
    *,
    account_id: Optional[str],
    name: str,
    secret_value: str,
    secret_kind: str,
    existing_secret_id: Optional[Any] = None,
) -> Any:
    """Encrypt a tracker credential into a SecretReference and return its id.

    Shared by the CRUD layer and the tracker API endpoints (which construct
    trackers via the ORM directly) so credentials are never persisted as
    plaintext regardless of the write path.
    """
    from preloop.services.secret_service import get_secret_service

    secret_ref = get_secret_service().create_local_secret_reference(
        db,
        account_id=account_id,
        name=name,
        secret_kind=secret_kind,
        secret_value=str(secret_value),
        existing_secret_id=existing_secret_id,
    )
    return secret_ref.id


class CRUDTracker(CRUDBase[Tracker]):
    """CRUD operations for Tracker model."""

    @staticmethod
    def _encrypt_credential_fields(
        db: Session,
        *,
        obj_data: Dict[str, Any],
        account_id: Optional[str],
        tracker_name: str,
        existing_api_secret_id: Optional[Any] = None,
        existing_webhook_secret_id: Optional[Any] = None,
    ) -> None:
        """Route incoming credential fields into encrypted SecretReferences.

        Mirrors the AIModel credential path so tracker tokens are never stored
        as plaintext at rest. Mutates ``obj_data`` in place: the plaintext
        columns are cleared and the ``*_secret_id`` FKs are set.
        """
        if "api_key" in obj_data:
            if obj_data.get("api_key"):
                obj_data["credentials_secret_id"] = store_tracker_secret(
                    db,
                    account_id=account_id,
                    name=f"{tracker_name} API key",
                    secret_value=obj_data["api_key"],
                    secret_kind=TRACKER_API_KEY_SECRET_KIND,
                    existing_secret_id=existing_api_secret_id,
                )
            else:
                obj_data["credentials_secret_id"] = None
            obj_data["api_key"] = None

        if "jira_webhook_secret" in obj_data:
            if obj_data.get("jira_webhook_secret"):
                obj_data["webhook_secret_id"] = store_tracker_secret(
                    db,
                    account_id=account_id,
                    name=f"{tracker_name} webhook secret",
                    secret_value=obj_data["jira_webhook_secret"],
                    secret_kind=TRACKER_WEBHOOK_SECRET_KIND,
                    existing_secret_id=existing_webhook_secret_id,
                )
            else:
                obj_data["webhook_secret_id"] = None
            obj_data.pop("jira_webhook_secret")

    def create(self, db: Session, *, obj_in: Dict[str, Any]) -> Tracker:
        """Create new tracker with initialized timestamp fields."""
        obj_data = dict(obj_in)

        # Initialize timestamp fields
        current_time = datetime.now(timezone.utc)
        obj_data.setdefault("created", current_time)
        obj_data.setdefault("last_updated", current_time)

        self._encrypt_credential_fields(
            db,
            obj_data=obj_data,
            account_id=obj_data.get("account_id"),
            tracker_name=str(obj_data.get("name") or "tracker"),
        )

        return super().create(db=db, obj_in=obj_data)

    def update(
        self, db: Session, *, db_obj: Tracker, obj_in: Dict[str, Any]
    ) -> Tracker:
        """Update tracker and its last_updated timestamp."""
        obj_data = dict(obj_in)
        # Update last_updated field
        obj_data["last_updated"] = datetime.now(timezone.utc)

        self._encrypt_credential_fields(
            db,
            obj_data=obj_data,
            account_id=db_obj.account_id,
            tracker_name=str(obj_data.get("name") or db_obj.name or "tracker"),
            existing_api_secret_id=db_obj.credentials_secret_id,
            existing_webhook_secret_id=db_obj.webhook_secret_id,
        )

        return super().update(db=db, db_obj=db_obj, obj_in=obj_data)

    def list_plaintext_credential_candidates(self, db: Session) -> List[Tracker]:
        """Return trackers that still store plaintext credentials to migrate."""
        return (
            db.query(Tracker)
            .filter(
                Tracker.api_key.isnot(None),
                Tracker.api_key != "",
                Tracker.credentials_secret_id.is_(None),
            )
            .all()
        )

    def migrate_plaintext_credentials(
        self, db: Session, *, tracker: Tracker, commit: bool = True
    ) -> dict[str, bool]:
        """Encrypt one tracker's plaintext credentials via Secret Service.

        Returns flags indicating which credential kinds were migrated.
        """
        migrated_api = False
        migrated_webhook = False
        if tracker.api_key and not tracker.credentials_secret_id:
            tracker.credentials_secret_id = store_tracker_secret(
                db,
                account_id=tracker.account_id,
                name=f"{tracker.name} API key",
                secret_value=tracker.api_key,
                secret_kind=TRACKER_API_KEY_SECRET_KIND,
            )
            tracker.api_key = None
            migrated_api = True
        if migrated_api or migrated_webhook:
            tracker.last_updated = datetime.now(timezone.utc)
            if commit:
                db.commit()
                db.refresh(tracker)
        return {
            "migrated_api_key": migrated_api,
            "migrated_webhook_secret": migrated_webhook,
        }

    def get_for_account(
        self, db: Session, *, account_id: str, skip: int = 0, limit: int = 100
    ) -> List[Tracker]:
        """Get trackers for an account.

        Eager-loads ``oauth_installation`` so tracker responses can expose
        ``github_installation_target_login`` without an N+1 lazy SELECT.
        """
        return (
            db.query(Tracker)
            .options(joinedload(Tracker.oauth_installation))
            .filter(Tracker.account_id == str(account_id))
            .filter(Tracker.is_deleted.is_(False))  # Exclude soft-deleted trackers
            .offset(skip)
            .limit(limit)
            .all()
        )

    def get_active(
        self,
        db: Session,
        *,
        account_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> List[Tracker]:
        """Get active trackers, optionally filtered by account."""
        query = db.query(Tracker).filter(Tracker.is_active.is_(True))
        if account_id:
            query = query.filter(Tracker.account_id == account_id)
        return query.offset(skip).limit(limit).all()

    def get_by_type(
        self,
        db: Session,
        *,
        tracker_type: TrackerType,
        account_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> List[Tracker]:
        """Get trackers by type, optionally filtered by account."""
        query = db.query(Tracker).filter(Tracker.tracker_type == tracker_type.value)
        if account_id:
            query = query.filter(Tracker.account_id == account_id)
        return query.offset(skip).limit(limit).all()

    def has_other_live_for_endpoint(
        self, db: Session, *, tracker: models.Tracker
    ) -> bool:
        """Keep shared external hooks while another non-deleted binding exists."""
        return (
            db.query(models.Tracker.id)
            .filter(
                models.Tracker.tracker_type == tracker.tracker_type,
                models.Tracker.url == tracker.url,
                models.Tracker.id != tracker.id,
                models.Tracker.is_deleted.is_(False),
            )
            .first()
            is not None
        )

    def get_by_id(self, db: Session, *, id: str) -> Optional[Tracker]:
        """Get tracker by ID."""
        return db.query(Tracker).filter(Tracker.id == id).first()

    def validate(
        self, db: Session, *, id: str, is_valid: bool, message: Optional[str] = None
    ) -> Optional[Tracker]:
        """Update tracker validation status."""
        tracker = self.get(db, id=id)
        if tracker:
            tracker.is_valid = is_valid
            current_time = datetime.now(timezone.utc)
            tracker.last_validation = current_time
            tracker.last_updated = current_time
            tracker.validation_message = message
            db.add(tracker)
            db.commit()
            db.refresh(tracker)
        return tracker

    def record_ignored_webhook(self, db: Session, *, id: str, reason: str) -> None:
        """Persist the last scope-related ignored delivery without payload data.

        Lock the row so this metadata update cannot clobber another webhook's
        metadata. Commit before intake closes its database session.
        """
        tracker = (
            db.query(models.Tracker)
            .filter(models.Tracker.id == id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if tracker is None:
            return
        tracker.meta_data = {
            **dict(tracker.meta_data or {}),
            "last_ignored_webhook": {
                "reason": reason,
                "at": datetime.now(timezone.utc).isoformat(),
            },
        }
        db.commit()

    def record_unknown_project(
        self,
        db: Session,
        *,
        id: str,
        project_identifier: str,
        now: Optional[datetime] = None,
    ) -> UnknownProjectState:
        """Record a webhook referencing a project we do not have, with backoff.

        A webhook can name a project the sync has never imported (repo outside
        the GitHub App's selected-repositories scope, or excluded by a
        ``TrackerScopeRule``). Re-syncing on every such event is useless work:
        the scan cannot return a repo the installation cannot see, so the next
        webhook fails the same lookup and triggers another scan.

        This tracks one failure counter per (tracker, project) in
        ``Tracker.meta_data`` and returns whether the caller should trigger a
        sync now. Retries use exponential backoff
        (:data:`UNKNOWN_PROJECT_BASE_BACKOFF` doubling up to
        :data:`UNKNOWN_PROJECT_MAX_BACKOFF`); after
        :data:`UNKNOWN_PROJECT_ATTEMPTS_BEFORE_DEGRADED` failed attempts the
        project is marked degraded so it is surfaced to the user instead of
        being retried forever.

        Args:
            db: Database session.
            id: Tracker id.
            project_identifier: Provider-side project/repo id from the webhook.
            now: Injectable clock for tests.

        Returns:
            An :class:`UnknownProjectState` describing whether to sync, the
            attempt count, and whether the project is degraded.
        """
        current_time = now or datetime.now(timezone.utc)
        tracker = self.get(db, id=id)
        if tracker is None:
            return UnknownProjectState(
                should_sync=False, attempts=0, degraded=False, retry_after_seconds=0
            )

        meta_data = dict(tracker.meta_data or {})
        unknown_projects = dict(meta_data.get(UNKNOWN_PROJECTS_META_KEY) or {})
        entry = dict(unknown_projects.get(project_identifier) or {})

        attempts = int(entry.get("attempts") or 0)
        last_attempt = _parse_timestamp(entry.get("last_attempt_at"))

        backoff = min(
            UNKNOWN_PROJECT_BASE_BACKOFF * (2 ** max(attempts - 1, 0)),
            UNKNOWN_PROJECT_MAX_BACKOFF,
        )
        due = last_attempt is None or (current_time - last_attempt) >= backoff
        degraded = attempts >= UNKNOWN_PROJECT_ATTEMPTS_BEFORE_DEGRADED
        should_sync = due and not degraded

        if should_sync:
            attempts += 1
            entry["attempts"] = attempts
            entry["last_attempt_at"] = current_time.isoformat()
            entry.setdefault("first_seen_at", current_time.isoformat())
            degraded = attempts >= UNKNOWN_PROJECT_ATTEMPTS_BEFORE_DEGRADED

        entry["degraded"] = degraded
        entry["last_seen_at"] = current_time.isoformat()
        unknown_projects[project_identifier] = entry
        meta_data[UNKNOWN_PROJECTS_META_KEY] = unknown_projects
        tracker.meta_data = meta_data
        flag_modified(tracker, "meta_data")
        tracker.last_updated = current_time
        db.add(tracker)
        db.commit()

        next_backoff = min(
            UNKNOWN_PROJECT_BASE_BACKOFF * (2 ** max(attempts - 1, 0)),
            UNKNOWN_PROJECT_MAX_BACKOFF,
        )
        return UnknownProjectState(
            should_sync=should_sync,
            attempts=attempts,
            degraded=degraded,
            retry_after_seconds=int(next_backoff.total_seconds()),
        )

    def clear_unknown_project(
        self, db: Session, *, id: str, project_identifier: str
    ) -> None:
        """Drop the unknown-project failure state once the project resolves."""
        tracker = self.get(db, id=id)
        if tracker is None:
            return
        meta_data = dict(tracker.meta_data or {})
        unknown_projects = dict(meta_data.get(UNKNOWN_PROJECTS_META_KEY) or {})
        if project_identifier not in unknown_projects:
            return
        unknown_projects.pop(project_identifier)
        if unknown_projects:
            meta_data[UNKNOWN_PROJECTS_META_KEY] = unknown_projects
        else:
            meta_data.pop(UNKNOWN_PROJECTS_META_KEY, None)
        tracker.meta_data = meta_data
        flag_modified(tracker, "meta_data")
        db.add(tracker)
        db.commit()

    def deactivate(self, db: Session, *, id: str) -> Optional[Tracker]:
        """Deactivate a tracker."""
        tracker = self.get(db, id=id)
        if tracker:
            tracker.is_active = False
            tracker.last_updated = datetime.now(timezone.utc)
            db.add(tracker)
            db.commit()
            db.refresh(tracker)
        return tracker

    def get_by_name(
        self,
        db: Session,
        *,
        name: str,
        account_id: str,
        include_deleted: bool = False,
    ) -> Optional[Tracker]:
        """Get tracker by name for a specific account."""
        query = db.query(Tracker).filter(
            Tracker.name == name, Tracker.account_id == account_id
        )
        if not include_deleted:
            query = query.filter(Tracker.is_deleted.is_(False))
        return query.first()

    def get_by_id_and_account(
        self,
        db: Session,
        *,
        id: str,
        account_id: str,
        include_deleted: bool = False,
    ) -> Optional[Tracker]:
        """Get tracker by ID for a specific account.

        Eager-loads ``oauth_installation`` so tracker responses can expose
        ``github_installation_target_login`` without a follow-up SELECT.
        """
        query = (
            db.query(Tracker)
            .options(joinedload(Tracker.oauth_installation))
            .filter(Tracker.id == str(id), Tracker.account_id == account_id)
        )
        if not include_deleted:
            query = query.filter(Tracker.is_deleted.is_(False))
        return query.first()

    def preview_project(
        self, db: Session, account_id: Any, tracker_id: Any, preferred: str
    ) -> models.Project | None:
        """Choose a visible example, never substituting a missing request."""
        project = models.Project
        query = visible_projects(db, account_id).filter(models.Tracker.id == tracker_id)
        if preferred:
            query = query.filter(
                or_(
                    cast(project.id, String) == preferred,
                    project.identifier == preferred,
                )
            )
        return query.order_by(project.name, project.id).first()

    def affected_flow_names(
        self, db: Session, account_id: Any, tracker_id: Any
    ) -> list[str]:
        """Only show active user-visible tracker bindings in a reconnect preview."""
        flow = models.Flow
        rows: Query = (
            db.query(flow.name)
            .filter(
                flow.account_id == account_id,
                flow.trigger_event_source == str(tracker_id),
                ~flow.builtin_agent,
                ~flow.is_preset,
                flow.retired_at.is_(None),
            )
            .order_by(flow.name, flow.id)
        )
        return [name for (name,) in rows]

    def delete_scope_rules(self, db: Session, *, tracker_id: str) -> None:
        """Delete all scope rules for a tracker."""
        from ..models.tracker_scope_rule import TrackerScopeRule

        db.query(TrackerScopeRule).filter(
            TrackerScopeRule.tracker_id == tracker_id
        ).delete(synchronize_session=False)

    def has_tracker(self, db: Session, *, account_id: str) -> bool:
        """Check if an account has at least one tracker.

        Args:
            db: Database session
            account_id: Account ID

        Returns:
            True if account has at least one tracker, False otherwise
        """
        return (
            db.query(Tracker)
            .filter(Tracker.account_id == str(account_id))
            .filter(Tracker.is_deleted.is_(False))
            .limit(1)
            .first()
        ) is not None

    def count_by_oauth_installation(
        self, db: Session, *, oauth_installation_id: Any
    ) -> int:
        """Count trackers using a specific OAuth installation.

        Args:
            db: Database session
            oauth_installation_id: OAuth installation ID

        Returns:
            Number of trackers using this installation
        """
        return (
            db.query(Tracker)
            .filter(Tracker.oauth_installation_id == oauth_installation_id)
            .count()
        )

    def get_by_oauth_installation(
        self,
        db: Session,
        *,
        oauth_installation_id: Any,
        active_only: bool = True,
    ) -> List[Tracker]:
        """Get trackers using a specific OAuth installation.

        Args:
            db: Database session
            oauth_installation_id: OAuth installation ID
            active_only: Only return active, non-deleted trackers

        Returns:
            List of trackers using this installation
        """
        query = db.query(Tracker).filter(
            Tracker.oauth_installation_id == oauth_installation_id
        )
        if active_only:
            query = query.filter(
                Tracker.is_active.is_(True),
                Tracker.is_deleted.is_(False),
            )
        return query.all()


# Create instance
crud_tracker = CRUDTracker(Tracker)


def visible_projects(db: Session, account_id: Any) -> Query:
    """Apply tracker inclusion and exclusion rules before paging or counting.

    Mirrors get_accessible_projects, including Jira's implicit site and legacy
    project keys. Correlated EXISTS avoids multiplying rows by the rule count.
    """
    t, o, p, r = (
        models.Tracker,
        models.Organization,
        models.Project,
        models.TrackerScopeRule,
    )
    jira = t.tracker_type == "jira"
    site = func.coalesce(
        t.connection_details["site_url"].as_string(),
        t.connection_details["jira_url"].as_string(),
        t.url,
        t.connection_details["url"].as_string(),
    )
    host = func.lower(func.split_part(func.split_part(site, "://", 2), "/", 1))
    org = or_(
        o.identifier == r.identifier,
        and_(jira, func.lower(o.identifier) == func.lower(r.identifier)),
    )
    project = or_(p.identifier == r.identifier, and_(jira, p.slug == r.identifier))

    def rule(scope: str, kind: str, match: Any = True) -> Any:
        return (
            exists()
            .where(
                r.tracker_id == t.id, r.scope_type == scope, r.rule_type == kind, match
            )
            .correlate(t, o, p)
        )

    includes = rule("PROJECT", "INCLUDE")
    return (
        db.query(p)
        .join(o, p.organization_id == o.id)
        .join(t, o.tracker_id == t.id)
        .filter(
            t.account_id == account_id,
            t.is_active,
            ~t.is_deleted,
            p.is_active,
            o.is_active,
            or_(
                rule("ORGANIZATION", "INCLUDE", org),
                and_(jira, includes, host == func.lower(o.identifier)),
            ),
            ~rule("ORGANIZATION", "EXCLUDE", org),
            ~rule("PROJECT", "EXCLUDE", project),
            or_(~includes, rule("PROJECT", "INCLUDE", project)),
        )
    )


def visible_project(
    db: Session, account_id: Any, tracker_id: Any, project_id: Any
) -> models.Project | None:
    """Find a visible project belonging to the specified tracker."""
    return (
        visible_projects(db, account_id)
        .filter(models.Tracker.id == tracker_id, models.Project.id == project_id)
        .first()
    )


def visible_project_ids(db: Session, account_id: Any, org_id: Any) -> set[Any]:
    """Return repository IDs eligible for automatic hook setup."""
    rows = (
        visible_projects(db, account_id)
        .filter(models.Project.organization_id == org_id)
        .with_entities(models.Project.id)
    )
    return {row.id for row in rows}


def missing_hook_projects(
    db: Session, account_id: Any, tracker_id: Any, *, after: Any, limit: int
) -> tuple[list[models.Project], int]:
    """Return the next visible repositories without any registration on record.

    "Missing" matches the Unconfirmed filter: no receipt, or a receipt whose
    subscription is empty or still pending. Verified, registered,
    provider-managed, manual and refused hooks are never selected, so a batch
    check cannot change them. Ordering by ID with ``after`` lets a caller walk
    the set once even when a repository stays unconfirmed after its check.

    Args:
        db: Database session.
        account_id: Owner of the tracker.
        tracker_id: Tracker whose repositories are checked.
        after: Last repository ID already handled, or None to start.
        limit: Largest number of repositories to return.

    Returns:
        The next repositories and how many missing ones follow ``after`` in all.
    """
    p, h = models.Project, models.TrackerHookReceipt
    query = (
        visible_projects(db, account_id)
        .filter(models.Tracker.id == tracker_id)
        .outerjoin(h, and_(h.project_id == p.id, h.tracker_id == models.Tracker.id))
        .filter(
            h.delivered_at.is_(None),
            or_(h.subscription.is_(None), h.subscription == "pending"),
        )
    )
    if after:
        query = query.filter(p.id > after)
    return query.order_by(p.id).limit(limit).all(), query.count()


def work_page(
    query: Query,
    *,
    total: Query,
    count: bool,
    cursor: int,
    limit: int,
    order: Any,
    stable: Any,
    descending: bool = False,
) -> dict[str, Any]:
    """Run either the scoped counts or one ordered page with a lookahead."""
    if count:
        return {"matched": query.count(), "total": total.count()}
    rows = (
        query.order_by(
            (order.desc() if descending else order.asc()).nullslast(), stable
        )
        .offset(cursor)
        .limit(limit + 1)
        .all()
    )
    return {
        "items": rows[:limit],
        "nextCursor": str(cursor + limit) if len(rows) > limit else None,
    }


def tracker_work(
    db: Session,
    account_id: Any,
    *,
    tracker_id: Any,
    projects: bool,
    search: str,
    state: str,
    since: datetime | None,
    count: bool,
    cursor: int,
    limit: int,
    sort: str,
    provider: str = "",
    preferred: str = "",
) -> dict[str, Any]:
    """List visible repositories or summarize their evidence by installation."""
    p, o, t, h, i = (
        models.Project,
        models.Organization,
        models.Tracker,
        models.TrackerHookReceipt,
        models.Issue,
    )
    visible = visible_projects(db, account_id)
    if tracker_id:
        visible = visible.filter(t.id == tracker_id)
    visible = visible.outerjoin(h, and_(h.project_id == p.id, h.tracker_id == t.id))
    name = func.coalesce(func.nullif(p.slug, ""), p.name)
    status = case(
        (h.subscription.in_(["manual", "denied"]), h.subscription),
        (h.delivered_at.is_not(None), "verified"),
        else_=func.coalesce(h.subscription, "pending"),
    )
    if projects:
        issue_count = (
            select(func.count(i.id))
            .where(
                i.project_id == p.id,
                i.tracker_id == t.id,
                func.lower(i.status).in_(["open", "opened"]),
            )
            .correlate(p, t)
            .scalar_subquery()
        )
        total = visible.with_entities(
            p.id,
            name.label("name"),
            p.identifier,
            o.name.label("organization"),
            p.meta_data["project_name"].as_string().label("group"),
            t.id.label("tracker_id"),
            t.name.label("tracker"),
            t.tracker_type,
            status.label("state"),
            h.subscription,
            h.checked_at,
            h.delivered_at,
            h.event,
            h.delivery_ref,
            issue_count.label("open_issues"),
            o.last_polling_update.label("synced"),
        )
        query = total
        if search:
            query = query.filter(
                or_(
                    name.icontains(search, autoescape=True),
                    o.name.icontains(search, autoescape=True),
                    p.meta_data["project_name"]
                    .as_string()
                    .icontains(search, autoescape=True),
                )
            )
        if preferred and not count:
            # Put the exact callback selection in the first page, even when
            # thousands of repositories precede it in alphabetical order.
            query = query.order_by(
                (cast(p.id, String) == preferred).desc(),
                (p.identifier == preferred).desc(),
            )
        if sort == "group" and not count:
            query = query.order_by(
                o.name, p.meta_data["project_name"].as_string().nullslast()
            )
        stable = p.id
        # Unconfirmed first, then hooks that need a person, then registered
        # without an event, then verified. Name keeps each group stable.
        attention = case(
            (status == "pending", 0),
            (status.in_(["manual", "denied"]), 1),
            (status == "verified", 3),
            else_=2,
        )
        if sort.lstrip("-") == "attention" and not count:
            query = query.order_by(
                attention.desc() if sort.startswith("-") else attention.asc()
            )
        orders = {
            "name": name,
            "state": status,
            "sync": o.last_polling_update,
            "attention": name,
        }
    else:
        summary = (
            visible.with_entities(
                t.id.label("tracker_id"),
                func.count(p.id).label("projects"),
                func.min(name).label("example"),
                func.max(o.last_polling_update).label("synced"),
                func.max(h.checked_at).label("checked_at"),
                func.max(h.delivered_at).label("delivered_at"),
                func.count(p.id).filter(status == "verified").label("verified"),
                func.count(h.id)
                .filter(h.subscription.in_(["manual", "denied"]))
                .label("manual"),
                func.count(h.id)
                .filter(h.subscription.in_(["registered", "provider"]))
                .label("registered"),
                func.bool_or(name.icontains(search, autoescape=True)).label("matches"),
            )
            .group_by(t.id)
            .subquery()
        )
        s = summary.c
        status = case(
            (~t.is_active, "disconnected"),
            (s.manual > 0, "manual"),
            (s.verified == s.projects, "verified"),
            (s.registered == s.projects, "registered"),
            else_="pending",
        )
        total = (
            db.query(
                t.id,
                t.name,
                t.tracker_type,
                t.auth_type,
                t.url,
                t.is_valid,
                t.last_validation,
                t.created_at,
                t.oauth_installation_id,
                (
                    case(
                        (
                            t.tracker_type == "jira",
                            t.connection_details["cloud_id"].as_string(),
                        ),
                        else_=t.connection_details["workspace"].as_string(),
                    )
                    != ""
                ).label("managed_bound"),
                (
                    t.connection_details["managed_state"].as_string() == "disconnected"
                ).label("managed_disconnected"),
                t.connection_details["token_expires_at"]
                .as_string()
                .label("token_expires_at"),
                s.example,
                s.synced,
                s.checked_at,
                s.delivered_at,
                func.coalesce(s.projects, 0).label("projects"),
                func.coalesce(s.verified, 0).label("verified"),
                status.label("state"),
            )
            .outerjoin(summary, t.id == s.tracker_id)
            .filter(t.account_id == account_id, ~t.is_deleted)
        )
        if tracker_id:
            total = total.filter(t.id == tracker_id)
        query = total
        if search:
            query = query.filter(
                or_(
                    t.name.icontains(search, autoescape=True),
                    t.tracker_type.icontains(search, autoescape=True),
                    func.split_part(func.split_part(t.url, "://", 2), "/", 1).icontains(
                        search, autoescape=True
                    ),
                    cast(t.oauth_installation_id, String).icontains(
                        search, autoescape=True
                    ),
                    s.matches,
                )
            )
        if provider:
            query = query.filter(t.tracker_type == provider)
        if since:
            query = query.filter(s.synced >= since)
        stable = t.id
        orders = {
            "name": t.name,
            "sync": s.synced,
            "state": status,
            "projects": s.projects,
            "provider": t.tracker_type,
            "checked": t.last_validation,
            "validation": t.is_valid,
        }
    if state:
        query = query.filter(status == state)
    return work_page(
        query,
        total=total,
        count=count,
        cursor=cursor,
        limit=limit,
        order=orders.get(sort.lstrip("-"), orders["name"]),
        stable=stable,
        descending=sort.startswith("-"),
    )


def scope_summary(db: Session, account_id: Any, tracker_id: Any) -> dict[str, int]:
    """Explain scope size and whether future projects are included."""
    rule = models.TrackerScopeRule
    rows = (
        db.query(rule.scope_type, rule.rule_type, func.count(rule.id))
        .join(Tracker, rule.tracker_id == Tracker.id)
        .filter(Tracker.account_id == account_id, Tracker.id == tracker_id)
        .group_by(rule.scope_type, rule.rule_type)
        .all()
    )
    return {f"{scope}_{kind}".lower(): count for scope, kind, count in rows}


def tracker_context(
    db: Session, account_id: Any, tracker_id: Any, issue_id: Any = None
) -> dict[str, Any]:
    """Return only names and case references, never flow configuration or inputs."""
    f, e = models.Flow, models.FlowExecution
    flows = db.query(f.id, f.name).filter(
        f.account_id == account_id, f.trigger_event_source == str(tracker_id)
    )
    details = e.trigger_event_details
    cases = (
        db.query(e.id, f.name, e.status, e.created_at)
        .join(f, e.flow_id == f.id)
        .filter(
            f.account_id == account_id,
            or_(
                f.trigger_event_source == str(tracker_id),
                details["tracker_id"].as_string() == str(tracker_id),
            ),
        )
    )
    if issue_id:
        cases = cases.filter(
            or_(
                details["issue_id"].as_string() == str(issue_id),
                details["target"]["issue_id"].as_string() == str(issue_id),
            )
        )
    return {
        "flows": [dict(row._mapping) for row in flows.order_by(f.name, f.id).all()],
        "cases": [
            dict(row._mapping)
            for row in cases.order_by(e.created_at.desc(), e.id).limit(4).all()
        ],
    }

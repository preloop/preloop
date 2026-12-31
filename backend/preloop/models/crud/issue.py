"""CRUD operations for Issue model."""

import uuid as uuid_module
from datetime import datetime, timezone  # Import timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import String, and_, case, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Query, Session, aliased

from preloop.models import models

from ..models.issue import Issue
from ..models.project import FORMER_SLUGS_KEY, KEY_PREFIXES_RECORDED_KEY, Project
from ..models.tracker import Tracker
from .base import CRUDBase
from .issue_compliance_result import issue_compliance_result
from .tracker import visible_projects, work_page


CLOSED_STATES = ("closed", "done", "resolved", "completed")


def _key_prefixes(slug: str, meta: Optional[Dict[str, Any]]) -> set[str]:
    """Return every prefix the project's synced issue keys may carry.

    Issue keys keep the repository or path name they were synced under, so a
    renamed or transferred project's keys may use its current slug or any
    former one (recorded by the Project model on every slug change, and by
    the transfer endpoint's history for older moves).

    Args:
        slug: The project's current slug.
        meta: The project's ``meta_data``.

    Returns:
        The current slug and every recorded former name.
    """
    prefixes = {slug}
    meta = meta if isinstance(meta, dict) else {}
    for former in meta.get(FORMER_SLUGS_KEY) or []:
        if isinstance(former, str) and former:
            prefixes.add(former)
    for move in meta.get("repository_transfers") or []:
        if isinstance(move, dict) and isinstance(move.get("from_full_name"), str):
            prefixes.add(move["from_full_name"])
    return prefixes


class CRUDIssue(CRUDBase[Issue]):
    """CRUD operations for Issue model."""

    def _scope_to_account(self, query: Query, account_id: Any) -> Query:
        """Scope through the issue's tracker, which owns the account."""
        return query.join(Tracker, Issue.tracker_id == Tracker.id).filter(
            Tracker.account_id == account_id
        )

    def create(
        self, db: Session, *, obj_in: Dict[str, Any], commit: bool = True
    ) -> Issue:
        """Create an issue without accepting a provider-supplied triage receipt."""
        values = dict(obj_in)
        if isinstance(values.get("meta_data"), dict):
            metadata = dict(values["meta_data"])
            metadata.pop("preloop_triage", None)
            values["meta_data"] = metadata
        return super().create(db, obj_in=values, commit=commit)

    def upsert(self, db: Session, *, obj_in: Dict[str, Any]) -> tuple[Issue, bool]:
        """Create or update the issue identified by ``(project_id, external_id)``.

        Concurrent writers (webhook deliveries, the poll sync, the triage
        controller) converge on one row: the insert uses ``ON CONFLICT DO
        NOTHING`` against ``uq_issue_project_external_id``, so a writer that
        loses the race waits for the winner's commit and then updates the row
        the winner inserted. The update path goes through :meth:`update`, which
        keeps a trusted triage receipt and invalidates compliance results.

        Args:
            db: Database session. The method commits.
            obj_in: Issue values; must include ``project_id`` and ``external_id``.

        Returns:
            The stored issue and whether this call inserted it.

        Raises:
            ValueError: When ``external_id`` is missing or empty.
        """
        values = dict(obj_in)
        if values.get("external_id") in (None, ""):
            # An empty id would merge unrelated issues under one key.
            raise ValueError("Issue upsert requires a provider external_id")
        values["external_id"] = str(values["external_id"])
        if isinstance(values.get("meta_data"), dict):
            metadata = dict(values["meta_data"])
            metadata.pop("preloop_triage", None)
            values["meta_data"] = metadata
        columns = {column.name for column in Issue.__table__.columns}
        row = {key: value for key, value in values.items() if key in columns}
        inserted_id = db.execute(
            pg_insert(Issue)
            .values(**row)
            .on_conflict_do_nothing(index_elements=["project_id", "external_id"])
            .returning(Issue.id)
        ).scalar_one_or_none()
        db.commit()
        if inserted_id is not None:
            issue = db.get(Issue, inserted_id)
            if issue is None:  # pragma: no cover - committed in this session
                raise RuntimeError("Inserted issue row is not readable")
            return issue, True
        existing = db.scalars(
            select(Issue).where(
                Issue.project_id == values["project_id"],
                Issue.external_id == values["external_id"],
            )
        ).one()
        return self.update(db, db_obj=existing, obj_in=values), False

    def heal_timestamps(
        self, db: Session, *, db_obj: Issue, values: Dict[str, Any]
    ) -> Issue:
        """Write provider timestamps exactly, bypassing ``updated_at`` onupdate.

        Keep the original update time when adding a missing close date.
        Otherwise the column's ``onupdate`` would stamp the current time.

        Args:
            db: Database session. The method commits.
            db_obj: Stored issue.
            values: Timestamp values to write.

        Returns:
            The refreshed issue.
        """
        allowed = {"created_at", "updated_at", "last_updated_external", "closed_at"}
        row = {key: value for key, value in values.items() if key in allowed}
        if row:
            db.execute(
                Issue.__table__.update().where(Issue.id == db_obj.id).values(**row)
            )
            db.commit()
            db.refresh(db_obj)
        return db_obj

    def set_triage_receipt(
        self, db: Session, *, db_obj: Issue, receipt: Dict[str, Any] | None
    ) -> Issue:
        """Persist trusted triage intent separately from provider metadata.

        Only the authorized triage writer calls this method. Ordinary issue
        ingestion cannot replace or create this receipt through ``update``.
        """
        db.refresh(db_obj, attribute_names=["meta_data"], with_for_update=True)
        metadata = dict(db_obj.meta_data or {})
        if receipt is None:
            metadata.pop("preloop_triage", None)
        else:
            metadata["preloop_triage"] = dict(receipt)
        return super().update(db, db_obj=db_obj, obj_in={"meta_data": metadata})

    def create_with_external(
        self, db: Session, *, obj_in: Dict, sync_to_tracker: bool = True
    ) -> Issue:
        """Create issue, optionally syncing with external tracker."""
        issue = self.create(db, obj_in=obj_in)

        if sync_to_tracker and issue.tracker_id:
            # Placeholder for logic to sync issue to external tracker
            # Update external_id and external_url after sync
            pass

        return issue

    def get_owned_ids(
        self, db: Session, *, ids: List[Any], account_id: Any
    ) -> set[str]:
        """The subset of ``ids`` that are issues of this account, as strings."""
        if not ids:
            return set()
        rows = (
            db.query(Issue.id)
            .join(Tracker, Issue.tracker_id == Tracker.id)
            .filter(Issue.id.in_(list(ids)), Tracker.account_id == account_id)
            .all()
        )
        return {str(issue_id) for (issue_id,) in rows}

    def get_by_title(
        self,
        db: Session,
        *,
        title: str,
        project_id: Optional[str] = None,
        organization_id: Optional[str] = None,
        tracker_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """
        Get issue by title with optional project, organization, and tracker filters.
        """
        query = db.query(Issue).filter(Issue.title == title)

        if project_id:
            query = query.filter(Issue.project_id == project_id)

        if organization_id:
            query = query.join(Project, Issue.project_id == Project.id).filter(
                Project.organization_id == organization_id
            )

        if tracker_id:
            query = query.filter(Issue.tracker_id == tracker_id)

        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)

        return query.first()

    def get_by_key(
        self,
        db: Session,
        *,
        key: str,
        project_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """Get issue by its unique key."""
        query = db.query(Issue).filter(Issue.key == key)
        if project_id:
            query = query.filter(Issue.project_id == project_id)
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query.first()

    def get_by_key_postfix(
        self,
        db: Session,
        *,
        key_postfix: str,
        project_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """Get issue by its unique key postfix."""
        query = db.query(Issue).filter(Issue.key.endswith(key_postfix))
        if project_id:
            query = query.filter(Issue.project_id == project_id)
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query.first()

    #: Candidate keys per ``key IN (...)`` query in ``list_by_issue_number``.
    ISSUE_NUMBER_BATCH = 500

    def issue_number_key_query(
        self, db: Session, *, keys: List[str], account_id: Optional[str] = None
    ) -> Query:
        """Build the equality read on ``Issue.key`` for candidate keys.

        Args:
            db: Database session.
            keys: Exact issue keys to look up.
            account_id: Restrict to trackers of this account.

        Returns:
            A query the ``issue.key`` index can serve.
        """
        query = db.query(Issue).filter(Issue.key.in_(keys))
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query

    def record_key_prefixes(self, db: Session, *, project: Project) -> None:
        """Record every prefix the project's stored issue keys use.

        Keys keep the name they were synced under, and renames made before
        former slugs were tracked left no record. Reading the distinct
        prefixes once lets ``list_by_issue_number`` compose exact keys for
        this project from then on. Later renames are recorded by the Project
        model. Flushes only; the caller commits.

        Args:
            db: Database session.
            project: The project whose issue keys to read.
        """
        prefix = func.regexp_replace(Issue.key, "[#-][0-9]+$", "")
        found = {
            row[0]
            for row in db.query(prefix)
            .filter(Issue.project_id == project.id, Issue.key.isnot(None))
            .distinct()
            if row[0]
        }
        meta = dict(project.meta_data or {})
        former = list(meta.get(FORMER_SLUGS_KEY) or [])
        former.extend(sorted(p for p in found if p != project.slug and p not in former))
        meta[FORMER_SLUGS_KEY] = former
        meta[KEY_PREFIXES_RECORDED_KEY] = True
        project.meta_data = meta  # reassign: JSON column mutations are untracked
        db.add(project)
        db.flush()

    def list_by_issue_number(
        self,
        db: Session,
        *,
        number: str,
        account_id: Optional[str] = None,
        limit: int = 11,
    ) -> List[Issue]:
        """List issues whose key ends in exactly this number.

        Matches ``<project>#<number>`` (GitHub, GitLab) and
        ``<project>-<number>`` (Jira), so ``12`` matches ``group/project#12``
        but never ``group/project#112``. The candidate keys are composed from
        the slugs of the account's projects (sync stores the GitHub full name,
        the GitLab path and the Jira project key there, which is exactly the
        issue key's prefix) and looked up in batches with ``key IN (...)``, so
        the key index serves the read.

        Args:
            db: Database session.
            number: All-digits issue number or iid.
            account_id: Restrict to projects and trackers of this account.
            limit: Maximum rows returned.

        Returns:
            Matching issues ordered by key.

        Raises:
            ValueError: If ``number`` is not all digits.
        """
        from ..models.organization import Organization

        if not number.isdigit():
            raise ValueError("number must be all digits")
        projects = (
            db.query(Project.id, Project.slug, Project.meta_data, Tracker.tracker_type)
            .join(Organization, Project.organization_id == Organization.id)
            .join(Tracker, Organization.tracker_id == Tracker.id)
        )
        if account_id:
            projects = projects.filter(Tracker.account_id == account_id)
        keys: List[str] = []
        unslugged: List[Any] = []
        for project_id, slug, meta, tracker_type in projects.order_by(Project.slug):
            if not slug or not (meta or {}).get(KEY_PREFIXES_RECORDED_KEY):
                # No slug, or the project's existing key prefixes were never
                # recorded (it may have been renamed before renames were
                # tracked): suffix-match inside this project as well.
                unslugged.append(project_id)
            if not slug:
                continue
            separator = "-" if tracker_type == "jira" else "#"
            keys.extend(
                f"{prefix}{separator}{number}"
                for prefix in sorted(_key_prefixes(slug, meta))
            )

        found: Dict[Any, Issue] = {}
        for start in range(0, len(keys), self.ISSUE_NUMBER_BATCH):
            if len(found) >= limit:
                break
            batch = keys[start : start + self.ISSUE_NUMBER_BATCH]
            for issue in self.issue_number_key_query(
                db, keys=batch, account_id=account_id
            ).limit(limit - len(found)):
                found[issue.id] = issue
        if unslugged and len(found) < limit:
            # Their key prefixes are not all derivable from the project row.
            # Match their issues by suffix, but only inside those projects, so
            # the project index bounds the scan. Sync records the prefixes
            # (record_key_prefixes), after which a project leaves this path.
            query = db.query(Issue).filter(
                Issue.project_id.in_(unslugged),
                Issue.key.like(f"%#{number}") | Issue.key.like(f"%-{number}"),
            )
            if account_id:
                query = query.join(Tracker).filter(Tracker.account_id == account_id)
            for issue in query.order_by(Issue.key).limit(limit - len(found)):
                found[issue.id] = issue
        return sorted(found.values(), key=lambda issue: issue.key or "")[:limit]

    def get_by_external_id(
        self,
        db: Session,
        *,
        project_id: str,
        external_id: str,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """Get issue by its external ID and project ID."""
        query = db.query(Issue).filter(
            Issue.project_id == project_id, Issue.external_id == str(external_id)
        )
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query.first()

    def get_by_external_url(
        self,
        db: Session,
        *,
        external_url: str,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """Get issue by its external URL."""
        query = db.query(Issue).filter(Issue.external_url == str(external_url))
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query.first()

    def get_for_project(
        self,
        db: Session,
        *,
        project_id: str,
        status: Optional[str] = None,
        issue_type: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
        account_id: Optional[str] = None,
    ) -> List[Issue]:
        """Get issues for a project with optional filters."""
        query = db.query(Issue).filter(Issue.project_id == project_id)

        if status:
            query = query.filter(Issue.status == status)
        if issue_type:
            query = query.filter(Issue.issue_type == issue_type)
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)

        return query.order_by(Issue.created_at.desc()).offset(skip).limit(limit).all()

    def list_in_projects(
        self,
        db: Session,
        *,
        account_id: uuid_module.UUID,
        project_ids: list[uuid_module.UUID],
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> List[Issue]:
        """List issues within an explicit accessible scope, including an empty one."""
        query = self._scope_to_account(db.query(Issue), account_id).filter(
            Issue.project_id.in_(project_ids)
        )
        if status == "opened":
            query = query.filter(Issue.status.in_(["opened", "open"]))
        elif status == "closed":
            query = query.filter(Issue.status.in_(["closed", "done"]))
        return (
            query.order_by(Issue.created_at.desc(), Issue.id)
            .offset(skip)
            .limit(limit)
            .all()
        )

    def list_filtered(
        self,
        db: Session,
        *,
        project_id: Optional[str] = None,
        tracker_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        skip: int = 0,
        limit: int = 20,
        account_id: Optional[str] = None,
    ) -> tuple[List[Issue], int]:
        """List issues for a project or tracker, newest updated first.

        ``status`` of ``open`` also matches GitLab's stored ``opened`` value.
        ``all`` or a missing status applies no status filter.

        Args:
            db: Database session.
            project_id: Optional project to scope the list.
            tracker_id: Optional tracker to scope the list.
            status: ``open``, ``closed``, ``all``, or a raw Issue.status value.
            q: Optional ILIKE filter on key and title.
            skip: Offset.
            limit: Page size.
            account_id: When set, restrict to issues on that account's trackers.

        Returns:
            A (items, total) tuple ordered by ``updated_at`` descending.
        """
        from sqlalchemy import or_
        from sqlalchemy.orm import joinedload

        query = db.query(Issue).options(
            joinedload(Issue.project).joinedload(Project.organization)
        )
        if project_id:
            query = query.filter(Issue.project_id == project_id)
        if tracker_id:
            query = query.filter(Issue.tracker_id == tracker_id)
        if status and status != "all":
            if status == "open":
                query = query.filter(Issue.status.in_(["open", "opened"]))
            else:
                query = query.filter(Issue.status == status)
        if q:
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            search_term = f"%{escaped}%"
            query = query.filter(
                or_(
                    Issue.key.ilike(search_term, escape="\\"),
                    Issue.title.ilike(search_term, escape="\\"),
                )
            )
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)

        total = query.order_by(None).count()
        items = query.order_by(Issue.updated_at.desc()).offset(skip).limit(limit).all()
        return items, int(total)

    def get_issue_counts_per_project(
        self,
        db: Session,
        *,
        project_ids: Optional[List[str]] = None,
        account_id: Optional[str] = None,
    ) -> Dict[str, Dict[str, int]]:
        """
        Get the number of issues for each project.
        """
        query = db.query(Issue.project_id, func.count(Issue.id))

        if project_ids is not None:
            if not project_ids:
                return {}
            query = query.filter(Issue.project_id.in_(project_ids))

        if account_id:
            query = query.join(Tracker).filter(
                Tracker.account_id == account_id,
                Tracker.is_active,
                ~Tracker.is_deleted,
            )

        result = query.group_by(Issue.project_id).all()
        return {project_id: {"total": count} for project_id, count in result}

    def get_issue_count(self, db: Session, *, account_id: str) -> int:
        """Get the total number of issues for an account from non-deleted trackers."""
        count = (
            db.query(func.count(Issue.id))
            .join(Tracker, Issue.tracker_id == Tracker.id)
            .filter(
                Tracker.account_id == account_id,
                Tracker.is_active,
                ~Tracker.is_deleted,
            )
            .scalar()
        )
        return count or 0

    def get_for_tracker(
        self,
        db: Session,
        *,
        tracker_id: str,
        skip: int = 0,
        limit: int = 100,
        account_id: Optional[str] = None,
    ) -> List[Issue]:
        """Get issues for a tracker."""
        query = db.query(Issue).filter(Issue.tracker_id == tracker_id)
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query.order_by(Issue.created_at.desc()).offset(skip).limit(limit).all()

    def get_for_trackers(
        self,
        db: Session,
        *,
        tracker_ids: List[str],
        account_id: Optional[str] = None,
    ):
        """Get issues query for multiple trackers. Returns a query object for further filtering."""
        query = db.query(Issue).filter(Issue.tracker_id.in_(tracker_ids))
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query

    def get_by_external_id_or_key_in_trackers(
        self,
        db: Session,
        *,
        external_id: str,
        key: str,
        tracker_ids: List[str],
        project_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """Get issue by external ID or key across multiple trackers."""
        from sqlalchemy import or_

        query = db.query(Issue).filter(
            Issue.tracker_id.in_(tracker_ids),
            or_(
                Issue.external_id == external_id,
                Issue.key == key,
            ),
        )

        if project_id:
            query = query.filter(Issue.project_id == project_id)

        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)

        return query.first()

    def find_by_flexible_identifier(
        self,
        db: Session,
        *,
        identifier: str,
        tracker_ids: List[str],
        project_id: Optional[str] = None,
        alternative_keys: Optional[List[str]] = None,
        account_id: Optional[str] = None,
    ) -> Optional[Issue]:
        """
        Find issue by flexible identifier matching external_id, key, or id.

        Args:
            identifier: Main identifier to search for
            tracker_ids: List of tracker IDs to search within
            project_id: Optional project ID to filter by
            alternative_keys: Optional list of alternative key formats to try
            account_id: Optional account ID for authorization

        Returns:
            First matching issue or None
        """
        from sqlalchemy import or_

        # Build list of conditions to check
        conditions = [
            Issue.external_id == identifier,
            Issue.key == identifier,
        ]
        # Only add id condition for valid UUIDs to avoid PostgreSQL cast errors
        try:
            uuid_module.UUID(identifier)
            conditions.append(Issue.id == identifier)
        except (ValueError, TypeError):
            # Identifier is not a UUID; skip id equality to avoid PostgreSQL cast errors.
            pass
        if alternative_keys:
            for alt_key in alternative_keys:
                conditions.append(Issue.key == alt_key)

        query = db.query(Issue).filter(
            Issue.tracker_id.in_(tracker_ids), or_(*conditions)
        )

        if project_id:
            query = query.filter(Issue.project_id == project_id)

        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)

        return query.order_by(Issue.last_updated_external.desc()).first()

    def sync_from_external(
        self, db: Session, *, tracker_id: str, external_id: str
    ) -> Optional[Issue]:
        """Sync issue from external tracker by ID."""
        # Placeholder for logic to fetch issue details from external tracker
        # and update or create local issue
        return None

    def update(self, db: Session, *, db_obj: Issue, obj_in: Dict) -> Optional[Issue]:
        """Update issue and optionally sync to tracker."""
        values = dict(obj_in)
        # Closure dates are cleared or set only when the update states a
        # status. A partial update (for example a metadata-only webhook) never
        # clears or re-dates them; it may only back-fill a legacy closed row.
        self._apply_closure_dates(db_obj, values)
        if "meta_data" in values:
            # A webhook may have loaded this row before the writer committed
            # its receipt. Serialize metadata merges against the latest row.
            db.refresh(db_obj, attribute_names=["meta_data"], with_for_update=True)
            metadata = dict(values["meta_data"] or {})
            metadata.pop("preloop_triage", None)
            receipt = (db_obj.meta_data or {}).get("preloop_triage")
            if receipt is not None:
                metadata["preloop_triage"] = receipt
            values["meta_data"] = metadata
        retval = super().update(db, db_obj=db_obj, obj_in=values)
        issue_compliance_result.delete_by_issue_id(db, issue_id=db_obj.id)
        return retval

    @staticmethod
    def _apply_closure_dates(db_obj: Issue, values: Dict[str, Any]) -> None:
        """Set the closure date fields of an issue update.

        A reopen clears both dates. A first close keeps the provider's
        ``closed_at`` or records when the close was observed. A later edit of
        an already closed issue keeps its known dates; older rows without
        either date use their first known provider update as a proxy. An
        update without a status never clears or invents a close.

        Args:
            db_obj: The issue as currently stored.
            values: The update values; modified in place.
        """
        status = values.get("status")
        was_closed = str(getattr(db_obj, "status", "") or "").lower() in CLOSED_STATES
        if status is None:
            if not values.get("closed_at"):
                values.pop("closed_at", None)
            if not was_closed:
                return
        elif str(status).lower() not in CLOSED_STATES:
            values.update(closed_at=None, closed_observed_at=None)
            return
        elif not was_closed:
            if not values.get("closed_at"):
                values["closed_observed_at"] = values.get(
                    "last_updated_external"
                ) or datetime.now(timezone.utc).replace(tzinfo=None)
            return
        # Already closed: an update without a close date must not clear one.
        if not values.get("closed_at"):
            values.pop("closed_at", None)
            if not getattr(db_obj, "closed_at", None) and not getattr(
                db_obj, "closed_observed_at", None
            ):
                values["closed_observed_at"] = getattr(
                    db_obj, "last_updated_external", None
                ) or getattr(db_obj, "updated_at", None)

    def update_status(
        self, db: Session, *, id: str, status: str, sync_to_tracker: bool = True
    ) -> Optional[Issue]:
        """Update issue status and optionally sync to tracker."""
        issue = self.get(db, id=id)
        if issue:
            if status.lower() not in CLOSED_STATES:
                issue.closed_at = issue.closed_observed_at = None
            elif issue.status.lower() not in CLOSED_STATES:
                issue.closed_observed_at = datetime.now(timezone.utc).replace(
                    tzinfo=None
                )
            issue.status = status

            if sync_to_tracker and issue.external_id:
                # Placeholder for logic to sync status to external tracker
                pass

            db.add(issue)
            db.commit()
            db.refresh(issue)
        return issue

    def assign_parent(
        self, db: Session, *, issue_id: str, parent_id: str
    ) -> Optional[Issue]:
        """Assign a parent to an issue."""
        if issue_id == parent_id:
            return None  # An issue cannot be its own parent

        issue = self.get(db, id=issue_id)
        parent_issue = self.get(db, id=parent_id)

        if issue and parent_issue:
            issue.parent_id = parent_id
            db.add(issue)
            db.commit()
            db.refresh(issue)
            return issue
        return None

    def get_children(
        self, db: Session, *, issue_id: str, skip: int = 0, limit: int = 100
    ) -> List[Issue]:
        """Get child issues for a given issue."""
        return (
            db.query(self.model)
            .filter(self.model.parent_id == issue_id)
            .offset(skip)
            .limit(limit)
            .all()
        )

    def update_last_synced(self, db: Session, *, id: str) -> Optional[Issue]:
        """Update last_synced timestamp."""
        issue = self.get(db, id=id)
        if issue:
            issue.last_synced = datetime.now(timezone.utc)
            db.add(issue)
            db.commit()
            db.refresh(issue)
        return issue

    def get_with_full_hierarchy(
        self, db: Session, *, id: str, account_id: Optional[str] = None
    ) -> Optional[Issue]:
        """Get issue by ID with project, organization, and tracker eagerly loaded."""
        from sqlalchemy.orm import joinedload

        from ..models.organization import Organization

        query = (
            db.query(Issue)
            .options(
                joinedload(Issue.project)
                .joinedload(Project.organization)
                .joinedload(Organization.tracker)
            )
            .filter(Issue.id == id)
        )
        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)
        return query.first()

    def get_for_project_with_embeddings(
        self,
        db: Session,
        *,
        project_id: str,
        status: Optional[str] = None,
        limit: int = 100,
        account_id: Optional[str] = None,
    ) -> List[Issue]:
        """Get issues for a project with embeddings eagerly loaded."""
        from sqlalchemy.orm import selectinload

        query = (
            db.query(Issue)
            .options(selectinload(Issue.embeddings))
            .filter(Issue.project_id == project_id)
        )

        if status and status != "all":
            query = query.filter(Issue.status == status)

        if account_id:
            query = query.join(Tracker).filter(Tracker.account_id == account_id)

        return query.limit(limit).all()


def work_issues(db: Session, account_id: Any) -> Query:
    """Bind each issue to both its own tracker and its visible project."""
    return (
        visible_projects(db, account_id)
        .with_entities(Issue)
        .join(
            Issue, and_(Issue.project_id == Project.id, Issue.tracker_id == Tracker.id)
        )
        .filter(Issue.status != "removed")
    )


def visible_issue(
    db: Session, account_id: Any, issue_id: Any, tracker_id: Any = None
) -> Issue | None:
    """Refresh the current issue through its authorized tracker and project."""
    query = work_issues(db, account_id).filter(Issue.id == issue_id)
    if tracker_id:
        query = query.filter(Issue.tracker_id == tracker_id)
    return query.populate_existing().first()


def visible_check_scope(
    db: Session, account_id: Any, ids: list[uuid_module.UUID]
) -> bool:
    """Check that every requested issue is visible in the same project."""
    rows = (
        work_issues(db, account_id)
        .filter(Issue.id.in_(ids))
        .with_entities(Issue.project_id)
        .all()
    )
    return len(rows) == len(set(ids)) and len({row.project_id for row in rows}) == 1


def similar_candidates(query: Query, threshold: float) -> Any:
    """Combine stored pairs and nearby embeddings without running a model.

    Compare only within the chosen projects. Keep five neighbors per source,
    normalizing the two possible directions before paginating the result.
    """
    rel, embedding = models.IssueDuplicate, models.IssueEmbedding
    a, b = aliased(embedding), aliased(embedding)
    target = aliased(Issue)
    distance = b.embedding.cosine_distance(a.embedding)
    neighbors = (
        select(b.issue_id.label("id"))
        .join(target, b.issue_id == target.id)
        .where(
            target.id != Issue.id,
            target.project_id == Issue.project_id,
            target.tracker_id == Issue.tracker_id,
            b.embedding_model_id == a.embedding_model_id,
            b.comment_id.is_(None),
            distance <= 1 - threshold,
        )
        .order_by(distance, b.issue_id)
        .limit(5)
        .correlate(a, Issue)
        .lateral()
    )
    candidates = (
        query.join(a, a.issue_id == Issue.id)
        .join(models.EmbeddingModel, models.EmbeddingModel.id == a.embedding_model_id)
        .filter(a.comment_id.is_(None), models.EmbeddingModel.is_active)
        .join(neighbors, neighbors.c.id != Issue.id)
        .with_entities(
            func.least(Issue.id, neighbors.c.id).label("first_id"),
            func.greatest(Issue.id, neighbors.c.id).label("second_id"),
        )
    )
    saved = query.join(rel, rel.issue1_id == Issue.id).with_entities(
        func.least(rel.issue1_id, rel.issue2_id),
        func.greatest(rel.issue1_id, rel.issue2_id),
    )
    return candidates.union(saved).subquery()


def issue_work(
    db: Session,
    account_id: Any,
    *,
    kind: str,
    tracker_id: Any,
    project_id: str,
    search: str,
    state: str,
    prompt: str,
    score: float,
    count: bool,
    cursor: int,
    limit: int,
    sort: str,
    resolution: str = "unresolved",
) -> dict[str, Any]:
    """Page stored evidence only, without invoking a model for a read."""
    query = work_issues(db, account_id)
    if tracker_id:
        query = query.filter(Tracker.id == tracker_id)
    if project_id:
        prefixes = [key for key in project_id.split(",") if len(key) >= 8]
        query = query.filter(
            or_(*[cast(Project.id, String).startswith(key) for key in prefixes])
            if prefixes
            else False
        )
    other = aliased(Issue)
    fields = [
        Issue.id.label("issue_id"),
        Issue.title,
        Issue.key,
        Issue.status,
        Issue.project_id,
        Issue.tracker_id,
        Issue.updated_at,
        func.coalesce(Project.slug, Project.name).label("project"),
    ]
    stable = Issue.id
    if kind in {"similar", "dependencies"}:
        duplicate = kind == "similar"
        rel = models.IssueDuplicate if duplicate else models.IssueRelationship
        if duplicate and project_id and resolution != "resolved":
            candidates = similar_candidates(query, score or 0.5)
            source, target = candidates.c.first_id, candidates.c.second_id
            query = query.join(candidates, source == Issue.id).outerjoin(
                rel,
                or_(
                    and_(rel.issue1_id == source, rel.issue2_id == target),
                    and_(rel.issue2_id == source, rel.issue1_id == target),
                ),
            )
            stable = func.coalesce(
                cast(rel.id, String), func.concat(source, "/", target)
            )
        else:
            source, target = (
                (rel.issue1_id, rel.issue2_id) if duplicate else blocker_edges()
            )
            stable = rel.id
            query = query.join(rel, source == Issue.id)
        query = query.join(
            other,
            and_(
                other.id == target,
                other.tracker_id == Tracker.id,
                other.project_id == Issue.project_id,
                other.id != Issue.id,
            ),
        )
        fields.extend(
            [
                other.id.label("other_id"),
                other.title.label("other_title"),
                other.key.label("other_key"),
                other.updated_at.label("other_updated_at"),
                rel.reason,
            ]
        )
        if duplicate:
            fields.extend([rel.resolution, rel.id.label("pair_id")])
            if resolution == "unresolved":
                query = query.filter(rel.resolution.is_(None))
            elif resolution == "resolved":
                query = query.filter(rel.resolution.is_not(None))
            a, b = aliased(models.IssueEmbedding), aliased(models.IssueEmbedding)
            similarity = (
                select(1 - a.embedding.cosine_distance(b.embedding))
                .select_from(a)
                .join(b, b.embedding_model_id == a.embedding_model_id)
                .where(
                    a.issue_id == Issue.id,
                    b.issue_id == other.id,
                    a.comment_id.is_(None),
                    b.comment_id.is_(None),
                )
                .order_by(a.updated_at.desc(), b.updated_at.desc())
                .limit(1)
                .correlate(Issue, other)
                .scalar_subquery()
            )
            fields.extend([rel.decision, rel.suggestion, similarity.label("score")])
        else:
            query = query.filter(
                rel.type.in_(["depends_on", "blocks", "is blocked by", "blocked_by"])
            )
            fields.extend(
                [
                    rel.confidence_score.label("score"),
                    (rel.is_committed | rel.comes_from_tracker).label("confirmed"),
                ]
            )
    elif kind == "compliance":
        verdict = models.IssueComplianceResult
        latest = (
            select(verdict.id)
            .where(
                verdict.issue_id == Issue.id,
                verdict.prompt_id == prompt,
                verdict.created_at >= Issue.updated_at,
            )
            .order_by(verdict.created_at.desc(), verdict.id)
            .limit(1)
            .correlate(Issue)
        )
        query = query.outerjoin(verdict, verdict.id == latest.scalar_subquery())
        fields.extend(
            [
                verdict.compliance_factor.label("score"),
                verdict.reason,
                verdict.suggestion,
                verdict.created_at.label("checked_at"),
            ]
        )
    total = query
    if score and kind == "similar":
        query = query.filter(similarity >= score)
    if state and state != "all":
        if state in {"opened", "open"}:
            query = query.filter(func.lower(Issue.status).in_(["open", "opened"]))
        else:
            query = query.filter(func.lower(Issue.status) == state.lower())
    if search:
        columns = [Issue.title, Issue.key, Issue.description, Issue.external_id]
        if kind in {"similar", "dependencies"}:
            columns += [other.key, other.title]
        query = query.filter(
            or_(*(col.icontains(search, autoescape=True) for col in columns))
        )
    orders = {"name": Issue.title, "state": Issue.status, "updated": Issue.updated_at}
    return work_page(
        query.with_entities(stable.label("id"), *fields),
        total=total,
        count=count,
        cursor=cursor,
        limit=limit,
        order=orders.get(sort.lstrip("-"), Issue.updated_at),
        stable=stable,
        descending=sort.startswith("-"),
    )


def blocker_edges() -> tuple[Any, Any]:
    """Normalize provider spellings to the scan's source-blocks-target direction."""
    rel = models.IssueRelationship
    inverse = rel.type.in_(["is blocked by", "blocked_by"])
    return (
        case((inverse, rel.target_issue_id), else_=rel.source_issue_id),
        case((inverse, rel.source_issue_id), else_=rel.target_issue_id),
    )


def dependency_cycle(db: Session, source: Issue, target: Issue) -> bool:
    """Follow confirmed blockers, including the inverse spelling of blocks."""
    rel = models.IssueRelationship
    a, b = blocker_edges()
    edges = (
        select(a.label("source"), b.label("target"))
        .join_from(rel, Issue, Issue.id == a)
        .where(
            Issue.project_id == source.project_id,
            rel.type.in_(["depends_on", "is blocked by", "blocked_by", "blocks"]),
            rel.is_committed | rel.comes_from_tracker,
        )
        .cte()
    )
    reachable = (
        select(edges.c.target).where(edges.c.source == target.id).cte(recursive=True)
    )
    reachable = reachable.union(
        select(edges.c.target).join(reachable, edges.c.source == reachable.c.target)
    )
    return bool(db.scalar(select(exists().where(reachable.c.target == source.id))))


def verified_dependency(db: Session, link: models.IssueRelationship) -> None:
    """Mark exactly the relationship that was confirmed by the tracker."""
    link.is_committed = True
    db.commit()


def issue_text_unchanged(
    db: Session, issue: Issue, checked: tuple[str, str | None]
) -> bool:
    """Discard a late model response when the input changed during scoring."""
    db.refresh(issue, attribute_names=["title", "description"], with_for_update=True)
    return (issue.title, issue.description) == checked


def lock_project_links(db: Session, project_id: uuid_module.UUID) -> None:
    """Serialize checks and writes to one project's dependency graph."""
    db.query(Project.id).filter(Project.id == project_id).with_for_update().one()

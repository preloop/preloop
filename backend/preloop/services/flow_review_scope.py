"""Resolve operator grants against current project and account visibility."""

from typing import cast
from uuid import UUID

from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from preloop.api.common import project_scope_denial
from preloop.models import models
from preloop.models.crud import crud_flow, crud_project
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.schemas.flow_change import ReviewGrant


def project_visible(db: Session, account_id: UUID, project_id: UUID) -> bool:
    """Apply the same tracker exclusions as current-definition inspection."""
    project = crud_project.get(db, id=project_id, account_id=str(account_id))
    if not project or not project.is_active or not project.organization.is_active:
        return False
    tracker = project.organization.tracker
    return bool(
        tracker.is_active
        and not tracker.is_deleted
        and not project_scope_denial(db, tracker, project.organization, project)
    )


def review_scope(
    db: Session, caller: models.Flow, project_id: UUID | None
) -> tuple[UUID | None, list[UUID] | None]:
    """An omitted grant retains exact single-project behavior."""
    grant = ReviewGrant.model_validate(caller.review_grant or {})
    if grant.mode == "project":
        projects = cast(list[str], caller.trigger_project_ids or [])
        bound = grant.project_id or (
            UUID(str(projects[0])) if len(projects) == 1 else None
        )
        if not bound or (project_id and project_id != bound):
            raise ToolError("Project unavailable to this execution")
        project_id = bound
    if project_id and not project_visible(
        db, cast(UUID, caller.account_id), project_id
    ):
        raise ToolError("Project unavailable to this execution")
    return project_id, grant.flow_ids if grant.mode == "flows" else None


def visible_targets(
    db: Session,
    user: models.User,
    caller: models.Flow,
    *,
    project_id: UUID | None,
    flow_id: UUID | None,
    only_ids: set[UUID] | None = None,
    after: UUID | None = None,
    limit: int = 1,
    lock: bool = False,
) -> tuple[list[models.Flow], UUID | None, UUID | None]:
    """Advance over hidden records within a fixed query budget."""
    project, ids = review_scope(db, caller, project_id)
    grant = ReviewGrant.model_validate(caller.review_grant or {})
    broad = grant.mode != "flows"
    if only_ids is not None:
        ids = list(only_ids if ids is None else only_ids.intersection(ids))
    visible: list[models.Flow] = []
    # Bound visibility scans even for an account full of hidden resources.
    for _ in range(4):
        rows = crud_flow.review_targets(
            db,
            account_id=user.account_id,
            project_id=project,
            ids=ids,
            flow_id=flow_id,
            after=after,
            limit=limit + 1,
            lock=lock,
            exclude_ids=grant.exclude_flow_ids if broad else None,
            enabled_only=broad and not grant.include_disabled,
        )
        page = filter_viewable(db, user, VISIBLE_FLOW, rows)
        if project is None:
            page = [
                flow
                for flow in page
                if all(
                    project_visible(db, user.account_id, UUID(str(pid)))
                    for pid in flow.trigger_project_ids or []
                )
            ]
        visible.extend(page)
        if len(visible) > limit:
            return visible[:limit], project, visible[limit - 1].id
        if len(rows) <= limit:
            return visible, project, None
        after = rows[-1].id
    return visible, project, after

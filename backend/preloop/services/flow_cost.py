"""Price coverage and verified delivery for one visible flow."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import review_scope
from preloop.models.crud.tracker import visible_project
from preloop.services.review_checks import event_identity, repository_name

from preloop.services import pull_request_cost
from preloop.schemas.pull_request_cost import Window


def review_cost(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    tracker: models.Tracker | None,
    can_view_projects: bool,
    days: int,
    reviewer: bool = True,
    timezone: str | None = None,
) -> dict[str, Any]:
    """Divide all metered attempts by distinct verified pull requests in range.

    Args:
        db: Request session.
        account_id: Authorized account.
        flow_id: Visible flow after owner and cost checks.
        tracker: Account-scoped event source, if any.
        can_view_projects: Whether project names may be disclosed.
        reviewer: Whether posting a review is required.
        days: Rolling window ending now.
        timezone: Validated IANA zone; when given, the result adds ``daily``
            rows grouped by local date and the exact ``since`` and ``until``.

    Returns:
        Coverage and first and latest matching receipts. An incomplete price
        or publication history cannot establish an exact cost per review.
    """
    until = datetime.utcnow()
    since = until - timedelta(days=days)
    window = Window(since.replace(tzinfo=UTC), until.replace(tzinfo=UTC))
    verified: set[UUID] = set()
    first: tuple[models.ReviewPublicationReceipt, UUID | None] | None = None
    latest = None
    if reviewer:
        kind = (
            str(getattr(tracker.tracker_type, "value", tracker.tracker_type)).lower()
            if tracker
            else None
        )
        candidates = review_scope.cost_publications(
            db,
            account_id=account_id,
            flow_id=flow_id,
            tracker_id=tracker.id if tracker else None,
            provider="bitbucket" if kind == "bitbucket_dc" else kind,
            since=since,
            until=until,
        )
        for receipt, event, project in candidates:
            try:
                target = event_identity(event)
            except (AttributeError, TypeError, ValueError):
                # Malformed historical inputs cannot prove a delivery.
                continue
            source = str(event.get("source") or "").lower()
            expected = kind or receipt.provider.lower()
            if expected == "bitbucket" and source == "bitbucket_dc" and kind is None:
                expected = source
            if (
                source != expected
                # CI and API starts name no project, only the pull request.
                or (project and receipt.repository != repository_name(project))
                or target["repository"] != receipt.repository
                or not target["number"].isdigit()
                or target["number"] != receipt.pull_request
                or not target["head"]
                or (receipt.head_sha and receipt.head_sha.lower() != target["head"])
            ):
                continue
            verified.add(receipt.execution_id)
            latest = (receipt, project.id if project else None)
            if first is None:
                first = latest

    # Only the two linked cases need repository display permissions. Keep
    # authorized history even if the tracker no longer includes a project.
    visible: dict[UUID, bool] = {}

    def link(
        ref: tuple[models.ReviewPublicationReceipt, UUID | None] | None,
    ) -> dict[str, Any] | None:
        if ref is None:
            return None
        row, project_id = ref
        if project_id is None or tracker is None:
            # Without a project there is no visibility rule to pass.
            return {
                "execution_id": str(row.execution_id),
                "repository": None,
                "pull_request": None,
                "created_at": row.created_at.isoformat(),
            }
        if project_id not in visible:
            visible[project_id] = (
                can_view_projects
                and visible_project(db, account_id, tracker.id, project_id) is not None
            )
        return {
            "execution_id": str(row.execution_id),
            "repository": row.repository if visible[project_id] else None,
            "pull_request": row.pull_request if visible[project_id] else None,
            "created_at": row.created_at.isoformat(),
        }

    totals = pull_request_cost.flow_summary(
        db,
        account_id,
        flow_id,
        window,
        verified=verified,
        reviewer=reviewer,
        timezone=timezone,
    )
    if timezone:
        totals.update(
            timezone=timezone,
            since=since.isoformat() + "Z",
            until=until.isoformat() + "Z",
        )
    return dict(
        **totals, days=days, first_posted=link(first), latest_posted=link(latest)
    )

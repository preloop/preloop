"""Price coverage and verified delivery for one visible flow."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import review_scope
from preloop.models.crud.tracker import visible_project
from preloop.services.review_checks import event_identity, repository_name

MAX_PUBLICATIONS = 5000


def review_cost(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    tracker: models.Tracker | None,
    can_view_projects: bool,
    days: int,
    timezone: str | None = None,
) -> dict[str, Any]:
    """Divide all metered attempts by distinct verified pull requests in range.

    Args:
        db: Request session.
        account_id: Authorized account.
        flow_id: Visible flow after owner and cost checks.
        tracker: Account-scoped event source, if any.
        can_view_projects: Whether project names may be disclosed.
        days: Rolling window ending now.
        timezone: Validated IANA zone; when given, the result adds ``daily``
            rows grouped by local date and the exact ``since`` and ``until``.

    Returns:
        Coverage and first and latest matching receipts. An incomplete price
        or publication history cannot establish an exact cost per review.
    """
    until = datetime.utcnow()
    since = until - timedelta(days=days)
    totals = review_scope.attempt_cost(
        db, account_id=account_id, flow_id=flow_id, since=since, until=until
    )
    seen: set[tuple[str, str]] = set()
    first: tuple[models.ReviewPublicationReceipt, UUID] | None = None
    latest = None
    truncated = False
    if tracker and totals["attempts"]:
        kind = str(getattr(tracker.tracker_type, "value", tracker.tracker_type)).lower()
        candidates = review_scope.cost_publications(
            db,
            account_id=account_id,
            flow_id=flow_id,
            tracker_id=tracker.id,
            provider="bitbucket" if kind == "bitbucket_dc" else kind,
            since=since,
            until=until,
            limit=MAX_PUBLICATIONS + 1,
        )
        for index, (receipt, event, project) in enumerate(candidates):
            if index == MAX_PUBLICATIONS:
                truncated = True
                break
            try:
                target = event_identity(event)
            except (AttributeError, TypeError, ValueError):
                # Malformed historical inputs cannot prove a delivery.
                continue
            if (
                str(event.get("source")).lower() != kind
                or receipt.repository != repository_name(project)
                or target["repository"] != receipt.repository
                or not target["number"].isdigit()
                or target["number"] != receipt.pull_request
                or not target["head"]
                or (receipt.head_sha and receipt.head_sha.lower() != target["head"])
            ):
                continue
            seen.add((receipt.repository, receipt.pull_request))
            latest = (receipt, project.id)
            if first is None:
                first = latest

    # Only the two linked cases need repository display permissions. Keep
    # authorized history even if the tracker no longer includes a project.
    visible: dict[UUID, bool] = {}

    def link(
        ref: tuple[models.ReviewPublicationReceipt, UUID] | None,
    ) -> dict[str, Any] | None:
        if ref is None or tracker is None:
            return None
        row, project_id = ref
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

    daily = (
        review_scope.daily_attempt_cost(
            db,
            account_id=account_id,
            flow_id=flow_id,
            since=since,
            until=until,
            timezone=timezone,
        )
        if timezone and totals["attempts"]
        else []
    )
    complete = not (totals["unpriced_cases"] or totals["unmetered_cases"] or truncated)
    extra: dict[str, Any] = (
        {
            "timezone": timezone,
            "since": since.isoformat() + "Z",
            "until": until.isoformat() + "Z",
            "daily": daily,
        }
        if timezone
        else {}
    )
    return {
        **extra,
        "days": days,
        **totals,
        "posted": len(seen),
        "first_posted": link(first),
        "latest_posted": None if truncated else link(latest),
        "posts_truncated": truncated,
        "complete": complete,
        "per_review": (
            totals["cost"] / len(seen)
            if complete and seen and totals["cost"] is not None
            else None
        ),
    }

"""Delivery Report runs for the console (collection and report page)."""

from __future__ import annotations

import asyncio
import math
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Optional, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_or_404
from preloop.api.endpoints.compliance_check import console_reader, page
from preloop.models import models
from preloop.models.crud import crud_delivery_report_policy as policy
from preloop.models.crud import crud_flow_execution
from preloop.models.crud import delivery_schedule as ledger
from preloop.models.db.session import get_db_session
from preloop.schemas.delivery_report import (
    DeliveryReportAttention,
    DeliveryReportDetail,
    DeliveryReportList,
)
from preloop.services import delivery_report_actions, delivery_report_views, velocity
from preloop.services.delivery_report_actions import (
    ActionContext,
    ReportActionError,
)
from preloop.services.delivery_schedule import ScheduleDraft, permitted, review_schedule
from preloop.services.execution_visibility import (
    without_report_usage,
    without_result_usage,
)
from preloop.services.flow_pr_binding import normalize_pr_url
from preloop.services.member_scope import ensure_execution_visible, own_work_user_id
from preloop.utils.email import email_is_configured
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter(prefix="/delivery-reports", tags=["Delivery Reports"])


@router.get("", response_model=DeliveryReportList)
@require_permission("view_flows")
def list_delivery_reports(
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    since: Optional[datetime] = Query(
        None, description="Runs that started at or after this time."
    ),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> DeliveryReportList:
    """Runs of the account's Delivery Report flows that stored a report."""
    account = get_account_or_404(db, current_user)
    rows, total = crud_flow_execution.list_delivery_reports(
        db, account_id=str(account.id), skip=offset, limit=limit, since=since
    )
    items = [delivery_report_views.report_row(row) for row in rows]
    if not permitted(db, current_user, "view_cost"):
        for item in items:
            item.cost_usd = None
            item.cost_withheld = True
    return DeliveryReportList(
        items=items,
        total=total,
        failing_flows=delivery_report_views.failing_report_flows(
            db, account_id=str(account.id)
        ),
    )


@router.get("/attention", response_model=list[DeliveryReportAttention])
@require_permission("view_flows")
def delivery_report_attention(
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> list[DeliveryReportAttention]:
    """Pending decisions from up to 100 runs for standalone API clients."""
    account = get_account_or_404(db, current_user)
    return delivery_report_views.list_report_attention(db, account_id=account.id)


class ReportFilter(BaseModel):
    """Server filters shared by the independent week and count calls."""

    since: datetime | None = None
    until: datetime | None = None
    q: str = ""
    project: str = ""
    state: str = ""


def report_reader(
    user: models.User = Depends(console_reader), db: Session = Depends(get_db_session)
) -> models.User:
    """Hold report permission even on counts and warm reads."""
    if not permitted(db, user, "view_flows"):
        raise HTTPException(403, "An admin can grant the required access.")
    return user


class PersonGrouping(BaseModel):
    """Owner consent to show weekly work grouped by the current assignee."""

    enabled: bool


@router.put("/velocity/people")
def set_person_grouping(
    body: PersonGrouping,
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Change this account's opt-in. Core members do not implicitly own it."""
    from preloop.models.crud import crud_account
    from preloop.models.crud.policy_proposal import is_owner

    account = get_account_or_404(db, user)
    if not is_owner(db, account, user):
        raise HTTPException(403, "Account owner required.")
    crud_account.update(db, db_obj=account, obj_in={"velocity_by_person": body.enabled})
    return {"enabled": body.enabled}


@router.get("/velocity")
def weekly_velocity(
    group: velocity.Grouping = "codebase",
    section: velocity.Section = "all",
    week_end: date | None = None,
    repository: str | None = Query(None, max_length=512),
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Read two completed UTC weeks within the caller's current tracker scope."""
    from preloop.models.crud.policy_proposal import is_owner
    from preloop.models.crud.velocity import people_enabled
    from preloop.tools.utils import run_async

    account = get_account_or_404(db, user)
    if own_work_user_id(db, user) is not None or not all(
        permitted(db, user, action) for action in ("view_projects", "view_issues")
    ):
        raise HTTPException(403, "Account report and issue access required.")
    if group == "person" and not account.velocity_by_person:
        raise HTTPException(403, "Person grouping is off.")
    today = datetime.now(UTC).date()
    latest = today - timedelta(days=today.weekday())
    stop = week_end or latest
    if stop.weekday() or stop > latest or stop < latest - timedelta(weeks=12):
        raise HTTPException(422, "Choose a Monday within the past twelve weeks.")
    end = datetime.combine(stop, datetime.min.time(), UTC)
    owner = is_owner(db, account, user)
    data = run_async(
        velocity.collect(db, user, end, group, repository, section=section)
    )
    enabled = people_enabled(db, user.account_id)
    if group == "person" and not enabled:
        raise HTTPException(403, "Person grouping is off.")
    return {**data, "owner": owner, "people": enabled, "end": stop.isoformat()}


@router.get("/schedules")
def schedule_status(
    search: str = "",
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Only show the owner failures for other recipients."""
    edit = permitted(db, user, "edit_flows")
    schedules = ledger.schedules(db, user.account_id)
    receipts = ledger.latest_receipts(db, user.account_id, user.id)
    successes = ledger.last_successes(db, user.account_id, user.id)
    projects = (
        policy.code_repositories(db, account_id=user.account_id)
        if permitted(db, user, "view_projects")
        else []
    )
    people = (
        ledger.members(db, user.account_id, search=search)
        if edit and permitted(db, user, "view_users")
        else [user]
    )
    everyone = own_work_user_id(db, user) is None
    own = ledger.flow_schedule(db, user.account_id) if everyone else None
    mine = [
        s
        for s in schedules
        if s.owner_id == user.id or str(user.id) in s.settings["recipients"]
    ]
    return {
        "self": user.id,
        "email": email_is_configured(),
        "projects": [p[0] for p in projects],
        "members": [{"id": p.id, "name": member_name(p)} for p in people],
        "schedules": [
            {
                "id": s.id,
                "revision": s.revision,
                "project_id": s.project_id,
                "next_at": s.next_at,
                "last_success": successes.get(s.id),
                **{
                    k: v
                    for k, v in s.settings.items()
                    if k != "recipients" or s.owner_id == user.id
                },
            }
            for s in mine
        ],
        # Schedules this reader is not part of, without whose they are.
        "others": everyone and len(schedules) > len(mine),
        "flow": {"id": own.id, "name": own.name} if own else None,
        "receipts": [
            {
                "id": r.id,
                "schedule_id": r.schedule_id,
                "status": r.status,
                "email": r.email,
                "at": r.due_at,
                "execution_id": r.execution_id,
                "recipient": r.recipient_id,
            }
            for r in receipts
        ],
        "failing": delivery_report_views.failing_report_flows(
            db, account_id=str(user.account_id)
        )
        if everyone
        else [],
    }


@router.post("/schedules")
@require_permission("edit_flows")
def schedule_report(
    body: ScheduleDraft,
    current_user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview first. Re-evaluate the exact scope at confirmation and on each tick."""
    if not ledger.report_flow(db, current_user.account_id):
        raise HTTPException(422, "Connect a project with a delivery report flow first.")
    return review_schedule(db, current_user, body, datetime.now(UTC))


@router.post("/page")
def week_page(
    body: ReportFilter,
    cursor: UUID | None = None,
    limit: int = Query(50, ge=1, le=50),
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return one week window with no spend fields for a non-cost reader."""
    filters = body.model_dump(exclude_defaults=True)
    filters["owner"] = own_work_user_id(db, user)
    rows = ledger.reports(db, user.account_id, filters, cursor, limit + 1)
    cost = permitted(db, user, "view_cost")
    items = []
    delivered = ledger.delivered_runs(
        db, user.account_id, [cast(UUID, r.id) for r in rows[:limit]]
    )
    for run in rows[:limit]:
        row = delivery_report_views.report_row(run).model_dump(by_alias=True)
        report: dict[str, Any] = run.result if isinstance(run.result, dict) else {}
        distribution = report.get("distribution")
        row["delivered"] = run.id in delivered or (
            isinstance(distribution, dict) and distribution.get("status") == "sent"
        )
        row["cost_withheld"] = not cost
        if not cost:
            row.pop("cost_usd", None)
        elif isinstance(report.get("pull_request_cost"), dict) and (
            metric := report["pull_request_cost"].get("per_pull_request")
        ):
            row["cost"] = {
                k: metric.get(k) for k in ("counted", "of", "shown", "subtotal")
            }
            row["cost"]["per_pull_request"] = metric.get("mean")
            row["cost"]["sessions"] = report["pull_request_cost"].get("sessions")
            row["cost_per_pr"] = metric.get("mean")
        else:
            shipped = report.get("shipped") or []
            prices = [
                float(c["cost_usd"])
                for c in shipped
                if isinstance(c, dict)
                and isinstance(c.get("cost_usd"), (float, int))
                and not isinstance(c["cost_usd"], bool)
                and math.isfinite(c["cost_usd"])
            ]
            if prices and len(prices) == len(shipped):
                row["cost_per_pr"] = sum(prices) / len(prices)
        if not row["projects"] and report.get("project"):
            row["projects"] = [run.result["project"]]
        items.append(row)
    return {
        "cost_withheld": not cost,
        "items": items,
        "nextCursor": str(rows[limit - 1].id) if len(rows) > limit else None,
    }


@router.post("/count")
def week_count(
    body: ReportFilter,
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, int]:
    """Count weeks independently, without loading rows."""
    filters = body.model_dump(exclude_defaults=True)
    filters["owner"] = own_work_user_id(db, user)
    return ledger.report_counts(db, user.account_id, filters)


def _execution(
    db: Session, user: models.User, execution_id: UUID
) -> models.FlowExecution:
    """Scope every report operation to a report flow in this account."""
    ensure_execution_visible(db, user, execution_id)
    run = crud_flow_execution.get_delivery_report(
        db, execution_id=execution_id, account_id=str(user.account_id)
    )
    if not run:
        raise HTTPException(404, "Delivery report not found")
    return run


class WorkFilter(BaseModel):
    """One bounded slice of the existing run document."""

    section: Literal[
        "shipped",
        "closed_issues",
        "open_past_window",
        "open_questions",
        "follow_ups",
        "reopen_requests",
    ] = "shipped"
    q: str = ""
    anchor: str = ""


def _matches_anchor(item: dict[str, Any], anchor: str) -> bool:
    """Map old project and area fragments to a server-side work filter."""
    project = item.get("project") or ""
    if anchor.startswith("area-"):
        name = f"{project}-{item.get('area') or ''}"
        prefix = "area"
    else:
        name, prefix = project, "project"
    slug = re.sub("[^a-z0-9]+", "-", name.lower()).strip("-")
    return f"{prefix}-{slug or 'none'}" == anchor


def _work(report: dict[str, Any], body: WorkFilter) -> list[dict[str, Any]]:
    """Retain original proposal indexes even when filtered."""
    return [
        {**item, "id": str(index)}
        for index, item in enumerate(report.get(body.section) or [])
        if isinstance(item, dict)
        and (not body.anchor or _matches_anchor(item, body.anchor))
        and any(
            body.q.casefold() in str(item.get(k, "")).casefold()
            for k in ("ref", "title", "question", "project")
        )
    ]


@router.post("/{execution_id}/work/count")
def work_count(
    execution_id: UUID,
    body: WorkFilter,
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, int]:
    """Count the selected section of the stored report."""
    report = delivery_report_views.report_document(_execution(db, user, execution_id))
    total = len(report.get(body.section) or [])
    return {
        "total": total,
        "matched": len(_work(report, body)) if body.q or body.anchor else total,
    }


@router.post("/{execution_id}/work/page")
def work_page(
    execution_id: UUID,
    body: WorkFilter,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=50),
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return only visible work and the runs behind its cost."""
    report = delivery_report_views.report_document(_execution(db, user, execution_id))
    result = page(_work(report, body), cursor, limit)
    items = result["items"]
    result["cost_withheld"] = not permitted(db, user, "view_cost")
    if body.section == "shipped" and not permitted(db, user, "view_projects"):
        result["items"] = [{"id": item["id"]} for item in items]
        return result
    if result["cost_withheld"]:
        result["items"] = without_report_usage(items)
    elif body.section == "shipped":
        owner = own_work_user_id(db, user)
        snapshot = report.get("pull_request_cost")
        if isinstance(snapshot, dict) and owner is None:
            costs_by_key = {
                r["key"]: r
                for r in snapshot.get("rows", [])
                if isinstance(r, dict) and r.get("key")
            }
            for item in items:
                item.pop("cost_usd", None)
                if match := costs_by_key.get(normalize_pr_url(item.get("url"))):
                    item.update(
                        cost_usd=match["amount"],
                        parts=match["parts"],
                        cost_status=match["status"],
                        unpriced=match.get("unpriced_requests", 0),
                        sessions=snapshot.get("sessions"),
                    )
        if owner is not None:
            for item in items:
                item.pop("cost_usd", None)
                item.pop("runs", None)
        window = report.get("window") or {}
        start = delivery_report_views._parse_time(window.get("from"))
        end = delivery_report_views._parse_time(window.get("to"))
        keys = [normalize_pr_url(i.get("url")) for i in items if i.get("url")]
        if keys and start and end:
            costs = ledger.contributions(db, user.account_id, keys, start, end, owner)
            for item in items:
                runs = costs.get(normalize_pr_url(item.get("url")), [])
                if runs:
                    item["runs"] = runs
                    if isinstance(snapshot, dict) and owner is None:
                        # Keep the week's case links beside the frozen lifetime parts.
                        continue
                    item["unpriced"] = sum(r["unpriced"] for r in runs)
                    prices = [r["cost_usd"] for r in runs if r["cost_usd"] is not None]
                    item["cost_usd"] = sum(prices) if prices else None
    return result


@router.get("/{execution_id}/summary")
def week_summary(
    execution_id: UUID,
    user: models.User = Depends(report_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return header facts without unbounded work collections."""
    run = _execution(db, user, execution_id)
    detail = delivery_report_views.report_detail(
        db, account_id=user.account_id, execution=run
    )
    data = detail.model_dump(by_alias=True)
    data["report"] = {
        k: v
        for k, v in detail.report.items()
        if k
        in (
            "status",
            "reason",
            "window",
            "summary",
            "reviewer_week",
            "velocity_path",
            "spend",
            "proposal_actions",
            "delta",
        )
    }
    if permitted(db, user, "view_cost") and isinstance(
        detail.report.get("pull_request_cost"), dict
    ):
        data["report"]["pull_request_cost"] = {
            k: v
            for k, v in detail.report["pull_request_cost"].items()
            if k
            in (
                "per_pull_request",
                "covered",
                "sessions",
                "backfilling",
                "counted_since",
            )
        }
    data["sections"] = {
        key: len(detail.report.get(key) or [])
        for key in (
            "shipped",
            "closed_issues",
            "open_past_window",
            "open_questions",
            "follow_ups",
            "reopen_requests",
        )
    }
    if run.status in {"FAILED", "TIMEOUT", "TIMED_OUT"} and not data["rerun_projects"]:
        from preloop.services.delivery_report import report_project_errors

        names = [p[0] for p in policy.code_repositories(db, account_id=user.account_id)]
        errors = report_project_errors(db, account_id=user.account_id, projects=names)
        data["rerun_projects"] = [name for name in names if name not in errors]
    if not data["projects"] and detail.report.get("project"):
        data["projects"] = [detail.report["project"]]
        data["rerun_projects"] = delivery_report_views.rerun_projects(
            db,
            account_id=user.account_id,
            report={"shipped": [{"project": detail.report["project"]}]},
        )
    if not permitted(db, user, "view_cost"):
        data = without_report_usage(data)
        data["cost_withheld"] = True
    return data


@router.get("/{execution_id}", response_model=DeliveryReportDetail)
@require_permission("view_flows")
def get_delivery_report(
    execution_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> DeliveryReportDetail:
    """One run's full report, with reopen requests that went stale marked."""
    account = get_account_or_404(db, current_user)
    execution = crud_flow_execution.get_delivery_report(
        db, execution_id=execution_id, account_id=str(account.id)
    )
    if execution is None or (
        not isinstance(execution.result, dict)
        and execution.status not in {"FAILED", "TIMEOUT", "TIMED_OUT"}
    ):
        raise HTTPException(status_code=404, detail="Delivery report not found")
    detail = delivery_report_views.report_detail(
        db, account_id=account.id, execution=execution
    )
    if not permitted(db, current_user, "view_cost"):
        detail.cost_usd = None
        detail.cost_withheld = True
        detail.report = without_result_usage(detail.report, delivery_report=True)
    if (
        not permitted(db, current_user, "view_projects")
        or own_work_user_id(db, current_user) is not None
    ):
        detail.report.pop("pull_request_cost", None)
    return detail


class DeliveryReportActionRequest(BaseModel):
    """One click on a proposal in the report page.

    ``open_issue`` names the follow-up by ``index``; ``reopen`` and ``close``
    name the issue by ``ref``; ``dismiss`` names the proposal by ``key``
    (``follow_up:<index>`` or ``reopen:<ref>``) and needs a ``reason``.
    """

    kind: Literal["open_issue", "reopen", "dismiss", "close"]
    title: str | None = Field(None, max_length=255)
    index: Optional[int] = Field(None, ge=0)
    ref: Optional[str] = None
    key: Optional[str] = None
    reason: Optional[str] = Field(None, max_length=2000)


class DeliveryReportActionResult(BaseModel):
    """The decision stored on the run for the proposal."""

    key: str
    decision: dict


#: The permission each action needs on top of reading the report.
_ACTION_PERMISSIONS = {
    "open_issue": "create_issues",
    "reopen": "edit_issues",
    "dismiss": "edit_issues",
    "close": "edit_issues",
}


@router.post(
    "/{execution_id}/actions",
    response_model=DeliveryReportActionResult,
    responses={
        403: {},
        404: {},
        409: {},
        # Python 3.11 and 3.13 name HTTP 422 differently. Keep the public
        # schema stable across development and CI interpreters.
        422: {"description": "Unprocessable Entity"},
        502: {},
    },
)
@require_permission("view_flows")
def act_on_delivery_report(
    execution_id: UUID,
    body: DeliveryReportActionRequest,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> DeliveryReportActionResult | JSONResponse:
    """Open a proposed follow-up, reopen an issue, or dismiss a proposal.

    The click is the approval: Open issue and Reopen write to the tracker
    whatever the account's ``tracker_writes`` rules say for the run itself.
    A stale reopen request (new commits on the closing pull request, or an
    issue edit after the assessment) is refused with 409 ``stale``. Close
    is always refused with 403 ``close_denied``, and the attempt is logged.
    """

    @require_permission(_ACTION_PERMISSIONS[body.kind])
    def authorize_action(*, db: Session, current_user: models.User) -> None:
        ensure_permission_in_oss(db, current_user, _ACTION_PERMISSIONS[body.kind])

    authorize_action(db=db, current_user=current_user)
    account = get_account_or_404(db, current_user)
    execution = crud_flow_execution.get_delivery_report(
        db, execution_id=execution_id, account_id=str(account.id)
    )
    if execution is None or not isinstance(execution.result, dict):
        raise HTTPException(status_code=404, detail="Delivery report not found")
    ctx = ActionContext(
        db=db, account_id=account.id, user=current_user, execution=execution
    )
    try:
        if body.kind == "close":
            raise delivery_report_actions.refuse_close(ctx, body.ref)
        if body.kind == "open_issue":
            if body.index is None:
                raise ReportActionError("invalid", "open_issue needs index.", 422)
            key = delivery_report_actions.follow_up_key(body.index)
            decision = asyncio.run(
                delivery_report_actions.open_follow_up(
                    ctx, body.index, title=body.title
                )
            )
        elif body.kind == "reopen":
            if not body.ref:
                raise ReportActionError("invalid", "reopen needs ref.", 422)
            key = delivery_report_actions.reopen_key(body.ref)
            decision = asyncio.run(
                delivery_report_actions.reopen_issue(ctx, body.ref, reason=body.reason)
            )
        else:
            reason = (body.reason or "").strip()
            if not body.key or not reason:
                raise ReportActionError("invalid", "dismiss needs key and reason.", 422)
            key = body.key
            decision = delivery_report_actions.dismiss(ctx, body.key, reason)
    except ReportActionError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": {"code": exc.code, "message": exc.message}},
        )
    return DeliveryReportActionResult(key=key, decision=decision)

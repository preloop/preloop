"""Reviewed weekly project delivery, independent of the account assessment cadence."""

import hashlib
import json
import logging
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth.permissions import has_permission
from preloop.api.common import project_scope_denial
from preloop.models import models
from preloop.models.crud import crud_delivery_report_policy as policy
from preloop.models.crud import delivery_schedule as ledger
from preloop.models.db.session import get_session_factory
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services import delivery_report as reports
from preloop.services.delivery_report_email import opt_out_url, report_url, cost_line
from preloop.services.delivery_report_facts import parse_pr_key
from preloop.services.member_scope import own_work_user_id
from preloop.utils.email import EmailError, email_is_configured, send_email

logger = logging.getLogger(__name__)


def permitted(
    db: Session, user: models.User, action: str, resource: Any = None
) -> bool:
    """Intersect active membership, effective roles and the resource authorizer."""
    ctx = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    return has_permission(user, action, db) and authorize(ctx, action, resource).allowed


class ScheduleDraft(BaseModel):
    """The same input is evaluated for the preview and the confirmed write."""

    project: str = Field(min_length=1, max_length=512)
    recipients: list[UUID] = Field(min_length=1, max_length=50)
    weekday: int = Field(default=0, ge=0, le=6)
    at: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    zone: str = "UTC"
    email: bool = False
    velocity: bool = False
    review: str | None = None
    sample_project: str | None = Field(default=None, max_length=512)

    @field_validator("zone")
    @classmethod
    def validate_zone(cls, value: str) -> str:
        """Reject unknown zones before any preview."""
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Choose a known time zone.") from exc
        return value


def next_occurrence(draft: ScheduleDraft, now: datetime) -> datetime:
    """Keep local time across DST, using first fold and rolling gaps forward."""
    zone = ZoneInfo(draft.zone)
    local = now.astimezone(zone)
    day = local.date() + timedelta(days=(draft.weekday - local.weekday()) % 7)
    wall = datetime.combine(day, time.fromisoformat(draft.at), zone)
    if wall.astimezone(UTC) <= now:
        wall += timedelta(days=7)
    return wall.astimezone(UTC)


def project_scope(db: Session, account_id: UUID, name: str) -> models.Project | None:
    """Reject disconnected, excluded or policy-disabled repositories."""
    row = policy.project_for_repository(db, account_id=account_id, repository=name)
    if not row or reports.report_project_errors(
        db, account_id=account_id, projects=[name]
    ):
        return None
    project, org, tracker = row
    if (
        not tracker.is_active
        or tracker.is_deleted
        or not project.is_active
        or project_scope_denial(db, tracker, org, project)
    ):
        return None
    return project


def can_receive(db: Session, user: models.User, project: models.Project) -> bool:
    """A schedule grants no project or report access."""
    if not (
        permitted(db, user, "view_flows", project)
        and permitted(db, user, "view_projects", project)
    ):
        return False
    owner = own_work_user_id(db, user)
    if owner is None:
        return True
    flow = ledger.report_flow(db, user.account_id)
    return bool(flow and flow.created_by_user_id == owner)


def review_schedule(
    db: Session, user: models.User, draft: ScheduleDraft, now: datetime
) -> dict[str, Any]:
    """Bind confirmation to project, recipients, first occurrence and stored revision."""
    if draft.review:
        policy.lock_account_for_activation(db, account_id=user.account_id)
    project = project_scope(db, user.account_id, draft.project)
    if not permitted(db, user, "view_users") and any(
        uid != user.id for uid in draft.recipients
    ):
        raise HTTPException(403, "Choose yourself as the recipient.")
    if (
        not project
        or not permitted(db, user, "edit_flows", project)
        or not can_receive(db, user, project)
    ):
        raise HTTPException(403, "Choose a connected project in the report policy.")
    people = ledger.members(db, user.account_id, draft.recipients)
    if len(people) != len(draft.recipients) or not all(
        can_receive(db, p, project) for p in people
    ):
        raise HTTPException(
            409 if draft.review else 422, "Choose recipients who can read this project."
        )
    if draft.email and not email_is_configured():
        raise HTTPException(422, "Email is unavailable. Use Inbox.")
    rows = ledger.schedules(db, user.account_id, project.id, lock=bool(draft.review))
    row = (
        rows[0]
        if rows
        else models.DeliverySchedule(
            account_id=user.account_id, project_id=project.id, revision=0
        )
    )
    settings = draft.model_dump(mode="json", exclude={"review", "sample_project"})
    next_at = next_occurrence(draft, now)
    recipients = [
        {
            "id": str(p.id),
            "name": member_name(p),
            "scope": draft.project,
            # Both reads use the project and report checks above. A sample is
            # never allowed to probe permissions on another project.
            "samples": {
                "open": True,
                "export": True,
                "outside": False,
                **(
                    {
                        "custom": draft.sample_project.casefold()
                        == draft.project.casefold()
                    }
                    if draft.sample_project
                    else {}
                ),
            },
            "cost": permitted(db, p, "view_cost"),
        }
        for p in people
    ]
    token = hashlib.sha256(
        json.dumps(
            [
                str(user.id),
                str(project.id),
                row.revision,
                settings,
                draft.sample_project,
                recipients,
                next_at.isoformat(),
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    result = {
        "next_at": next_at.astimezone(ZoneInfo(draft.zone)).isoformat(),
        "review": token,
        "recipients": recipients,
        "replaces": bool(rows),
    }
    if draft.review is None:
        return result
    if draft.review != token:
        raise HTTPException(409, "Review the change again.")
    row.settings = settings
    row.owner_id = user.id
    row.revision += 1
    row.next_at = next_at
    ledger.save(db, row)
    return {**result, "id": str(row.id), "revision": row.revision}


def _weekly_report(
    db: Session, schedule: models.DeliverySchedule, draft: ScheduleDraft
) -> dict[str, Any]:
    """Build only from this project's stored facts. A project tick cannot start analysis."""
    end = schedule.next_at
    start = (end.astimezone(ZoneInfo(draft.zone)) - timedelta(days=7)).astimezone(UTC)
    prs = [
        pr
        for pr in policy.pull_request_facts(
            db, account_id=schedule.account_id, start=start, end=end
        )
        if (key := parse_pr_key(pr.get("url") or ""))
        and key[0].lower() == draft.project.lower()
    ]
    issues = [
        i
        for i in policy.issue_facts(
            db, account_id=schedule.account_id, start=start, end=end
        )
        if str(i.get("project")).lower() == draft.project.lower()
    ]
    effective = reports.resolve_policy(
        policy.get_overrides(db, account_id=schedule.account_id),
        policy.get_overrides(
            db, account_id=schedule.account_id, project_id=schedule.project_id
        ),
    )
    window = {"from": start.isoformat(), "to": end.isoformat()}
    report = reports.assemble_report(
        window=window,
        previous=ledger.previous_report(db, schedule),
        merge_audits=reports.load_merge_audits(
            db, account_id=schedule.account_id, window=window
        )["audits"],
        pull_requests=prs,
        issues=issues,
        policy=effective,
        now=end,
    )
    reports.freeze_cost(db, schedule.account_id, report)
    report["project"] = draft.project
    if draft.velocity:
        day = end.astimezone(UTC).date()
        report["velocity_path"] = "/console/reports/delivery?" + urlencode(
            {
                "tab": "velocity",
                "repository": draft.project,
                "week_end": (day - timedelta(days=day.weekday())).isoformat(),
            }
        )
    # The account-wide distribution worker must never resend a project report.
    report["distribution"] = {"status": "project_schedule"}
    return report


def deliver_due(db: Session, now: datetime) -> bool:
    """Take one locked occurrence. Never retry SMTP after an ambiguous handoff."""
    row = ledger.claim_due(db, now)
    if not row:
        return False
    draft = ScheduleDraft.model_validate(row.settings)
    project = project_scope(db, row.account_id, draft.project)
    users = {
        p.id: p
        for p in ledger.members(db, row.account_id, [*draft.recipients, row.owner_id])
    }
    owner = users.get(row.owner_id)
    valid = (
        project
        and project.id == row.project_id
        and owner
        and permitted(db, owner, "edit_flows", project)
    )
    flow = ledger.report_flow(db, row.account_id) if valid else None
    overrides = policy.get_overrides(db, account_id=row.account_id) or {}
    outcomes: dict[UUID, tuple[str, str]] = {}
    for uid in draft.recipients:
        person = users.get(uid)
        if not flow:
            outcomes[uid] = ("failed", "skipped")
        elif not person or not project or not can_receive(db, person, project):
            outcomes[uid] = ("access_lost", "skipped")
        else:
            email = draft.email and str(uid) not in overrides.get(
                "opted_out_user_ids", []
            )
            outcomes[uid] = ("delivered", "pending" if email else "off")
    report = None
    if any(status == "delivered" for status, _ in outcomes.values()):
        try:
            report = _weekly_report(db, row, draft)
        except (ValueError, TypeError, KeyError) as exc:
            logger.error(
                "Could not assemble weekly delivery report",
                extra={"schedule_id": str(row.id), "error_type": type(exc).__name__},
            )
            outcomes = {key: ("failed", "skipped") for key in outcomes}
    receipts = ledger.publish(
        db,
        row,
        flow.id if flow else None,
        report,
        outcomes,
        next_occurrence(draft, now),
    )
    from preloop.services.notification_dispatch import record_subscription
    from preloop.models.crud import notification_preferences

    def finish(receipt: Any, status: str, attempts: int = 1) -> None:
        """Persist the same result with the weekly report and the Inbox."""
        record_subscription(
            db,
            row.account_id,
            receipt.recipient_id,
            f"report:{receipt.id}",
            "report",
            "email",
            "initial",
            status,
            attempts,
        )
        ledger.finish_email(db, receipt, status)

    for receipt in receipts:
        if receipt.email != "pending":
            continue
        members = ledger.members(db, row.account_id, [receipt.recipient_id])
        target = project_scope(db, row.account_id, draft.project)
        if (
            not members
            or not target
            or target.id != row.project_id
            or not can_receive(db, members[0], target)
        ):
            finish(receipt, "access_lost", 0)
            continue
        person = members[0]
        if str(person.id) in (
            policy.get_overrides(db, account_id=row.account_id) or {}
        ).get("opted_out_user_ids", []):
            finish(receipt, "off", 0)
            continue
        prefs = notification_preferences.get_by_user(db, person.id)
        if prefs and not prefs.enable_email:
            finish(receipt, "off", 0)
            continue
        sent = False
        attempts = 0
        if person.email and person.email_verified:
            link = report_url(receipt.execution_id)
            if draft.velocity and report and report.get("velocity_path"):
                from preloop.config import settings

                link += (
                    "\n\nWeekly velocity for this repository\n"
                    + str(settings.preloop_url).rstrip("/")
                    + report["velocity_path"]
                )
            stop = opt_out_url(
                user_id=person.id, account_id=row.account_id, email=person.email
            )
            line = cost_line(report or {}) if permitted(db, person, "view_cost") else ""
            for attempts in (1, 2):
                try:
                    sent = send_email(
                        person.email,
                        "Your weekly delivery report",
                        (line + "\n" if line else "")
                        + f"Open the report in your account\n{link}\n\nStop these emails\n{stop}",
                        timeout=15,
                    )
                    break
                except EmailError:
                    logger.warning(
                        "Weekly report email failed",
                        extra={"receipt": str(receipt.id), "attempt": attempts},
                    )
        finish(
            receipt,
            ("sent" if sent else "failed") if attempts else "disconnected",
            attempts,
        )
    return True


def tick() -> None:
    """Run bounded batches on the scheduler's executor, independently of its event loop."""
    factory = get_session_factory()
    for _ in range(50):
        with factory() as db:
            if not deliver_due(db, datetime.now(UTC)):
                break

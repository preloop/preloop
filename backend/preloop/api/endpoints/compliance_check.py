"""Scoped Reports reads over core evidence and optional weekly review output."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_or_404
from preloop.api.endpoints import extension_policy
from preloop.api.endpoints.agent_discovery import inventory_collection_enabled
from preloop.api.endpoints.console_navigation import operator_id
from preloop.models import models
from preloop.models.crud import compliance_check as checks
from preloop.models.crud import console_preference
from preloop.models.crud.governance_review import crud_governance_finding
from preloop.models.db.session import get_db_session
from preloop.plugins.base import get_plugin_manager
from preloop.services.delivery_schedule import permitted
from preloop.services.member_scope import own_work_user_id


def console_reader(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> models.User:
    """Check the verified operator's frame choice, including delegated sessions."""
    frame = console_preference.get(db, user, operator).frame
    if not frame or not frame.new_console:
        raise HTTPException(404, "Reports unavailable.")
    return user


router = APIRouter(tags=["Reports"])


def check_reader(
    user: models.User = Depends(console_reader), db: Session = Depends(get_db_session)
) -> models.User:
    """Use the same intersection for history, check, detail and export."""
    if not all(permitted(db, user, key) for key in ("view_agents", "view_policies")):
        raise HTTPException(403, "An admin can grant the required access.")
    return user


class CheckDraft(BaseModel):
    """Selected checks and the revisions that the person reviewed."""

    rules: dict[str, int] = Field(min_length=1, max_length=100)


@router.post("/compliance-checks")
def run_check(
    body: CheckDraft,
    user: models.User = Depends(check_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Take a snapshot without running any external analysis."""
    try:
        account = get_account_or_404(db, user)
        current: set[str] = set()
        if "claude_code" in body.rules:
            _, current = extension_policy._delivered_current(
                db, account, extension_policy._policy(db, account)
            )
        row = checks.take_snapshot(
            db,
            user,
            body.rules,
            inventory_collection_enabled(account),
            datetime.now(UTC),
            current,
        )
    except ValueError as exc:
        raise HTTPException(409, "Review the change again.") from exc
    return {"id": row.id, "eligible": row.snapshot["eligible"]}


def _check(
    db: Session, user: models.User, check: UUID | None
) -> models.ComplianceCheck | None:
    """Require the named snapshot to belong to this account."""
    rows = checks.checks(db, user.account_id, check)
    if check and not rows:
        raise HTTPException(404, "Check unavailable.")
    return rows[0] if rows else None


@router.get("/compliance-checks")
def current_check(
    check: UUID | None = None,
    offset: int = Query(0, ge=0),
    user: models.User = Depends(check_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return facts, assigned checks and bounded history."""
    row = _check(db, user, check)
    history = checks.checks(db, user.account_id, offset=offset, limit=51)
    return {
        "id": row.id if row else None,
        "rules": checks.rules(db, user.account_id),
        "enabled": inventory_collection_enabled(get_account_or_404(db, user)),
        "facts": {k: v for k, v in row.snapshot.items() if k != "controls"}
        if row
        else {},
        "history": [{"id": r.id, "at": r.snapshot["checked_at"]} for r in history[:50]],
        "more": len(history) > 50,
    }


class CheckFilter(BaseModel):
    """A control selection, or the gaps in one control."""

    check: UUID | None = None
    q: str = ""
    state: str = ""
    control: str = ""


def _controls(
    db: Session, user: models.User, body: CheckFilter
) -> tuple[list[dict[str, Any]], int]:
    """Apply the same snapshot and field filter for rows and counts."""
    row = _check(db, user, body.check)
    if not row:
        return [], 0
    controls = row.snapshot["controls"]
    if body.control:
        controls = next((x["gaps"] for x in controls if x["id"] == body.control), [])
    items = [
        {k: v for k, v in x.items() if k != "gaps"}
        for x in controls
        if body.q.casefold() in x["id"].casefold()
        and (not body.state or x.get("result") == body.state)
    ]
    return items, len(controls)


def page(items: list[Any], cursor: int, limit: int) -> dict[str, Any]:
    """Page a stable, immutable document with a keyboard-friendly continuation."""
    return {
        "items": items[cursor : cursor + limit],
        "nextCursor": str(cursor + limit) if len(items) > cursor + limit else None,
    }


@router.post("/compliance-checks/page")
def control_page(
    body: CheckFilter,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=50),
    user: models.User = Depends(check_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return a page of controls or device gaps."""
    return page(_controls(db, user, body)[0], cursor, limit)


@router.post("/compliance-checks/count")
def control_count(
    body: CheckFilter,
    user: models.User = Depends(check_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, int]:
    """Count controls independently of the visible window."""
    items, total = _controls(db, user, body)
    return {"matched": len(items), "total": total}


@router.get("/compliance-checks/{check}/export")
def export_check(
    check: UUID,
    user: models.User = Depends(check_reader),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Export a particular account check, retaining its original rule revisions."""
    row = _check(db, user, check)
    assert row is not None
    return {"id": row.id, **row.snapshot}


class ReviewScope:
    """Resolve the same capability, own-work restriction and kinds on every read."""

    def __init__(
        self,
        user: models.User = Depends(console_reader),
        db: Session = Depends(get_db_session),
    ) -> None:
        self.db = db
        self.user = user
        if (
            not get_plugin_manager()
            .get_enabled_features()["features"]
            .get("governance_review")
        ):
            raise HTTPException(404, "Review is unavailable on this account.")
        self.policy = permitted(db, user, "view_policies")
        self.cost = permitted(db, user, "view_cost")
        self.kinds = (["violation", "anomaly"] if self.policy else []) + (
            ["inefficiency"] if self.cost else []
        )
        if not self.kinds:
            raise HTTPException(403, "An admin can grant the required access.")
        self.own = own_work_user_id(db, user)
        self.args = (db, user.account_id, self.kinds, self.own)

    def get(self, finding_id: UUID, lock: bool = False) -> models.GovernanceFinding:
        """Hide both out-of-scope ids and unavailable findings."""
        row = checks.finding(*self.args, finding_id, lock)
        if not row:
            raise HTTPException(404, "This finding is no longer available.")
        return row

    def summary(self, row: models.GovernanceFinding) -> dict[str, Any]:
        """Only project fields permitted for the finding's kind."""
        latest = (row.decision_history or [{}])[-1]
        return {
            "id": row.id,
            "kind": row.kind,
            "title": row.title,
            "category": row.category,
            "severity": row.severity,
            "created_at": row.created_at,
            "run_id": row.run_id,
            "user_id": row.user_id,
            "state": "Dismissed"
            if row.dismissed_at
            else "Reviewed"
            if latest.get("decision") == "acknowledge"
            else "Open",
            "rule_ref": row.rule_ref if self.policy else None,
        }


class FindingFilter(BaseModel):
    """Scoped search across weekly runs."""

    q: str = ""
    run_id: UUID | None = None
    user_id: UUID | None = None
    severity: str = ""
    kind: str = ""
    category: str = ""
    state: str = ""
    sort: str = ""


@router.post("/weekly-findings/page")
def findings(
    body: FindingFilter,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=50),
    scope: ReviewScope = Depends(),
) -> dict[str, Any]:
    """Page plugin findings, leaving evidence on the focused read."""
    rows = checks.finding_page(*scope.args, body.model_dump(), cursor, limit + 1)
    weeks = checks.finding_weeks(
        scope.db, scope.user.account_id, [r.run_id for r in rows]
    )
    names = crud_governance_finding.member_names(
        scope.db,
        account_id=scope.user.account_id,
        user_ids=[r.user_id for r in rows if r.user_id],
    )
    return {
        "items": [
            {
                **scope.summary(r),
                "week": weeks.get(r.run_id),
                "user_name": names.get(r.user_id) if r.user_id else None,
            }
            for r in rows[:limit]
        ],
        "nextCursor": str(cursor + limit) if len(rows) > limit else None,
    }


@router.post("/weekly-findings/count")
def count_findings(
    body: FindingFilter, scope: ReviewScope = Depends()
) -> dict[str, int]:
    """Return counts in the caller's access scope."""
    return checks.finding_counts(*scope.args, body.model_dump())


@router.get("/weekly-findings/owners")
def finding_owners(
    cursor: UUID | None = None,
    limit: int = Query(50, ge=1, le=50),
    scope: ReviewScope = Depends(),
) -> dict[str, Any]:
    """Offer only owners of findings the caller can see, independent of list paging."""
    ids = checks.finding_owners(*scope.args, cursor, limit + 1)
    names = crud_governance_finding.member_names(
        scope.db, account_id=scope.user.account_id, user_ids=ids[:limit]
    )
    return {
        "items": [{"id": uid, "name": names.get(uid, "Member")} for uid in ids[:limit]],
        "nextCursor": str(ids[limit - 1]) if len(ids) > limit else None,
    }


@router.get("/weekly-findings/{finding_id}")
def finding_detail(finding_id: UUID, scope: ReviewScope = Depends()) -> dict[str, Any]:
    """Never include restricted excerpts, ids, amounts or session links."""
    row = scope.get(finding_id)
    user, db = scope.user, scope.db
    audit = permitted(db, user, "view_audit_logs")
    sessions = permitted(db, user, "view_runtime_sessions") and scope.own is None
    evidence: list[dict[str, Any]] = []
    targets = (
        checks.price_targets(db, user.account_id, row.evidence, scope.own)
        if scope.cost
        and permitted(db, user, "view_ai_models")
        and permitted(db, user, "edit_ai_models")
        else {}
    )
    for item in row.evidence:
        source = str(item.get("source", "")).lower()
        if (
            (("audit" in source or item.get("audit_event_id")) and not audit)
            or (
                (
                    "usage" in source
                    or "spend" in source
                    or item.get("api_usage_id")
                    or item.get("spend")
                )
                and not scope.cost
            )
            or (
                ("session" in source or source == "summary" or item.get("tool"))
                and not sessions
            )
            or (("policy" in source or item.get("rule_ref")) and not scope.policy)
        ):
            evidence.append({"excerpt": "Evidence unavailable", "source": ""})
            continue
        safe: dict[str, Any] = {
            key: item[key]
            for key in ("excerpt", "source", "audit_event_id", "api_usage_id")
            if key in item
        }
        if model_id := targets.get(
            str(item.get("ai_model_id") or item.get("api_usage_id"))
        ):
            safe["ai_model_id"] = model_id
        if scope.cost:
            for field in ("spend", "tool"):
                if isinstance(item.get(field), dict):
                    safe[field] = {
                        k: v
                        for k, v in item[field].items()
                        if k != "contributing_sessions"
                    }
                    if field == "spend" and sessions:
                        safe[field]["contributing_sessions"] = [
                            {
                                k: v
                                for k, v in entry.items()
                                if not k.endswith("href")
                                and (
                                    not k.startswith("flow_")
                                    or permitted(db, user, "view_flows")
                                )
                                and (
                                    not k.startswith("agent_")
                                    or permitted(db, user, "view_agents")
                                )
                            }
                            for entry in item[field].get("contributing_sessions") or []
                            if isinstance(entry, dict)
                        ]
        evidence.append(safe)
    return {
        **scope.summary(row),
        "week": checks.finding_weeks(db, user.account_id, [row.run_id]).get(row.run_id),
        "suggestion": row.suggestion,
        "agent_ref": row.agent_ref if permitted(db, user, "view_agents") else None,
        "estimated_weekly_savings": row.estimated_weekly_savings
        if scope.cost
        else None,
        "session_ids": row.session_ids if sessions else [],
        "evidence": evidence,
        "revision": checks.revision(row),
        "history": row.decision_history,
        "dismissed_reason": row.dismissed_reason,
        "dismissed_at": row.dismissed_at,
    }


class FindingDecision(BaseModel):
    """A decision applies only to the reviewed revision."""

    revision: str
    decision: Literal["acknowledge", "reopen", "dismiss", "restore"]
    reason: str = Field(min_length=1, max_length=2000)


@router.post("/weekly-findings/{finding_id}/decisions")
def decide_finding(
    finding_id: UUID, body: FindingDecision, scope: ReviewScope = Depends()
) -> dict[str, Any]:
    """Record a reason without changing the underlying rule."""
    if not permitted(scope.db, scope.user, "manage_policies"):
        raise HTTPException(403, "An admin can grant the required access.")
    if not body.reason.strip():
        raise HTTPException(422, "Explain what you checked.")
    row = scope.get(finding_id, True)
    try:
        checks.decide(
            scope.db, row, scope.user, body.revision, body.decision, body.reason.strip()
        )
    except ValueError as exc:
        raise HTTPException(409, "Review the change again.") from exc
    return {"revision": checks.revision(row), "receipt": row.decision_history[-1]}

"""Account-wide decisions about agent types and versions.

Mirrors extension approvals: viewing needs ``view_agents``, deciding needs
``manage_agents``, every change appends a decision event and an audit row.
Decisions are recorded and shown; nothing here blocks an agent from running.
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import crud_agent_approval, crud_discovery_device
from preloop.models.db.session import get_db_session
from preloop.schemas.agent_approval import (
    AgentApprovalSummary,
    AgentApprovalUpdate,
    AgentDecisionList,
    AgentInventory,
)
from preloop.schemas.agent_discovery import AGENT_KIND_PATTERN
from preloop.services.agent_policy import build_inventory
from preloop.services.harness_inventory import viewer_is_account_admin
from preloop.utils.audit import decision_actor, log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get(
    "/agents/agent-inventory",
    response_model=AgentInventory,
    response_model_exclude_unset=True,
)
@require_permission("view_agents")
def get_agent_inventory(
    request: Request,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    impact: bool = False,
) -> AgentInventory:
    """Return every agent type seen or decided, evaluated against its policy."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    if impact:
        from preloop.api.endpoints.discovery_rules import _frame, operator_id
        from preloop.models.crud import discovery_progress, discovery_rule

        _frame(current_user, operator_id(request, response, current_user), db)
        if current_user.account_id != account.id or not discovery_rule.eligible(
            db, current_user, "view_agents"
        ):
            raise HTTPException(403, "Cannot read this inventory.")
    versions_visible = viewer_is_account_admin(db, current_user)
    approvals = crud_agent_approval.list_for_account(db, account_id=account.id)
    items = build_inventory(
        crud_agent_approval.sightings(
            db, account_id=account.id, include_runner_versions=versions_visible
        ),
        approvals,
    )
    if impact:
        discovery_progress.inventory_impact(db, current_user, items, approvals)
    counts: dict[str, int] = {"needs_decision": 0, "approved": 0, "not_allowed": 0}
    for item in items:
        counts[item["verdict"]] += 1
    return AgentInventory.model_validate(
        {
            "items": items,
            "counts": counts,
            "versions_visible": versions_visible,
            "report_sources": crud_discovery_device.report_sources(
                db, account_id=account.id
            ),
        },
        from_attributes=True,
    )


@router.get("/agents/agent-decisions", response_model=AgentDecisionList)
@require_permission("view_agents")
def list_agent_decisions(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    limit: int = Query(default=50, ge=1, le=500),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentDecisionList:
    """Return recent agent-type decisions, newest first."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    return AgentDecisionList.model_validate(
        {
            "items": crud_agent_approval.list_events(
                db, account_id=account.id, limit=limit
            )
        }
    )


@router.put("/agents/agent-approvals/{agent_kind}", response_model=AgentApprovalSummary)
@require_permission("manage_agents")
def set_agent_approval(
    payload: AgentApprovalUpdate,
    request: Request,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=AGENT_KIND_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentApprovalSummary:
    """Replace the account decision for one agent type."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    if payload.expected_revision is not None:
        from preloop.api.endpoints.discovery_rules import _frame, operator_id
        from preloop.models.crud import discovery_rule

        _frame(current_user, operator_id(request, response, current_user), db)
        if (
            current_user.account_id != account.id
            or not discovery_rule.eligible(db, current_user, "view_agents")
            or not discovery_rule.eligible(db, current_user, "manage_agents")
        ):
            raise HTTPException(403, "You cannot review these devices.")
    try:
        row, previous = crud_agent_approval.set_state(
            db,
            account_id=account.id,
            agent_kind=agent_kind,
            approval_state=payload.approval_state,
            min_version=payload.min_version,
            blocked_versions=payload.blocked_versions,
            note=payload.note,
            decided_by_user_id=current_user.id,
            exact_version=payload.exact_version,
            expected_revision=payload.expected_revision,
            review_id=payload.review_id,
            evidence_revision=payload.evidence_revision,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    result = AgentApprovalSummary.model_validate(row)
    db.commit()
    _audit(db, current_user, agent_kind, previous, payload.model_dump())
    return result


def _audit(
    db: Session,
    user: models.User,
    agent_kind: str,
    old_state: str | None,
    new_value: dict[str, Any],
) -> None:
    """Write an ``agent_approval`` audit row; a failure never fails the call."""
    try:
        log_config_change(
            db,
            user=user,
            config_type="agent_approval",
            action="updated",
            old_value={"agent_kind": agent_kind, "approval_state": old_state},
            new_value={
                "agent_kind": agent_kind,
                **new_value,
                "decided_by": decision_actor(user),
            },
        )
    except Exception as exc:
        logger.warning(
            "Agent decision audit row was not written: %s", type(exc).__name__
        )


@router.get("/agents/discovery-summary")
@require_permission("view_agents")
def discovery_summary(
    request: Request,
    response: Response,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Report only decisions and machine gaps the caller can review."""
    from preloop.api.endpoints.console_navigation import operator_id
    from preloop.models.crud import (
        agent_directory,
        console_preference,
        discovery_rule,
        tool_sets,
    )
    from preloop.models.crud.discovery_progress import governance_counts
    from preloop.plugins.base import get_plugin_manager
    from preloop.services.discovery_coverage import fleet_coverage
    from preloop.utils.permissions import user_holds_permission

    ensure_permission_in_oss(db, current_user, "view_agents")
    frame = None
    if getattr(current_user, "_auth_api_key", None) is None:
        operator = operator_id(request, response, current_user)
        frame = console_preference.get(db, current_user, operator).frame
    if not frame or not frame.new_console:
        fleet = (
            get_plugin_manager()
            .get_enabled_features()["features"]
            .get("fleet_coverage")
        )
        return agent_directory.discovery_summary(
            db,
            current_user,
            include_fleet=fleet is True
            and user_holds_permission(db, current_user, "view_device_fleet"),
            admin=viewer_is_account_admin(db, current_user),
        )
    if not discovery_rule.eligible(db, current_user, "view_agents"):
        raise HTTPException(403, "Discovery is unavailable.")
    roster = (
        discovery_rule.can_view_roster(db, current_user)
        and not fleet_coverage(db, current_user).unavailable
    )
    result = governance_counts(db, current_user, roster=roster)
    if discovery_rule.eligible(db, current_user):
        result.update(
            agent_directory.discovery_summary(
                db,
                current_user,
                include_fleet=False,
                require_evidence=True,
                admin=tool_sets.can_manage(db, current_user),
            )
        )
    return result

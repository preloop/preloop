"""Review, save, undo and propose what happens when a server's tools are called."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_rules as editor
from preloop.api.endpoints.mcp_servers import _caller_rules
from preloop.api.endpoints.policy_proposals import (
    Human,
    ReviewedRule,
    ReviewedTarget,
    ToolEdits,
    propose,
)
from preloop.models import models
from preloop.models.crud import crud_mcp_server
from preloop.models.db.session import get_db_session
from preloop.schemas.management_tools import RuleOperation
from preloop.services import tool_outcome_changes as changes
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import require_permission

router = APIRouter(prefix="/mcp-servers/{server_id}/tool-outcomes")
Db = Annotated[Session, Depends(get_db_session)]
User = Annotated[models.User, Depends(get_current_active_user)]


def _server(
    db: Session, user: models.User, server_id: UUID, *, lock: bool = False
) -> models.MCPServer:
    """Find an account server whose tools the user may list."""
    editor.require(db, user, "view_mcp_servers")
    editor.require(db, user, "view_tools")
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(user.account_id), for_update=lock
    )
    from preloop.services.runner_mcp import can_use

    if server is None or not can_use(server, user):
        raise HTTPException(404, "Server unavailable")
    return server


def _access(db: Session, user: models.User) -> dict[str, Any]:
    """Say what the reader may see about rules and routes."""
    return {
        "caller_rules": _caller_rules(db, user),
        "show_conditions": editor.may(db, user, "view_policies"),
        "show_route": editor.may(db, user, "view_approvals"),
    }


def _refusal(db: Session, exc: Exception) -> HTTPException:
    """Release the locks and say what the person can do next."""
    db.rollback()
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc.args[0]))
    if isinstance(exc, changes.RouteMissingError):
        return HTTPException(
            422, {"code": "approval_route_missing", "message": str(exc)}
        )
    conflict = isinstance(exc, changes.ChangeConflictError)
    return HTTPException(409 if conflict else 422, str(exc))


@router.post("/review")
@require_permission("view_tools")
def review_tool_outcomes(
    server_id: UUID,
    change: changes.OutcomeChange,
    current_user: User,
    db: Db,
) -> dict[str, Any]:
    """List what a change would do to each tool. Nothing is saved."""
    server = _server(db, current_user, server_id)
    access = editor.rule_access(db, current_user)
    if access is None:
        raise HTTPException(403, "An account admin can review your access.")
    try:
        found = changes.review(
            db, current_user, server, change, **_access(db, current_user)
        )
    except (LookupError, ValueError) as exc:
        raise _refusal(db, exc) from exc
    return {**found.view(), "rule_access": access}


@router.post("/apply")
@require_permission("manage_tools")
def apply_tool_outcomes(
    server_id: UUID,
    change: changes.ReviewedOutcomeChange,
    current_user: User,
    db: Db,
) -> dict[str, Any]:
    """Save a reviewed change and return the outcomes read back afterwards."""
    editor.require_rule_write(db, current_user)
    server = _server(db, current_user, server_id, lock=True)
    name = server.name
    access = _access(db, current_user)
    try:
        found, undo = changes.apply(db, current_user, server, change, **access)
    except (LookupError, ValueError) as exc:
        raise _refusal(db, exc) from exc
    if found.changes:
        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="updated",
            old_value={row["name"]: row["from"] for row in found.changes},
            new_value={
                "server": name,
                "outcome": change.outcome,
                "tools": [row["name"] for row in found.changes],
            },
        )
    if undo and (undo["previous"] or {}).get("description"):
        # Undo carries the former rule's own words. Only rule readers get them.
        undo = undo if access["show_conditions"] else None
    ids = [UUID(row["id"]) for row in found.changes]
    return {
        "items": changes.outcomes_after(db, current_user, server, ids, **access),
        "undo": undo,
    }


@router.post("/undo")
@require_permission("manage_tools")
def undo_tool_outcome(
    server_id: UUID, change: changes.UndoChange, current_user: User, db: Db
) -> dict[str, Any]:
    """Put one tool's rule back, unless somebody changed it since."""
    editor.require_rule_write(db, current_user)
    server = _server(db, current_user, server_id, lock=True)
    label = server.name
    try:
        name = changes.undo_change(db, current_user, server, change)
    except (LookupError, ValueError) as exc:
        raise _refusal(db, exc) from exc
    log_config_change(
        db,
        user=current_user,
        config_type="tool_rule",
        action="updated",
        old_value={name: change.outcome},
        new_value={"server": label, "undone": name},
    )
    return {
        "items": changes.outcomes_after(
            db, current_user, server, [change.tool_id], **_access(db, current_user)
        )
    }


@router.post("/propose", status_code=201)
@require_permission("view_policies")
def propose_tool_outcomes(
    server_id: UUID,
    change: changes.ReviewedOutcomeChange,
    current_user: Human,
    db: Db,
) -> dict[str, str]:
    """Send a reviewed change to the people who decide rule proposals."""
    server = _server(db, current_user, server_id)
    try:
        found = changes.review(
            db, current_user, server, change, **_access(db, current_user)
        )
        found.require_route()
    except (LookupError, ValueError) as exc:
        raise _refusal(db, exc) from exc
    if found.revision != change.revision:
        raise HTTPException(
            409, "The rules changed since you opened this. Review them again."
        )
    if not 0 < len(found.changes) <= changes.PROPOSAL_LIMIT:
        raise HTTPException(
            422,
            f"Propose between 1 and {changes.PROPOSAL_LIMIT} changes at a time.",
        )
    rule = {"expression": "true", "action": changes.ACTIONS[change.outcome]}
    if found.route:
        rule["approval_workflow"] = found.route["workflow_name"]
    operations, targets = [], []
    for row in found.changes:
        key = UUID(row["id"])
        config, current = found.configs[key], found.rules[key]
        operations.append(
            RuleOperation(
                op="replace" if current else "add",
                server=server.name,
                tool=row["name"],
                tool_set=None,
                index=0 if current else None,
                rule=dict(rule),
            )
        )
        targets.append(
            ReviewedTarget(
                server_id=server.id,
                config_id=config.id if config else None,
                rule=ReviewedRule.model_validate(current) if current else None,
            )
        )
    result: dict[str, str] = propose(
        ToolEdits(
            operations=operations,
            expected_targets=targets,
            workflow_id=UUID(found.route["workflow_id"]) if found.route else None,
        ),
        db=db,
        current_user=current_user,
    )
    return result

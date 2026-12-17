"""Human review of management-tool policy proposals."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.policies import (
    _record_applied_version,
    handle_policy_contention,
)
from preloop.models import models
from preloop.models.crud import policy_proposal as queue
from preloop.models.crud import tool_sets
from preloop.models.db.session import get_db_session
from preloop.schemas.management_tools import Change, RuleOperation
from preloop.services.policy import PolicyApplier, export_current_policy
from preloop.services.policy_changes import base_digest, canonical, prepare
from preloop.services.policy.schema import ModelIORule
from preloop.services.policy_proposals import display, review_change
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

router = APIRouter(prefix="/policies/proposals")
Db = Annotated[Session, Depends(get_db_session)]


def human(
    request: Request, db: Db, user: models.User = Depends(get_current_active_user)
) -> models.User:
    """Require positive console sign-in proof regardless of account role."""
    flags = vars(user)
    if (
        not flags.get("_auth_session_digest")
        or flags.get("_auth_api_key") is not None
        or any(
            flags.get(key)
            for key in (
                "_auth_cli_session",
                "_auth_bound_channel_action",
                "_auth_oauth_client_id",
                "_auth_managed_agent_id",
            )
        )
    ):
        if pid := request.path_params.get("pid"):
            try:
                proposal_id = UUID(str(pid))
            except ValueError:
                pass
            else:
                queue.record_attempt(db, user.account_id, user.id, proposal_id)
        raise HTTPException(403, "A signed-in human console session is required")
    return user


Human = Annotated[models.User, Depends(human)]


class ToolEdits(BaseModel, extra="forbid"):
    """Limit the rule editor to individual tool conditions."""

    operations: list[RuleOperation] = Field(min_length=1, max_length=100)


class ModelEdit(BaseModel, extra="forbid"):
    """A single model rule edit against the current account document."""

    op: Literal["add", "replace", "remove"]
    model_id: str = Field(min_length=1)
    rule: ModelIORule | None = None


@router.post("", status_code=201)
@require_permission("view_policies")
def propose(body: ToolEdits | ModelEdit, db: Db, current_user: Human) -> dict[str, str]:
    """Queue an editor change without giving the submitter audit replay data."""
    ensure_permission_in_oss(db, current_user, "view_policies")
    account = current_user.account_id
    if isinstance(body, ToolEdits):
        if not user_holds_permission(db, current_user, "view_tools"):
            raise HTTPException(403, "Permission to view tools required")
        if any(not op.tool or op.tool_set or op.defaults for op in body.operations):
            raise HTTPException(422, "Choose an individual tool rule")
    live = export_current_policy(db, account_id=account, include_credentials=False)
    if isinstance(body, ModelEdit):
        rules = {rule.id: rule for rule in live.model_io or []}
        if (body.op == "add") == (body.model_id in rules):
            raise HTTPException(409, "Model rule already exists or is missing")
        if body.op == "remove" and body.rule is None:
            del rules[body.model_id]
        elif body.op != "remove" and body.rule and body.rule.id == body.model_id:
            rules[body.model_id] = body.rule
        else:
            raise HTTPException(422, "Invalid model rule edit")
        updated = live.model_copy(update={"model_io": list(rules.values())})
        change = Change(
            yaml=canonical(updated.model_dump(mode="json", exclude_none=True))
        )
    else:
        change = Change(operations=body.operations)
    try:
        result = review_change(
            db,
            account,
            {"user_id": str(current_user.id), "source": "console"},
            live,
            change,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": result["id"], "status": result["status"]}


@router.get("")
@require_permission("manage_policies")
def pending(
    db: Db,
    current_user: Human,
    offset: int = Query(0, ge=0),
    proposal: UUID | None = None,
) -> list[dict[str, Any]]:
    """List pending reviews or follow a notification to the exact decision."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    if proposal:
        queue.expire(db, current_user.account_id)
        row = queue.fetch(db, current_user.account_id, proposal)
        return [display(row)] if row else []
    return [
        display(row) for row in queue.page(db, current_user.account_id, offset=offset)
    ]


def locked(db: Session, user: models.User, pid: UUID) -> models.PolicyProposal:
    """Only one reviewer may transition a pending proposal."""
    ensure_permission_in_oss(db, user, "manage_policies")
    row = queue.fetch(db, user.account_id, pid, lock=True)
    if not row:
        raise HTTPException(404, "Proposal unavailable")
    if row.status == "pending" and row.expires_at <= datetime.now(UTC):
        queue.finish(db, row, "expired", None)
    if row.status != "pending":
        raise HTTPException(409, f"Proposal already {row.status}")
    return row


@router.post("/{pid}/decline")
@require_permission("manage_policies")
def decline(pid: UUID, db: Db, current_user: Human) -> dict[str, Any]:
    """Decline without touching any policy objects."""
    row = locked(db, current_user, pid)
    queue.finish(db, row, "declined", current_user.id)
    return display(row)


@router.post("/{pid}/apply")
@require_permission("manage_policies")
def apply(pid: UUID, db: Db, current_user: Human) -> dict[str, Any]:
    """Revalidate the exact reviewed change under lock and commit once."""
    with handle_policy_contention():
        return _apply(pid, db, current_user)


def _apply(pid: UUID, db: Session, current_user: models.User) -> dict[str, Any]:
    """Check reviewer authority before deciding whether the stored diff is stale."""
    row = locked(db, current_user, pid)
    account = current_user.account_id
    actor = current_user.id
    if row.patch.get("tool_sets") and not tool_sets.can_manage(db, current_user):
        queue.record_attempt(db, account, actor, pid)
        raise HTTPException(403, "Permission to manage tool sets required")
    if row.patch.get("approval_workflows"):
        if not current_user.is_superuser and not user_holds_permission(
            db, current_user, "manage_approval_workflows"
        ):
            queue.record_attempt(db, account, actor, pid)
            raise HTTPException(403, "Permission to manage approval workflows required")
    queue.lock_policy(db, account)
    live = export_current_policy(db, account_id=account, include_credentials=False)
    if base_digest(live) != row.base_digest:
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(
            409, "Policy changed since this proposal. Request a fresh diff."
        )
    try:
        _, patch, review = prepare(
            db, account, actor, live, Change(yaml=canonical(row.patch), operations=None)
        )
    except ValueError as exc:
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(409, f"Revalidation failed. {exc}") from exc
    if sorted(map(canonical, review["diff"]["changes"])) != sorted(
        map(canonical, row.review["diff"]["changes"])
    ):
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(409, "The reviewed diff changed. Request a fresh proposal.")
    if row.expires_at <= datetime.now(UTC):
        queue.finish(db, row, "expired", None)
        raise HTTPException(409, "Proposal expired")
    result = PolicyApplier(db, account_id=account, actor_id=actor).apply(
        patch, commit=False
    )
    if not result.success:
        queue.fail_import(db, row, actor)
        raise HTTPException(422, "Policy import failed. Review the current policy.")
    queue.finish(db, row, "applied", actor)
    _record_applied_version(db, str(account), actor, patch.metadata.name, result)
    return display(row)

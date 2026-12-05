"""Human review of evidence-backed changes to flow definitions."""

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastmcp.exceptions import ToolError
from pydantic import Field, ValidationError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_flow,
    crud_user,
    flow_change_proposal,
)
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.schemas.flow_change import (
    ClosedModel,
    HumanProposalReview,
    ProposalPage,
    ReviewStatus,
    ReviewGrant,
    RunSettings,
    VerifiedProposal,
)
from preloop.services.flow_definition_tools import _digest, _display, validated_change
from preloop.services.flow_review_scope import project_visible, visible_targets
from preloop.services.mcp_config_service import DEFAULT_TOOL_SERVER, MCPConfigService
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()
Db = Annotated[Session, Depends(get_db_session)]


def human_session(user: models.User = Depends(get_current_active_user)) -> models.User:
    """Require a signed-in console session for operator decisions.

    API keys, paired channel actions and CLI login tokens (JWTs carrying a
    ``sid`` claim for a ``cli_session`` row) are rejected: only a person in
    the console may set the review grant or decide a proposal.
    """
    if (
        not vars(user).get("_auth_session_digest")
        or vars(user).get("_auth_cli_session")
        or vars(user).get("_auth_api_key")
        or vars(user).get("_auth_bound_channel_action")
    ):
        raise HTTPException(403, "Sign in to review flow changes")
    return user


Human = Annotated[models.User, Depends(human_session)]


class Decision(ClosedModel):
    """The decision binds the note to the immutable digest in the route."""

    decision: Literal["accept", "reject"]
    note: str = Field(min_length=1, max_length=2000)


def _flow(
    db: Session, user: models.User, flow_id: UUID, lock: bool = False
) -> models.Flow:
    """Resolve visible account flows and optionally lock the latest configuration."""
    flow = crud_flow.get(db, id=flow_id, account_id=user.account_id, for_update=lock)
    if not flow or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        raise HTTPException(404, "Flow unavailable")
    return flow


@router.get("/flows/{flow_id}/review-grant")
@require_permission("view_flows")
def get_review_grant(flow_id: UUID, db: Db, current_user: Human) -> ReviewGrant:
    """Read the operator grant on the reviewing flow."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    return ReviewGrant.model_validate(
        _flow(db, current_user, flow_id).review_grant or {}
    )


@router.put("/flows/{flow_id}/review-grant")
@require_permission("edit_flows")
def set_review_grant(
    flow_id: UUID, grant: ReviewGrant, db: Db, current_user: Human
) -> ReviewGrant:
    """Authorize a project, selected flows, or the account for future reviews."""
    ensure_permission_in_oss(db, current_user, "edit_flows")
    flow = _flow(db, current_user, flow_id, lock=True)
    for target in [*grant.flow_ids, *grant.exclude_flow_ids]:
        _flow(db, current_user, target)
    if grant.project_id and not project_visible(
        db, current_user.account_id, grant.project_id
    ):
        raise HTTPException(404, "Project unavailable")
    value = grant.model_dump(mode="json")
    crud_flow.set_review_grant(db, flow=flow, grant=value)
    crud_audit_log.log_action(
        db,
        account_id=current_user.account_id,
        user_id=current_user.id,
        action="flow_review_scope_updated",
        status="success",
        resource_type="flow",
        resource_id=str(flow_id),
        details=value,
    )
    return grant


def _detail(row: models.FlowChangeProposal) -> dict[str, Any]:
    """Never expose unverified bytes as an approvable diff."""
    if _digest(row.document) != row.digest:
        raise HTTPException(409, "Proposal integrity check failed")
    return {
        "digest": row.digest,
        "status": row.status,
        "note": row.note,
        "decided_at": row.decided_at,
        "applied_revision": row.applied_revision,
        "created_at": row.created_at,
        "document": _display(json.loads(row.document)),
    }


@router.get("/flow-change-proposals", response_model=ProposalPage)
@require_permission("view_flows")
def list_proposals(
    db: Db,
    current_user: Human,
    status: ReviewStatus | None = None,
    after: UUID | None = None,
    limit: int = Query(20, ge=1, le=50),
) -> dict[str, Any]:
    """List reviewable changes and decisions in the signed-in account."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    rows = flow_change_proposal.list_reviews(
        db,
        account_id=current_user.account_id,
        status="applied" if status == "accepted" else status,
        after=after,
        limit=limit + 1,
    )
    page = rows[:limit]
    targets = crud_flow.review_targets(
        db,
        account_id=current_user.account_id,
        project_id=None,
        ids=[row.flow_id for row in page],
        limit=limit,
    )
    visible = {
        f.id: f for f in filter_viewable(db, current_user, VISIBLE_FLOW, targets)
    }
    items = []
    for row in page:
        target = visible.get(row.flow_id)
        if target:
            items.append({**_detail(row), "flow_name": _display(target.name)})
    return {
        "proposals": items,
        "next_after": rows[limit - 1].id if len(rows) > limit else None,
    }


@router.get("/flow-change-proposals/{digest}", response_model=HumanProposalReview)
@require_permission("view_flows")
def get_proposal(digest: str, db: Db, current_user: Human) -> dict[str, Any]:
    """Open one proposal by its exact canonical digest."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    row = flow_change_proposal.by_digest(
        db, account_id=current_user.account_id, digest=digest
    )
    if not row:
        raise HTTPException(404, "Proposal unavailable")
    flow = _flow(db, current_user, row.flow_id)
    return {**_detail(row), "flow_name": _display(flow.name)}


@router.post(
    "/flow-change-proposals/{digest}/decision", response_model=HumanProposalReview
)
@require_permission("edit_flows")
def decide_proposal(
    digest: str, decision: Decision, db: Db, current_user: Human
) -> dict[str, Any]:
    """Serialize acceptance, revision update, immutable decision and audit."""
    ensure_permission_in_oss(db, current_user, "edit_flows")
    # Discover immutable participants first, then use the same flow-before-
    # proposal lock order as a submission retrying its canonical digest.
    candidate = flow_change_proposal.by_digest(
        db, account_id=current_user.account_id, digest=digest
    )
    if not candidate:
        raise HTTPException(404, "Proposal unavailable")
    participants = (candidate.flow_id, candidate.proposer_flow_id)
    flow_ids = {candidate.flow_id}
    if candidate.proposer_flow_id and decision.decision == "accept":
        flow_ids.add(candidate.proposer_flow_id)
    locked = {fid: _flow(db, current_user, fid, lock=True) for fid in sorted(flow_ids)}
    row = flow_change_proposal.by_digest(
        db, account_id=current_user.account_id, digest=digest, lock=True
    )
    if not row or (row.flow_id, row.proposer_flow_id) != participants:
        raise HTTPException(409, "Proposal participants changed")
    document = _detail(row)["document"]
    flow = locked[row.flow_id]
    status = "applied" if decision.decision == "accept" else "rejected"
    if row.status != "pending":
        if (
            row.status == status
            and row.decided_by == current_user.id
            and row.note == _display(decision.note)
        ):
            return _detail(row)
        raise HTTPException(409, "Proposal is " + row.status)
    if status == "applied":
        try:
            doc = VerifiedProposal.model_validate(document)
        except ValidationError:
            raise HTTPException(
                409, "Proposal lacks verified revision evidence"
            ) from None
        if (
            doc.account_id != current_user.account_id
            or doc.flow_id != flow.id
            or doc.proposer_flow_id != row.proposer_flow_id
            or doc.proposer_flow_id == flow.id
            or doc.project_id != row.project_id
        ):
            raise HTTPException(409, "Proposal scope has changed")
        author = crud_user.get(
            db, id=doc.proposer_user_id, account_id=str(current_user.account_id)
        )
        caller = locked[doc.proposer_flow_id]
        allowed = MCPConfigService.validate_tool_access(
            DEFAULT_TOOL_SERVER,
            "propose_flow_change",
            cast(list[dict[str, str]], caller.allowed_mcp_tools or []),
        )
        if not author or not author.is_active or not allowed:
            raise HTTPException(409, "Review authority has changed")
        try:
            page, project, _ = visible_targets(
                db, author, caller, project_id=row.project_id, flow_id=row.flow_id
            )
            if (
                not page
                or project != row.project_id
                or not filter_viewable(db, author, VISIBLE_FLOW, [caller])
            ):
                raise ToolError("Review authority has changed")
            if flow.config_revision != doc.base_revision:
                status = "stale"
            else:
                edits = RunSettings.model_validate(doc.requested_changes)
                diff, patch = validated_change(db, current_user, flow, edits)
                if diff != doc.diff:
                    raise ToolError("Proposal diff has changed")
                crud_flow.update(
                    db,
                    db_obj=flow,
                    flow_in=patch,
                    account_id=current_user.account_id,
                    commit=False,
                )
        except (ToolError, ValidationError, ValueError):
            raise HTTPException(
                409, "Proposal no longer matches an authorized change"
            ) from None
    flow_change_proposal.record_decision(
        db,
        row=row,
        user=current_user,
        status=status,
        note=_display(decision.note),
        now=datetime.now(UTC),
        revision=cast(int, flow.config_revision) if status == "applied" else None,
    )
    if status == "stale":
        raise HTTPException(409, "Flow changed since proposal. Marked stale.")
    return _detail(row)

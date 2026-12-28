"""Human review of evidence-backed changes to flow definitions."""

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastmcp.exceptions import ToolError
from pydantic import AwareDatetime, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_flow,
    crud_user,
    flow_change_proposal,
    flow_history,
)
from preloop.models.crud.flow_decisions import require_current_permission
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.schemas.flow_change import (
    ClosedModel,
    HumanProposalReview,
    ProposalPage,
    ReviewGrant,
    ReviewStatus,
    RunSettings,
    VerifiedProposal,
)
from preloop.services.flow_definition_tools import _digest, _display, validated_change
from preloop.services.flow_review_scope import project_visible, visible_targets
from preloop.services.mcp_config_service import DEFAULT_TOOL_SERVER, MCPConfigService
from preloop.services.repository_context import Proposal as RepositoryContextProposal
from preloop.services.repository_context.preview import preview as preview_sources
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

    @field_validator("note")
    @classmethod
    def validate_note(cls, value: str) -> str:
        """Reject whitespace even for direct API callers."""
        if not value.strip():
            raise ValueError("Enter a decision note.")
        return value.strip()


def _flow(
    db: Session, user: models.User, flow_id: UUID, lock: bool = False
) -> models.Flow:
    """Resolve visible account flows and optionally lock the latest configuration."""
    flow = crud_flow.get(db, id=flow_id, account_id=user.account_id, for_update=lock)
    if not flow or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        raise HTTPException(404, "Flow unavailable")
    return flow


@router.post("/flows/{flow_id}/repository-context/preview")
@require_permission("edit_flows")
def preview_repository_context(
    flow_id: UUID, proposal: RepositoryContextProposal, db: Db, current_user: Human
) -> dict[str, Any]:
    """Check proposed read-only sources for one saved primary without granting access."""
    ensure_permission_in_oss(db, current_user, "edit_flows")
    flow = _flow(db, current_user, flow_id)
    try:
        return preview_sources(db, current_user, flow, proposal)
    except PermissionError:
        raise HTTPException(
            403, "Repository context preview requires an enabled account and its owner"
        ) from None
    except ValueError:
        raise HTTPException(
            400, "Check the saved primary and distinct, active GitHub App projects"
        ) from None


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


class ProposalSummary(ClosedModel):
    """Signed document identity and the fields needed by a collapsed row."""

    digest: str
    flow_id: UUID
    flow_name: str
    reason: str
    created_at: datetime
    status: ReviewStatus


class ProposalTarget(ClosedModel):
    """The proposals matching one authorized target in the current window."""

    id: UUID
    flow_name: str
    matched: int
    pending: int


class ProposalSummaryPage(ClosedModel):
    """A bounded page ordered by the chosen field and a unique tie breaker."""

    items: list[ProposalSummary]
    next_after: UUID | None


class ProposalTargetPage(ClosedModel):
    """A bounded page of matching targets ordered by name and id."""

    items: list[ProposalTarget]
    next_after: UUID | None


class ProposalCounts(ClosedModel):
    """Visible totals with and without the selected filters."""

    total: int
    matched: int
    pending: int
    targets: int
    matched_targets: int


def _filters(
    status: ReviewStatus | None = None,
    flow_id: UUID | None = None,
    since: AwareDatetime | None = None,
    q: str = Query("", max_length=200),
) -> flow_change_proposal.ReviewFilter:
    """Use one cutoff and literal search across pages, groups and totals."""
    return flow_change_proposal.ReviewFilter(status, flow_id, since, q)


Filters = Annotated[flow_change_proposal.ReviewFilter, Depends(_filters)]


@router.get("/flow-change-proposals/count", response_model=ProposalCounts)
@require_permission("view_flows")
def count_proposals(db: Db, current_user: Human, filters: Filters) -> dict[str, int]:
    """Count visible proposals and distinct targets independently of paging."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    return flow_change_proposal.review_counts(db, current_user, filters)


@router.get("/flow-change-proposals/targets", response_model=ProposalTargetPage)
@require_permission("view_flows")
def proposal_targets(
    db: Db,
    current_user: Human,
    filters: Filters,
    after: UUID | None = None,
    limit: int = Query(50, ge=1, le=50),
) -> dict[str, Any]:
    """Group by target inside the current search and time window."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    rows = flow_change_proposal.target_page(
        db, current_user, filters, after=after, limit=limit + 1
    )
    return {
        "items": [
            {
                "id": r.id,
                "flow_name": _display(r.name),
                "matched": r.matched,
                "pending": r.pending,
            }
            for r in rows[:limit]
        ],
        "next_after": rows[limit - 1].id if len(rows) > limit else None,
    }


@router.get("/flow-change-proposals/summaries", response_model=ProposalSummaryPage)
@require_permission("view_flows")
def proposal_summaries(
    db: Db,
    current_user: Human,
    filters: Filters,
    after: UUID | None = None,
    order: Literal["pending", "newest", "oldest", "flow"] = "pending",
    limit: int = Query(50, ge=1, le=50),
) -> dict[str, Any]:
    """Leave long diffs and citations for a fresh read of the selected digest."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    rows = flow_change_proposal.review_page(
        db, current_user, filters, after=after, limit=limit + 1, order=order
    )
    items = []
    for row, name, _ in rows[:limit]:
        if _digest(row.document) != row.digest:
            raise HTTPException(409, "Proposal integrity check failed")
        items.append(
            {
                "digest": row.digest,
                "flow_id": row.flow_id,
                "flow_name": _display(name),
                "reason": _display(json.loads(row.document)["reason"]),
                "created_at": row.created_at,
                "status": row.status,
            }
        )
    return {
        "items": items,
        "next_after": rows[limit - 1][0].id if len(rows) > limit else None,
    }


@router.get("/flow-change-proposals", response_model=ProposalPage)
@require_permission("view_flows")
def list_proposals(
    db: Db,
    current_user: Human,
    filters: Filters,
    after: UUID | None = None,
    limit: int = Query(20, ge=1, le=50),
) -> dict[str, Any]:
    """List reviewable changes and decisions in the signed-in account."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    rows = flow_change_proposal.review_page(
        db, current_user, filters, after=after, limit=limit + 1
    )
    return {
        "proposals": [
            {**_detail(row), "flow_name": _display(name), "current_revision": revision}
            for row, name, revision in rows[:limit]
        ],
        "next_after": rows[limit - 1][0].id if len(rows) > limit else None,
    }


def _verified_evidence(db: Session, doc: VerifiedProposal) -> bool:
    """Recheck the original fixed window, including deleted or changed citations."""
    evidence = doc.evidence
    scope: dict[str, Any] = dict(
        account_id=doc.account_id,
        flow_id=doc.flow_id,
        project_id=doc.project_id,
        start=evidence.start,
        end=evidence.end,
    )
    ids = evidence.execution_ids
    if ids and len(flow_history.rows(db, **scope, ids=ids, limit=len(ids))) != len(
        set(ids)
    ):
        return False
    stats = flow_history.aggregates(db, **scope)
    return bool(
        evidence.runs
        and stats["runs"] == evidence.runs
        and evidence.metric
        and evidence.value is not None
        and stats.get(evidence.metric) == evidence.value
    )


def _has_review_authority(
    db: Session, caller: models.Flow, doc: VerifiedProposal
) -> bool:
    """Check the current proposing grant on both preview and acceptance."""
    author = crud_user.get(db, id=doc.proposer_user_id, account_id=str(doc.account_id))
    if not author or not MCPConfigService.validate_tool_access(
        DEFAULT_TOOL_SERVER,
        "propose_flow_change",
        cast(list[dict[str, str]], caller.allowed_mcp_tools or []),
    ):
        return False
    try:
        require_current_permission(db, author, "edit_flows")
        page, project, _ = visible_targets(
            db, author, caller, project_id=doc.project_id, flow_id=doc.flow_id
        )
        return bool(
            page
            and project == doc.project_id
            and filter_viewable(db, author, VISIBLE_FLOW, [caller])
        )
    except (HTTPException, ToolError, ValidationError, ValueError):
        return False


@router.get("/flow-change-proposals/{digest}", response_model=HumanProposalReview)
@require_permission("view_flows")
def get_proposal(digest: str, db: Db, current_user: Human) -> dict[str, Any]:
    """Open one proposal by its exact canonical digest."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    row = flow_change_proposal.visible_review(db, current_user, digest)
    if not row:
        raise HTTPException(404, "Proposal unavailable")
    flow = _flow(db, current_user, row.flow_id)
    detail = _detail(row)
    caller = (
        _flow(db, current_user, row.proposer_flow_id) if row.proposer_flow_id else None
    )
    detail.update(
        flow_name=_display(flow.name),
        current_revision=flow.config_revision,
        source_name=_display(caller.name) if caller else None,
        source_revision=flow_change_proposal.source_revision(db, row),
        can_apply=False,
    )
    if row.status == "pending" and caller and detail["document"].get("version") == 2:
        doc = VerifiedProposal.model_validate(detail["document"])
        if (
            doc.account_id == current_user.account_id
            and doc.flow_id == flow.id
            and doc.proposer_flow_id == caller.id
            and doc.proposer_execution_id == row.proposer_execution_id
            and doc.proposer_flow_id != flow.id
            and _has_review_authority(db, caller, doc)
            and doc.project_id == row.project_id
            and doc.base_revision == flow.config_revision
            and _verified_evidence(db, doc)
        ):
            detail["can_apply"] = True
            if doc.access_changes:
                from preloop.services.proposal_access import proposal_samples

                detail["samples"] = proposal_samples(db, current_user, flow, doc)
    return detail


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
    candidate = flow_change_proposal.visible_review(db, current_user, digest)
    if not candidate:
        raise HTTPException(404, "Proposal unavailable")
    participants = (candidate.flow_id, candidate.proposer_flow_id)
    flow_ids = {candidate.flow_id}
    if candidate.proposer_flow_id:
        flow_ids.add(candidate.proposer_flow_id)
    locked = {fid: _flow(db, current_user, fid, lock=True) for fid in sorted(flow_ids)}
    row = flow_change_proposal.by_digest(
        db, account_id=current_user.account_id, digest=digest, lock=True
    )
    if not row or (row.flow_id, row.proposer_flow_id) != participants:
        raise HTTPException(409, "Proposal participants changed")
    require_current_permission(db, current_user, "edit_flows")
    if not flow_change_proposal.visible_review(db, current_user, digest):
        raise HTTPException(404, "Proposal unavailable")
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
            or doc.proposer_execution_id != row.proposer_execution_id
            or doc.proposer_flow_id == flow.id
            or doc.project_id != row.project_id
        ):
            raise HTTPException(409, "Proposal scope has changed")
        caller = locked[doc.proposer_flow_id]
        if not _has_review_authority(db, caller, doc):
            raise HTTPException(409, "Proposal no longer matches an authorized change")
        try:
            if flow.config_revision != doc.base_revision or not _verified_evidence(
                db, doc
            ):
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
        raise HTTPException(
            409, "Flow or evidence changed since proposal. Marked stale."
        )
    return _detail(row)

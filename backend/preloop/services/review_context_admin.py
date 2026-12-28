"""Owner approval for one upcoming same-repository GitHub event."""

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services import event_review
from preloop.services.review_context import ContextPin, _repository_identity
from preloop.services.review_context_grants import (
    ContextAudience,
    _scope,
    approve_context,
    preview_context,
)


class ReviewContextProposal(BaseModel):
    """The owner chooses files and recipients, never a URL or installation."""

    model_config = ConfigDict(extra="forbid")
    flow_id: UUID
    pr_number: int = Field(gt=0, strict=True)
    head_sha: str = Field(pattern="^[0-9a-f]{40}$")
    action: Literal["ready_for_review", "reopened"]
    sources: list[ContextPin] = Field(min_length=1, max_length=8)
    audience: ContextAudience


class ReviewContextApproval(ReviewContextProposal):
    preview_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    authorize_one_paid_comparison_per_execution: Literal[True]


async def administer(
    db: Session, actor: models.User, proposal: ReviewContextProposal
) -> dict[str, Any]:
    """Refresh all provider facts both at preview and under approval."""
    account = actor.account_id
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=account
    )
    flow = crud.crud_flow.get(db, id=proposal.flow_id, account_id=account, refresh=True)
    if not event_review.CONTEXT_RUNTIME_AVAILABLE or flow is None:
        raise PermissionError("Pinned review unavailable")
    if not all(pin.files for pin in proposal.sources):
        raise ValueError("Select required files")
    if not flow.ai_model or not flow.ai_model.credentials_secret_id:
        raise ValueError("Account API key required")
    ids: Any = flow.trigger_project_ids
    (project_id,) = ids or []
    project_id = UUID(str(project_id))
    known = crud.crud_ci_administration.active_account_projects(
        db, account_id=account, project_ids=[project_id]
    )
    if str(project_id) not in known:
        raise PermissionError("Project unavailable")
    project, tracker = known[str(project_id)]
    identifier, slug, installation = _repository_identity(project, tracker, account)
    tracker_id, url = tracker.id, tracker.url
    crud.crud_ci_execution.release_read(db)
    try:
        pull = await event_review.read_pull_request_for_event(
            tracker, identifier, proposal.pr_number
        )
    except event_review.EventReviewDeniedError:
        raise PermissionError("Pull request unavailable") from None
    ready = proposal.action == "ready_for_review"
    if pull.get("state") != "open" or pull.get("draft") is not ready:
        raise ValueError("Expected an open PR with matching draft state")
    base = pull.get("base") or {}
    if (
        not isinstance(base, dict)
        or not isinstance(base.get("sha"), str)
        or not isinstance(base.get("ref"), str)
    ):
        raise ValueError("Invalid pull request base")
    primary = EventReviewBinding(
        version=2,
        source="tracker_event",
        account_id=account,
        flow_id=proposal.flow_id,
        tracker_id=tracker_id,
        installation_id=installation,
        project_id=project_id,
        repository_identifier=identifier,
        repository_slug=slug,
        tracker_type="github",
        tracker_url=url,
        provider_pr_id=str(pull.get("id") or ""),
        pr_number=proposal.pr_number,
        head_sha=proposal.head_sha,
        base_sha=base["sha"],
        base_branch=base["ref"],
        event_type="pull_request_ready_for_review"
        if ready
        else "pull_request_reopened",
        action=proposal.action,
        delivery_id="preview",
        draft=False,
    )
    if not event_review.native_review_recovery_matches(
        primary.model_copy(update={"draft": ready}), pull
    ):
        raise ValueError("Pull request changed")
    snapshot = preview_context(
        db,
        actor=actor,
        primary=primary,
        pins=[p.model_dump(mode="json") for p in proposal.sources],
        audience=proposal.audience,
    )
    scope = _scope(db, snapshot, proposal.audience)
    digest = hashlib.sha256(
        json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if isinstance(proposal, ReviewContextApproval):
        if digest != proposal.preview_sha256:
            raise PermissionError("Preview changed")
        grant = approve_context(
            db,
            actor=actor,
            expected=snapshot,
            expected_scope=scope,
            audience=proposal.audience,
        )
        return {"grant_id": str(grant)}
    return {"scope": scope, "preview_sha256": digest}


def context_status(
    db: Session, actor: models.User, flow_id: UUID, *, clear_revision: int | None = None
) -> dict[str, Any]:
    """Recover a lost grant ID, or explicitly clear a disabled, revoked flow."""
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=actor.account_id
    )
    flow = crud.crud_flow.get(
        db,
        id=flow_id,
        account_id=actor.account_id,
        refresh=True,
        for_update=clear_revision is not None,
    )
    if flow is None:
        raise LookupError("Unknown flow")
    grant = crud.crud_review_context_grant.active(
        db, account_id=actor.account_id, flow_id=flow_id
    )
    if clear_revision is not None:
        if (
            grant is not None
            or flow.is_enabled
            or flow.config_revision != clear_revision
        ):
            raise PermissionError(
                "Disable the flow and revoke approval before clearing"
            )
        crud.crud_review_context_grant.clear(db, flow=flow)
    return {
        "flow_revision": flow.config_revision,
        "grant_id": str(grant.id) if grant else None,
        "scope": grant.scope if grant else None,
    }

"""Private approval and reauthorization for hosted pinned-source reviews."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.models.flow_execution import resolve_execution_agent_selection
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services.review_context import (
    RECEIPT_KEY,
    ContextSnapshot,
    resolve_context,
)


class ContextAudience(BaseModel):
    """The only exposure contract supported by the isolated controller."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", revalidate_instances="always"
    )
    model_id: UUID
    model_identifier: str = Field(min_length=1, max_length=255)
    provider: Literal["openai"]
    result: Literal["primary_pull_request_and_account"]
    artifacts: Literal["none"]
    logs: Literal["metadata_only"]


def _scope(
    db: Session, snapshot: ContextSnapshot, audience: ContextAudience
) -> dict[str, Any]:
    """Bind immutable PR and repository identities. Verified redeliveries may differ."""
    from preloop.services.flow_execution_limits import resolve_execution_limits
    from preloop.services.flow_review_scope import project_visible

    primary = snapshot.primary
    flow = crud.crud_flow.get(
        db, id=primary.flow_id, account_id=primary.account_id, refresh=True
    )
    model = flow.ai_model if flow is not None else None
    config: Any = flow.agent_config if flow is not None else None
    if (
        flow is None
        or flow.config_revision != snapshot.revision
        or flow.agent_type != "codex"
        or (flow.agent_config or {}) not in ({}, {"native_result": True})
        or flow.custom_commands
        or not resolve_execution_limits(config).is_empty
        or not all(source.pin.files for source in snapshot.sources)
        or model is None
        or model.account_id != primary.account_id
        or model.credential_type != "api_key"
        or model.credentials_secret is None
        or model.credentials_secret.account_id != primary.account_id
        or model.credentials_status != "active"
        or model.id != audience.model_id
        or model.model_identifier != audience.model_identifier
        or model.provider_name != audience.provider
        or model.endpoint_type != "direct"
        or model.api_endpoint
        or model.runner_id
        or model.model_parameters
        or model.meta_data
    ):
        raise PermissionError("Dependency audience changed or unavailable")
    for project_id in (
        primary.project_id,
        *(source.pin.project_id for source in snapshot.sources),
    ):
        if not project_visible(db, primary.account_id, project_id):
            raise PermissionError("Dependency project outside approved tracker scope")
    return {
        "version": 1,
        "revision": snapshot.revision,
        "credential_id": str(model.credentials_secret_id),
        "credential_version": model.credentials_version,
        "primary": primary.model_dump(
            mode="json", exclude={"delivery_id", "context_grant_id"}
        ),
        "audience": audience.model_dump(mode="json"),
        "sources": [
            {
                **source.pin.model_dump(mode="json"),
                "tracker_id": str(source.tracker_id),
                "installation_id": source.installation_id,
                "repository_identifier": source.repository_identifier,
                "repository_slug": source.repository_slug,
            }
            for source in snapshot.sources
        ],
    }


def preview_context(
    db: Session,
    *,
    actor: models.User,
    primary: EventReviewBinding,
    pins: list[dict[str, Any]],
    audience: ContextAudience,
) -> ContextSnapshot:
    """Resolve the proposed allowlist without editing a flow or minting any lease."""
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=primary.account_id
    )
    snapshot = resolve_context(db, primary, proposed=pins)
    if snapshot is None or primary.context_grant_id is not None:
        raise ValueError("Expected new pinned review sources")
    _scope(db, snapshot, ContextAudience.model_validate(audience))
    return snapshot


def approve_context(
    db: Session,
    *,
    actor: models.User,
    expected: ContextSnapshot,
    expected_scope: dict[str, Any] | None = None,
    audience: ContextAudience,
) -> UUID:
    """Approve an exact preview under a flow lock. Grant changes require revocation."""
    primary = expected.primary
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=primary.account_id
    )
    from preloop.services.event_review import CONTEXT_RUNTIME_AVAILABLE

    if not CONTEXT_RUNTIME_AVAILABLE:
        raise PermissionError("Pinned review context unavailable")
    flow = crud.crud_flow.get(
        db, id=primary.flow_id, account_id=primary.account_id, for_update=True
    )
    pins = [source.pin.model_dump(mode="json") for source in expected.sources]
    if (
        flow is None
        or primary.context_grant_id is not None
        or resolve_context(db, primary, proposed=pins) != expected
        or crud.crud_review_context_grant.active(
            db, account_id=primary.account_id, flow_id=primary.flow_id
        )
    ):
        raise PermissionError("Dependency approval changed or already exists")
    scope = _scope(db, expected, ContextAudience.model_validate(audience))
    if expected_scope is not None and scope != expected_scope:
        raise PermissionError("Dependency audience changed after preview")
    return crud.crud_review_context_grant.create(
        db,
        actor=actor,
        flow=flow,
        pins=pins,
        scope=scope,
    )


def revoke_context(db: Session, *, actor: models.User, grant_id: UUID) -> None:
    """Revoke one approval even when its model or projects are no longer available."""
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=actor.account_id
    )
    crud.crud_review_context_grant.revoke(db, actor=actor, grant_id=grant_id)


def _authorize(
    db: Session, primary: EventReviewBinding
) -> tuple[UUID, ContextSnapshot, ContextAudience]:
    """Recheck the original human, provider identities, PR, revision and model."""
    grant = crud.crud_review_context_grant.active(
        db, account_id=primary.account_id, flow_id=primary.flow_id
    )
    if (
        grant is None
        or grant.granted_by_user_id is None
        or (
            primary.context_grant_id is not None
            and primary.context_grant_id != grant.id
        )
        or not isinstance(grant.scope, dict)
    ):
        raise PermissionError("Dependency grant unavailable")
    actor = crud.crud_user.get(
        db, id=grant.granted_by_user_id, account_id=str(primary.account_id)
    )
    if actor is None:
        raise PermissionError("Dependency grant administrator unavailable")
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=primary.account_id
    )
    current = resolve_context(db, primary)
    audience = ContextAudience.model_validate(grant.scope.get("audience"))
    if current is None or grant.scope != _scope(db, current, audience):
        raise PermissionError("Dependency grant changed")
    return grant.id, current, audience


def bind_context_event(db: Session, primary: EventReviewBinding) -> EventReviewBinding:
    """Attach the grant only after signed event and provider identity validation."""
    grant_id, _, _ = _authorize(db, primary)
    return EventReviewBinding.model_validate(
        primary.model_copy(update={"context_grant_id": grant_id})
    )


def authorize_context_execution(
    db: Session,
    *,
    execution_id: UUID,
    account_id: UUID,
    phase: Literal["admission", "live", "verification"] = "admission",
) -> ContextSnapshot:
    """Require a fresh, directly admitted execution and the original active grant."""
    from preloop.services.event_review import CONTEXT_RUNTIME_AVAILABLE

    if not CONTEXT_RUNTIME_AVAILABLE:
        raise PermissionError("Pinned review context unavailable")
    execution = crud.crud_flow_execution.get(
        db, id=execution_id, account_id=str(account_id), refresh=True
    )
    if execution is None:
        raise PermissionError("Dependency execution unavailable")
    primary = EventReviewBinding.model_validate(execution.ci_review_binding)
    if (
        primary.context_grant_id is None
        or primary.account_id != account_id
        or execution.flow_id != primary.flow_id
        or execution.webhook_delivery_key != f"delivery:{primary.delivery_id}"
        or execution.ci_principal_id
        or execution.initiating_ci_key_id
        or execution.parent_execution_id
        or execution.root_execution_id
        or execution.batch_id
        or execution.retry_of_execution_id
        or execution.delegation_depth != 0
    ):
        raise PermissionError("Dependency execution provenance changed")
    live = crud.crud_flow_execution.LIVE_LAUNCH_STATUSES
    statuses = {
        "admission": {"PENDING", *live},
        "live": live,
        "verification": {"SUCCEEDED", "FAILED", *live},
    }
    if execution.status not in statuses[phase] or (
        phase != "verification" and RECEIPT_KEY in (execution.startup_receipt or {})
    ):
        raise PermissionError("Dependency execution is not live or already recorded")
    _, snapshot, audience = _authorize(db, primary)
    details = execution.trigger_event_details
    if not isinstance(details, dict):
        raise PermissionError("Dependency trigger details unavailable")
    agent, model_id = resolve_execution_agent_selection(
        details,
        flow_agent_type="codex",
        flow_ai_model_id=str(audience.model_id),
    )
    if (
        execution.flow_revision != snapshot.revision
        or agent != "codex"
        or str(model_id) != str(audience.model_id)
    ):
        raise PermissionError("Dependency execution revision or audience changed")
    return snapshot

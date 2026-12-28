"""Human-only native restricted CI provisioning and safe metadata/recovery."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.flow_preconditions import (
    CONDITIONAL_RESPONSES,
    IF_MATCH_DESCRIPTION,
    if_match_condition,
    precondition_failed,
    set_flow_etag,
)
from preloop.models import crud, models
from preloop.models.crud import agent_directory
from preloop.models.crud.ci_administration import CiSharedFlowError
from preloop.models.crud.ci_principal import CiProjectMismatchError
from preloop.models.db.session import get_db_session
from preloop.models.schemas.flow_revision import FlowRevisionMismatchError
from preloop.schemas.ci_administration import (
    CiAdminCapabilities,
    CiAdminCreate,
    CiAdminDispatchSubscription,
    CiAdminDispatchToken,
    CiAdminIdentityRead,
    CiAdminIssue,
    CiAdminIssued,
    CiAdminKeyIssued,
    CiAdminPreview,
    CiAdminRotate,
    CiAdminSubscription,
    CiAdminUpdate,
    CiSharedFlowRead,
    CiSharedFlowUpdate,
)
from preloop.schemas.webhook_endpoint import (
    WebhookEndpointCreated,
    WebhookEndpointRead,
)
from preloop.services.review_context_admin import (
    ReviewContextApproval,
    ReviewContextProposal,
    administer,
    context_status,
)
from preloop.services.review_context_grants import revoke_context

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ci-identities", tags=["Restricted CI administration"])
T = TypeVar("T")


def _call(operation: Callable[[], T]) -> T:
    """Keep public errors generic and prevent secrets in error/log projections."""
    try:
        return operation()
    except PermissionError:
        raise HTTPException(403, "CI administration denied") from None
    except LookupError:
        raise HTTPException(404, "CI resource not found") from None
    except CiSharedFlowError as error:
        # Fixed sentences only; see CiSharedFlowError.
        raise HTTPException(409, str(error)) from None
    except CiProjectMismatchError:
        raise HTTPException(
            400,
            "Shared CI requires matching checkout and trigger projects. Check trigger_selected in the shared flow.",
        ) from None
    except ValueError:
        raise HTTPException(
            400, "Invalid CI administration request or resource binding"
        ) from None
    except (RuntimeError, SQLAlchemyError) as error:
        logger.warning("CI administration unavailable (%s)", type(error).__name__)
        raise HTTPException(503, "Restricted CI setup is not available") from None


def _context_call(
    db: Session, actor: models.User, proposal: ReviewContextProposal
) -> dict[str, Any]:
    try:
        # FastAPI dispatches both sync routes to a worker. Keep the ORM
        # operations on that thread on both sides of the provider request.
        return asyncio.run(administer(db, actor, proposal))
    except PermissionError:
        raise HTTPException(
            403, "Pinned review approval unavailable or changed"
        ) from None
    except (ValueError, TypeError):
        raise HTTPException(
            400, "Check the dedicated flow, model, selected files and pull request"
        ) from None
    except (RuntimeError, SQLAlchemyError):
        raise HTTPException(503, "Pinned review unavailable") from None


@router.get("/review-context/flows/{flow_id}")
def pinned_review_status(
    flow_id: UUID,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Read the recorded approval. Authorization is checked again for each use."""
    return _call(lambda: context_status(db, actor, flow_id))


@router.delete("/review-context/flows/{flow_id}")
def clear_pinned_review(
    flow_id: UUID,
    revision: int = Query(ge=1),
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Remove pins after disabling the flow and revoking the grant."""
    return _call(lambda: context_status(db, actor, flow_id, clear_revision=revision))


@router.post("/review-context/preview")
def preview_pinned_review(
    payload: ReviewContextProposal,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview a dedicated hosted review without starting it or approving access."""
    return _context_call(db, actor, payload)


@router.post("/review-context/approve")
def approve_pinned_review(
    payload: ReviewContextApproval,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Approve an unchanged owner preview for the next matching PR event."""
    return _context_call(db, actor, payload)


@router.delete("/review-context/{grant_id}", status_code=204)
def revoke_pinned_review(
    grant_id: UUID,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Stop pinned reviews without falling back to primary-only publication."""
    _call(lambda: revoke_context(db, actor=actor, grant_id=grant_id))
    return Response(status_code=204)


@router.get("/capabilities", response_model=CiAdminCapabilities)
def capabilities(
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminCapabilities:
    """Report rollout readiness and current human view/manage authority."""
    return _call(lambda: crud.crud_ci_administration.capabilities(db, actor=actor))


@router.post("/preview")
def preview(
    payload: CiAdminPreview,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Validate the actual dedicated hosted binding before creating secrets."""
    return _call(
        lambda: crud.crud_ci_administration.preview(
            db, actor=actor, grant=payload.grant
        )
    )


@router.get("", response_model=list[CiAdminIdentityRead])
def list_identities(
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[CiAdminIdentityRead]:
    """List only safe account-local metadata the human may currently view."""
    return _call(lambda: crud.crud_ci_administration.list(db, actor=actor))


@router.post("", response_model=CiAdminIssued, status_code=201)
def create_identity(
    payload: CiAdminCreate,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminIssued:
    """Create one stable principal and return its initial token exactly once."""

    return _call(
        lambda: crud.crud_ci_administration.create(db, actor=actor, payload=payload)
    )


@router.get("/shared-flows/{flow_id}", response_model=CiSharedFlowRead)
def get_shared_flow(
    flow_id: UUID,
    response: Response,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiSharedFlowRead:
    """Read which projects a flow admits for restricted CI.

    Human administrators only. A CI credential cannot call this route, so an
    identity cannot learn which other projects share its flow.
    """
    shared = _call(
        lambda: crud.crud_ci_administration.shared_flow(
            db, actor=actor, flow_id=flow_id
        )
    )
    set_flow_etag(response, shared.revision)
    return shared


@router.put(
    "/shared-flows/{flow_id}",
    response_model=CiSharedFlowRead,
    responses=CONDITIONAL_RESPONSES,
)
def put_shared_flow(
    flow_id: UUID,
    payload: CiSharedFlowUpdate,
    response: Response,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    if_match: str | None = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
) -> CiSharedFlowRead:
    """Replace the project allowlist of a shared read-only review flow.

    The flow must already be an enabled read-only review flow
    (``git_clone_config.publication_mode: read_only``) in the caller's
    account. ``project_ids`` is the complete new allowlist; every project
    must be an active project of the same account on a GitHub App tracker.
    Preloop writes one clone repository per project, from the project's own
    tracker, and the matching trigger projects.

    Admitting a project grants nothing by itself: provision a CI identity for
    that project and this flow. Each identity stays bound to one project and
    can start and read only its own executions. Removing a project denies
    every identity bound to it from its next request on. A dedicated flow
    that still has identities bound to it is refused with 409; retire them
    first, because an identity's binding mode is fixed at provisioning.

    The allowlist is part of the flow's configuration: a successful PUT
    moves the flow's revision, returned as ``revision`` and in the ``ETag``
    header. With ``If-Match`` the PUT applies only at that revision and is
    refused with 412 otherwise.
    """
    expected = if_match_condition(if_match)
    try:
        shared = _call(
            lambda: crud.crud_ci_administration.share_flow(
                db,
                actor=actor,
                flow_id=flow_id,
                payload=payload,
                expected_revision=expected,
            )
        )
    except FlowRevisionMismatchError as exc:
        raise precondition_failed(exc.current_revision) from None
    set_flow_etag(response, shared.revision)
    return shared


@router.post("/directory", response_model=CiAdminIdentityRead, status_code=201)
def create_ci_binding(
    payload: CiAdminCreate,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminIdentityRead:
    """Create a restricted CI identity without issuing an initial credential."""
    return _call(
        lambda: crud.crud_ci_administration.create_without_key(
            db, actor=actor, payload=payload
        )
    )


@router.get("/directory")
def list_ci_directory(
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    count: bool = False,
    limit: int = Query(50, ge=1, le=50),
    cursor: str | None = Query(None, max_length=8192),
    query: str = Query("", max_length=256),
    state: str = "",
    sort: str = "name",
    action: str = "",
    expiry: str = "",
    identify: str = "",
) -> dict[str, Any]:
    """Read key and binding metadata without materializing issued credentials."""
    return _call(
        lambda: agent_directory.ci_directory(
            db,
            actor,
            count=count,
            limit=limit,
            cursor=cursor,
            query=query,
            state=state,
            sort=sort,
            action=action,
            expiry=expiry,
            identify=identify,
        )
    )


@router.get("/{principal_id}", response_model=CiAdminIdentityRead)
def get_identity(
    principal_id: UUID,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminIdentityRead:
    """Read safe metadata including revoked/expired key recovery identifiers."""
    return _call(
        lambda: crud.crud_ci_administration.get(
            db, actor=actor, principal_id=principal_id
        )
    )


@router.patch("/{principal_id}", response_model=CiAdminIdentityRead)
def update_identity(
    principal_id: UUID,
    payload: CiAdminUpdate,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminIdentityRead:
    """Narrow/disable or explicitly change a grant without moving its resources."""

    def change() -> CiAdminIdentityRead:
        row = crud.crud_ci_administration.change(
            db, actor=actor, principal_id=principal_id, payload=payload
        )
        return crud.crud_ci_administration.project_metadata(db, principal=row)

    return _call(change)


@router.post("/{principal_id}/retire", response_model=CiAdminIdentityRead)
def retire_identity(
    principal_id: UUID,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminIdentityRead:
    """Permanently disable an identity and release its flow binding.

    All keys are revoked and the identity can never be re-enabled. Its grant,
    execution attribution and audit history are kept, and the flow it was
    bound to can then be deleted. Provision a new identity to resume CI.
    """

    def retire() -> CiAdminIdentityRead:
        row = crud.crud_ci_administration.retire(
            db, actor=actor, principal_id=principal_id
        )
        return crud.crud_ci_administration.project_metadata(db, principal=row)

    return _call(retire)


@router.post("/{principal_id}/keys", response_model=CiAdminKeyIssued, status_code=201)
def issue_key(
    principal_id: UUID,
    payload: CiAdminIssue,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminKeyIssued:
    """Issue a replacement key after expiry/revocation without changing ownership."""
    return _call(
        lambda: crud.crud_ci_administration.issue(
            db, actor=actor, principal_id=principal_id, payload=payload
        )
    )


@router.post("/{principal_id}/keys/{key_id}/rotate", response_model=CiAdminKeyIssued)
def rotate_key(
    principal_id: UUID,
    key_id: UUID,
    payload: CiAdminRotate,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CiAdminKeyIssued:
    """Atomically revoke one valid key and return its replacement token once."""
    return _call(
        lambda: crud.crud_ci_administration.rotate(
            db, actor=actor, principal_id=principal_id, key_id=key_id, payload=payload
        )
    )


@router.delete("/{principal_id}/keys/{key_id}", status_code=204)
def revoke_key(
    principal_id: UUID,
    key_id: UUID,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Revoke authentication without deleting principal-owned resources."""
    _call(
        lambda: crud.crud_ci_administration.revoke(
            db, actor=actor, principal_id=principal_id, key_id=key_id
        )
    )
    return Response(status_code=204)


@router.post(
    "/{principal_id}/subscriptions",
    response_model=WebhookEndpointCreated,
    status_code=201,
)
def create_subscription(
    principal_id: UUID,
    payload: CiAdminSubscription,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WebhookEndpointCreated:
    """Human-authorize a stable principal callback; no machine impersonation token."""
    from preloop.api.endpoints.event_webhooks import _to_read

    def create() -> WebhookEndpointCreated:
        endpoint, secret = crud.crud_ci_administration.create_subscription(
            db, actor=actor, principal_id=principal_id, payload=payload
        )
        return WebhookEndpointCreated(**_to_read(endpoint).model_dump(), secret=secret)

    return _call(create)


@router.get(
    "/{principal_id}/github-dispatch-subscriptions",
    response_model=list[WebhookEndpointRead],
)
def list_github_dispatch_subscriptions(
    principal_id: UUID,
    response: Response,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[WebhookEndpointRead]:
    """List this identity's GitHub repository_dispatch subscriptions.

    Neither the signing secret nor the GitHub token is ever returned; only
    whether a dispatch credential is configured.

    Args:
        principal_id: CI identity whose subscriptions are listed.
        response: Response used to set the ``X-Total-Count`` header.
        actor: Authenticated human user.
        db: Database session.

    Returns:
        Safe projections of the identity's dispatch subscriptions.
    """
    from preloop.api.endpoints.event_webhooks import _to_read

    rows = _call(
        lambda: crud.crud_ci_administration.list_dispatch_subscriptions(
            db, actor=actor, principal_id=principal_id
        )
    )
    response.headers["X-Total-Count"] = str(len(rows))
    return [_to_read(row) for row in rows]


@router.post(
    "/{principal_id}/github-dispatch-subscriptions",
    response_model=WebhookEndpointCreated,
    status_code=201,
)
def create_github_dispatch_subscription(
    principal_id: UUID,
    payload: CiAdminDispatchSubscription,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WebhookEndpointCreated:
    """Deliver this identity's completion as a GitHub repository_dispatch.

    The dispatch is sent to the identity's bound GitHub repository with the
    given ``event_type``. Its ``client_payload`` carries the signed
    ``flow.execution.finished`` envelope; verify it with the signing secret
    returned once in this response. The GitHub token needs ``contents: write``
    on that repository; it is stored encrypted, never returned and never
    passed to an execution.
    """
    from preloop.api.endpoints.event_webhooks import _to_read

    def create() -> WebhookEndpointCreated:
        endpoint, secret = crud.crud_ci_administration.create_dispatch_subscription(
            db, actor=actor, principal_id=principal_id, payload=payload
        )
        return WebhookEndpointCreated(**_to_read(endpoint).model_dump(), secret=secret)

    return _call(create)


@router.put(
    "/{principal_id}/github-dispatch-subscriptions/{endpoint_id}/token",
    response_model=WebhookEndpointRead,
)
def replace_github_dispatch_token(
    principal_id: UUID,
    endpoint_id: UUID,
    payload: CiAdminDispatchToken,
    actor: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WebhookEndpointRead:
    """Replace the stored GitHub dispatch token; the value is never returned."""
    from preloop.api.endpoints.event_webhooks import _to_read

    return _call(
        lambda: _to_read(
            crud.crud_ci_administration.replace_dispatch_token(
                db,
                actor=actor,
                principal_id=principal_id,
                endpoint_id=endpoint_id,
                payload=payload,
            )
        )
    )

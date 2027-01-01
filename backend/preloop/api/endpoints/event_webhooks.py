"""Outbound event webhooks: endpoint CRUD, test send, deliveries, replay.

Distinct from :mod:`preloop.api.endpoints.webhooks`, which receives inbound
tracker webhooks, and from the inbound flow trigger documented in
``docs/webhook-triggers.md``. This module is the other direction: Preloop
POSTing signed governance events to a customer's SIEM or GRC platform.

The delivery log is the operational surface: an integrator who is not
receiving events needs to see whether the event was queued, how many attempts
it took and what the receiver answered, without asking for a server log.

Every handler here is a plain ``def``. They all hold a synchronous session,
and FastAPI dispatches sync handlers on the anyio threadpool, so a wait for a
pool connection blocks a worker thread rather than the event loop
(``tests/api/test_event_loop_pool_wait.py`` ratchets that count).

Permissions reuse ``view_policies`` / ``manage_policies``. A webhook endpoint
is a governance egress control and sits beside policies in the console; a
brand new permission would need seeding in the RBAC role matrix, which is not
part of this change.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Callable, List, Optional, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import ValidationError
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.api.common import get_account_for_user
from preloop.models import crud, models
from preloop.models.crud import settings_lists
from preloop.models.crud.ci_principal import CiAuthorizationContext
from preloop.models.crud.ci_subscription import is_ci_endpoint, is_github_dispatch
from preloop.models.db.session import get_db_session
from preloop.models.models.webhook_endpoint import (
    DELIVERY_DEAD,
    SOURCE_ACCOUNT,
)
from preloop.schemas.ci_principal import CiAction
from preloop.schemas.ci_subscription import CiSubscriptionCreate, CiSubscriptionUpdate
from preloop.schemas.webhook_endpoint import (
    WebhookCatalogue,
    WebhookDeliveryRead,
    WebhookEndpointCreate,
    WebhookEndpointCreated,
    WebhookEndpointRead,
    WebhookEndpointUpdate,
    WebhookEventTypeInfo,
    WebhookReplayResult,
    WebhookTestSendResult,
)
from preloop.services.event_webhooks import outbox
from preloop.services.event_webhooks.events import (
    ENVELOPE_VERSION,
    EVENT_FLEET_FINDING,
    EVENT_TEST,
    EVENT_TYPE_DESCRIPTIONS,
    EVENT_TYPES_V1,
)
from preloop.services.event_webhooks.signing import (
    DEFAULT_TOLERANCE_SECONDS,
    SIGNATURE_HEADER,
    generate_secret,
    secret_hint,
)
from preloop.services.event_webhooks.targets import (
    INTERNAL_TARGET_MESSAGE,
    blocked_target_reason,
    is_internal_target,
)
from preloop.utils.encryption import encrypt_value
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/event-webhooks", tags=["Outbound Webhooks"])

VIEW_PERMISSION = "view_policies"
MANAGE_PERMISSION = "manage_policies"

# An account cannot register an unbounded number of endpoints: every event
# fans out to all of them, so the ceiling is a load control, not policy.
MAX_ENDPOINTS_PER_ACCOUNT = 20


def _account_for_actor(
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
) -> models.Account:
    """Resolve an actor account without authenticating machines as humans."""
    account = crud.crud_account.get(db, id=current_user.account_id)
    if account is None:
        raise HTTPException(401, "Account not found")
    return account


async def _raw_ci_body(request: Request) -> Any:
    """Retain raw fields which permissive human schemas otherwise discard."""
    if isinstance(getattr(request.state, "ci_context", None), CiAuthorizationContext):
        body = await request.body()
        try:
            raw = await request.json() if body else {}
            if request.method == "POST" and request.url.path.endswith("/endpoints"):
                CiSubscriptionCreate.model_validate(raw)
            elif request.method == "PATCH":
                CiSubscriptionUpdate.model_validate(raw)
            elif raw != {}:
                raise ValueError("This operation accepts no body overrides")
            return raw
        except ValueError:
            raise HTTPException(422, "Invalid callback request") from None
    return None


_OperationResult = TypeVar("_OperationResult")


def _ci_operation(operation: Callable[[], _OperationResult]) -> _OperationResult:
    """Translate safe CRUD failures without including provider/private values."""
    try:
        return operation()
    except (ValidationError, ValueError):
        raise HTTPException(422, "Invalid restricted CI subscription") from None
    except PermissionError:
        raise HTTPException(403, "Restricted CI authorization denied") from None
    except LookupError:
        raise HTTPException(404, "Webhook endpoint not found") from None


def _to_read(endpoint: models.WebhookEndpoint) -> WebhookEndpointRead:
    """Render an endpoint row for the API, without its secret."""
    from preloop.models.schemas.webhook_urls import (
        public_route_webhook_url,
        public_webhook_url,
    )

    return WebhookEndpointRead(
        id=endpoint.id,
        url=(
            public_webhook_url(endpoint.url)
            if endpoint.source == SOURCE_ACCOUNT
            else public_route_webhook_url(endpoint.url)
        ),
        description=endpoint.description,
        event_types=list(endpoint.event_types or []),
        active=bool(endpoint.active),
        source=endpoint.source,
        restricted_ci=is_ci_endpoint(endpoint),
        secret_hint=endpoint.secret_hint,
        created_by_user_id=endpoint.created_by_user_id,
        consecutive_failures=endpoint.consecutive_failures or 0,
        circuit_open=endpoint.circuit_opened_at is not None,
        last_delivery_status=endpoint.last_delivery_status,
        last_delivery_at=endpoint.last_delivery_at,
        last_response_code=endpoint.last_response_code,
        last_error=endpoint.last_error,
        created_at=getattr(endpoint, "created_at", None),
        delivery_kind=getattr(endpoint, "delivery_kind", None) or "http",
        dispatch_event_type=getattr(endpoint, "dispatch_event_type", None),
        # For projected reads, ck_webhook_endpoint_dispatch_settings guarantees
        # that exactly the GitHub dispatch rows have a stored credential.
        dispatch_credential_configured=(
            is_github_dispatch(endpoint)
            if "dispatch_token_encrypted" in inspect(endpoint).unloaded
            else bool(endpoint.dispatch_token_encrypted)
        ),
    )


def _get_owned(db: Session, account_id, endpoint_id: UUID) -> models.WebhookEndpoint:
    """Fetch an endpoint or 404. Scoping to the account is mandatory."""
    endpoint = db.execute(
        select(models.WebhookEndpoint).where(
            models.WebhookEndpoint.id == endpoint_id,
            models.WebhookEndpoint.account_id == account_id,
        )
    ).scalar_one_or_none()
    if endpoint is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Webhook endpoint not found"
        )
    return endpoint


def _reject_blocked_target(url: str) -> None:
    """Refuse an internal target when the deployment blocks them."""
    reason = blocked_target_reason(url)
    if is_internal_target(url):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=INTERNAL_TARGET_MESSAGE
        )
    if reason:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"This deployment refuses webhook targets in {reason} address "
                "space. Use a publicly routable URL."
            ),
        )


def _reject_shim_edit(endpoint: models.WebhookEndpoint, verb: str) -> None:
    """Shim rows mirror an approval route; they are edited over there."""
    if endpoint.source != SOURCE_ACCOUNT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "This endpoint is managed by an approval route. "
                f"{verb} the workflow's webhook_url instead."
            ),
        )


@router.get("/catalogue", response_model=WebhookCatalogue)
@require_permission(VIEW_PERMISSION)
def get_webhook_catalogue(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WebhookCatalogue:
    """Return the subscribable events and the delivery contract."""
    from preloop.plugins.base import get_plugin_manager

    fleet_enabled = (
        get_plugin_manager().get_enabled_features()["features"].get("fleet_coverage")
        is True
    )
    return WebhookCatalogue(
        version=ENVELOPE_VERSION,
        event_types=[
            WebhookEventTypeInfo(
                name=name, description=EVENT_TYPE_DESCRIPTIONS.get(name, "")
            )
            for name in EVENT_TYPES_V1
            if name != EVENT_FLEET_FINDING or fleet_enabled
        ],
        signature_header=SIGNATURE_HEADER,
        tolerance_seconds=DEFAULT_TOLERANCE_SECONDS,
        max_attempts=outbox.MAX_ATTEMPTS,
        retry_delays_seconds=list(outbox.RETRY_BASE_DELAYS),
    )


@router.get("/endpoints", response_model=List[WebhookEndpointRead] | dict[str, int])
@require_permission(VIEW_PERMISSION, ci_action=CiAction.READ_SUBSCRIPTION)
def list_webhook_endpoints(
    account: Annotated[models.Account, Depends(_account_for_actor)],
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
    raw_body: Any = Depends(_raw_ci_body),
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
    cursor: UUID | None = None,
    q: Annotated[str, Query(max_length=200)] = "",
    count_only: bool = False,
) -> list[WebhookEndpointRead] | dict[str, int]:
    """List this account's webhook endpoints, newest first.

    Includes the read-only rows the approval-workflow shim owns, so an
    operator can see why a legacy approval webhook is failing.
    """
    if isinstance(current_user, CiAuthorizationContext):
        return [
            _to_read(row)
            for row in _ci_operation(
                lambda: crud.crud_ci_subscription.list_owned(db, context=current_user)
            )
        ]

    rows = settings_lists.webhook_endpoints(
        db,
        account.id,
        search=q,
        cursor=cursor,
        limit=limit,
        count_only=count_only,
    )
    if isinstance(rows, dict):
        return rows
    return [_to_read(row) for row in rows]


@router.get("/endpoints/{endpoint_id}", response_model=WebhookEndpointRead)
@require_permission(VIEW_PERMISSION)
def get_webhook_endpoint(
    endpoint_id: UUID,
    account: Annotated[models.Account, Depends(_account_for_actor)],
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
    raw_body: Any = Depends(_raw_ci_body),
) -> WebhookEndpointRead:
    """Read one of this account's webhook endpoints, without its secret.

    Args:
        endpoint_id: Endpoint identifier.
        account: The actor's account.
        current_user: Human user or restricted CI authorization context.
        db: Database session.
        raw_body: Validated restricted CI body; a read accepts none.

    Returns:
        The endpoint's safe projection.

    Raises:
        HTTPException: 404 when the endpoint is unknown or another account's;
            403 for a restricted CI key.
    """
    # Restricted CI keys stay on the reviewed machine-route ceiling, which
    # covers the collection read but not this single-endpoint read.
    if isinstance(current_user, CiAuthorizationContext):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="CI access denied"
        )

    endpoint = crud.crud_ci_subscription.get_for_account(
        db, account_id=account.id, endpoint_id=endpoint_id
    )
    if endpoint is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Webhook endpoint not found"
        )
    return _to_read(endpoint)


@router.post(
    "/endpoints",
    response_model=WebhookEndpointCreated,
    status_code=status.HTTP_201_CREATED,
)
@require_permission(MANAGE_PERMISSION, ci_action=CiAction.CREATE_SUBSCRIPTION)
def create_webhook_endpoint(
    payload: WebhookEndpointCreate,
    account: Annotated[models.Account, Depends(_account_for_actor)],
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
    raw_body: Any = Depends(_raw_ci_body),
):
    """Create an endpoint and return its signing secret, once."""
    if isinstance(current_user, CiAuthorizationContext):
        endpoint, secret = _ci_operation(
            lambda: crud.crud_ci_subscription.create(
                db,
                context=current_user,
                payload=CiSubscriptionCreate.model_validate(raw_body),
                max_endpoints=MAX_ENDPOINTS_PER_ACCOUNT,
            )
        )
        return WebhookEndpointCreated(**_to_read(endpoint).model_dump(), secret=secret)

    ensure_permission_in_oss(db, current_user, "manage_policies")
    _reject_blocked_target(payload.url)
    existing = (
        db.execute(
            select(models.WebhookEndpoint).where(
                models.WebhookEndpoint.account_id == account.id,
                models.WebhookEndpoint.source == SOURCE_ACCOUNT,
            )
        )
        .scalars()
        .all()
    )
    if len(existing) >= MAX_ENDPOINTS_PER_ACCOUNT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"An account may register at most {MAX_ENDPOINTS_PER_ACCOUNT} "
                "webhook endpoints"
            ),
        )

    secret = generate_secret()
    endpoint = models.WebhookEndpoint(
        account_id=account.id,
        url=payload.url,
        description=payload.description,
        event_types=payload.event_types,
        active=payload.active,
        source=SOURCE_ACCOUNT,
        secret_encrypted=encrypt_value(secret),
        secret_hint=secret_hint(secret),
        created_by_user_id=current_user.id,
    )
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)

    return WebhookEndpointCreated(**_to_read(endpoint).model_dump(), secret=secret)


@router.patch("/endpoints/{endpoint_id}", response_model=WebhookEndpointRead)
@require_permission(MANAGE_PERMISSION, ci_action=CiAction.UPDATE_SUBSCRIPTION)
def update_webhook_endpoint(
    endpoint_id: UUID,
    payload: WebhookEndpointUpdate,
    account: Annotated[models.Account, Depends(_account_for_actor)],
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
    raw_body: Any = Depends(_raw_ci_body),
):
    """Update an endpoint's URL, filter, description or active flag."""
    if isinstance(current_user, CiAuthorizationContext):
        endpoint = _ci_operation(
            lambda: crud.crud_ci_subscription.update_owned(
                db,
                context=current_user,
                endpoint_id=endpoint_id,
                payload=CiSubscriptionUpdate.model_validate(raw_body),
            )
        )
        return _to_read(endpoint)

    ensure_permission_in_oss(db, current_user, "manage_policies")
    endpoint = _get_owned(db, account.id, endpoint_id)
    _reject_shim_edit(endpoint, "Edit")

    fields = payload.model_dump(exclude_unset=True)
    if (
        is_ci_endpoint(endpoint)
        and "event_types" in fields
        and fields["event_types"] != endpoint.event_types
    ):
        raise HTTPException(422, "Restricted CI callback filter is immutable")
    if (
        is_github_dispatch(endpoint)
        and "url" in fields
        and fields["url"] != endpoint.url
    ):
        raise HTTPException(
            422, "A GitHub dispatch target follows the bound repository"
        )
    if fields.get("url"):
        _reject_blocked_target(fields["url"])
    for name, value in fields.items():
        setattr(endpoint, name, value)
    if "url" in fields or fields.get("active") is True:
        # An operator changing the URL or re-enabling the endpoint is fixing
        # something. Close the breaker so the fix is tried on the next tick.
        endpoint.consecutive_failures = 0
        endpoint.circuit_opened_at = None
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return _to_read(endpoint)


@router.delete("/endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
@require_permission(MANAGE_PERMISSION, ci_action=CiAction.DELETE_SUBSCRIPTION)
def delete_webhook_endpoint(
    endpoint_id: UUID,
    account: Annotated[models.Account, Depends(_account_for_actor)],
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
    raw_body: Any = Depends(_raw_ci_body),
):
    """Delete an endpoint and its delivery history."""
    if isinstance(current_user, CiAuthorizationContext):
        _ci_operation(
            lambda: crud.crud_ci_subscription.remove_owned(
                db, context=current_user, endpoint_id=endpoint_id
            )
        )
        return None

    ensure_permission_in_oss(db, current_user, "manage_policies")
    endpoint = _get_owned(db, account.id, endpoint_id)
    _reject_shim_edit(endpoint, "Clear")
    db.delete(endpoint)
    db.commit()
    return None


@router.post(
    "/endpoints/{endpoint_id}/secret/rotate", response_model=WebhookEndpointCreated
)
@require_permission(MANAGE_PERMISSION, ci_action=CiAction.ROTATE_SUBSCRIPTION_SECRET)
def rotate_webhook_endpoint_secret(
    endpoint_id: UUID,
    account: Annotated[models.Account, Depends(_account_for_actor)],
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    db: Session = Depends(get_db_session),
    raw_body: Any = Depends(_raw_ci_body),
) -> WebhookEndpointCreated:
    """Rotate the secret, returned once; queued sends use the current secret."""
    if isinstance(current_user, CiAuthorizationContext):
        if raw_body != {}:
            raise HTTPException(422, "Secret rotation accepts no overrides")
        endpoint, secret = _ci_operation(
            lambda: crud.crud_ci_subscription.rotate_secret(
                db,
                context=current_user,
                endpoint_id=endpoint_id,
            )
        )
    else:
        ensure_permission_in_oss(db, current_user, "manage_policies")
        endpoint, secret = _ci_operation(
            lambda: crud.crud_ci_subscription.rotate_human_secret(
                db,
                account_id=account.id,
                endpoint_id=endpoint_id,
            )
        )
    return WebhookEndpointCreated(**_to_read(endpoint).model_dump(), secret=secret)


@router.post("/endpoints/{endpoint_id}/test", response_model=WebhookTestSendResult)
@require_permission(MANAGE_PERMISSION)
def test_webhook_endpoint(
    endpoint_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Queue a ``webhook.test`` event for one endpoint.

    Queued, not sent: the response says the event is on its way, and the
    deliveries list says what the receiver actually answered. Reporting the
    outcome synchronously would mean putting an HTTP call back on the request
    path, which is the thing this change removed.
    """
    ensure_permission_in_oss(db, current_user, "manage_policies")
    endpoint = _get_owned(db, account.id, endpoint_id)
    # A shim row only ever carries the legacy approval body, so a v1 test
    # envelope posted there would tell the operator nothing about the
    # deliveries that endpoint actually gets.
    _reject_shim_edit(endpoint, "Test")
    if is_ci_endpoint(endpoint):
        raise HTTPException(
            422,
            "CI completion callbacks do not accept synthetic test events",
        )
    result = outbox.enqueue_event(
        db,
        account_id=account.id,
        event_type=EVENT_TEST,
        data={
            "message": "Test event from Preloop.",
            "endpoint_id": str(endpoint.id),
            "requested_by_user_id": str(current_user.id),
        },
        endpoints=[endpoint],
    )
    db.commit()
    if result.skipped_queue_full:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="The delivery queue for this account is full",
        )
    return WebhookTestSendResult(
        event_id=result.event_id,
        delivery_ids=result.delivery_ids,
        queued=len(result.delivery_ids),
    )


@router.get("/deliveries/dead-letter", response_model=List[WebhookDeliveryRead])
@require_permission(VIEW_PERMISSION)
def list_dead_letter_deliveries(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    limit: int = Query(50, ge=1, le=200),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """List deliveries that exhausted their retries."""
    rows = (
        db.execute(
            select(models.WebhookDelivery)
            .where(
                models.WebhookDelivery.account_id == account.id,
                models.WebhookDelivery.status == DELIVERY_DEAD,
            )
            .order_by(models.WebhookDelivery.updated_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return [WebhookDeliveryRead.model_validate(row) for row in rows]


@router.get("/deliveries", response_model=List[WebhookDeliveryRead] | dict[str, int])
@require_permission(VIEW_PERMISSION)
def list_webhook_deliveries(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    endpoint_id: Optional[UUID] = Query(None),
    delivery_status: Optional[str] = Query(
        None, description="pending, delivered or dead"
    ),
    limit: int = Query(50, ge=1, le=200),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    cursor: UUID | None = None,
    count_only: bool = False,
) -> list[WebhookDeliveryRead] | dict[str, int]:
    """List recent deliveries, newest first.

    Dead-lettered rows are visible here rather than only in a server log:
    they are the ones an operator needs to find and replay.
    """
    rows = settings_lists.webhook_deliveries(
        db,
        account.id,
        endpoint_id=endpoint_id,
        status=delivery_status,
        cursor=cursor,
        limit=limit,
        count_only=count_only,
    )
    if isinstance(rows, dict):
        return rows
    return [WebhookDeliveryRead.model_validate(row) for row in rows]


@router.post("/deliveries/{event_id}/replay", response_model=WebhookReplayResult)
@require_permission(MANAGE_PERMISSION)
def replay_webhook_event(
    event_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Re-queue one event id to every endpoint that already received it.

    The original rows are left alone: a replay is a new generation, so a
    dead-lettered attempt stays on the record.
    """
    ensure_permission_in_oss(db, current_user, "manage_policies")
    delivery_ids = outbox.replay_event(db, account_id=account.id, event_id=event_id)
    if not delivery_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No deliveries found for that event id",
        )
    db.commit()
    return WebhookReplayResult(
        event_id=event_id, delivery_ids=delivery_ids, queued=len(delivery_ids)
    )

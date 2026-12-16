"""Scoped Settings collections with independent counts and stable continuations."""

from typing import TypeVar
from uuid import UUID

from sqlalchemy import ColumnElement, String, case, cast, func, select, true, tuple_
from sqlalchemy.orm import Session, defer

from preloop.models import models

Row = TypeVar("Row", bound=models.Base)


def newest(
    db: Session,
    model: type[Row],
    scope: ColumnElement[bool],
    *,
    cursor: UUID | None,
    limit: int | None,
    count_only: bool,
    matches: ColumnElement[bool] = true(),
) -> list[Row] | dict[str, int]:
    """Seek within the authorized set, including when timestamps tie.

    Args:
        db: Request session.
        model: Collection to read.
        scope: Account, object and member visibility predicate.
        cursor: Last visible row on the preceding page.
        limit: Page size, omitted for legacy unpaged reads.
        count_only: Return counts without materializing any rows.
        matches: Optional user filter, applied before paging.

    Returns:
        Newest first rows or matched and authorized totals.
    """
    if count_only:
        matched, total = db.execute(
            select(func.count().filter(matches), func.count())
            .select_from(model)
            .where(scope)
        ).one()
        return {"matched": matched, "total": total}

    query = select(model).where(scope, matches)
    if cursor:
        boundary = (
            select(model.created_at, model.id)
            .where(scope, matches, model.id == cursor)
            .correlate(None)
            .scalar_subquery()
        )
        query = query.where(tuple_(model.created_at, model.id) < boundary)
    if model is models.WebhookDelivery:
        query = query.options(defer(models.WebhookDelivery.payload))
    if model is models.WebhookEndpoint:
        query = query.options(
            defer(models.WebhookEndpoint.secret_encrypted),
            defer(models.WebhookEndpoint.dispatch_token_encrypted),
        )
    return list(
        db.scalars(
            query.order_by(model.created_at.desc(), model.id.desc()).limit(limit)
        )
    )


def webhook_endpoints(
    db: Session,
    account_id: UUID,
    *,
    search: str,
    cursor: UUID | None,
    limit: int | None,
    count_only: bool,
) -> list[models.WebhookEndpoint] | dict[str, int]:
    """Search displayed facts only. A URL's path and query may be credentials."""
    endpoint = models.WebhookEndpoint
    state = case(
        (~endpoint.active, "Paused"),
        (endpoint.circuit_opened_at.is_not(None), "Circuit open"),
        (endpoint.last_delivery_status == "dead", "Failing"),
        (endpoint.last_delivery_status == "delivered", "Delivering"),
        else_="No traffic yet",
    )
    origin = func.substring(endpoint.url, r"^https?://[^/?#@]+(?=[/?#]|$)")
    facts = func.concat_ws(
        " ", origin, endpoint.description, state, cast(endpoint.event_types, String)
    )
    return newest(
        db,
        endpoint,
        endpoint.account_id == account_id,
        cursor=cursor,
        limit=limit,
        count_only=count_only,
        matches=facts.icontains(search.strip(), autoescape=True)
        if search.strip()
        else true(),
    )


def webhook_deliveries(
    db: Session,
    account_id: UUID,
    *,
    endpoint_id: UUID | None,
    status: str | None,
    cursor: UUID | None,
    limit: int,
    count_only: bool,
) -> list[models.WebhookDelivery] | dict[str, int]:
    """Keep the endpoint predicate on both totals and delivery rows."""
    delivery = models.WebhookDelivery
    scope = delivery.account_id == account_id
    if endpoint_id is not None:
        scope = scope & (delivery.endpoint_id == endpoint_id)
    return newest(
        db,
        delivery,
        scope,
        cursor=cursor,
        limit=limit,
        count_only=count_only,
        matches=delivery.status == status if status else true(),
    )

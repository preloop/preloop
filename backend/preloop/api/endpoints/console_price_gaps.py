"""Unpriced-model gaps for the console: diagnosis and per-person dismissal.

Reading a gap needs ``view_cost``, the same right that shows it in the
Inbox. Dismissing one is a personal choice about what the caller is shown,
so it needs only that read right and never hides the gap from anyone else.
Nothing here writes usage, spend or prices.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import get_user_permissions
from preloop.models import models
from preloop.models.crud import price_gap
from preloop.models.db.session import get_db_session
from preloop.models.gateway_usage import (
    MODEL_ALIAS_MAX_LENGTH,
    PRICE_GAP_ITEM_ID_MAX_LENGTH,
)
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services.configuration_gating import configuration_capabilities
from preloop.services.price_gap_access import model_access
from preloop.utils.permissions import members_have_full_access

router = APIRouter()

PriceGapItemId = Annotated[
    str, Path(min_length=7, max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH, pattern=r"^price:")
]


class PriceGapDismissRequest(BaseModel):
    """What the person looked at when they dismissed the gap."""

    fingerprint: str = Field(min_length=1, max_length=64)
    last_at: datetime = Field(
        description="Latest unpriced request shown to the person (UTC)."
    )


def _rights(db: Session, user: models.User) -> dict[str, bool]:
    """Resolve the caller's rights that shape what a gap offers."""
    held = None if members_have_full_access() else set(get_user_permissions(user, db))
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)

    def can(action: str) -> bool:
        return (held is None or action in held) and authorize(context, action).allowed

    features = get_plugin_manager().get_enabled_features()["features"]
    overrides = features.get("model_price_overrides") is True and bool(
        configuration_capabilities(db, str(user.account_id)).get("custom_model_prices")
    )
    return {
        "view_cost": can("view_cost"),
        "edit_ai_models": can("edit_ai_models"),
        "manage_budgets": can("manage_budgets"),
        "overrides": overrides,
    }


def _project(gap: price_gap.PriceGap, rights: dict[str, bool]) -> dict[str, Any]:
    return {
        "id": gap.item_id,
        "model_alias": gap.alias,
        "requests": gap.requests,
        "first_at": gap.first_at.isoformat(),
        "last_at": gap.last_at.isoformat(),
        "providers": gap.providers,
        # Requests that name no model id or no provider: a single id or
        # provider beside them does not speak for them.
        "unattributed_requests": gap.unattributed_requests,
        "unknown_provider_requests": gap.unknown_provider_requests,
        "cause": gap.cause,
        "ai_model_id": gap.ai_model_id,
        "model_name": gap.model_name,
        "current_alias": gap.current_alias,
        "fingerprint": gap.fingerprint,
        "editor": {
            "available": gap.editable,
            "ai_model_id": gap.ai_model_id if gap.editable else None,
        },
        "historical": price_gap.historical_pricing(
            gap,
            can_edit_prices=rights["edit_ai_models"],
            can_reprice=rights["manage_budgets"],
            overrides=rights["overrides"],
        ),
    }


def _readable(db: Session, user: models.User) -> dict[str, bool]:
    rights = _rights(db, user)
    if not rights["view_cost"]:
        raise HTTPException(403, "An admin can grant access to spend.")
    return rights


@router.get("/price-gaps")
def list_price_gaps(
    include_dismissed: bool = Query(False),
    alias: list[str] | None = Query(
        None,
        max_length=price_gap.ALIAS_LIMIT,
        description="Answer for these exact aliases only, wherever they rank.",
    ),
    dismissed: Literal["only"] | None = Query(
        None, description="Only the gaps this person dismissed, paged."
    ),
    offset: int = Query(0, ge=0, le=100_000),
    limit: int = Query(price_gap.ALIAS_LIMIT, ge=0, le=price_gap.ALIAS_LIMIT),
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Diagnosed unpriced models, without the ones this person dismissed.

    Without ``alias`` or ``dismissed`` this is the account's top
    :data:`~preloop.models.crud.price_gap.GAP_LIMIT` aliases, as before;
    ``complete`` is false when that bound was reached, so an alias missing
    from the reply is not proof that it has no gap. ``alias`` answers for up
    to 50 exact aliases beyond that bound. ``dismissed=only`` pages this
    person's own dismissed gaps, 50 at a time, with their total.

    Args:
        include_dismissed: Also return this person's dismissed gaps, marked.
        alias: Exact aliases to answer for.
        dismissed: ``only`` for this person's dismissed gaps.
        offset: Rows skipped in ``dismissed=only``.
        limit: Rows returned in ``dismissed=only``; 0 returns the total only.
        user: The signed-in caller.
        db: Database session.

    Returns:
        ``items``, ``total`` and ``complete``; each item names its cause, its
        dates, the editor it can open and whether its past period can be
        priced.
    """
    rights = _readable(db, user)
    seen = model_access(db, user)
    if dismissed == "only":
        page, total = price_gap.dismissed_page(
            db,
            account_id=user.account_id,
            user_id=user.id,
            readable=seen.readable,
            editable=seen.editable,
            offset=offset,
            limit=limit,
        )
        return {
            "items": [{**_project(gap, rights), "dismissed": True} for gap in page],
            "total": total,
            "complete": True,
        }
    if alias is not None and any(
        not a or len(a) > MODEL_ALIAS_MAX_LENGTH for a in alias
    ):
        raise HTTPException(
            422, f"Name each alias in 1 to {MODEL_ALIAS_MAX_LENGTH} characters."
        )
    gaps = price_gap.diagnosed_gaps(
        db,
        account_id=user.account_id,
        readable=seen.readable,
        editable=seen.editable,
        aliases=alias,
    )
    mine = price_gap.dismissals_for(db, account_id=user.account_id, user_id=user.id)
    items = []
    for gap in gaps:
        is_hidden = price_gap.is_dismissed(gap, mine.get(gap.item_id))
        if is_hidden and not include_dismissed:
            continue
        items.append({**_project(gap, rights), "dismissed": is_hidden})
    return {
        "items": items,
        "total": len(items),
        "complete": alias is not None or len(gaps) < price_gap.GAP_LIMIT,
    }


def _gaps(
    db: Session, user: models.User, aliases: list[str] | None = None
) -> list[price_gap.PriceGap]:
    """Diagnose for this viewer: only models they could open are named."""
    seen = model_access(db, user)
    return price_gap.diagnosed_gaps(
        db,
        account_id=user.account_id,
        readable=seen.readable,
        editable=seen.editable,
        aliases=aliases,
    )


def _current(db: Session, user: models.User, item_id: str) -> price_gap.PriceGap:
    # Read the one alias, wherever it ranks among the account's gaps.
    for gap in _gaps(db, user, aliases=[item_id[len("price:") :]]):
        if gap.item_id == item_id:
            return gap
    raise HTTPException(404, "This price gap is no longer open.")


@router.put("/price-gaps/dismissals/{item_id:path}")
def dismiss_price_gap(
    payload: PriceGapDismissRequest,
    item_id: PriceGapItemId,
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Stop showing one gap to the caller until it changes or grows.

    The server reads the gap again: if its cause changed or a newer unpriced
    request arrived since the person looked, the dismissal is refused with
    409 so they review what is new instead of hiding it unseen.

    Args:
        payload: The fingerprint and latest request the person saw.
        item_id: The gap's Inbox item id, ``price:<alias>``.
        user: The signed-in caller.
        db: Database session.

    Returns:
        The stored dismissal.
    """
    _readable(db, user)
    gap = _current(db, user, item_id)
    seen = (
        payload.last_at
        if payload.last_at.tzinfo
        else payload.last_at.replace(tzinfo=UTC)
    )
    if payload.fingerprint != gap.fingerprint or gap.last_at > seen:
        raise HTTPException(409, "This price gap changed. Review it again.")
    stored = price_gap.dismiss(db, account_id=user.account_id, user_id=user.id, gap=gap)
    return {
        "id": gap.item_id,
        "fingerprint": stored.fingerprint,
        "dismissed_through": stored.dismissed_through.isoformat(),
    }


@router.delete("/price-gaps/dismissals/{item_id:path}", status_code=204)
def restore_price_gap(
    item_id: PriceGapItemId,
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Show a gap the caller dismissed again.

    Args:
        item_id: The gap's Inbox item id.
        user: The signed-in caller.
        db: Database session.

    Returns:
        204 when restored.
    """
    _readable(db, user)
    if not price_gap.restore(
        db, account_id=user.account_id, user_id=user.id, item_id=item_id
    ):
        raise HTTPException(404, "Dismissal not found")
    return Response(status_code=204)

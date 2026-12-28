"""Transactional, account-scoped subscription edits and their audit records."""

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.provider_plans import PLANS

from preloop.models.crud import crud_account
from .audit_log import crud_audit_log
from .provider_subscription import _lock_account

Subscription = models.ProviderSubscription
Seat = models.ProviderSubscriptionSeat
Login = models.ProviderSubscriptionLogin


class EditConflictError(ValueError):
    """The resource has a login, is detected or conflicts with another seat."""


def _check_member(db: Session, account: UUID, member: UUID | None) -> None:
    """Reject assignments across account boundaries."""
    if member and not db.scalar(
        select(models.User.id).where(
            models.User.account_id == account, models.User.id == member
        )
    ):
        raise ValueError("Select an account member")


def _audit_values(row: Subscription | Seat, keys: set[str]) -> dict[str, str | None]:
    """Record pricing and assignment changes without free text or addresses."""
    return {
        key: str(value) if (value := getattr(row, key)) is not None else None
        for key in sorted(keys - {"note", "email", "external_ref"})
    }


def _save(
    db: Session,
    actor: models.User,
    row: Subscription | Seat,
    action: str,
    fields: set[str],
    old: dict[str, str | None],
    *,
    delete: bool = False,
) -> UUID:
    """Write the event and resource together, including changes to zero or null."""
    try:
        db.flush()
        key = row.id
        details = {
            "fields": sorted(fields),
            "old": old,
            "new": {} if delete else _audit_values(row, fields),
        }
        if delete:
            db.delete(row)
        crud_audit_log.log_action(
            db,
            account_id=actor.account_id,
            user_id=actor.id,
            action=f"subscription.{action}",
            resource_type=row.__tablename__,
            resource_id=str(key),
            status="success",
            details=details,
            commit=False,
        )
        crud_account.bump_cost_revision(db, account_id=actor.account_id)
        db.commit()
        return key
    except IntegrityError as exc:
        db.rollback()
        raise EditConflictError("This identity already exists") from exc


def _get(db: Session, account: UUID, key: UUID) -> Subscription:
    """Lock a subscription in the same order used for identity resolution."""
    sub = db.scalar(
        select(Subscription)
        .where(Subscription.id == key, Subscription.account_id == account)
        .with_for_update()
    )
    if not sub:
        raise LookupError("Subscription not found")
    return sub


def edit_subscription(
    db: Session,
    actor: models.User,
    key: UUID | None,
    values: dict[str, Any],
    *,
    delete: bool = False,
) -> UUID:
    """Create, edit, end or remove a billing relationship and its first seat."""
    account = actor.account_id
    _lock_account(db, account)
    sub = (
        _get(db, account, key)
        if key
        else Subscription(account_id=account, origin="manual")
    )
    if delete:
        if sub.origin != "manual" or db.scalar(
            select(Login.id)
            .join(Seat, Seat.id == Login.seat_id)
            .where(Seat.subscription_id == key)
            .limit(1)
        ):
            raise EditConflictError("End this subscription to keep its logins")
        fields = {
            "plan_key",
            "plan_label",
            "price_amount",
            "price_basis",
            "billing_period",
            "currency",
            "owner_user_id",
        }
        return _save(
            db, actor, sub, "deleted", fields, _audit_values(sub, fields), delete=True
        )
    _check_member(db, account, values.get("owner_user_id"))
    if "plan_key" in values or "plan_label" in values:
        plan = PLANS.get(values.get("plan_key"))
        if values.get("plan_key") and (
            not plan
            or (
                plan.key != "custom"
                and plan.provider != values.get("provider", sub.provider)
            )
        ):
            raise ValueError("Plan does not belong to this provider")
        if plan and plan.key != "custom":
            values["plan_label"] = plan.label
            values.setdefault("price_basis", plan.price_basis)
        elif "plan_key" not in values:
            values["plan_key"] = None
        elif "plan_label" not in values:
            values["plan_label"] = plan.label if plan else None
        values["plan_source"] = "manual"
    if "price_amount" in values:
        values["price_source"] = (
            "manual" if values["price_amount"] is not None else "none"
        )
    start, end = (
        values.get("started_on", sub.started_on),
        values.get("ended_on", sub.ended_on),
    )
    if start and end and end < start:
        raise ValueError("End date precedes start date")
    action = (
        "created" if not key else "ended" if end and sub.ended_on != end else "updated"
    )
    old = _audit_values(sub, set(values)) if key else {}
    for field, value in values.items():
        setattr(sub, field, value)
    if not key:
        if sub.external_ref and db.scalar(
            select(Subscription.id).where(
                Subscription.account_id == account,
                Subscription.provider == sub.provider,
                func.lower(Subscription.external_ref) == sub.external_ref.lower(),
            )
        ):
            raise EditConflictError("This Copilot subscription already exists")
        db.add(sub)
        db.flush()
        # A personal plan starts with its single seat. Teams enter named seats
        # separately so purchased but vacant seats remain unassigned.
        if sub.price_basis == "flat":
            db.add(
                Seat(
                    account_id=account,
                    subscription_id=sub.id,
                    identity_source="manual",
                    assigned_user_id=sub.owner_user_id,
                )
            )
    return _save(db, actor, sub, action, set(values), old)


def edit_seat(
    db: Session,
    actor: models.User,
    subscription_id: UUID,
    key: UUID | None,
    values: dict[str, Any],
    *,
    delete: bool = False,
) -> UUID:
    """Mutate one seat while serializing with automatic login attachment."""
    account = actor.account_id
    _lock_account(db, account)
    _get(db, account, subscription_id)
    if key:
        seat = db.scalar(
            select(Seat)
            .where(
                Seat.id == key,
                Seat.subscription_id == subscription_id,
                Seat.account_id == account,
            )
            .with_for_update()
        )
        if not seat:
            raise LookupError("Seat not found")
    else:
        seat = Seat(
            account_id=account,
            subscription_id=subscription_id,
            identity_source="manual",
        )
    if delete:
        if seat.identity_source != "manual" or db.scalar(
            select(Login.id).where(Login.seat_id == key).limit(1)
        ):
            raise EditConflictError("Only manual seats without logins can be removed")
        fields = {"assigned_user_id", "seat_tier", "price_amount"}
        return _save(
            db,
            actor,
            seat,
            "seat_deleted",
            fields,
            _audit_values(seat, fields),
            delete=True,
        )
    _check_member(db, account, values.get("assigned_user_id"))
    if "email" in values and seat.identity_source != "manual":
        raise EditConflictError("Only a manual seat email can be edited")
    if email := values.get("email"):
        duplicate = select(Seat.id).where(
            Seat.subscription_id == subscription_id,
            func.lower(Seat.email) == email.lower(),
        )
        if key:
            duplicate = duplicate.where(Seat.id != key)
        if db.scalar(duplicate.limit(1)):
            raise EditConflictError("This email already has a seat")
    old = _audit_values(seat, set(values)) if key else {}
    for field, value in values.items():
        setattr(seat, field, value)
    db.add(seat)
    return _save(db, actor, seat, "seat_assigned", set(values), old)

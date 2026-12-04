"""Purchase lifecycle for prepaid credit. Callers commit or roll back.

Every transition locks the account before the purchase, like the credit wallet.
Provider event receipts and money movements flush in the same transaction.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import hosted_credit as credit
from preloop.models.crud.hosted_spend import lock_account, money

ZERO = Decimal(0)
FLOOR = Decimal("-1")


class PendingPurchaseError(ValueError):
    """An identical purchase is already being opened."""


def create_pending(
    db: Session,
    *,
    account_id: Any,
    pack_id: str,
    amount: Any,
    now: datetime | None = None,
) -> models.HostedCreditPurchase:
    """Persist a purchase attempt, serializing the 60-second duplicate check.

    The caller resolves pack_id and amount from its trusted server-side catalog,
    never from client-supplied monetary values. Core owns accounting, not pricing.
    """
    if (
        not isinstance(pack_id, str)
        or not pack_id
        or len(pack_id) > 64
        or pack_id != pack_id.strip()
    ):
        raise ValueError("Invalid credit pack identifier.")
    stamp = credit._aware(now) if now is not None else datetime.now(UTC)
    amount = credit._amount(amount)
    lock_account(db, account_id)
    recent = db.scalar(
        select(models.HostedCreditPurchase.id)
        .where(
            models.HostedCreditPurchase.account_id == account_id,
            models.HostedCreditPurchase.pack_id == pack_id,
            models.HostedCreditPurchase.status == "pending",
            models.HostedCreditPurchase.created_at > stamp - timedelta(seconds=60),
        )
        .limit(1)
    )
    if recent is not None:
        raise PendingPurchaseError(
            "A checkout for this pack is already pending. Please wait a minute."
        )
    row = models.HostedCreditPurchase(
        account_id=account_id,
        pack_id=pack_id,
        amount_usd=amount,
        source="checkout",
        status="pending",
        remaining_usd=ZERO,
        created_at=stamp,
    )
    db.add(row)
    db.flush()
    return row


def get(
    db: Session,
    *,
    purchase_id: Any,
    account_id: Any,
) -> models.HostedCreditPurchase | None:
    """Resolve only the purchase belonging to this account."""
    return db.scalar(
        select(models.HostedCreditPurchase)
        .where(
            models.HostedCreditPurchase.id == purchase_id,
            models.HostedCreditPurchase.account_id == account_id,
        )
        .execution_options(populate_existing=True)
    )


def find_by_payment_intent(
    db: Session, *, payment_intent_id: Any
) -> models.HostedCreditPurchase | None:
    """Resolve the purchase a provider reversal names by its payment intent.

    Refund and dispute events carry the payment intent, not our purchase id.
    The column is unique, so at most one row matches. Malformed ids resolve to
    nothing instead of raising, because webhooks also deliver foreign events.

    Args:
        db: Session.
        payment_intent_id: Provider payment intent identifier.

    Returns:
        The purchase, or None when no purchase was paid with that intent.
    """
    if (
        not isinstance(payment_intent_id, str)
        or not payment_intent_id
        or len(payment_intent_id) > 255
    ):
        return None
    return db.scalar(
        select(models.HostedCreditPurchase)
        .where(
            models.HostedCreditPurchase.stripe_payment_intent_id == payment_intent_id
        )
        .execution_options(populate_existing=True)
    )


def list_for_account(
    db: Session, *, account_id: Any, limit: int = 50, before_id: Any = None
) -> list[models.HostedCreditPurchase]:
    """List one account's purchases and grants, newest first, a page at a time.

    Args:
        db: Session.
        account_id: Account whose lots are listed.
        limit: Page size, 1 to 100.
        before_id: Keyset cursor. Pass the id of the last lot of the previous
            page to get the next (older) page; ``None`` starts at the newest.

    Returns:
        Lots ordered by creation time, then id, descending.

    Raises:
        ValueError: When ``limit`` is out of range, or ``before_id`` does not
            name a lot of this account.
    """
    if not 1 <= limit <= 100:
        raise ValueError("Credit purchase listing size must be between 1 and 100")
    lot = models.HostedCreditPurchase
    query = select(lot).where(lot.account_id == account_id)
    if before_id is not None:
        try:
            before_id = UUID(str(before_id))
        except ValueError as exc:
            raise ValueError("Credit purchase cursor was not found.") from exc
        cursor = get(db, purchase_id=before_id, account_id=account_id)
        if cursor is None:
            raise ValueError("Credit purchase cursor was not found.")
        query = query.where(
            tuple_(lot.created_at, lot.id) < tuple_(cursor.created_at, cursor.id)
        )
    return list(
        db.scalars(
            query.order_by(lot.created_at.desc(), lot.id.desc()).limit(limit)
        )
    )


def due_for_expiry(db: Session, *, now: datetime, limit: int = 500) -> list[Any]:
    """Ids of granted lots with credit left whose clock has run out.

    Args:
        db: Session.
        now: Aware timestamp to compare with ``expires_at``.
        limit: Maximum ids returned, so one sweep stays bounded.

    Returns:
        Purchase ids, soonest expiry first. Pass each to ``hosted_credit.expire``.
    """
    stamp = credit._aware(now)
    return list(
        db.scalars(
            select(models.HostedCreditPurchase.id)
            .where(
                models.HostedCreditPurchase.status == "granted",
                models.HostedCreditPurchase.remaining_usd > 0,
                models.HostedCreditPurchase.expires_at.is_not(None),
                models.HostedCreditPurchase.expires_at <= stamp,
            )
            .order_by(
                models.HostedCreditPurchase.expires_at.asc(),
                models.HostedCreditPurchase.id.asc(),
            )
            .limit(limit)
        )
    )


def _locked(
    db: Session, purchase_id: Any, account_id: Any
) -> models.HostedCreditPurchase:
    lock_account(db, account_id)
    row = get(db, purchase_id=purchase_id, account_id=account_id)
    if row is None:
        raise ValueError("Credit purchase was not found.")
    return row


def _bind(row: models.HostedCreditPurchase, field: str, value: str | None) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not value or len(value) > 255:
        raise ValueError(f"Invalid {field}.")
    current = getattr(row, field)
    if current is not None and current != value:
        raise ValueError(f"Conflicting {field}.")
    setattr(row, field, value)


def bind_session(
    db: Session,
    *,
    purchase_id: Any,
    account_id: Any,
    session_id: str,
) -> None:
    """Bind the provider response without overwriting an early webhook."""
    row = _locked(db, purchase_id, account_id)
    _bind(row, "stripe_checkout_session_id", session_id)
    db.flush()


def refundable_amount(
    row: models.HostedCreditPurchase,
    *,
    now: datetime | None = None,
) -> Decimal:
    """Maximum policy refund; external refunds must still be accounted for."""
    stamp = credit._aware(now) if now is not None else datetime.now(UTC)
    if (
        row.status != "granted"
        or row.granted_at is None
        or row.expires_at is None
        or stamp > row.granted_at + timedelta(days=60)
        or stamp >= row.expires_at
    ):
        return ZERO
    return row.remaining_usd


def _reversed(db: Session, row: models.HostedCreditPurchase) -> Decimal:
    return sum(
        (
            entry.amount
            for entry in db.scalars(
                select(models.HostedCreditLedger).where(
                    models.HostedCreditLedger.account_id == row.account_id,
                    models.HostedCreditLedger.purchase_id == row.id,
                    models.HostedCreditLedger.kind.in_(("refund", "chargeback")),
                )
            )
        ),
        ZERO,
    )


def _reverse(
    db: Session,
    row: models.HostedCreditPurchase,
    *,
    kind: str,
    total: Decimal,
    key: str,
    stamp: datetime,
) -> None:
    """Apply cumulative provider totals, including late/excess policy refunds."""
    if kind == "chargeback":
        setting = db.scalar(
            select(models.HostedCreditTopupSetting).where(
                models.HostedCreditTopupSetting.account_id == row.account_id
            )
        )
        if setting is not None:
            setting.enabled = False
            setting.disabled_reason = "chargeback"
            setting.disabled_at = stamp
    if row.granted_at is None:
        # A refund or dispute delivered before payment completion prevents a sale.
        if row.status != "charged_back":
            row.status = "charged_back" if kind == "chargeback" else "refunded"
        row.remaining_usd = ZERO
        return
    delta = max(ZERO, total - _reversed(db, row))
    if delta > ZERO:
        wallet = credit._require_credit(db, row.account_id)
        wallet.refunded += delta
        credit._rebalance(wallet)
        row.remaining_usd = max(ZERO, row.remaining_usd - delta)
        credit._append(
            db,
            wallet,
            kind=kind,
            amount=delta,
            operation_key=key,
            actor="stripe",
            purchase_id=row.id,
            note=f"Provider {kind}; cumulative amount {total} USD.",
        )
        if wallet.balance < FLOOR:
            absorbed = FLOOR - wallet.balance
            wallet.purchased += absorbed
            credit._rebalance(wallet)
            credit._append(
                db,
                wallet,
                kind="adjustment",
                amount=absorbed,
                operation_key=f"{key}:floor",
                actor="system",
                purchase_id=row.id,
                note="Reversal beyond the -1 USD floor absorbed by the service.",
            )
    if kind == "chargeback":
        row.status = "charged_back"
    elif row.status != "charged_back" and row.remaining_usd == ZERO:
        row.status = "refunded"


def apply_event(
    db: Session,
    *,
    purchase_id: Any,
    account_id: Any,
    event_id: str,
    kind: str,
    session_id: str | None = None,
    payment_intent_id: str | None = None,
    amount: Any = None,
    now: datetime | None = None,
) -> models.HostedCreditPurchase:
    """Atomically receipt an event and grant, expire, refund or charge back.

    Refund amount is the charge's cumulative refunded total. Dispute amount is
    the disputed total. Duplicate or older totals cannot debit twice. Stripe
    identifiers retain their underscores; unlike user debit keys these keys
    are exact lookups, never LIKE expressions.
    """
    stamp = credit._aware(now) if now is not None else datetime.now(UTC)
    if kind not in {"completed", "expired", "refund", "chargeback"}:
        raise ValueError("Unsupported credit purchase event.")
    if not isinstance(event_id, str) or not event_id or len(event_id) > 80:
        raise ValueError("Invalid provider event identifier.")
    if kind != "expired" and not payment_intent_id:
        raise ValueError("Credit purchase requires a payment intent.")
    if kind in {"completed", "expired"} and not session_id:
        raise ValueError("Credit checkout requires a session.")
    total = money(amount) if kind in {"refund", "chargeback"} else ZERO
    row = _locked(db, purchase_id, account_id)
    _bind(row, "stripe_checkout_session_id", session_id)
    _bind(row, "stripe_payment_intent_id", payment_intent_id)
    key = f"credit-event:{event_id}"
    prior = db.scalar(
        select(models.BillingOperation).where(
            models.BillingOperation.account_id == account_id,
            models.BillingOperation.operation_key == key,
        )
    )
    payload = {"purchase_id": str(row.id), "kind": kind, "amount": str(total)}
    if prior is not None:
        if prior.payload != payload:
            raise ValueError("Conflicting provider event.")
        return row
    if kind == "completed" and row.status == "pending":
        credit.grant(
            db,
            account_id=account_id,
            amount=row.amount_usd,
            operation_key=f"credit-purchase:{payment_intent_id}",
            kind="purchase",
            purchase_id=row.id,
            actor="stripe",
            now=stamp,
        )
    elif kind == "expired" and row.status == "pending":
        row.status = "failed"
        row.failure_code = "expired"
    elif kind in {"refund", "chargeback"}:
        if total > row.amount_usd:
            raise ValueError("Provider reversal exceeds the purchase amount.")
        # A dispute revokes the whole pack, net of any previous refunds.
        # Leaving a remainder on a terminal charged_back lot would strand it.
        target = row.amount_usd if kind == "chargeback" else total
        _reverse(db, row, kind=kind, total=target, key=key, stamp=stamp)
    db.add(
        models.BillingOperation(
            account_id=account_id,
            operation_key=key,
            kind="credit_event",
            status="completed",
            payload=payload,
            result={},
        )
    )
    db.flush()
    return row

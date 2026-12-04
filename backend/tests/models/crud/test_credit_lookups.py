"""Lookups and the operator revoke that billing plugins build on."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import update

from preloop.models import models
from preloop.models.crud import credit_purchase as purchase
from preloop.models.crud import hosted_credit as credit
from preloop.models.crud.hosted_spend import (
    HostedSpendExceededError,
    HostedSpendUnavailableError,
)

NOW = datetime(2028, 3, 1, 12, tzinfo=UTC)


def _paid(db, account_id, *, intent="pi_lookup", event="evt_paid", now=NOW):
    row = purchase.create_pending(
        db,
        account_id=account_id,
        pack_id="hosted_credits_10",
        amount="10",
        now=now - timedelta(hours=1),
    )
    purchase.apply_event(
        db,
        purchase_id=row.id,
        account_id=account_id,
        event_id=event,
        kind="completed",
        session_id=f"cs_{intent}",
        payment_intent_id=intent,
        now=now,
    )
    return row


def _promo(db, account_id, *, key="promo-1", amount="5", now=NOW):
    entry = credit.grant(
        db,
        account_id=account_id,
        amount=amount,
        operation_key=key,
        kind="promotional_grant",
        actor="operator:test",
        note="welcome credit",
        now=now,
    )
    return entry.purchase_id


def test_find_by_payment_intent(db_session, create_account):
    account = create_account()
    row = _paid(db_session, account.id)
    assert purchase.find_by_payment_intent(db_session, payment_intent_id="pi_lookup")
    assert (
        purchase.find_by_payment_intent(db_session, payment_intent_id="pi_lookup").id
        == row.id
    )
    assert purchase.find_by_payment_intent(db_session, payment_intent_id="pi_x") is None


@pytest.mark.parametrize("value", ["", None, "x" * 256, 7])
def test_find_by_payment_intent_refuses_bad_ids(db_session, value):
    assert purchase.find_by_payment_intent(db_session, payment_intent_id=value) is None


def test_list_for_account_is_scoped_and_newest_first(db_session, create_account):
    mine, other = create_account(), create_account()
    # The promotional lot's created_at is the wall clock, so date the paid one
    # well before it.
    early = datetime(2020, 1, 1, tzinfo=UTC)
    _paid(db_session, mine.id, intent="pi_a", event="evt_a", now=early)
    _promo(db_session, mine.id)
    _paid(db_session, other.id, intent="pi_b", event="evt_b")
    rows = purchase.list_for_account(db_session, account_id=mine.id)
    assert [row.pack_id for row in rows] == ["promotional", "hosted_credits_10"]
    assert len(purchase.list_for_account(db_session, account_id=mine.id, limit=1)) == 1
    with pytest.raises(ValueError):
        purchase.list_for_account(db_session, account_id=mine.id, limit=0)


def test_due_for_expiry(db_session, create_account):
    account = create_account()
    row = _paid(db_session, account.id)
    assert purchase.due_for_expiry(db_session, now=NOW) == []
    later = row.expires_at + timedelta(seconds=1)
    assert purchase.due_for_expiry(db_session, now=later) == [row.id]
    credit.expire(db_session, purchase_id=row.id)
    assert purchase.due_for_expiry(db_session, now=later) == []


def test_revoke_promotional_grant_is_idempotent(db_session, create_account):
    account = create_account()
    lot_id = _promo(db_session, account.id)
    kwargs = {
        "account_id": account.id,
        "purchase_id": lot_id,
        "amount": "2",
        "operation_key": "revoke-1",
        "actor": "operator:test",
        "note": "granted twice by mistake",
    }
    first = credit.revoke_grant(db_session, **kwargs)
    again = credit.revoke_grant(db_session, **kwargs)
    assert first.id == again.id
    assert first.kind == "refund"
    state = credit.balance(db_session, account_id=account.id)
    assert state["balance"] == Decimal("3")
    assert state["refunded"] == Decimal("2")
    assert credit.recompute(db_session, account_id=account.id)["status"] == "ok"
    with pytest.raises(HostedSpendUnavailableError):
        credit.revoke_grant(db_session, **{**kwargs, "amount": "1"})


def test_revoke_whole_remainder_closes_lot(db_session, create_account):
    account = create_account()
    lot_id = _promo(db_session, account.id)
    credit.revoke_grant(
        db_session,
        account_id=account.id,
        purchase_id=lot_id,
        amount="5",
        operation_key="revoke-all",
        actor="operator:test",
        note="trial ended",
    )
    lot = purchase.get(db_session, purchase_id=lot_id, account_id=account.id)
    assert lot.status == "refunded"
    assert lot.remaining_usd == 0


def test_revoke_refuses_paid_lots_and_overdraw(db_session, create_account):
    account = create_account()
    paid = _paid(db_session, account.id)
    with pytest.raises(HostedSpendUnavailableError, match="Stripe"):
        credit.revoke_grant(
            db_session,
            account_id=account.id,
            purchase_id=paid.id,
            amount="1",
            operation_key="revoke-paid",
            actor="operator:test",
            note="no",
        )
    lot_id = _promo(db_session, account.id)
    with pytest.raises(HostedSpendExceededError):
        credit.revoke_grant(
            db_session,
            account_id=account.id,
            purchase_id=lot_id,
            amount="6",
            operation_key="revoke-big",
            actor="operator:test",
            note="too much",
        )


def test_revoke_requires_reason_and_owner(db_session, create_account):
    account, other = create_account(), create_account()
    lot_id = _promo(db_session, account.id)
    base = {
        "purchase_id": lot_id,
        "amount": "1",
        "operation_key": "revoke-x",
        "actor": "operator:test",
    }
    with pytest.raises(HostedSpendUnavailableError):
        credit.revoke_grant(db_session, account_id=account.id, note="", **base)
    with pytest.raises(HostedSpendUnavailableError):
        credit.revoke_grant(db_session, account_id=other.id, note="why", **base)


def test_revoke_accepts_a_string_id_from_an_api(db_session, create_account):
    account = create_account()
    lot_id = _promo(db_session, account.id)
    entry = credit.revoke_grant(
        db_session,
        account_id=account.id,
        purchase_id=str(lot_id),
        amount="1",
        operation_key="revoke-str",
        actor="operator:test",
        note="api call",
    )
    assert entry.purchase_id == lot_id
    with pytest.raises(HostedSpendUnavailableError):
        credit.revoke_grant(
            db_session,
            account_id=account.id,
            purchase_id="not-a-uuid",
            amount="1",
            operation_key="revoke-bad",
            actor="operator:test",
            note="api call",
        )


def test_list_for_account_pages_with_a_keyset_cursor(db_session, create_account):
    account, other = create_account(), create_account()
    for day in range(1, 4):
        _paid(
            db_session,
            account.id,
            intent=f"pi_page_{day}",
            event=f"evt_page_{day}",
            now=datetime(2020, 1, day, tzinfo=UTC),
        )
    everything = purchase.list_for_account(db_session, account_id=account.id)
    first = purchase.list_for_account(db_session, account_id=account.id, limit=2)
    second = purchase.list_for_account(
        db_session, account_id=account.id, limit=2, before_id=str(first[-1].id)
    )
    assert [row.id for row in first + second] == [row.id for row in everything]
    assert len(second) == 1
    assert (
        purchase.list_for_account(
            db_session, account_id=account.id, before_id=second[-1].id
        )
        == []
    )
    foreign = _promo(db_session, other.id, key="promo-other")
    for cursor in (foreign, "not-a-uuid"):
        with pytest.raises(ValueError, match="cursor"):
            purchase.list_for_account(
                db_session, account_id=account.id, before_id=cursor
            )


def test_due_for_expiry_index_matches_the_sweep():
    from preloop.models import models

    index = next(
        item
        for item in models.HostedCreditPurchase.__table__.indexes
        if item.name == "ix_hosted_credit_purchase_due"
    )
    assert [column.name for column in index.columns] == ["expires_at", "id"]
    where = str(index.dialect_options["postgresql"]["where"])
    assert "status = 'granted'" in where
    assert "remaining_usd > 0" in where


def _hold(db, account_id, amount, key="hold-1"):
    return credit.hold(
        db,
        account_id=account_id,
        amount=amount,
        operation_key=key,
        actor="system",
    )


def test_revoke_cannot_take_credit_a_live_hold_uses(db_session, create_account):
    account = create_account()
    lot_id = _promo(db_session, account.id)
    _hold(db_session, account.id, "3")
    before = credit.balance(db_session, account_id=account.id)
    base = {
        "account_id": account.id,
        "purchase_id": lot_id,
        "actor": "operator:test",
        "note": "held credit",
    }
    with pytest.raises(HostedSpendExceededError):
        credit.revoke_grant(
            db_session, amount="2.01", operation_key="revoke-held", **base
        )
    after_refusal = credit.balance(db_session, account_id=account.id)
    assert after_refusal == before
    assert after_refusal["reserved"] == Decimal("3")
    assert credit.recompute(db_session, account_id=account.id)["status"] == "ok"

    credit.revoke_grant(db_session, amount="2", operation_key="revoke-free", **base)
    state = credit.balance(db_session, account_id=account.id)
    assert state["reserved"] == Decimal("3")
    assert state["available"] == Decimal("0")
    assert credit.recompute(db_session, account_id=account.id)["status"] == "ok"

    credit.release(
        db_session, account_id=account.id, operation_key="hold-1", actor="system"
    )
    assert credit.balance(db_session, account_id=account.id)["available"] == Decimal(
        "3"
    )


def test_revoke_an_adjustment_lot(db_session, create_account):
    account = create_account()
    entry = credit.grant(
        db_session,
        account_id=account.id,
        amount="4",
        operation_key="adjust-1",
        kind="adjustment",
        actor="operator:test",
        note="goodwill for an outage",
        now=NOW,
    )
    revoked = credit.revoke_grant(
        db_session,
        account_id=account.id,
        purchase_id=entry.purchase_id,
        amount="1.50",
        operation_key="revoke-adjust",
        actor="operator:test",
        note="over-credited",
    )
    assert revoked.purchase_id == entry.purchase_id
    assert credit.balance(db_session, account_id=account.id)["balance"] == Decimal(
        "2.50"
    )
    assert credit.recompute(db_session, account_id=account.id)["status"] == "ok"


def test_history_is_newest_first_without_hold_markers(db_session, create_account):
    account, other = create_account(), create_account()
    _promo(db_session, account.id, key="promo-a", amount="5")
    _promo(db_session, other.id, key="promo-b", amount="5")
    _hold(db_session, account.id, "1", key="hold-h")
    credit.release(
        db_session, account_id=account.id, operation_key="hold-h", actor="system"
    )
    credit.grant(
        db_session,
        account_id=account.id,
        amount="2",
        operation_key="adjust-h",
        kind="adjustment",
        actor="operator:test",
        note=None,
    )
    # Rows of one transaction share now(); date them apart to test the order.
    for kind, stamp in (
        ("promotional_grant", datetime(2028, 1, 1)),
        ("adjustment", datetime(2028, 1, 2)),
    ):
        db_session.execute(
            update(models.HostedCreditLedger)
            .where(
                models.HostedCreditLedger.account_id == account.id,
                models.HostedCreditLedger.kind == kind,
            )
            .values(created_at=stamp)
        )
    rows = credit.history(db_session, account_id=account.id)
    assert [row.kind for row in rows] == ["adjustment", "promotional_grant"]
    assert all(row.account_id == account.id for row in rows)
    first = credit.history(db_session, account_id=account.id, limit=1)
    rest = credit.history(db_session, account_id=account.id, before_id=str(first[0].id))
    assert [row.id for row in first + rest] == [row.id for row in rows]
    foreign = credit.history(db_session, account_id=other.id)[0].id
    for cursor in (foreign, "nope"):
        with pytest.raises(ValueError, match="cursor"):
            credit.history(db_session, account_id=account.id, before_id=cursor)
    with pytest.raises(ValueError):
        credit.history(db_session, account_id=account.id, limit=101)

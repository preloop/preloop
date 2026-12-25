"""Persistence contracts for detected subscriptions."""

from uuid import UUID, uuid4
from decimal import Decimal
from dataclasses import replace

import pytest
from sqlalchemy.exc import IntegrityError

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_managed_agent,
    crud_managed_agent_ai_model_binding,
)
from preloop.models.crud import provider_subscription as subscriptions


def login(db: Session, account_id: UUID, kind: str = "oauth_openai_codex") -> UUID:
    """Insert a synthetic stored login."""
    secret = models.SecretReference(
        account_id=account_id,
        name="Stored login",
        backend_type="local_encrypted",
        secret_kind="ai_model_credentials",
        meta_data={"credential_type": kind},
    )
    db.add(secret)
    db.flush()
    return secret.id


def test_attach_groups_and_moves(db_session: Session, test_user: models.User) -> None:
    """protects: one seat per identity / fails_when: a move leaves empty rows
    / no_claim: provider response parsing.
    """
    db, account = db_session, test_user.account_id
    ids = [login(db, account) for _ in range(4)]
    identity = subscriptions.ProviderIdentity(
        "openai", "plan-a", "user-a", test_user.email, "token_claims"
    )
    seats = [subscriptions.attach_login(db, account, key, identity) for key in ids[:3]]
    assert len({seat.id for seat in seats}) == 1
    assert seats[0].assigned_user_id == test_user.id
    other = subscriptions.attach_login(
        db,
        account,
        ids[3],
        subscriptions.ProviderIdentity(
            "openai", "plan-b", "user-b", None, "token_claims"
        ),
    )
    assert other.subscription_id != seats[0].subscription_id
    old_id = other.subscription_id
    subscriptions.attach_login(db, account, ids[3], identity)
    db.expire_all()
    assert db.get(models.ProviderSubscription, old_id) is None
    changed = db.scalars(
        select(models.AuditLog).where(
            models.AuditLog.resource_id == str(ids[3]),
            models.AuditLog.action == "subscription.identity_changed",
        )
    ).one()
    assert changed.details == {
        "seat_id": str(seats[0].id),
        "subscription_id": str(seats[0].subscription_id),
        "source": "token_claims",
    }
    assert (
        len(
            db.scalars(
                select(models.ProviderSubscriptionLogin).where(
                    models.ProviderSubscriptionLogin.seat_id == seats[0].id
                )
            ).all()
        )
        == 4
    )


def test_placeholder_moves_and_delete_cascades(
    db_session: Session, test_user: models.User
) -> None:
    """protects: unresolved and deleted logins / fails_when: empty groups survive
    / no_claim: retries or quota.
    """
    db, account = db_session, test_user.account_id
    key = login(db, account, "oauth_anthropic_claude_code")
    placeholder = subscriptions.attach_unresolved(db, account, key, "anthropic")
    old = placeholder.subscription_id
    assert (
        subscriptions.attach_unresolved(db, account, key, "anthropic").id
        == placeholder.id
    )
    resolved = subscriptions.attach_login(
        db,
        account,
        key,
        subscriptions.ProviderIdentity(
            "anthropic", "team", "member", None, "provider_profile"
        ),
    )
    new = resolved.subscription_id
    db.expire_all()
    assert db.get(models.ProviderSubscription, old) is None
    db.delete(db.get(models.SecretReference, key))
    db.flush()
    db.expire_all()
    assert db.get(models.ProviderSubscription, new) is None


def test_foreign_credentials_and_unique_keys(
    db_session: Session, test_user: models.User
) -> None:
    """protects: account isolation and database uniqueness / fails_when: repeated
    identities can produce duplicate seats or logins / no_claim: provider calls.
    """
    db, account = db_session, test_user.account_id
    key = login(db, account)
    identity = subscriptions.ProviderIdentity(
        "openai", "billing", "member", None, "token_claims"
    )
    with pytest.raises(ValueError):
        subscriptions.attach_login(db, uuid4(), key, identity)
    seat = subscriptions.attach_login(db, account, key, identity)
    repeats = [
        models.ProviderSubscription(
            account_id=account, provider="openai", external_ref="billing"
        ),
        models.ProviderSubscriptionSeat(
            account_id=account,
            subscription_id=seat.subscription_id,
            external_account_ref="member",
            identity_source="token_claims",
        ),
        models.ProviderSubscriptionLogin(
            account_id=account,
            seat_id=seat.id,
            secret_reference_id=key,
            identity_status="resolved",
        ),
    ]
    for repeat in repeats:
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(repeat)
            db.flush()


def test_manual_seat_price_survives(
    db_session: Session, test_user: models.User
) -> None:
    """protects: manual seat edits / fails_when: removing the last credential
    deletes a priced seat / no_claim: price calculation.
    """
    db, account = db_session, test_user.account_id
    key = login(db, account)
    seat = subscriptions.attach_login(
        db,
        account,
        key,
        subscriptions.ProviderIdentity(
            "openai", "billing", "member", None, "token_claims"
        ),
    )
    seat.price_amount = Decimal("10")
    seat_id, sub_id = seat.id, seat.subscription_id
    db.flush()
    db.delete(db.get(models.SecretReference, key))
    db.flush()
    db.expire_all()
    assert db.get(models.ProviderSubscriptionSeat, seat_id).price_amount == Decimal(
        "10"
    )
    assert db.get(models.ProviderSubscription, sub_id)


@pytest.mark.parametrize("matched", [False, True])
def test_single_bound_owner_is_assigned_once(
    db_session: Session, test_user: models.User, matched: bool
) -> None:
    """protects: stable email and fallback assignments / fails_when: agent ownership changes
    the seat assignee / no_claim: inferred ownership for unbound logins.
    """
    db, account = db_session, test_user.account_id
    key = login(db, account)
    model = crud_ai_model.create_with_account(
        db,
        account_id=str(account),
        obj_in={
            "name": "Shared model",
            "provider_name": "openai-codex",
            "model_identifier": "gpt-5.4",
            "credentials_secret_id": key,
        },
    )
    agent = crud_managed_agent.create_custom_agent(
        db,
        account_id=account,
        display_name="Desktop",
        owner_user_id=None if matched else test_user.id,
    )
    crud_managed_agent_ai_model_binding.ensure_active_binding(
        db,
        account_id=str(account),
        agent_id=str(agent.id),
        ai_model_id=str(model.id),
        gateway_alias="codex",
        config_key="local",
    )
    identity = subscriptions.ProviderIdentity(
        "openai",
        "billing",
        "member",
        test_user.email if matched else None,
        "token_claims",
    )
    seat = subscriptions.attach_login(db, account, key, identity)
    assert seat.assigned_user_id == test_user.id
    other = models.User(
        account_id=account,
        email="new-owner@example.com",
        username="new-owner",
        hashed_password="synthetic",
        is_active=True,
    )
    db.add(other)
    db.flush()
    agent.owner_user_id = other.id if matched else None
    identity = replace(identity, email=None)
    db.flush()
    assert (
        subscriptions.attach_login(db, account, key, identity).assigned_user_id
        == test_user.id
    )


def test_reassigned_seat_survives_last_credential(
    db_session: Session, test_user: models.User
) -> None:
    """protects: manual assignment / fails_when: an empty edited seat disappears
    / no_claim: manual price editing.
    """
    db, account = db_session, test_user.account_id
    key = login(db, account)
    seat = subscriptions.attach_login(
        db,
        account,
        key,
        subscriptions.ProviderIdentity(
            "openai", "billing", "member", test_user.email, "token_claims"
        ),
    )
    seat_id, sub_id = seat.id, seat.subscription_id
    assert seat.assigned_user_id == test_user.id
    seat.assigned_user_id = None
    db.flush()
    db.delete(db.get(models.SecretReference, key))
    db.flush()
    db.expire_all()
    assert db.get(models.ProviderSubscriptionSeat, seat_id).assignment_edited
    assert db.get(models.ProviderSubscription, sub_id)


@pytest.mark.parametrize(
    "prior_source,expected",
    [("provider", None), ("manual", "Entered plan"), ("device", "Device plan")],
)
def test_unrecognized_profile_plan(
    db_session: Session, test_user: models.User, prior_source: str, expected: str | None
) -> None:
    """protects: current plan provenance / fails_when: a fresh profile keeps a stale
    provider plan or clears a manual or device label / no_claim: catalog pricing.
    """
    account = test_user.account_id
    key = login(db_session, account, "oauth_anthropic_claude_code")
    identity = subscriptions.ProviderIdentity(
        "anthropic", "team", "member", None, "provider_profile", "Ultra"
    )
    seat = subscriptions.attach_login(db_session, account, key, identity)
    plan = db_session.get(models.ProviderSubscription, seat.subscription_id)
    assert plan and plan.plan_label == "Ultra"
    if expected:
        plan.plan_source = prior_source
        plan.plan_label = expected
        db_session.flush()
    subscriptions.attach_login(
        db_session, account, key, replace(identity, plan_label=None)
    )
    assert plan.plan_label == expected
    assert plan.plan_source == (prior_source if expected else "unknown")

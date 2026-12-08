"""Persistence contracts for detected subscriptions."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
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

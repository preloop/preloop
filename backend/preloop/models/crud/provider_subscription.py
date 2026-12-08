"""Account-scoped persistence for provider billing relationships and their seats."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models

from .audit_log import crud_audit_log
from .secret_reference import crud_secret_reference
from .subscription_quota import crud_subscription_quota

PROVIDERS = {
    "oauth_anthropic_claude_code": "anthropic",
    "oauth_openai_codex": "openai",
}


@dataclass(frozen=True)
class ProviderIdentity:
    """Provider identifiers and labels, scoped to the owning Preloop account."""

    provider: str
    external_ref: str
    external_account_ref: str
    email: str | None
    source: str
    plan_label: str | None = None


def _assigned_user(
    db: Session, account_id: UUID, secret_id: UUID, email: str | None
) -> UUID | None:
    if email:
        members = db.scalars(
            select(models.User.id)
            .where(
                models.User.account_id == account_id,
                func.lower(models.User.email) == email.lower(),
            )
            .limit(2)
        ).all()
        if len(members) == 1:
            return members[0]
    agent, binding, model = (
        models.ManagedAgent,
        models.ManagedAgentAIModelBinding,
        models.AIModel,
    )
    owners = db.scalars(
        select(agent.owner_user_id)
        .join(binding, binding.managed_agent_id == agent.id)
        .join(model, model.id == binding.ai_model_id)
        .where(
            agent.account_id == account_id,
            agent.lifecycle_state == "active",
            binding.account_id == account_id,
            binding.status != "inactive",
            model.account_id == account_id,
            model.credentials_secret_id == secret_id,
        )
        .distinct()
        .limit(2)
    ).all()
    return owners[0] if len(owners) == 1 else None


def _attach(
    db: Session,
    account_id: UUID,
    secret_id: UUID,
    provider: str,
    identity: ProviderIdentity | None,
) -> models.ProviderSubscriptionSeat:
    secret = crud_secret_reference.get_for_update(
        db, secret_id=secret_id, account_id=account_id
    )
    if (
        secret is None
        or PROVIDERS.get((secret.meta_data or {}).get("credential_type")) != provider
    ):
        raise ValueError(
            "Subscription credential does not belong to this account and provider"
        )
    # Serialize the short parent lookup/create/move transaction. A NO KEY UPDATE
    # lock remains compatible with other writers referencing this account by FK.
    db.execute(
        select(models.Account.id)
        .where(models.Account.id == account_id)
        .with_for_update(key_share=True)
    )
    login = db.scalar(
        select(models.ProviderSubscriptionLogin).where(
            models.ProviderSubscriptionLogin.secret_reference_id == secret_id,
            models.ProviderSubscriptionLogin.account_id == account_id,
        )
    )
    previous = db.get(models.ProviderSubscriptionSeat, login.seat_id) if login else None
    if identity is None and previous and previous.identity_source == "none":
        return previous
    now = datetime.now(timezone.utc)
    sub, seat = None, None
    if identity:
        sub = db.scalar(
            select(models.ProviderSubscription)
            .where(
                models.ProviderSubscription.account_id == account_id,
                models.ProviderSubscription.provider == provider,
                models.ProviderSubscription.external_ref == identity.external_ref,
            )
            .with_for_update()
        )
    new_subscription = sub is None
    if sub is None:
        sub = models.ProviderSubscription(
            account_id=account_id,
            provider=provider,
            external_ref=identity.external_ref if identity else None,
            origin="detected",
        )
        db.add(sub)
        db.flush()
    if identity:
        seat = db.scalar(
            select(models.ProviderSubscriptionSeat).where(
                models.ProviderSubscriptionSeat.subscription_id == sub.id,
                models.ProviderSubscriptionSeat.external_account_ref
                == identity.external_account_ref,
            )
        )
        if identity.plan_label and sub.plan_source in ("unknown", "provider"):
            sub.plan_label = identity.plan_label
            sub.plan_source = "provider"
    if seat is None:
        email = identity.email if identity else None
        seat = models.ProviderSubscriptionSeat(
            account_id=account_id,
            subscription_id=sub.id,
            external_account_ref=identity.external_account_ref if identity else None,
            email=email,
            identity_source=identity.source if identity else "none",
            assigned_user_id=_assigned_user(db, account_id, secret_id, email),
            first_seen_at=now,
            last_seen_at=now,
        )
        db.add(seat)
        db.flush()
        if new_subscription:
            sub.owner_user_id = seat.assigned_user_id
    elif identity:
        seat.email = identity.email or seat.email
        seat.last_seen_at = now
    if login is None:
        login = models.ProviderSubscriptionLogin(
            account_id=account_id, secret_reference_id=secret_id
        )
        db.add(login)
    login.seat_id = seat.id
    login.identity_status = "resolved" if identity else "unresolved"
    login.identity_checked_at = now if identity else None
    login.secret_version = secret.version
    login.identity_failures = 0
    db.flush()
    if identity and (previous is None or previous.id != seat.id):
        action = (
            "identity_changed"
            if previous and previous.identity_source != "none"
            else "identity_resolved"
        )
        crud_audit_log.log_action(
            db,
            account_id=account_id,
            action=f"subscription.{action}",
            resource_type="secret_reference",
            resource_id=str(secret_id),
            status="success",
            details={
                "seat_id": str(seat.id),
                "subscription_id": str(sub.id),
                "source": identity.source,
            },
            commit=False,
        )
    return seat


def attach_login(
    db: Session, account_id: UUID, secret_reference_id: UUID, identity: ProviderIdentity
) -> models.ProviderSubscriptionSeat:
    """Attach or move one stored login, leaving the commit to its caller."""
    return _attach(db, account_id, secret_reference_id, identity.provider, identity)


def attach_unresolved(
    db: Session, account_id: UUID, secret_reference_id: UUID, provider: str
) -> models.ProviderSubscriptionSeat:
    """Give an unidentified login its own seat and subscription."""
    return _attach(db, account_id, secret_reference_id, provider, None)


def list_for_account(db: Session, account_id: UUID) -> list[dict[str, Any]]:
    """Load each stored login with its subscription, seat, models, agents and quota."""
    return crud_subscription_quota.list_subscriptions(
        db, account_id=account_id, with_identity=True
    )

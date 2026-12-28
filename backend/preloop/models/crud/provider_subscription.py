"""Account-scoped persistence for provider billing relationships and their seats."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from itertools import groupby
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session, aliased, defer

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.services.provider_plans import PLANS, match_label
from preloop.services.subscription_fees import FeeLine, dates, fee_lines

from . import provider_seat_quota
from .audit_log import crud_audit_log
from .secret_reference import crud_secret_reference

PROVIDERS = {
    "oauth_anthropic_claude_code": "anthropic",
    "oauth_openai_codex": "openai",
}

#: Catalog plans billed to an organization rather than to one person.
SHARED_PLAN_KEYS = frozenset({"claude_team", "chatgpt_business"})
#: Provider plan names for organization plans the catalog does not price yet.
SHARED_PLAN_LABELS = frozenset({"enterprise"})

#: Bounded codes recorded on a login when its identity lookup did not resolve.
IDENTITY_FAILURE_REASONS = frozenset(
    {
        "token_expired",
        "token_rejected",
        "no_organization",
        "profile_malformed",
        "provider_unavailable",
        "unreadable_payload",
        "no_identity",
    }
)


def _shared_plan(provider: str, label: str | None) -> bool:
    """Whether a plan label names an organization plan with many members."""
    if not label:
        return False
    return (
        match_label(provider, label) in SHARED_PLAN_KEYS
        or label.strip().casefold() in SHARED_PLAN_LABELS
    )


@dataclass(frozen=True)
class ProviderIdentity:
    """Provider identifiers and labels, scoped to the owning Preloop account."""

    provider: str
    external_ref: str
    external_account_ref: str
    email: str | None
    source: str
    plan_label: str | None = None


def _plan_basis(sub: models.ProviderSubscription) -> None:
    """Apply the catalog basis to detected plans without overriding entered prices."""
    if (
        sub.origin == "detected"
        and sub.plan_source != "manual"
        and sub.price_source != "manual"
    ):
        if plan := PLANS.get(sub.plan_key or ""):
            sub.price_basis = plan.price_basis
            sub.price_source = "list"


def _clear_shared_owner(sub: models.ProviderSubscription) -> None:
    """Drop the single owner of a detected organization plan.

    An organization plan belongs to no single member; each seat keeps its own
    assignee. Manual subscriptions keep whatever owner an operator chose.
    """
    if (
        sub.origin == "detected"
        and not sub.assignment_edited
        and sub.plan_source in ("provider", "device")
        and _shared_plan(sub.provider, sub.plan_label)
    ):
        sub.owner_user_id = None


def stage_device_hint(
    db: Session, secret: models.SecretReference, hint: dict[str, str]
) -> None:
    """Save labels only for the credential version this transaction accepted."""
    login = db.scalars(
        select(models.ProviderSubscriptionLogin).where(
            models.ProviderSubscriptionLogin.account_id == secret.account_id,
            models.ProviderSubscriptionLogin.secret_reference_id == secret.id,
        )
    ).one()
    login.pending_hint = {
        **{key: hint[key] for key in ("source", "email", "plan_label") if key in hint},
        "version": secret.version,
    }


def _apply_device_hint(
    db: Session,
    login: models.ProviderSubscriptionLogin,
    seat: models.ProviderSubscriptionSeat,
    sub: models.ProviderSubscription,
    version: int,
    identity: ProviderIdentity | None,
) -> None:
    """Fill missing labels after checking the current provider identity."""
    hint = login.pending_hint
    if not hint:
        return
    if hint.get("version") != version:
        login.pending_hint = None
        return
    email = hint.get("email")
    if email and seat.email and identity and seat.email.casefold() != email.casefold():
        crud_audit_log.log_action(
            db,
            account_id=login.account_id,
            action="subscription.identity_mismatch",
            resource_type="secret_reference",
            resource_id=str(login.secret_reference_id),
            status="denied",
            details={"source": hint["source"], "seat_id": str(seat.id)},
            commit=False,
        )
        login.pending_hint = None
        return
    if not seat.email:
        seat.email = email
    label = hint.get("plan_label")
    if label and sub.plan_source in ("unknown", "device"):
        sub.plan_label = label
        sub.plan_source = "device"
        sub.plan_key = match_label(sub.provider, label)
        _plan_basis(sub)
        _clear_shared_owner(sub)
    if identity:
        login.pending_hint = None


def _assigned_user(
    db: Session, account_id: UUID, secret_id: UUID | None, email: str | None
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
    if secret_id is None:
        return None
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


def _lock_account(db: Session, account_id: UUID) -> None:
    """Serialize parent creation with login attachment and orphan cleanup."""
    # Serialize the short parent lookup/create/move transaction. A NO KEY UPDATE
    # lock remains compatible with other writers referencing this account by FK.
    db.execute(
        select(models.Account.id)
        .where(models.Account.id == account_id)
        .with_for_update(key_share=True)
    )


def _find_or_create_seat(
    db: Session,
    account_id: UUID,
    provider: str,
    identity: ProviderIdentity | None,
    secret_id: UUID | None,
) -> models.ProviderSubscriptionSeat:
    """Find or create parents while the account lock is held."""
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
    email = identity.email if identity else None
    if sub is not None and identity:
        seat = db.scalar(
            select(models.ProviderSubscriptionSeat).where(
                models.ProviderSubscriptionSeat.subscription_id == sub.id,
                models.ProviderSubscriptionSeat.external_account_ref
                == identity.external_account_ref,
            )
        )
    if seat is None and identity and email:
        # A mailbox may belong to more than one organization. Only a single,
        # unclaimed manual match can be safely associated with this login.
        parent, member = models.ProviderSubscription, models.ProviderSubscriptionSeat
        matches = db.execute(
            select(parent, member)
            .join(member, member.subscription_id == parent.id)
            .where(
                parent.account_id == account_id,
                parent.provider == provider,
                parent.id == sub.id
                if sub is not None
                else parent.external_ref.is_(None),
                member.account_id == account_id,
                member.identity_source == "manual",
                member.external_account_ref.is_(None),
                func.lower(member.email) == email.lower(),
            )
            .limit(2)
            .with_for_update()
        ).all()
        if len(matches) == 1:
            sub, seat = matches[0]
            sub.external_ref = identity.external_ref
            seat.external_account_ref = identity.external_account_ref
            seat.identity_source = identity.source
            seat.first_seen_at = now
    if seat is None:
        assignee = _assigned_user(db, account_id, secret_id, email)
        if sub is None:
            sub = models.ProviderSubscription(
                account_id=account_id,
                provider=provider,
                origin="detected",
                owner_user_id=assignee,
                external_ref=identity.external_ref if identity else None,
            )
            db.add(sub)
            db.flush()
        seat = models.ProviderSubscriptionSeat(
            account_id=account_id,
            subscription_id=sub.id,
            external_account_ref=identity.external_account_ref if identity else None,
            email=email,
            identity_source=identity.source if identity else "none",
            assigned_user_id=assignee,
            first_seen_at=now,
            last_seen_at=now,
        )
        db.add(seat)
        db.flush()
    elif identity:
        seat.email = identity.email or seat.email
        if not seat.last_reading:
            seat.last_seen_at = now
    assert sub is not None
    if identity and identity.plan_label and sub.plan_source != "manual":
        if identity.source != "device" or sub.plan_source != "provider":
            sub.plan_key = match_label(provider, identity.plan_label)
            sub.plan_label = identity.plan_label
            sub.plan_source = "device" if identity.source == "device" else "provider"
    elif (
        identity
        and identity.source == "provider_profile"
        and sub.plan_source == "provider"
    ):
        sub.plan_label = None
        sub.plan_key = None
        sub.plan_source = "unknown"
    _plan_basis(sub)
    _clear_shared_owner(sub)
    # Both stored logins and newly forwarded identities can change the plan,
    # billable seat count or assignee. Publish the revision with the mutation.
    from preloop.models.crud import crud_account

    crud_account.bump_cost_revision(db, account_id=account_id)
    return seat


def attach_seat_identity(
    db: Session, account_id: UUID, identity: ProviderIdentity
) -> models.ProviderSubscriptionSeat:
    """Resolve a verified forwarded seat without using a stored login."""
    seat, sub = models.ProviderSubscriptionSeat, models.ProviderSubscription
    existing = db.scalar(
        select(seat)
        .join(sub, sub.id == seat.subscription_id)
        .where(
            sub.account_id == account_id,
            sub.provider == identity.provider,
            sub.external_ref == identity.external_ref,
            seat.account_id == account_id,
            seat.external_account_ref == identity.external_account_ref,
        )
    )
    if existing is not None:
        if identity.email and existing.email != identity.email:
            existing.email = identity.email
        return existing
    _lock_account(db, account_id)
    return _find_or_create_seat(db, account_id, identity.provider, identity, None)


def quota_seat_for_login(
    db: Session, account_id: UUID, secret_id: UUID, provider: str
) -> tuple[UUID, list[tuple[UUID, int]]]:
    """Resolve the binding and sibling throttle keys in one indexed statement."""
    login = models.ProviderSubscriptionLogin
    sibling = aliased(login)
    rows = db.execute(
        select(login.seat_id, sibling.secret_reference_id, sibling.secret_version)
        .join(
            sibling,
            (sibling.seat_id == login.seat_id) & (sibling.account_id == account_id),
        )
        .where(login.account_id == account_id, login.secret_reference_id == secret_id)
        .limit(256)
        .with_for_update(read=True, of=login)
    ).all()
    if rows:
        return rows[0].seat_id, [
            (row.secret_reference_id, row.secret_version) for row in rows
        ]
    seat = _attach(db, account_id, secret_id, provider, None, only_if_missing=True)
    return seat.id, []


def _attach(
    db: Session,
    account_id: UUID,
    secret_id: UUID,
    provider: str,
    identity: ProviderIdentity | None,
    *,
    only_if_missing: bool = False,
) -> models.ProviderSubscriptionSeat:
    secret = crud_secret_reference.get_for_update(
        db, secret_id=secret_id, account_id=account_id
    )
    if (
        secret is None
        or PROVIDERS.get((secret.meta_data or {}).get("credential_type", ""))
        != provider
    ):
        raise ValueError(
            "Subscription credential does not belong to this account and provider"
        )
    _lock_account(db, account_id)
    login = db.scalar(
        select(models.ProviderSubscriptionLogin)
        .where(
            models.ProviderSubscriptionLogin.secret_reference_id == secret_id,
            models.ProviderSubscriptionLogin.account_id == account_id,
        )
        .with_for_update()
    )
    previous = (
        db.get(models.ProviderSubscriptionSeat, login.seat_id, populate_existing=True)
        if login
        else None
    )
    if previous and (
        only_if_missing or (identity is None and previous.identity_source == "none")
    ):
        if (
            identity is None
            and previous.identity_source == "none"
            and login.pending_hint
        ):
            sub = db.get(models.ProviderSubscription, previous.subscription_id)
            assert sub is not None
            from preloop.models.crud import crud_account

            _apply_device_hint(db, login, previous, sub, secret.version, None)
            if db.is_modified(sub):
                crud_account.bump_cost_revision(db, account_id=account_id)
        return previous
    seat = _find_or_create_seat(db, account_id, provider, identity, secret_id)
    now = datetime.now(timezone.utc)
    if previous and previous.id != seat.id and previous.identity_source == "none":
        provider_seat_quota.move_placeholder(db, previous, seat)
    if login is None:
        login = models.ProviderSubscriptionLogin(
            account_id=account_id, secret_reference_id=secret_id
        )
        db.add(login)
    login.resolved_subscription_ref = identity.external_ref if identity else None
    login.resolved_member_ref = identity.external_account_ref if identity else None
    login.seat_id = seat.id
    login.identity_status = "resolved" if identity else "unresolved"
    login.identity_checked_at = now if identity else None
    login.secret_version = secret.version
    login.identity_failures = 0
    login.identity_failure_reason = None
    sub = db.get(models.ProviderSubscription, seat.subscription_id)
    assert sub is not None
    _apply_device_hint(db, login, seat, sub, secret.version, identity)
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
                "subscription_id": str(seat.subscription_id),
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


def login_identity(
    db: Session, account_id: UUID, secret_id: UUID
) -> tuple[str | None, str | None, str | None] | None:
    """Read seat labels and the billing account for this version of a login."""
    login, seat, sub, secret = (
        models.ProviderSubscriptionLogin,
        models.ProviderSubscriptionSeat,
        models.ProviderSubscription,
        models.SecretReference,
    )
    row = db.execute(
        select(
            seat.email,
            sub.plan_label,
            sub.external_ref,
            login.secret_version,
            secret.version,
        )
        .select_from(login)
        .join(seat, seat.id == login.seat_id)
        .join(sub, sub.id == seat.subscription_id)
        .join(secret, secret.id == login.secret_reference_id)
        .where(
            login.secret_reference_id == secret_id,
            login.account_id == account_id,
            seat.account_id == account_id,
            sub.account_id == account_id,
            secret.account_id == account_id,
        )
    ).one_or_none()
    if row is None:
        return None
    if row.secret_version != row.version:
        return None, None, None
    return row.email, row.plan_label, row.external_ref


def list_for_account(
    db: Session, account_id: UUID, *, seat_ids: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """Load seats and their optional logins, models and agents in bounded queries."""
    login, seat, sub, secret = (
        models.ProviderSubscriptionLogin,
        models.ProviderSubscriptionSeat,
        models.ProviderSubscription,
        models.SecretReference,
    )
    records = db.execute(
        select(secret, login, seat, sub)
        .select_from(sub)
        .outerjoin(
            seat, (seat.subscription_id == sub.id) & (seat.account_id == account_id)
        )
        .outerjoin(login, (login.seat_id == seat.id) & (login.account_id == account_id))
        .outerjoin(
            secret,
            (secret.id == login.secret_reference_id)
            & (secret.account_id == account_id),
        )
        .options(defer(secret.encrypted_value), defer(secret.external_ref))
        .where(sub.account_id == account_id)
        .where(seat.id.in_(seat_ids) if seat_ids is not None else True)
        .order_by(
            *((sub.provider, sub.id, seat.id) if seat_ids is not None else ()),
            secret.created_at,
            secret.id,
            seat.id,
        )
    )
    entries = []
    result: dict[UUID, dict[str, Any]] = {}
    for credential, attached, member, subscription in records:
        entry = dict(
            secret=credential,
            login=attached,
            seat=member,
            subscription=subscription,
            agents=[],
            models=[],
        )
        if credential is not None:
            result[credential.id] = entry
        entries.append(entry)
    if not result:
        return entries
    secret_ids = list(result)
    usage, model, audit = models.ApiUsage, models.AIModel, models.AuditLog
    # Look up the latest gateway request per bound model through the existing
    # timestamp index. A quota reading can belong to a different login.
    last_request = (
        select(usage.timestamp)
        .where(
            usage.account_id == account_id,
            usage.ai_model_id == model.id,
            usage.action_type == "model_gateway",
        )
        .order_by(usage.timestamp.desc(), usage.id.desc())
        .limit(1)
        .correlate(model)
        .scalar_subquery()
    )
    for key, used in db.execute(
        select(model.credentials_secret_id, func.max(last_request))
        .where(
            model.account_id == account_id, model.credentials_secret_id.in_(secret_ids)
        )
        .group_by(model.credentials_secret_id)
    ):
        result[key]["last_used_at"] = used
    for secret_id, refreshed in db.execute(
        select(audit.resource_id, func.max(audit.timestamp))
        .where(
            audit.account_id == account_id,
            audit.resource_type == "secret_reference",
            audit.action == "subscription.refreshed",
            audit.status == "success",
            audit.resource_id.in_([str(key) for key in secret_ids]),
        )
        .group_by(audit.resource_id)
    ):
        result[UUID(secret_id)]["refreshed"] = refreshed
    ai_models = (
        db.execute(
            select(models.AIModel)
            .where(
                models.AIModel.account_id == account_id,
                models.AIModel.credentials_secret_id.in_(secret_ids),
            )
            .order_by(models.AIModel.name)
        )
        .scalars()
        .all()
    )
    binding = models.ManagedAgentAIModelBinding
    agent_rows = db.execute(
        select(
            models.AIModel.credentials_secret_id,
            models.ManagedAgent.id,
            models.ManagedAgent.display_name,
            models.ManagedAgent.enrollment_hostname,
            models.ManagedAgent.owner_user_id,
            models.ManagedAgent.last_seen_at,
        )
        .join(binding, binding.ai_model_id == models.AIModel.id)
        .join(models.ManagedAgent, models.ManagedAgent.id == binding.managed_agent_id)
        .where(
            models.AIModel.account_id == account_id,
            models.AIModel.credentials_secret_id.in_(secret_ids),
            binding.account_id == account_id,
            binding.status != "inactive",
            models.ManagedAgent.account_id == account_id,
            models.ManagedAgent.lifecycle_state == "active",
        )
        .distinct()
    ).all()
    for ai_model in ai_models:
        if ai_model.credentials_secret_id in result:
            result[ai_model.credentials_secret_id]["models"].append(ai_model)
    for secret_id, agent_id, name, host, owner_id, last_seen in agent_rows:
        if secret_id not in result:
            continue
        result[secret_id]["agents"].append(
            {
                "id": agent_id,
                "name": name,
                "hostname": host,
                "owner_user_id": owner_id,
                "last_seen_at": last_seen,
            }
        )
    return entries


def _due(now: datetime) -> ColumnElement[bool]:
    """Whether a credential is new, rotated, or eligible for another attempt."""
    secret, login = models.SecretReference, models.ProviderSubscriptionLogin
    return or_(
        login.id.is_(None),
        login.secret_version != secret.version,
        # A resolved login never has a NULL check time except when it was
        # queued to re-read its plan.
        and_(
            login.identity_status == "resolved",
            login.identity_checked_at.is_(None),
        ),
        and_(
            login.identity_status != "resolved",
            login.identity_failures < 7,
            or_(
                login.identity_checked_at.is_(None),
                login.identity_checked_at <= now - timedelta(days=1),
            ),
        ),
    )


def due_logins(db: Session, now: datetime) -> list[tuple[UUID, UUID]]:
    """Select a bounded, fair batch, including credentials from older writers."""
    secret, login = models.SecretReference, models.ProviderSubscriptionLogin
    order = (
        login.identity_checked_at.asc().nulls_first(),
        secret.created_at,
        secret.id,
    )
    ranked = (
        select(
            secret.account_id,
            secret.id,
            func.row_number()
            .over(partition_by=secret.account_id, order_by=order)
            .label("position"),
            login.identity_checked_at,
        )
        .outerjoin(login, login.secret_reference_id == secret.id)
        .where(
            secret.account_id.is_not(None),
            secret.backend_type == "local_encrypted",
            secret.secret_kind == "ai_model_credentials",
            secret.meta_data["credential_type"].astext.in_(PROVIDERS),
            secret.status.not_in(("return_pending", "handed_back")),
            _due(now),
        )
        .subquery()
    )
    rows = db.execute(
        select(ranked.c.account_id, ranked.c.id)
        .where(ranked.c.position <= 20)
        .order_by(
            ranked.c.position,
            ranked.c.identity_checked_at.asc().nulls_first(),
            ranked.c.id,
        )
        .limit(100)
    )
    return [(account_id, key) for account_id, key in rows]


def claim_identity(
    db: Session, account_id: UUID, key: UUID, now: datetime
) -> models.SecretReference | None:
    """Reserve one attempt. Recheck under lock in case another worker got there."""
    secret = crud_secret_reference.get_for_update(
        db, secret_id=key, account_id=account_id
    )
    if (
        secret is None
        or secret.subscription_return_started
        or secret.backend_type != "local_encrypted"
        or secret.secret_kind != "ai_model_credentials"
    ):
        return None
    provider = PROVIDERS.get((secret.meta_data or {}).get("credential_type", ""))
    if not provider:
        return None
    login = db.scalar(
        select(models.ProviderSubscriptionLogin).where(
            models.ProviderSubscriptionLogin.secret_reference_id == key
        )
    )
    if login is None:
        attach_unresolved(db, account_id, key, provider)
        login = db.scalars(
            select(models.ProviderSubscriptionLogin).where(
                models.ProviderSubscriptionLogin.secret_reference_id == key
            )
        ).one()
    if (
        login.secret_version == secret.version
        and login.identity_status == "resolved"
        and login.identity_checked_at is None
    ):
        # Re-read the plan of a resolved login once; it stays on its seat.
        login.identity_checked_at = now
        db.flush()
        return secret
    if login.secret_version != secret.version:
        login.identity_failures = 0
    elif (
        login.identity_status == "resolved"
        or login.identity_failures >= 7
        or (
            login.identity_checked_at is not None
            and login.identity_checked_at > now - timedelta(days=1)
        )
    ):
        return None
    login.secret_version = secret.version
    login.identity_status = "unresolved"
    login.identity_checked_at = now
    db.flush()
    return secret


def finish_identity(
    db: Session,
    account_id: UUID,
    key: UUID,
    checked_at: datetime,
    identity: ProviderIdentity | None,
    reason: str | None = None,
    *,
    counted: bool = True,
) -> None:
    """Apply a lookup only to the same credential version and reservation.

    Args:
        db: Session; the caller commits.
        account_id: Account that owns the login.
        key: The login's secret reference id.
        checked_at: The reservation time returned by ``claim_identity``.
        identity: The resolved identity, or None when the lookup failed.
        reason: A code from ``IDENTITY_FAILURE_REASONS`` for a failed lookup.
        counted: False when the attempt never reached the provider (for example
            an expired copy of the login), so it does not use up the budget.
    """
    secret = crud_secret_reference.get_for_update(
        db, secret_id=key, account_id=account_id
    )
    if secret is None or secret.subscription_return_started:
        return
    login = db.scalar(
        select(models.ProviderSubscriptionLogin).where(
            models.ProviderSubscriptionLogin.secret_reference_id == key,
            models.ProviderSubscriptionLogin.secret_version == secret.version,
            models.ProviderSubscriptionLogin.identity_checked_at == checked_at,
        )
    )
    if not login:
        return
    if identity:
        attach_login(db, account_id, key, identity)
        return
    if login.identity_status == "resolved":
        # A failed plan re-read keeps the seat that was already verified.
        login.identity_failure_reason = (
            reason if reason in IDENTITY_FAILURE_REASONS else "no_identity"
        )
        db.flush()
        return
    failures = login.identity_failures + (1 if counted else 0)
    provider = PROVIDERS[(secret.meta_data or {})["credential_type"]]
    attach_unresolved(db, account_id, key, provider)
    login.identity_checked_at = checked_at
    login.identity_failures = failures
    login.identity_failure_reason = (
        reason if reason in IDENTITY_FAILURE_REASONS else "no_identity"
    )
    login.identity_status = "failed" if counted and failures < 7 else "unresolved"
    db.flush()


def fee_subscription_scope(
    account_id: UUID, start: datetime, end: datetime
) -> ColumnElement[bool]:
    """Match subscriptions that can accrue fees in the window.

    Args:
        account_id: Account whose subscriptions are visible.
        start: First included instant.
        end: Exclusive upper bound.

    Returns:
        An account and date predicate for the subscription table.
    """
    first, stop = dates(start, end)
    sub = models.ProviderSubscription
    return and_(
        sub.account_id == account_id,
        or_(sub.started_on.is_(None), sub.started_on < stop),
        or_(sub.ended_on.is_(None), sub.ended_on >= first),
    )


def fees_for_range(
    db: Session, account_id: UUID, start: datetime, end: datetime
) -> list[FeeLine]:
    """Load one account's charges and assignees in a single bounded round trip.

    Args:
        db: Caller-owned session.
        account_id: Account whose plan prices are visible.
        start: First included instant, UTC.
        end: Exclusive upper bound, UTC.

    Returns:
        Unrounded fee lines including explicit gaps for unknown prices.
    """
    sub, seat, user = (
        models.ProviderSubscription,
        models.ProviderSubscriptionSeat,
        models.User,
    )
    query = (
        select(sub, seat, member_label(user))
        .options(defer(seat.last_reading))
        .select_from(sub)
        .outerjoin(
            seat, and_(seat.subscription_id == sub.id, seat.account_id == account_id)
        )
        .outerjoin(
            user, and_(user.id == seat.assigned_user_id, user.account_id == account_id)
        )
        .where(fee_subscription_scope(account_id, start, end))
        .order_by(sub.id, seat.id)
    )
    charges: list[FeeLine] = []
    for plan, group in groupby(db.execute(query), key=lambda row: row[0]):
        seats = []
        names = {}
        for _, member, name in group:
            if member is not None:
                seats.append(member)
                if member.assigned_user_id and name:
                    names[member.assigned_user_id] = name
        charges.extend(fee_lines(plan, seats, names, start, end))
    return charges


def covers_copilot_organization(
    db: Session, account_id: UUID, organization: str, start: datetime, end: datetime
) -> bool:
    """Whether an overlapping Copilot plan names this same organization."""
    sub = models.ProviderSubscription
    first, stop = dates(start, end)
    return (
        db.scalar(
            select(sub.id)
            .where(
                sub.account_id == account_id,
                sub.provider == "github_copilot",
                sub.plan_key.in_(("copilot_business", "copilot_enterprise")),
                func.lower(sub.external_ref) == organization.strip().lower(),
                or_(sub.started_on.is_(None), sub.started_on < stop),
                or_(sub.ended_on.is_(None), sub.ended_on >= first),
            )
            .limit(1)
        )
        is not None
    )


def directory_billing(
    db: Session, account_id: UUID, ids: list[UUID] | None = None
) -> dict[
    models.ProviderSubscription, list[tuple[models.ProviderSubscriptionSeat, int]]
]:
    """Group seats by pricing inputs in SQL, optionally for just the visible plans."""
    sub, seat = models.ProviderSubscription, models.ProviderSubscriptionSeat
    result: dict[
        models.ProviderSubscription, list[tuple[models.ProviderSubscriptionSeat, int]]
    ] = {}
    query = (
        select(sub, seat.seat_tier, seat.price_amount, func.count(seat.id))
        .select_from(sub)
        .outerjoin(
            seat, and_(seat.account_id == account_id, seat.subscription_id == sub.id)
        )
        .where(sub.account_id == account_id)
        .group_by(sub.id, seat.seat_tier, seat.price_amount)
    )
    if ids is not None:
        query = query.where(sub.id.in_(ids))
    for plan, tier, amount, count in db.execute(query):
        groups = result.setdefault(plan, [])
        if count:
            groups.append((seat(seat_tier=tier, price_amount=amount), count))
    return result


def parent_overview(
    db: Session, account: models.Account, user: models.User
) -> tuple[models.User, str, int] | None:
    """Return only the count for a parent with an explicit active membership.

    The parent is the entry before the account itself in ``hierarchy_path``,
    like every other tree walk, so this holds at any depth.
    """
    path = list(account.hierarchy_path or [])
    if len(path) < 2 or not user.person_id or account.id != user.account_id:
        return None
    parent_id = path[-2]
    member, parent, sub = models.User, models.Account, models.ProviderSubscription
    row = db.execute(
        select(member, parent.organization_name, func.count(sub.id))
        .select_from(member)
        .join(parent, parent.id == member.account_id)
        .join(sub, sub.account_id == parent.id)
        .where(
            member.person_id == user.person_id,
            member.is_active,
            parent.id == parent_id,
            parent.is_active,
        )
        .group_by(member.id, parent.id)
    ).first()
    return (row[0], row[1] or "Parent account", row[2]) if row else None


def assignment_options(db: Session, account_id: UUID) -> list[tuple[UUID, str]]:
    """Read only display names and IDs for the account member picker."""
    user = models.User
    name = member_label(user)
    return [
        (key, label)
        for key, label in db.execute(
            select(user.id, name)
            .where(user.account_id == account_id, user.is_active)
            .order_by(name, user.id)
        )
    ]

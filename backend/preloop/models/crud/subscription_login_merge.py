"""Preview and apply an explicit merge of duplicate subscription logins."""

import hashlib
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from preloop.models import models
from preloop.models.crud import crud_ai_model
from preloop.models.crud.audit_log import crud_audit_log
from preloop.models.crud.provider_subscription import PROVIDERS
from preloop.schemas.subscription_quota import (
    SubscriptionMergeLogin,
    SubscriptionMergePlan,
    SubscriptionMergeRequest,
    SubscriptionModel,
)


class LoginMergeConflictError(ValueError):
    """The seat no longer has the reviewed set of healthy, matching logins."""


def merge_logins(
    db: Session,
    account_id: UUID,
    user_id: UUID,
    seat_id: UUID,
    request: SubscriptionMergeRequest,
) -> SubscriptionMergePlan | None:
    """Lock credentials in the same order as rotation and hand-back, then recheck.

    Args:
        db: Request transaction.
        account_id: Account in which the seat must exist.
        user_id: Operator requesting the merge.
        seat_id: Seat whose logins should share a credential.
        request: Preview or apply, including the operator's choice of survivor.

    Returns:
        The routing changes, or None for a missing seat in this account.

    Raises:
        LoginMergeConflictError: The login, seat, or reviewed changes are ineligible.
    """
    login, secret = models.ProviderSubscriptionLogin, models.SecretReference
    membership = select(login.secret_reference_id).where(
        login.account_id == account_id, login.seat_id == seat_id
    )
    credentials = db.scalars(
        select(secret)
        .where(secret.account_id == account_id, secret.id.in_(membership))
        .options(defer(secret.encrypted_value))
        .order_by(secret.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    # _attach locks the credential before the account. Serialize new arrivals
    # and inspect membership again after acquiring the account lock.
    db.execute(
        select(models.Account.id)
        .where(models.Account.id == account_id)
        .with_for_update(key_share=True)
    )
    seat = db.scalar(
        select(models.ProviderSubscriptionSeat)
        .where(
            models.ProviderSubscriptionSeat.id == seat_id,
            models.ProviderSubscriptionSeat.account_id == account_id,
        )
        .with_for_update()
    )
    if not seat:
        return None
    sub = db.scalar(
        select(models.ProviderSubscription).where(
            models.ProviderSubscription.id == seat.subscription_id,
            models.ProviderSubscription.account_id == account_id,
        )
    )
    members = {
        row.secret_reference_id: row
        for row in db.scalars(
            select(login)
            .where(login.account_id == account_id, login.seat_id == seat_id)
            .with_for_update()
        )
    }
    ids = {s.id for s in credentials}
    if (
        not credentials
        or ids != set(members)
        or not sub
        or not sub.external_ref
        or not seat.external_account_ref
    ):
        raise LoginMergeConflictError(
            "The seat needs a resolved identity and matching logins."
        )
    for ref in credentials:
        member = members[ref.id]
        if (
            member.identity_status != "resolved"
            or member.secret_version != ref.version
            or member.resolved_subscription_ref != sub.external_ref
            or member.resolved_member_ref != seat.external_account_ref
            or PROVIDERS.get((ref.meta_data or {}).get("credential_type"))
            != sub.provider
        ):
            raise LoginMergeConflictError(
                "The logins must resolve to the same current provider identity."
            )
        if ref.status != "active" or ref.upstream_credential_rejection:
            raise LoginMergeConflictError("Every login must be healthy before merging.")
    keep = _preferred_login(db, account_id, credentials)
    if not request.dry_run and request.keep_login_id != keep.id:
        raise LoginMergeConflictError(
            "The login to keep changed. Preview the merge again."
        )
    model = models.AIModel
    rows = db.scalars(
        select(model)
        .where(model.credentials_secret_id.in_(ids))
        .order_by(model.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if any(row.account_id != account_id for row in rows):
        raise LoginMergeConflictError("A login also has a model outside this account.")
    plan = _routing_plan(db, account_id, credentials, rows, keep.id)
    retire = plan.retire
    if request.dry_run or not retire:
        return plan
    if request.preview_revision and request.preview_revision != plan.revision:
        raise LoginMergeConflictError(
            "The affected logins or routes changed. Preview the merge again."
        )
    for row in rows:
        if row.credentials_secret_id != keep.id:
            row.credentials_secret_id = keep.id
            row.merged_login_id = keep.id
    db.flush()
    for retired in retire:
        crud_ai_model._delete_unreferenced_credential_secret(db, retired.id)
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=user_id,
        action="subscription.logins_merged",
        resource_type="provider_subscription_seat",
        resource_id=str(seat_id),
        status="success",
        details={
            "keep_login_id": str(keep.id),
            "retired_login_ids": [str(r.id) for r in retire],
            "model_ids": [m.id for r in retire for m in r.models],
        },
        commit=False,
    )
    db.commit()
    return plan


def _preferred_login(
    db: Session, account_id: UUID, credentials: Sequence[models.SecretReference]
) -> models.SecretReference:
    """Select the most recently refreshed healthy login, with a stable fallback."""
    ids = {ref.id for ref in credentials}
    audit = models.AuditLog
    refreshed = dict(
        db.execute(
            select(audit.resource_id, func.max(audit.timestamp))
            .where(
                audit.account_id == account_id,
                audit.action == "subscription.refreshed",
                audit.status == "success",
                audit.resource_type == "secret_reference",
                audit.resource_id.in_([str(key) for key in ids]),
            )
            .group_by(audit.resource_id)
        ).all()
    )
    # Last successful refresh wins. If none has refreshed, prefer the latest
    # locally verified upload. The stable id resolves timestamp ties.
    return max(
        credentials,
        key=lambda s: (
            str(s.id) in refreshed,
            refreshed.get(str(s.id)),
            s.last_verified_at is not None,
            s.last_verified_at,
            str(s.id),
        ),
    )


def _routing_plan(
    db: Session,
    account_id: UUID,
    credentials: Sequence[models.SecretReference],
    rows: Sequence[models.AIModel],
    keep_id: UUID,
) -> SubscriptionMergePlan:
    """List each affected route and fingerprint exactly what the operator reviews."""
    model = models.AIModel
    ids = {ref.id for ref in credentials}
    logins = {
        s.id: SubscriptionMergeLogin(id=s.id, name=s.name, models=[], agents=[])
        for s in credentials
    }
    for row in rows:
        logins[row.credentials_secret_id].models.append(
            SubscriptionModel(id=str(row.id), name=row.name)
        )
    agent, binding = models.ManagedAgent, models.ManagedAgentAIModelBinding
    bound = db.execute(
        select(model.credentials_secret_id, agent.id, agent.display_name)
        .join(binding, binding.ai_model_id == model.id)
        .join(agent, agent.id == binding.managed_agent_id)
        .where(
            model.credentials_secret_id.in_(ids),
            binding.account_id == account_id,
            agent.account_id == account_id,
            binding.status != "inactive",
        )
        .distinct()
        .order_by(model.credentials_secret_id, agent.id)
    )
    for key, agent_id, name in bound:
        logins[key].agents.append(
            SubscriptionModel(id=str(agent_id), name=name or str(agent_id))
        )
    retire = [item for key, item in logins.items() if key != keep_id]
    plan = SubscriptionMergePlan(
        keep_login_id=keep_id, keep=logins[keep_id], retire=retire, revision=""
    )
    plan.revision = hashlib.sha256(plan.model_dump_json().encode()).hexdigest()
    return plan

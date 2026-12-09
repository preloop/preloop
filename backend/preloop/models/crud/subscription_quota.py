"""CRUD for subscription credentials and their latest quota windows."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, defer

from preloop.models import models
from .base import CRUDBase

#: Credential types that are a person's subscription login.
SUBSCRIPTION_CREDENTIAL_TYPES = ("oauth_anthropic_claude_code", "oauth_openai_codex")


def _has_reset(window: Dict[str, Any], at: datetime) -> bool:
    """Whether a window's reported reset has passed by the given instant."""
    reset = window.get("resets_at")
    return reset is not None and datetime.fromisoformat(reset) < at


def _merge_windows(
    stored: models.SubscriptionQuota,
    incoming: List[Dict[str, Any]],
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """Keep the freshest reading for each key, pruning omitted, expired windows."""
    by_key = {window["key"]: window for window in incoming}
    now = datetime.now(timezone.utc)
    merged = []
    for window in stored.windows:
        replacement = by_key.pop(window["key"], None)
        # Rows written before per-window timestamps used a single observation.
        previous_time = window.get("observed_at") or stored.observed_at.isoformat()
        if replacement is not None and observed_at >= datetime.fromisoformat(
            previous_time
        ):
            merged.append(replacement)
        elif replacement is not None or not _has_reset(window, now):
            merged.append({**window, "observed_at": previous_time})

    # A late response can add a missing key, unless it had already reset by
    # the newer observation that omitted it.
    merged.extend(
        window
        for window in by_key.values()
        if observed_at >= stored.observed_at
        or not _has_reset(window, stored.observed_at)
    )
    # Match the parser order even when a shorter window or primary slot
    # first appears on a later response.
    if stored.provider == "anthropic":
        merged.sort(key=lambda w: (w.get("window_minutes") or float("inf"), w["key"]))
    else:
        merged.sort(key=lambda w: w["key"])
    return merged


class CRUDSubscriptionQuota(CRUDBase[models.SubscriptionQuota]):
    """Latest quota observation per subscription credential."""

    def record_observation(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        secret_reference_id: Union[uuid.UUID, str],
        provider: str,
        source: str,
        windows: List[Dict[str, Any]],
        status: Optional[str],
        details: Optional[Dict[str, Any]],
        observed_at: datetime,
        ai_model_id: Optional[Union[uuid.UUID, str]] = None,
        user_id: Optional[Union[uuid.UUID, str]] = None,
        agent_name: Optional[str] = None,
    ) -> None:
        """Merge quota windows and keep the latest request attribution.

        Args:
            db: Database session; the caller commits.
            account_id: Owning account.
            secret_reference_id: The credential the windows belong to.
            provider: ``anthropic`` or ``openai-codex``.
            source: Where the windows came from.
            windows: Parsed windows.
            status: Provider's overall verdict, if any.
            details: Other provider fields.
            observed_at: When the response carrying the windows arrived.
            ai_model_id: Model that served the request.
            user_id: Person whose request it was.
            agent_name: Agent or principal that sent it.
        """
        incoming = [
            {**window, "observed_at": observed_at.isoformat()} for window in windows
        ]
        latest = {
            "provider": provider,
            "source": source,
            "status": status,
            "details": details or None,
            "observed_at": observed_at,
            "last_ai_model_id": ai_model_id,
            "last_user_id": user_id,
            "last_agent_name": agent_name[:255] if agent_name else None,
        }
        quota = models.SubscriptionQuota
        locked = (
            select(quota)
            .where(
                quota.secret_reference_id == secret_reference_id,
                quota.account_id == account_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        row = db.scalars(locked).one_or_none()
        if row is None:
            # There is no row to lock on first use. If a concurrent insert wins,
            # read its committed windows under the same lock as any later write.
            insert = (
                pg_insert(quota)
                .values(
                    account_id=account_id,
                    secret_reference_id=secret_reference_id,
                    windows=incoming,
                    **latest,
                )
                .on_conflict_do_nothing(index_elements=[quota.secret_reference_id])
                .returning(quota.id)
            )
            if db.scalar(insert) is not None:
                return
            row = db.scalars(locked).one()

        row.windows = _merge_windows(row, incoming, observed_at)
        if observed_at >= row.observed_at:
            for field, value in latest.items():
                setattr(row, field, value)
        db.flush([row])

    def list_subscriptions(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        with_identity: bool = False,
    ) -> List[Dict[str, Any]]:
        """Every subscription credential on the account with what uses it.

        Args:
            db: Database session.
            account_id: Account to list.

        Returns:
            One dict per credential secret: ``secret`` (the reference row),
            ``credential_type``, ``models`` (AI model rows on the secret),
            ``agents`` (active bound agents with owner and host) and
            ``quota`` (the latest observation, or None).
        """
        secret_model = models.SecretReference
        query = (
            select(secret_model)
            .where(
                secret_model.account_id == account_id,
                secret_model.meta_data["credential_type"].astext.in_(
                    SUBSCRIPTION_CREDENTIAL_TYPES
                ),
            )
            .order_by(secret_model.created_at, secret_model.id)
        )
        if with_identity:
            login, seat, sub = (
                models.ProviderSubscriptionLogin,
                models.ProviderSubscriptionSeat,
                models.ProviderSubscription,
            )
            query = (
                query.options(
                    defer(secret_model.encrypted_value),
                    defer(secret_model.external_ref),
                )
                .add_columns(login, seat, sub)
                .join(login, login.secret_reference_id == secret_model.id)
                .join(seat, seat.id == login.seat_id)
                .join(sub, sub.id == seat.subscription_id)
                .where(
                    login.account_id == account_id,
                    seat.account_id == account_id,
                    sub.account_id == account_id,
                )
            )
        records = db.execute(query).all()
        secrets = [row[0] for row in records]
        if not secrets:
            return []
        secret_ids = [secret.id for secret in secrets]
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
            .join(
                models.ManagedAgent, models.ManagedAgent.id == binding.managed_agent_id
            )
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
        quotas = {
            row.secret_reference_id: row
            for row in db.execute(
                select(models.SubscriptionQuota).where(
                    models.SubscriptionQuota.account_id == account_id,
                    models.SubscriptionQuota.secret_reference_id.in_(secret_ids),
                )
            )
            .scalars()
            .all()
        }
        result: Dict[uuid.UUID, Dict[str, Any]] = {
            secret.id: {
                "secret": secret,
                "credential_type": (secret.meta_data or {}).get("credential_type"),
                "models": [],
                "agents": [],
                "quota": quotas.get(secret.id),
            }
            for secret in secrets
        }
        if with_identity:
            for secret, login_row, seat_row, subscription in records:
                result[secret.id].update(
                    login=login_row, seat=seat_row, subscription=subscription
                )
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
        return list(result.values())


crud_subscription_quota = CRUDSubscriptionQuota(models.SubscriptionQuota)

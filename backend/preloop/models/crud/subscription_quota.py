"""CRUD for subscription credentials and their latest quota windows."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, defer

from preloop.models import models
from .base import CRUDBase

#: Credential types that are a person's subscription login.
SUBSCRIPTION_CREDENTIAL_TYPES = ("oauth_anthropic_claude_code", "oauth_openai_codex")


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
        """Store an observation unless a newer one is already stored.

        Concurrent requests on one credential race to write; the row keeps
        whichever observation is newest, never the last writer.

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
        values = {
            "account_id": account_id,
            "secret_reference_id": secret_reference_id,
            "provider": provider,
            "source": source,
            "windows": windows,
            "status": status,
            "details": details or None,
            "observed_at": observed_at,
            "last_ai_model_id": ai_model_id,
            "last_user_id": user_id,
            "last_agent_name": (agent_name or None) and agent_name[:255],
        }
        statement = pg_insert(models.SubscriptionQuota).values(
            id=uuid.uuid4(), **values
        )
        update: Dict[str, Any] = {
            key: statement.excluded[key]
            for key in values
            if key not in ("account_id", "secret_reference_id")
        }
        update["updated_at"] = func.now()
        db.execute(
            statement.on_conflict_do_update(
                index_elements=["secret_reference_id"],
                set_=update,
                where=(
                    models.SubscriptionQuota.observed_at
                    <= statement.excluded.observed_at
                ),
            )
        )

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

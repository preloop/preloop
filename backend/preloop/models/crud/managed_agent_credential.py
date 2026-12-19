"""CRUD operations for durable managed-agent credentials."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from preloop.models import models

from .base import CRUDBase

ApiKey = models.ApiKey
ManagedAgentCredential = models.ManagedAgentCredential


def _utc_now() -> datetime:
    return datetime.now(UTC)


class CRUDManagedAgentCredential(CRUDBase[ManagedAgentCredential]):
    """CRUD helpers for durable managed-agent credentials."""

    def revoke_all_for_agent(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        reason: str,
        revoked_at: datetime,
    ) -> int:
        """Revoke credential metadata and keys in the caller's transaction.

        Args:
            db: Active database session.
            account_id: Owning account.
            agent_id: Agent being offboarded.
            reason: Operator-visible revocation explanation.
            revoked_at: Timestamp shared with the lifecycle transition.

        Returns:
            Number of newly revoked credential records.
        """
        rows = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.managed_agent_id == agent_id,
                self.model.status != "revoked",
            )
            .with_for_update()
            .all()
        )
        for row in rows:
            row.status = "revoked"
            row.revoked_at = revoked_at
            row.revoked_reason = reason
            if row.api_key is not None:
                row.api_key.is_active = False
                db.add(row.api_key)
            db.add(row)
        db.flush()
        return len(rows)

    def list_for_agent(
        self, db: Session, *, account_id: str, agent_id: str
    ) -> list[dict[str, Any]]:
        rows = (
            db.query(self.model, ApiKey, models.ToolSet.name)
            .join(ApiKey, self.model.api_key_id == ApiKey.id)
            .outerjoin(models.ToolSet, models.ToolSet.id == ApiKey.tool_set_id)
            .filter(
                self.model.account_id == account_id,
                self.model.managed_agent_id == agent_id,
            )
            .order_by(self.model.created_at.desc())
            .all()
        )
        return [
            {**self._row_to_summary(credential, key), "tool_set_name": name}
            for credential, key, name in rows
        ]

    def first_use(
        self,
        db: Session,
        *,
        account_id: UUID,
        user_id: UUID,
        agent_id: UUID,
        credential_id: UUID,
    ) -> dict[str, Any] | None:
        """Check custom setup without touching the key or loading usage contents.

        Args:
            db: Active session.
            account_id: Current account.
            user_id: Issuing membership, independent of the selected owner.
            agent_id: Visible custom agent.
            credential_id: Durable credential from the setup receipt.

        Returns:
            The current binding and two completion flags, or None if unavailable.
        """
        agent = models.ManagedAgent
        owner = aliased(models.User)
        usage = models.ApiUsage
        now = _utc_now().replace(tzinfo=None)
        # One snapshot of the live binding and both indexed existence checks.
        # Authentication alone can update last_used_at. Successful model calls
        # use the custom source principal, whereas MCP records the agent UUID.
        completed = select(usage.id).where(
            usage.account_id == account_id,
            usage.api_key_id == self.model.api_key_id,
            usage.timestamp.between(self.model.last_issued_at, now),
            usage.status_code == 200,
            usage.error_class.is_(None),
            usage.method == "POST",
            usage.usage_source.is_distinct_from("imported"),
            usage.usage_source.is_distinct_from("partial"),
            usage.meta_data["preview"].astext.is_(None),
            usage.meta_data["purpose"].astext.is_(None),
        )
        model = completed.where(
            usage.action_type == "model_gateway",
            usage.auth_subject_type == "api_key",
            usage.runtime_principal_type == agent.session_source_type,
            usage.runtime_principal_id == agent.session_source_id,
        )
        tool = completed.where(
            usage.action_type == "mcp_tool_call",
            usage.runtime_principal_type == "managed_agent",
            usage.runtime_principal_id == str(agent_id),
        )
        context = ApiKey.context_data
        principal = context["runtime_principal"]
        row = (
            db.execute(
                select(
                    self.model.id.label("credential_id"),
                    self.model.api_key_id,
                    self.model.last_issued_at,
                    agent.id.label("agent_id"),
                    agent.owner_user_id,
                    model.exists().label("model_succeeded"),
                    tool.exists().label("mcp_succeeded"),
                )
                .select_from(self.model)
                .join(ApiKey, ApiKey.id == self.model.api_key_id)
                .join(agent, agent.id == self.model.managed_agent_id)
                .join(models.Account, models.Account.id == agent.account_id)
                .join(models.User, models.User.id == self.model.created_by_user_id)
                .join(owner, owner.id == agent.owner_user_id)
                .where(
                    models.Account.is_active.is_(True),
                    models.User.account_id == account_id,
                    models.User.id == user_id,
                    models.User.is_active.is_(True),
                    owner.account_id == account_id,
                    owner.is_active.is_(True),
                    agent.id == agent_id,
                    agent.account_id == account_id,
                    agent.session_source_type == "custom",
                    agent.lifecycle_state == "active",
                    self.model.id == credential_id,
                    self.model.account_id == account_id,
                    self.model.credential_type == "durable_api_key",
                    self.model.status == "active",
                    self.model.revoked_at.is_(None),
                    self.model.last_issued_at <= now,
                    self.model.last_issued_at >= self.model.created_at,
                    self.model.last_issued_at >= ApiKey.created_at,
                    ApiKey.account_id == account_id,
                    ApiKey.user_id == user_id,
                    ApiKey.is_active.is_(True),
                    ApiKey.expires_at.is_(None) | (ApiKey.expires_at > now),
                    ApiKey.credential_type == "legacy",
                    ApiKey.credential_version.is_(None),
                    ApiKey.ci_principal_id.is_(None),
                    ApiKey.ci_actions.is_(None),
                    context["credential_kind"].as_string() == "managed_agent_durable",
                    context["managed_agent_id"].as_string() == str(agent_id),
                    principal["type"].as_string() == agent.session_source_type,
                    principal["id"].as_string() == agent.session_source_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row else None

    def count_active_for_agent(
        self, db: Session, *, account_id: str, agent_id: str
    ) -> int:
        """Count the agent's credentials that have not been revoked.

        Args:
            db: Database session.
            account_id: Account the agent belongs to.
            agent_id: Managed agent id.

        Returns:
            Number of credentials in the ``active`` status.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.managed_agent_id == agent_id,
                self.model.status == "active",
            )
            .count()
        )

    def get_for_agent(
        self, db: Session, *, account_id: str, agent_id: str, credential_id: str
    ) -> Optional[ManagedAgentCredential]:
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.managed_agent_id == agent_id,
                self.model.id == credential_id,
            )
            .first()
        )

    def create_for_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        agent_id: Any,
        api_key_id: Any,
        created_by_user_id: Any,
        name: str,
        description: Optional[str] = None,
        scopes: Optional[list[str]] = None,
        key_prefix: Optional[str] = None,
        credential_type: str = "durable_api_key",
        issued_at: Optional[datetime] = None,
        commit: bool = True,
    ) -> ManagedAgentCredential:
        db_obj = ManagedAgentCredential(
            account_id=account_id,
            managed_agent_id=agent_id,
            api_key_id=api_key_id,
            created_by_user_id=created_by_user_id,
            name=name,
            description=description,
            credential_type=credential_type,
            status="active",
            scopes=scopes or [],
            key_prefix=key_prefix,
            last_issued_at=issued_at or _utc_now(),
        )
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def revoke_for_agent(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        credential_id: str,
        reason: Optional[str] = None,
        commit: bool = True,
    ) -> Optional[ManagedAgentCredential]:
        db_obj = self.get_for_agent(
            db,
            account_id=account_id,
            agent_id=agent_id,
            credential_id=credential_id,
        )
        if db_obj is None:
            return None
        db_obj.status = "revoked"
        db_obj.revoked_at = _utc_now()
        db_obj.revoked_reason = reason
        if db_obj.api_key is not None:
            db_obj.api_key.is_active = False
            context = dict(db_obj.api_key.context_data or {})
            context.pop("native_hook_lifecycle", None)
            db_obj.api_key.context_data = context
            db.add(db_obj.api_key)
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    @staticmethod
    def _row_to_summary(
        credential: ManagedAgentCredential, api_key: Optional[ApiKey]
    ) -> dict[str, Any]:
        return {
            "id": str(credential.id),
            "api_key_id": str(credential.api_key_id),
            "tool_set_id": api_key.tool_set_id if api_key else None,
            "created_by_user_id": (
                str(credential.created_by_user_id)
                if credential.created_by_user_id
                else None
            ),
            "name": credential.name,
            "description": credential.description,
            "credential_type": credential.credential_type,
            "status": credential.status,
            "scopes": list(credential.scopes or []),
            "key_prefix": credential.key_prefix,
            "created_at": credential.created_at,
            "updated_at": credential.updated_at,
            "last_issued_at": credential.last_issued_at,
            "last_used_at": api_key.last_used_at if api_key is not None else None,
            "expires_at": api_key.expires_at if api_key is not None else None,
            "revoked_at": credential.revoked_at,
            "revoked_reason": credential.revoked_reason,
        }


crud_managed_agent_credential = CRUDManagedAgentCredential(ManagedAgentCredential)

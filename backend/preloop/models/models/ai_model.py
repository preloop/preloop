"""AIModel model for storing model configurations."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

if TYPE_CHECKING:
    from .account import Account
    from .flow import Flow
    from .issue_set import IssueSet
    from .managed_agent_ai_model_binding import ManagedAgentAIModelBinding
    from .secret_reference import SecretReference


class AIModel(Base):
    """
    Stores AI model configurations.
    """

    __tablename__ = "ai_model"

    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Provider and model details
    provider_name: Mapped[str] = mapped_column(String(255), nullable=False)
    model_identifier: Mapped[str] = mapped_column(
        String(255), nullable=False, index=True
    )
    endpoint_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="direct", server_default="direct"
    )
    runner_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("flow_runner.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    api_endpoint: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    @property
    def api_key(self) -> None:
        """Compatibility read: credentials live only in SecretReference."""
        return None

    credentials_secret_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("secret_reference.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # A model repointed by a duplicate-login merge follows the surviving login.
    merged_login_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))

    # Ownership and sharing
    account_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Subscription-OAuth opt-in: the user who allowed their own hosted flow
    # executions to use this subscription. Applies only while that user still
    # owns the subscription (see ``services.subscription_flow_use``).
    owner_flow_use_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Additional parameters
    model_parameters: Mapped[Optional[Dict]] = mapped_column(JSONB, nullable=True)
    meta_data: Mapped[Optional[Dict]] = mapped_column(
        JSONB, nullable=True, default=dict
    )

    # Relationships
    account: Mapped[Optional["Account"]] = relationship(back_populates="ai_models")
    credentials_secret: Mapped[Optional["SecretReference"]] = relationship(
        back_populates="ai_models"
    )
    flows: Mapped[List["Flow"]] = relationship(back_populates="ai_model")
    issue_sets: Mapped[List["IssueSet"]] = relationship(back_populates="ai_model")
    managed_agent_bindings: Mapped[List["ManagedAgentAIModelBinding"]] = relationship(
        "ManagedAgentAIModelBinding",
        back_populates="ai_model",
        cascade="all, delete-orphan",
    )

    @property
    def model_kind(self) -> str:
        """Return the model service kind stored in metadata."""
        meta_data = self.meta_data if isinstance(self.meta_data, dict) else {}
        service_kind = meta_data.get("service_kind") or meta_data.get("model_kind")
        if isinstance(service_kind, str) and service_kind.strip():
            normalized = service_kind.strip().lower()
            if normalized in {"llm", "stt", "tts"}:
                return normalized
        return "llm"

    @property
    def uses_ambient_credentials(self) -> bool:
        """Whether this model uses provider-native ambient credentials."""
        meta_data = self.meta_data if isinstance(self.meta_data, dict) else {}
        provider_runtime = (
            meta_data.get("provider_runtime")
            if isinstance(meta_data.get("provider_runtime"), dict)
            else {}
        )
        if provider_runtime.get("ambient_credentials"):
            return True
        # Azure OpenAI with Entra ID authenticates from the server's identity.
        provider = (self.provider_name or "").strip().lower()
        azure_auth = provider_runtime.get("azure_auth")
        return (
            provider == "azure"
            and isinstance(azure_auth, str)
            and azure_auth.strip().lower() == "entra"
        )

    @property
    def has_api_key(self) -> bool:
        """Whether this model has any configured credential source."""
        return bool(self.credentials_secret_id or self.uses_ambient_credentials)

    @property
    def credential_type(self) -> Optional[str]:
        """Return the logical credential type configured for the model."""
        if self.credentials_secret:
            secret_kind = (self.credentials_secret.secret_kind or "").strip().lower()
            secret_meta = (
                self.credentials_secret.meta_data
                if isinstance(self.credentials_secret.meta_data, dict)
                else {}
            )
            if secret_kind == "ai_model_credentials":
                credential_type = secret_meta.get("credential_type")
                if isinstance(credential_type, str) and credential_type.strip():
                    return credential_type.strip()
            return "api_key"
        if self.uses_ambient_credentials:
            return "ambient_provider"
        return None

    @property
    def is_principal_bound_oauth(self) -> bool:
        """Whether this model's credential is bound to a human principal.

        Claude Code / Codex OAuth credentials authorize only that principal's
        own interactive traffic. They cannot serve Preloop's server-side
        generation (optimization, policy generation, summaries), so they must
        never be auto-selected as a default.
        """
        from preloop.services.secret_service import (
            PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES,
        )

        return self.credential_type in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES

    @property
    def supports_server_side_generation(self) -> bool:
        """Whether Preloop can run its own generation calls with this model."""
        return self.has_api_key and not self.is_principal_bound_oauth

    @property
    def credentials_upstream_rejection(self) -> Optional[Dict[str, Any]]:
        """The provider's standing rejection of the stored API key, if any.

        Recorded by the model gateway when the provider answers 401 for this
        credential, and removed when the provider next accepts it or the key
        is replaced or rotated.
        """
        if self.credentials_secret:
            return self.credentials_secret.upstream_credential_rejection
        return None

    @property
    def credentials_rejected(self) -> bool:
        """Whether the provider currently rejects the stored API key."""
        return self.credentials_upstream_rejection is not None

    @property
    def credentials_status(self) -> Optional[str]:
        """Status of the configured credential secret, if any.

        ``error`` covers both a failed OAuth refresh (stored on the secret)
        and an API key the provider rejected on its last use.
        """
        if self.credentials_secret:
            if self.credentials_secret.status == "active" and self.credentials_rejected:
                return "error"
            return self.credentials_secret.status
        return None

    @property
    def credentials_last_error(self) -> Optional[str]:
        """Summary of the last credential refresh error or key rejection."""
        rejection = self.credentials_upstream_rejection
        if rejection is not None and self.credentials_status == "error":
            from preloop.services.model_credential_health import (
                credential_rejection_summary,
            )

            return credential_rejection_summary(rejection)
        if (
            self.credentials_status == "error"
            and self.credentials_secret
            and isinstance(self.credentials_secret.meta_data, dict)
        ):
            return self.credentials_secret.meta_data.get("last_refresh_error")
        return None

    @property
    def credentials_last_error_code(self) -> Optional[str]:
        """Error code from the last refresh attempt or key rejection."""
        if self.credentials_rejected and self.credentials_status == "error":
            from preloop.services.model_credential_health import (
                UPSTREAM_AUTH_REJECTED_CODE,
                UPSTREAM_BILLING_REJECTED_CODE,
            )

            return (
                UPSTREAM_BILLING_REJECTED_CODE
                if self.credentials_upstream_rejection.get("status_code") == 402
                else UPSTREAM_AUTH_REJECTED_CODE
            )
        if (
            self.credentials_status == "error"
            and self.credentials_secret
            and isinstance(self.credentials_secret.meta_data, dict)
        ):
            code = self.credentials_secret.meta_data.get("last_refresh_code")
            return str(code) if code is not None else None
        return None

    @property
    def credentials_last_failed_at(self) -> Optional[datetime]:
        """Timestamp of the last failed refresh or provider rejection."""
        rejection = self.credentials_upstream_rejection
        if rejection is not None and self.credentials_status == "error":
            try:
                return datetime.fromisoformat(str(rejection["last_rejected_at"]))
            except (KeyError, ValueError):
                return None
        if (
            self.credentials_status == "error"
            and self.credentials_secret
            and isinstance(self.credentials_secret.meta_data, dict)
        ):
            val = self.credentials_secret.meta_data.get("last_refresh_failed_at")
            if isinstance(val, str) and val.strip():
                try:
                    return datetime.fromisoformat(val)
                except (ValueError, TypeError):
                    return None
            elif isinstance(val, datetime):
                return val
        return None

    @property
    def credentials_last_verified_at(self) -> Optional[datetime]:
        """Timestamp when the credentials were last verified or refreshed."""
        if self.credentials_secret:
            return self.credentials_secret.last_verified_at
        return None

    @property
    def credentials_version(self) -> Optional[int]:
        """Rotation counter of the credential secret (1 = never rotated)."""
        if self.credentials_secret:
            return self.credentials_secret.version
        return None

    @property
    def credentials_rotated_at(self) -> Optional[datetime]:
        """When the credential material was last replaced, if ever."""
        if self.credentials_secret:
            return self.credentials_secret.rotated_at
        return None

    @property
    def credentials_backend_type(self) -> Optional[str]:
        """Return the backend type for the configured credentials."""
        if self.credentials_secret:
            return self.credentials_secret.backend_type
        if self.uses_ambient_credentials:
            return "ambient_provider"
        return None

    @property
    def credentials_external_ref(self) -> Optional[str]:
        """Return the external secret reference when applicable."""
        if self.credentials_secret:
            return self.credentials_secret.external_ref
        return None

    def __repr__(self):
        return f"<AIModel(id={self.id}, name='{self.name}')>"

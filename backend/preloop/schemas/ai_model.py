"""Pydantic schemas for AIModel."""

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)

from preloop.models.schemas.executor_eligibility import ExecutorEligibility
from preloop.schemas.gateway_usage import (
    AccountGatewayUsageSearchResponse,
    GatewayTokenUsage,
    GatewayUsageSearchResultItem,
    GatewayUsageByDay,
    GatewayUsageBySession,
)
from preloop.schemas.openrouter import validate_model_routing
from preloop.services.azure_openai import normalize_azure_auth_meta

OPENAI_CODEX_OAUTH_TYPE = "oauth_openai_codex"
ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE = "oauth_anthropic_claude_code"


class AIModelAgentLink(BaseModel):
    """An agent configured to use this model, independent of traffic."""

    id: str
    name: str
    agent_kind: str


class AIModelFlowLink(BaseModel):
    """A flow whose saved model selection names this model."""

    id: str
    name: str
    is_enabled: Optional[bool] = Field(
        default=None, description="Whether the flow can be triggered"
    )
    last_execution_at: Optional[datetime] = Field(
        default=None, description="Start time of the flow's most recent run"
    )
    last_execution_status: Optional[str] = Field(
        default=None, description="Status of the flow's most recent run"
    )


class AIModelCiIdentityLink(BaseModel):
    """A restricted CI identity bound to a flow that uses this model.

    Carries lifetime metadata only, never key material.
    """

    id: str
    name: str
    flow_id: str
    is_active: bool
    retired: bool = False
    active_key_count: int = 0
    key_expires_at: Optional[datetime] = Field(
        default=None,
        description=(
            "Soonest expiry among the identity's active keys; null when no "
            "active key expires"
        ),
    )


class AIModelSharedCredentialLink(BaseModel):
    """Another model of the account that resolves the same credential secret."""

    id: str
    name: str
    credentials_status: Optional[str] = None


class AIModelUsedByResponse(BaseModel):
    """Visible configured consumers; observed usage has its own endpoint."""

    agents: list[AIModelAgentLink] = Field(default_factory=list)
    flows: list[AIModelFlowLink] = Field(default_factory=list)
    ci_identities: list[AIModelCiIdentityLink] = Field(
        default_factory=list,
        description="Restricted CI identities bound to the listed flows",
    )
    shared_credential_models: list[AIModelSharedCredentialLink] = Field(
        default_factory=list,
        description="Other models that use the same stored credential",
    )
    enabled_flow_count: int = Field(
        default=0, description="Listed flows that can run and would break"
    )
    disabled_flow_count: int = Field(
        default=0, description="Listed flows that are disabled and cannot run"
    )
    truncated: bool = False


class AIModelInUseDetail(BaseModel):
    """Body of the 409 a delete returns while flows still select the model."""

    code: Literal["model_in_use"] = "model_in_use"
    message: str
    flow_count: int = Field(
        description=(
            "Enabled flows of the account that select the model, visible or "
            "not; only these block the delete"
        )
    )
    disabled_flow_count: int = Field(
        default=0,
        description=(
            "Disabled flows that select the model. They do not block the "
            "delete; it marks them and names them in the audit entry"
        ),
    )
    flows: list[AIModelFlowLink] = Field(
        default_factory=list, description="The enabled flows the caller can see"
    )


class AIModelInUseResponse(BaseModel):
    """The 409 body as sent: FastAPI wraps the refusal in ``detail``."""

    detail: AIModelInUseDetail


# Keys the credential resolver reads for each subscription-OAuth type. Codex
# needs the ChatGPT account id on every upstream call, and the server refreshes
# its single-use token, so refresh and expiry are mandatory. Claude Code also
# supports long-lived access-only tokens, which the resolver never refreshes.
_OAUTH_REQUIRED_PAYLOAD_KEYS: Dict[str, Tuple[str, ...]] = {
    OPENAI_CODEX_OAUTH_TYPE: ("access", "refresh", "account_id", "expires"),
    ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE: ("access",),
}
_OAUTH_OPTIONAL_PAYLOAD_KEYS: Dict[str, Tuple[str, ...]] = {
    OPENAI_CODEX_OAUTH_TYPE: (),
    ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE: ("refresh", "expires"),
}
# Key names used by the provider tools' own auth files, mapped to the name
# Preloop stores. Sending these is the most common mistake.
_OAUTH_PAYLOAD_KEY_ALIASES: Dict[str, str] = {
    "access_token": "access",
    "refresh_token": "refresh",
    "expires_at": "expires",
}
# 10**12 ms is 2001-09-09. Any smaller positive expiry is almost certainly
# epoch seconds, which the resolver would read as an already-expired token.
_MIN_EPOCH_MILLIS = 10**12
# 10**14 ms is the year 5138. A larger value is epoch micro- or nanoseconds,
# which the resolver would read as a far-future expiry and never refresh.
_MAX_EPOCH_MILLIS = 10**14

CREDENTIAL_PAYLOAD_DESCRIPTION = (
    "Inline credential payload for non-API-key auth, stored encrypted. "
    "Validated per credential_type at write time; an invalid payload returns "
    "422 and nothing is stored. For 'oauth_openai_codex' send "
    "{access, refresh, account_id, expires}: access, refresh and account_id "
    "are non-empty strings and expires is the access-token expiry as an "
    "integer in epoch milliseconds. For 'oauth_anthropic_claude_code' "
    "send {access, expires} for a copied workstation login, with expires in "
    "epoch milliseconds. Claude Code renews it and keeps its refresh grant. "
    "For a separately issued gateway grant, include refresh (non-empty string) "
    "and set refresh_owner to gateway. "
    "For an access-only token from claude setup-token, send setup_token=true "
    "and omit refresh. Include expires when the issuer reports an expiry. "
    "The key names from the tools' own auth files "
    "(access_token, refresh_token, expires_at) are rejected. This is the "
    "same shape POST /ai-models/{model_id}/credentials/export returns."
)


def _oauth_payload_value_error(key: str, value: Any) -> Optional[str]:
    """Return a validation message for one OAuth payload value, or None.

    Args:
        key: Canonical payload key being checked.
        value: The value the caller sent for ``key``.

    Returns:
        A short message naming the key and the problem, or None when valid.
    """
    if key == "expires":
        if isinstance(value, bool) or not isinstance(value, int):
            return "expires must be an integer (epoch milliseconds)"
        if value <= 0:
            return "expires must be a positive integer (epoch milliseconds)"
        if value < _MIN_EPOCH_MILLIS:
            return (
                "expires looks like epoch seconds; send epoch milliseconds "
                "(seconds * 1000)"
            )
        if value > _MAX_EPOCH_MILLIS:
            return (
                "expires is too large for epoch milliseconds (microseconds or "
                "nanoseconds?)"
            )
        return None
    if not isinstance(value, str) or not value.strip():
        return f"{key} must be a non-empty string"
    return None


def validate_credential_payload(
    credential_type: Optional[str], credential_payload: Optional[Dict]
) -> None:
    """Check an inline credential payload against its credential type.

    Only the subscription-OAuth types have a fixed shape. Other types are
    accepted unchanged. Extra keys that are not known aliases are ignored.

    Args:
        credential_type: The ``credential_type`` sent with the payload.
        credential_payload: The ``credential_payload`` dict sent by the caller.

    Raises:
        ValueError: If required keys are missing, a value has the wrong type,
            or a known alias is used instead of the canonical key. The message
            lists every problem found.
    """
    if credential_type not in _OAUTH_REQUIRED_PAYLOAD_KEYS:
        return
    payload = credential_payload or {}
    required = _OAUTH_REQUIRED_PAYLOAD_KEYS[credential_type]
    optional = _OAUTH_OPTIONAL_PAYLOAD_KEYS[credential_type]
    problems: List[str] = []

    missing = [key for key in required if key not in payload]
    if missing:
        problems.append("missing keys: " + ", ".join(missing))
    for alias, expected in _OAUTH_PAYLOAD_KEY_ALIASES.items():
        if alias in payload:
            problems.append(f"unexpected key '{alias}': use '{expected}'")
    for key in (*required, *optional):
        if key not in payload:
            continue
        message = _oauth_payload_value_error(key, payload[key])
        if message:
            problems.append(message)

    if problems:
        raise ValueError(
            f"invalid credential_payload for {credential_type}: " + "; ".join(problems)
        )
    if (
        credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE
        and "refresh_owner" in payload
    ):
        if payload["refresh_owner"] != "gateway" or not payload.get("refresh"):
            raise ValueError("refresh_owner requires a dedicated gateway refresh grant")
    expires = payload.get("expires")
    if credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE and "setup_token" in payload:
        if payload["setup_token"] is not True or payload.get("refresh"):
            raise ValueError("setup_token requires true and no refresh grant")
    # Claude imports require a current native login. Do not consume its
    # single-use refresh grant merely to establish whether a stale local
    # bundle is usable. Stored gateway grants still refresh normally.
    if (
        credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE
        and expires is not None
        and expires <= int(datetime.now(timezone.utc).timestamp() * 1000)
    ):
        if payload.get("refresh"):
            raise ValueError(
                "Open Claude Code once so it refreshes its login, then rerun."
            )
        raise ValueError(
            "Claude's access token expired. Run `claude auth login --claudeai`, "
            "then rerun."
        )


class CredentialIdentityHint(BaseModel):
    """Allowlisted display labels accompanying a native subscription login."""

    model_config = ConfigDict(extra="forbid")
    source: Literal["claude_local_config", "codex_token_claims", "codex_app_server"]
    email: str | None = Field(default=None, max_length=128)
    plan_label: str | None = Field(default=None, max_length=128)
    organization_name: str | None = Field(default=None, max_length=128)

    @field_validator("email", "plan_label", "organization_name")
    @classmethod
    def bounded_label(cls, value: str | None) -> str | None:
        """Accept printable labels of up to 128 UTF-8 bytes."""
        if value is not None and (not value.isprintable() or len(value.encode()) > 128):
            raise ValueError("Expected a printable label of at most 128 bytes")
        return value

    def validate_provider(self, credential_type: str | None) -> None:
        """Require a hint to accompany its provider's inline credential."""
        expected = (
            "oauth_anthropic_claude_code"
            if self.source == "claude_local_config"
            else "oauth_openai_codex"
        )
        if credential_type != expected:
            raise ValueError(
                "Identity hint requires the corresponding subscription login"
            )


class AIModelBase(BaseModel):
    """Base schema for AIModel, containing common attributes."""

    name: str = Field(..., description="User-defined name for this model configuration")
    description: Optional[str] = Field(None, description="Optional description")
    provider_name: str = Field(..., description="e.g., 'openai', 'anthropic'")
    model_identifier: str = Field(
        ..., description="Standardized identifier, e.g., 'gpt-5.4-turbo'"
    )
    model_kind: Literal["llm", "stt", "tts"] = Field(
        "llm",
        description="Service kind for this model configuration: inference, STT, or TTS",
    )
    endpoint_type: Literal["direct", "runner"] = "direct"
    runner_id: Optional[uuid.UUID] = None
    api_endpoint: Optional[str] = Field(
        None, description="URL for the model's API, if not standard"
    )
    api_key: Optional[str] = Field(None, description="API key for the model provider")
    credential_type: Optional[str] = Field(
        None,
        description=(
            "Optional inline credential envelope type, e.g. 'oauth_openai_codex'"
        ),
    )
    credential_identity_hint: CredentialIdentityHint | None = None
    credential_payload: Optional[Dict] = Field(
        None, description=CREDENTIAL_PAYLOAD_DESCRIPTION
    )
    credentials_backend_type: Optional[str] = Field(
        None,
        description="Optional external credential backend type, e.g. 'vault_kv_v2'",
    )
    credentials_external_ref: Optional[str] = Field(
        None,
        description="Optional external secret reference for provider credentials",
    )
    credentials_meta_data: Optional[Dict] = Field(
        None,
        description="Optional metadata for external secret backends, e.g. field/version",
    )
    is_default: bool = Field(
        False, description="Indicates if this is the default model for the account"
    )
    model_parameters: Optional[Dict] = Field(
        None,
        description=(
            "Model-specific parameters such as temperature and max_tokens. "
            "For OpenRouter, provider is a validated routing preferences object; "
            "saved preferences override client routing and unknown fields are rejected."
        ),
    )
    meta_data: Optional[Dict] = Field(
        None, description="Optional, for custom fields, labels, etc."
    )

    _validate_model_routing = field_validator("model_parameters")(
        validate_model_routing
    )


class AIModelCreate(AIModelBase):
    """Schema for creating a new AIModel entry."""

    credentials_secret_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "Reuse an existing SecretReference instead of minting a new one. Used to "
            "create several models that share a single provider key. The secret must "
            "already belong to the caller's account."
            " A matching subscription credential_payload may repair a terminally "
            "failed shared secret in place; a healthy shared secret is preserved."
        ),
    )

    @model_validator(mode="after")
    def validate_credentials(self):
        # Azure auth mode lives in provider_runtime (azure_auth key|entra).
        self.meta_data = normalize_azure_auth_meta(
            self.meta_data, provider_name=self.provider_name
        )
        has_inline_payload = (
            self.credential_type is not None or self.credential_payload is not None
        )
        has_external = any(
            value is not None
            for value in (
                self.credentials_backend_type,
                self.credentials_external_ref,
                self.credentials_meta_data,
            )
        )
        if self.credentials_secret_id is not None and (
            self.api_key
            or has_external
            or (
                has_inline_payload
                and self.credential_type not in _OAUTH_REQUIRED_PAYLOAD_KEYS
            )
        ):
            raise ValueError(
                "credentials_secret_id cannot be combined with new credential material"
            )
        if self.api_key and (has_external or has_inline_payload):
            raise ValueError("api_key cannot be combined with other credential fields")
        if has_inline_payload and has_external:
            raise ValueError(
                "credential_type/credential_payload cannot be combined with external credential fields"
            )
        if has_inline_payload and (
            not self.credential_type or self.credential_payload is None
        ):
            raise ValueError(
                "credential_type and credential_payload are required together"
            )
        if has_external and (
            not self.credentials_backend_type or not self.credentials_external_ref
        ):
            raise ValueError(
                "credentials_backend_type and credentials_external_ref are required together"
            )
        if self.credential_identity_hint:
            self.credential_identity_hint.validate_provider(self.credential_type)
        if has_inline_payload:
            validate_credential_payload(self.credential_type, self.credential_payload)
        return self


class AIModelUpdate(BaseModel):
    """Schema for updating an existing AIModel entry. All fields are optional."""

    name: Optional[str] = None
    description: Optional[str] = None
    provider_name: Optional[str] = None
    model_identifier: Optional[str] = None
    model_kind: Optional[Literal["llm", "stt", "tts"]] = None
    endpoint_type: Optional[Literal["direct", "runner"]] = None
    runner_id: Optional[uuid.UUID] = None
    api_endpoint: Optional[str] = None
    api_key: Optional[str] = None
    expected_login_id: uuid.UUID | None = Field(
        default=None,
        description="Login adopted by this device after an explicit merge.",
    )
    credential_type: Optional[str] = None
    credential_identity_hint: CredentialIdentityHint | None = None
    credential_payload: Optional[Dict] = Field(
        None, description=CREDENTIAL_PAYLOAD_DESCRIPTION
    )
    credentials_backend_type: Optional[str] = None
    credentials_external_ref: Optional[str] = None
    credentials_meta_data: Optional[Dict] = None
    credentials_secret_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "Repoint this model at an existing SecretReference instead of minting a "
            "new one. Used to keep several models on one provider key or OAuth "
            "lineage. The secret must already belong to the caller's account."
            " A matching subscription credential_payload may repair a terminally "
            "failed shared secret in place; a healthy shared secret is preserved."
        ),
    )
    is_default: Optional[bool] = None
    expected_default_model_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "Precondition for a change of is_default: the id of the model that is "
            "the account's own default of this kind now, or null when the account "
            "has none. The update answers 409 and changes nothing when it does not "
            "hold. Omit it to change the default without a check."
        ),
    )
    model_parameters: Optional[Dict] = None
    meta_data: Optional[Dict] = None
    _validate_model_routing = field_validator("model_parameters")(
        validate_model_routing
    )

    codex_upstream_websocket: Optional[bool] = Field(
        None,
        description=(
            "openai-codex models only: per-model override for the Codex upstream "
            "WebSocket transport, stored as meta_data.codex_upstream_websocket. "
            "true/false wins over the account override and the global "
            "CODEX_UPSTREAM_WEBSOCKET setting; null removes the override. "
            "Merged into the stored meta_data, so other keys are kept."
        ),
    )

    @model_validator(mode="after")
    def validate_credentials(self):
        if (
            "expected_default_model_id" in self.model_fields_set
            and self.is_default is None
        ):
            raise ValueError("expected_default_model_id requires is_default")
        # Azure auth mode lives in provider_runtime (azure_auth key|entra).
        # provider_name is optional on update; CRUD re-runs this with the
        # stored provider so a partial write still cannot mark a non-Azure
        # model configured.
        if "meta_data" in self.model_fields_set:
            self.meta_data = normalize_azure_auth_meta(
                self.meta_data, provider_name=self.provider_name
            )
        has_inline_payload = (
            self.credential_type is not None or self.credential_payload is not None
        )
        has_external = any(
            value is not None
            for value in (
                self.credentials_backend_type,
                self.credentials_external_ref,
                self.credentials_meta_data,
            )
        )
        if self.credentials_secret_id is not None and (
            self.api_key
            or has_external
            or (
                has_inline_payload
                and self.credential_type not in _OAUTH_REQUIRED_PAYLOAD_KEYS
            )
        ):
            raise ValueError(
                "credentials_secret_id cannot be combined with new credential material"
            )
        if self.api_key and (has_external or has_inline_payload):
            raise ValueError("api_key cannot be combined with other credential fields")
        if has_inline_payload and has_external:
            raise ValueError(
                "credential_type/credential_payload cannot be combined with external credential fields"
            )
        if has_inline_payload and (
            not self.credential_type or self.credential_payload is None
        ):
            raise ValueError(
                "credential_type and credential_payload are required together"
            )
        if has_external and (
            not self.credentials_backend_type or not self.credentials_external_ref
        ):
            raise ValueError(
                "credentials_backend_type and credentials_external_ref are required together"
            )
        if self.credential_identity_hint:
            self.credential_identity_hint.validate_provider(self.credential_type)
        if has_inline_payload:
            validate_credential_payload(self.credential_type, self.credential_payload)
        return self


class AIModelInDBBase(BaseModel):
    """Base schema for AIModel entries as stored in the database."""

    id: uuid.UUID = Field(..., description="Primary key")
    name: str
    description: Optional[str] = None
    provider_name: str
    model_identifier: str
    model_kind: Literal["llm", "stt", "tts"] = "llm"
    endpoint_type: Literal["direct", "runner"] = "direct"
    runner_id: Optional[uuid.UUID] = None
    api_endpoint: Optional[str] = None
    is_default: bool = False
    model_parameters: Optional[Dict] = None
    meta_data: Optional[Dict] = None
    account_id: Optional[uuid.UUID] = Field(
        None, description="Account this model belongs to"
    )
    credentials_secret_id: Optional[uuid.UUID] = Field(
        None, description="Secret reference ID for model credentials"
    )
    credentials_backend_type: Optional[str] = Field(
        None, description="Backend type used for credential storage"
    )
    credentials_external_ref: Optional[str] = Field(
        None, description="External secret reference when using a non-local backend"
    )
    credential_type: Optional[str] = Field(
        None, description="Logical credential type stored for the model"
    )
    updated_at: Optional[datetime] = Field(
        None, description="When this AI model row was last updated"
    )
    unpriced: bool = Field(
        False,
        description=(
            "True only in the platform-admin list response, for a "
            "deployment-provided hosted model with no verified operator "
            "tariff; such rows are omitted for everyone else."
        ),
    )
    credentials_status: Optional[str] = Field(
        None,
        description=(
            "Status of the model's credential secret. `error` means the last "
            "OAuth refresh failed, or the provider rejected the stored API "
            "key for authentication (HTTP 401) or billing (HTTP 402) on its last use."
        ),
    )
    credentials_last_error: Optional[str] = Field(
        None,
        description=(
            "Summary of the last credential refresh error or provider "
            "rejection of the stored API key"
        ),
    )
    credentials_last_error_code: Optional[str] = Field(
        None,
        description=(
            "Error code from the last credential refresh attempt, or "
            "`upstream_auth_rejected` for an authentication rejection or "
            "`upstream_billing_rejected` for a billing rejection"
        ),
    )
    credentials_last_failed_at: Optional[datetime] = Field(
        None,
        description=(
            "Timestamp of the last failed credential refresh or provider rejection"
        ),
    )
    credentials_last_verified_at: Optional[datetime] = Field(
        None, description="Timestamp when credentials were last verified or refreshed"
    )
    credentials_version: Optional[int] = Field(
        None,
        description="Rotation counter of the credential secret (1 = never rotated)",
    )
    credentials_expires_at: Optional[datetime] = Field(
        None,
        description=(
            "When the stored subscription login's access token expires, from "
            "the bundle's `expires`. Single-model read only, for account "
            "admins and the model's editors; null otherwise or when the "
            "credential has no expiry (API keys)"
        ),
    )
    credentials_setup_token: Optional[bool] = Field(
        None,
        description="Whether this subscription uses a dedicated Claude Code setup token. Single-model read only, for account admins and the model's editors.",
    )
    credentials_rotated_at: Optional[datetime] = Field(
        None, description="When the credential material was last replaced"
    )
    has_api_key: bool = Field(
        False, description="Whether this model has credentials configured"
    )
    supports_server_side_generation: bool = Field(
        False,
        description=(
            "Whether Preloop can run its own generation calls with this model. "
            "False for principal-bound OAuth (Claude Code / Codex subscription) "
            "credentials, which only authorize their owner's interactive traffic "
            "and must never be auto-selected as a default."
        ),
    )

    @field_serializer("account_id")
    def serialize_account_id(self, value: Optional[uuid.UUID]) -> Optional[str]:
        """Serialize UUID to string for JSON response."""
        return str(value) if value is not None else None

    model_config = ConfigDict(from_attributes=True)


class ModelRoute(BaseModel):
    """Saved model settings, independent of per-request provider decisions."""

    requested_model: str
    credential_source: Literal["managed", "account", "ambient", "missing"]
    credential_reference: str | None = None
    endpoint_host: str | None = None
    openrouter: bool = False
    openrouter_preferences: dict[str, Any] | None = None


class AIModelRead(AIModelInDBBase):
    """Schema for reading AIModel entries, including timestamps."""

    executor_eligibility: dict[str, ExecutorEligibility] = Field(
        default_factory=dict,
        description=(
            "Credential identity compatibility for the caller: hosted and private_runner_container "
            "describe their own flows; private_runner_host and interactive_agent require their "
            "authorized agent login. Does not probe provider health, budgets or runner availability."
        ),
    )

    is_built_in: bool = False
    route: ModelRoute | None = None


class AIModelCredentialExportResponse(BaseModel):
    """Live subscription-OAuth bundle exported to the owning operator.

    Returned once over the authenticated API so the CLI can restore an
    agent's local login at offboard time (subscription refresh tokens are
    single-use, so the Preloop-held copy is the only live lineage after a
    server-side refresh). Token material must never be logged.
    """

    credential_type: str
    access: str
    refresh: Optional[str] = None
    expires: Optional[int] = None
    account_id: Optional[str] = None
    last_refresh: Optional[datetime] = Field(
        None,
        description=(
            "When Preloop last wrote this bundle (import, CLI push, or "
            "server-side refresh), in UTC"
        ),
    )


class SubscriptionHandbackBundle(AIModelCredentialExportResponse):
    """Frozen subscription login awaiting local installation."""

    secret_id: uuid.UUID
    gateway_owned: bool = False


class SubscriptionHandbackDelivery(BaseModel):
    """Machine-generated transport key persisted before requesting hand-back."""

    delivery_key: str = Field(pattern=r"^[a-f0-9]{64}$")
    disabled_flow_ids: set[uuid.UUID] = Field(default_factory=set)


class SubscriptionHandbackEnvelope(BaseModel):
    """One sealed delivery, recoverable only on the requesting machine."""

    secret_id: uuid.UUID
    sealed: str


class SubscriptionHandbackReceipt(BaseModel):
    """Identity of the credential and the local disposition selected by the operator."""

    secret_id: uuid.UUID
    mode: Literal["installed", "discard", "access_only", "check"] = "installed"
    disabled_flow_ids: set[uuid.UUID] = Field(default_factory=set)


class SubscriptionHandbackResult(BaseModel):
    """Family model names and the credential removed on confirmation."""

    secret_id: uuid.UUID
    removed_models: list[str]


class AIModelCredentialRotateRequest(BaseModel):
    """New credential material for an operator rotation.

    Send ``api_key`` for a locally encrypted key, or ``external_ref`` for a
    Vault/OpenBao reference. Exactly one non-blank value is required; the
    endpoint checks this itself so a rejected body is never echoed back in a
    validation error.
    """

    model_config = ConfigDict(extra="forbid")

    api_key: Optional[str] = Field(None, description="Replacement provider API key")
    external_ref: Optional[str] = Field(
        None, description="Replacement external secret path"
    )

    def __repr__(self) -> str:
        return "AIModelCredentialRotateRequest(<redacted>)"

    __str__ = __repr__


class AIModelCredentialRotateResponse(BaseModel):
    """Rotation metadata; never carries credential material."""

    secret_id: uuid.UUID
    backend_type: str
    version: int
    rotated_at: datetime
    shared_model_count: int = Field(
        description="Models of this account that resolve the rotated secret"
    )
    affected_models: list[AIModelSharedCredentialLink] = Field(
        default_factory=list,
        description="Every model of the account that resolves the rotated secret",
    )
    affected_flows: list[AIModelFlowLink] = Field(
        default_factory=list,
        description="Visible flows that select any of the affected models",
    )


class AIModelCredentialMarkerResponse(BaseModel):
    """Rotation marker for a stored subscription-OAuth bundle.

    Carries no token material. The CLI reads it on the Codex permission hook
    to decide whether Preloop's copy is newer than the local login before it
    downloads the bundle through the export endpoint.
    """

    credential_type: str = Field(
        ..., description="Logical credential type stored for the model"
    )
    merged_login_id: uuid.UUID | None = None
    gateway_owned: bool = Field(
        False,
        description="A dedicated subscription credential held only by the gateway.",
    )
    has_refresh_token: bool = Field(
        False, description="The stored bundle includes a refresh token."
    )
    expires: Optional[int] = Field(
        None,
        description=(
            "Access-token expiry of the stored bundle in epoch milliseconds. "
            "It moves forward every time the bundle is rotated."
        ),
    )
    last_refresh: Optional[datetime] = Field(
        None,
        description=(
            "When Preloop last wrote this bundle (import, CLI push, or "
            "server-side refresh), in UTC"
        ),
    )
    credentials_status: Optional[str] = Field(
        None, description="Status of the model's credential secret"
    )
    account_id: Optional[str] = Field(
        None,
        description=(
            "Provider account the bundle belongs to (the ChatGPT account id "
            "for Codex), so the CLI never pulls another account's login"
        ),
    )
    login_id: Optional[uuid.UUID] = Field(
        None, description="Credential secret id, as the sign-in endpoints take it"
    )
    sign_in_required_since: Optional[datetime] = Field(
        None,
        description=(
            "When the login ended and only a new sign-in can restore it. Null "
            "while it works. A new value is a new lapse."
        ),
    )


class ClaudeSubscriptionSyncBundle(BaseModel):
    """Local credential snapshot accepted from older Claude CLI sync clients."""

    access: SecretStr = Field(min_length=1)
    expires: int = Field(ge=_MIN_EPOCH_MILLIS, le=_MAX_EPOCH_MILLIS)
    refresh: SecretStr | None = Field(default=None, min_length=1)


class AvailableModelsRequest(BaseModel):
    """Discovery request for a provider's model catalog.

    The API key is carried in the body rather than the query string on
    purpose: as a query parameter it was written to access logs in plaintext
    and leaked live provider keys.
    """

    api_key: Optional[str] = Field(
        None,
        description=(
            "Provider API key used to list models. Never logged and never "
            "persisted by this endpoint. When omitted, pass ai_model_id so "
            "the server can decrypt the stored key; the stored key is never "
            "returned to the client. A typed key always wins over the stored "
            "one."
        ),
    )
    ai_model_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "Existing AI model id. When no typed api_key is sent, the server "
            "decrypts the stored credentials via CRUD and lists live. The "
            "plaintext key is never returned in the response."
        ),
    )
    endpoint_type: Literal["direct", "runner"] = "direct"
    runner_id: Optional[uuid.UUID] = None
    api_endpoint: Optional[str] = Field(
        None,
        description=(
            "Base URL of an OpenAI-compatible endpoint, e.g. "
            "https://openrouter.ai/api/v1. Required for the "
            "'openai-compatible' and 'custom' providers, which have no fixed "
            "model catalog."
        ),
    )
    model_kind: Literal["llm", "stt", "tts"] = Field(
        "llm", description="Model service kind to fetch"
    )
    aws_bearer_token_bedrock: Optional[str] = Field(
        None,
        repr=False,
        description="Bedrock API key. Never logged or persisted by this endpoint.",
    )
    aws_access_key_id: Optional[str] = Field(
        None,
        description=(
            "AWS access key id for the bedrock provider. Never logged and "
            "never persisted by this endpoint."
        ),
    )
    aws_secret_access_key: Optional[str] = Field(
        None,
        description=(
            "AWS secret access key for the bedrock provider. Never logged "
            "and never persisted by this endpoint."
        ),
    )
    aws_session_token: Optional[str] = Field(
        None,
        description=(
            "Optional temporary-session token for the bedrock provider. "
            "Never logged and never persisted by this endpoint."
        ),
    )
    aws_region_name: Optional[str] = Field(
        None,
        description=(
            "AWS region for the bedrock provider, e.g. us-east-1. Falls "
            "back to boto3's default region chain when omitted."
        ),
    )

    @field_serializer("api_key")
    def _hide_api_key(self, value: Optional[str]) -> Optional[str]:
        """Keep the key out of any serialized copy of this model (logs, traces)."""
        return "***" if value else value

    @field_serializer(
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
        "aws_bearer_token_bedrock",
    )
    def _hide_aws_secrets(self, value: Optional[str]) -> Optional[str]:
        """Keep AWS credential material out of serialized copies (logs, traces)."""
        return "***" if value else value


class AvailableModelsResponse(BaseModel):
    """A provider's model listing plus the provenance of the result.

    ``source`` reports whether the ids came from the provider's live listing
    endpoint ("live") or an empty fallback ("fallback"). There is no bundled
    picker catalog. ``error`` is a short machine-readable reason drawn from a
    fixed vocabulary (e.g. "timeout", "network", "empty_response",
    "unsupported", "missing_endpoint", "sdk_missing", "missing_key", "auth",
    "unknown", "subscription_oauth") when a live attempt failed or was
    impossible; it never carries raw exception text, which can embed endpoint
    URLs or key material. "subscription_oauth" marks a stored principal-bound
    subscription-OAuth credential (e.g. Claude Code): the server never
    queries the provider with such a token, and the models list is the
    account's own catalog for the provider instead.
    """

    models: List[str] = Field(
        default_factory=list, description="Model identifiers to offer in the picker"
    )
    source: Literal["live", "fallback"] = Field(
        "fallback",
        description=(
            "'live' when the provider's listing endpoint answered; 'fallback' "
            "when an empty list was returned instead of a live catalog"
        ),
    )
    error: Optional[str] = Field(
        None,
        description=(
            "Short safe reason for a fallback after a failed or impossible "
            "live attempt (fixed vocabulary, never raw provider error text). "
            "None for a clean live result."
        ),
    )

    warnings: List[str] = Field(
        default_factory=list,
        description="Safe warning codes for incomplete provider discovery",
    )


class AIModelCatalogSyncRequest(BaseModel):
    """Request body for the account model-catalog sync."""

    provider: Optional[str] = Field(
        None,
        description=(
            "Optional provider filter, e.g. 'anthropic'. When omitted, every "
            "provider the account has credentialed models for is synced."
        ),
    )
    dry_run: bool = Field(
        False,
        description="Report what would be added without creating any models",
    )


class AIModelCatalogSyncProviderResult(BaseModel):
    """Sync outcome for one provider."""

    provider: str = Field(..., description="Provider name, e.g. 'anthropic'")
    source: Literal["live", "fallback"] = Field(
        "fallback",
        description=(
            "'live' when the provider's listing endpoint answered; "
            "'fallback' when discovery failed or was impossible"
        ),
    )
    error: Optional[str] = Field(
        None,
        description=(
            "Short safe reason when nothing could be discovered (fixed "
            "vocabulary; never raw provider error text)"
        ),
    )
    discovered: int = Field(
        0, description="Total model identifiers the provider listed"
    )
    added: List[str] = Field(
        default_factory=list,
        description="Gateway aliases of newly added catalog models",
    )
    skipped_existing: int = Field(
        0, description="Discovered identifiers already present in the catalog"
    )
    note: Optional[str] = Field(
        None, description="Human-readable context for skips and errors"
    )


class AIModelCatalogSyncResponse(BaseModel):
    """Per-provider results of one model-catalog sync run."""

    providers: List[AIModelCatalogSyncProviderResult] = Field(default_factory=list)
    dry_run: bool = False


class AIModelAliasFailure(BaseModel):
    """One alias-group of failures, matching how the inbox keys a model."""

    alias: str = Field(
        ...,
        description=(
            "Alias the failing calls carried (the provider name when they "
            "carried none), which is how the console groups gateway failures."
        ),
    )
    last_failure_at: datetime = Field(
        ...,
        description=(
            "Newest failed request for this alias in the window. The "
            "console fingerprints a dismissed attention item with it."
        ),
    )
    failed_requests: int = Field(
        0, description="Failed requests for this alias in the window"
    )
    failed_requests_since: Optional[int] = Field(
        None,
        description=(
            "Failures for this alias newer than this model's failed_since "
            "query parameter. Null when the caller asked for no such moment."
        ),
    )


class AIModelOverviewItem(BaseModel):
    """One row of the Models page: what this model did in the window."""

    ai_model_id: str
    model_name: str
    provider_name: str
    model_identifier: str
    model_alias: Optional[str] = Field(
        None, description="Gateway alias clients call this model by, if configured"
    )
    is_default: bool = False
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage = Field(default_factory=GatewayTokenUsage)
    estimated_cost: float | None = None
    cost_withheld: bool = False
    unpriced_request_count: int = Field(
        0, description="Requests with tokens but no price to apply"
    )
    active_session_count: int = Field(
        0, description="Runtime sessions still open that used this model"
    )
    last_request_at: Optional[datetime] = Field(
        None, description="Timestamp of the most recent gateway request"
    )
    last_failure_at: Optional[datetime] = Field(
        None,
        description=(
            "Timestamp of the most recent failed gateway request in the "
            "window. The console fingerprints a dismissed 'needs attention' "
            "item with it, so one more failure brings the item back."
        ),
    )
    last_failure_alias: Optional[str] = Field(
        None,
        description=(
            "Alias the most recent failed request carried (the provider name "
            "when it carried none), which is how the console groups gateway "
            "failures."
        ),
    )
    failed_requests_since: Optional[int] = Field(
        None,
        description=(
            "Failures newer than this model's failed_since query parameter. "
            "Null when the caller asked for no such moment."
        ),
    )
    alias_failures: List[AIModelAliasFailure] = Field(
        default_factory=list,
        description=(
            "Per-alias failure groups for this model, one item per inbox "
            "key. The row is Attention if any group is unacknowledged."
        ),
    )
    pricing_source: Literal["override", "model_config", "catalog", "none"] = Field(
        "none", description="Where this model's effective price comes from"
    )


class AIModelsOverviewResponse(BaseModel):
    """Batch answer for the Models page.

    Replaces one request per model per panel with a single response, so
    opening the page costs a fixed number of queries no matter how many
    models an account has configured.
    """

    period_start: datetime
    period_end: datetime
    cost_withheld: bool = False
    models: List[AIModelOverviewItem] = Field(default_factory=list)
    prior_period_estimated_cost: Optional[float] = Field(
        None,
        description=(
            "Estimated cost of the same models over the window of equal "
            "length that ends where this one starts. Only set when the "
            "request asked for it with include_prior_period and complete spend is visible."
        ),
    )


class AIModelUsageOverviewItem(BaseModel):
    """Recorded gateway usage for one visible model."""

    ai_model_id: str
    total_requests: int
    token_usage: GatewayTokenUsage
    estimated_cost: float | None
    cost_withheld: bool = False


class AIModelsUsageOverviewResponse(BaseModel):
    """Usage counters for callers that already have a model inventory."""

    period_start: datetime
    period_end: datetime
    cost_withheld: bool = False
    models: List[AIModelUsageOverviewItem]


# Only the model routes mix ordinary usage with optional spend. Keep the
# account gateway contracts numeric for their existing readers.
class AIModelUsageDay(GatewayUsageByDay):
    """Daily model traffic, even when spend is unavailable."""

    estimated_cost: float | None = None  # type: ignore[assignment]
    cost_withheld: bool = False


class AIModelUsageSession(GatewayUsageBySession):
    """A session slice of the model usage summary."""

    estimated_cost: float | None = None  # type: ignore[assignment]
    cost_withheld: bool = False


class AIModelInteraction(GatewayUsageSearchResultItem):
    """A model interaction with independently projected spend."""

    estimated_cost: float | None = None  # type: ignore[assignment]
    cost_withheld: bool = False


class AIModelGatewayUsageSearchResponse(AccountGatewayUsageSearchResponse):
    """Model interactions, including the decision on an empty page."""

    cost_withheld: bool = False
    items: List[AIModelInteraction] = Field(default_factory=list)  # type: ignore[assignment]


class AIModelGatewayUsageSummaryResponse(BaseModel):
    """Gateway usage summary for one durable AI model."""

    ai_model_id: str
    model_name: str
    provider_name: str
    model_identifier: str
    period_start: datetime
    period_end: datetime
    unpriced_requests: int = 0
    review_runs: int | None = None
    cost_per_review: float | None = None
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    last_failure_at: Optional[datetime] = Field(
        None,
        description=(
            "Timestamp of the most recent failed gateway request in the "
            "window, which the console fingerprints a dismissed 'needs "
            "attention' item with"
        ),
    )
    last_failure_alias: Optional[str] = Field(
        None,
        description=(
            "Alias the most recent failed request carried (the provider name "
            "when it carried none)"
        ),
    )
    failed_requests_since: Optional[int] = Field(
        None,
        description=(
            "Failures newer than the failed_since query parameter. Null when "
            "the caller asked for no such moment."
        ),
    )
    alias_failures: List[AIModelAliasFailure] = Field(
        default_factory=list,
        description=(
            "Per-alias failure groups for this model, one item per inbox "
            "key. The page is Attention if any group is unacknowledged."
        ),
    )
    token_usage: GatewayTokenUsage
    estimated_cost: float | None = None
    zero_cost: Literal["covered", "unclear"] | None = Field(
        None,
        description=(
            "What a zero in these amounts stands for: use a subscription "
            "covered, or too many requests to check. Null for a real zero."
        ),
    )
    cost_withheld: bool = False
    unpriced_request_count: int = 0
    requests_by_day: List[AIModelUsageDay] = Field(default_factory=list)
    usage_by_session: List[AIModelUsageSession] = Field(default_factory=list)


class AIModelOwnerFlowUsage(BaseModel):
    """Last-30-day usage of a subscription model by its owner's flows."""

    request_count: int = 0
    total_tokens: int = 0
    execution_count: int = 0
    api_equivalent_cost: float = Field(
        0.0, description="Estimated pay-per-use price; the subscription paid it."
    )


class AIModelOwnerFlowUseRead(BaseModel):
    """Owner opt-in state for using a subscription model from own flows."""

    applicable: bool = Field(
        description="The model uses subscription (OAuth) credentials."
    )
    enabled: bool = Field(
        description=(
            "The subscription's current owner allows flows they own to use it."
        )
    )
    can_manage: bool = Field(
        description="The current user owns the subscription and may toggle it."
    )
    usage: Optional[AIModelOwnerFlowUsage] = Field(
        None, description="Owner-flow usage, shown to the owner only."
    )


class AIModelOwnerFlowUseUpdate(BaseModel):
    """Turn the owner-flow subscription opt-in on or off."""

    enabled: bool

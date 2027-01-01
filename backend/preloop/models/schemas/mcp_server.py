"""Pydantic schemas for MCP server configuration."""

from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Optional, cast
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from preloop.models.schemas.grant_introspection import IntrospectionConfig
from preloop.models.schemas.route_credentials import public_channel_configs
from preloop.route_fields import RouteFields
from preloop.utils.redaction import REDACTED_STRING, _is_sensitive_key

#: auth_config keys that look sensitive by name but hold no secret. They stay
#: readable so the console and CLI can show how a server authenticates.
NON_SECRET_AUTH_CONFIG_KEYS = frozenset(
    {
        "authorization_endpoint",
        "authorization_params",
        "authorization_response_iss_parameter_supported",
        "issuer",
        "resource",
        "redirect_uri",
        "revocation_endpoint",
        "token_endpoint_auth_method",
        "client_id",
        "expires_at",
        "key_in",
        "key_name",
        "registration_endpoint",
        "scope",
        "scopes",
        "token_endpoint",
        "token_type",
    }
)


def _is_secret_auth_key(key: Any) -> bool:
    """Return True when an auth_config key holds a secret value."""
    if not isinstance(key, str):
        return False
    if key.lower().strip() in {"code", "state", "code_verifier", "pkce_verifier"}:
        return True
    if key.lower().strip() in NON_SECRET_AUTH_CONFIG_KEYS:
        return False
    return _is_sensitive_key(key)


def redact_auth_config(auth_config: Any) -> Any:
    """Return a copy of an MCP server auth_config with secret values masked.

    Secret values are replaced with ``REDACTED_STRING`` recursively (so a
    nested ``headers`` dict is covered). Non-secret fields are kept. Every
    read path (API responses, policy version snapshots) must go through this.

    Args:
        auth_config: The stored auth_config, or None.

    Returns:
        A redacted copy, or the input unchanged if it is not a dict or list.
    """
    if isinstance(auth_config, dict):
        return {
            key: (
                REDACTED_STRING
                if _is_secret_auth_key(key) and value not in (None, "")
                else redact_auth_config(value)
            )
            for key, value in auth_config.items()
        }
    if isinstance(auth_config, list):
        return [redact_auth_config(item) for item in auth_config]
    return auth_config


def redact_snapshot_credentials(snapshot_data: Any) -> Any:
    """Mask MCP and approval route credentials in a policy snapshot copy.

    Snapshots store credentials so rollback can restore them. Anything that
    leaves the API (version detail, rollback diff) must use this copy.

    Args:
        snapshot_data: A stored policy snapshot dict.

    Returns:
        A copy with credentials masked. The input is not modified.
    """
    if not isinstance(snapshot_data, dict):
        return snapshot_data
    redacted = dict(snapshot_data)
    workflows = snapshot_data.get(
        "approval_workflows", snapshot_data.get("approval_routes")
    )
    if isinstance(workflows, list):
        redacted.pop("approval_routes", None)
        redacted["approval_workflows"] = [
            {
                **workflow,
                "channel_configs": public_channel_configs(workflow["channel_configs"]),
            }
            if isinstance(workflow, dict)
            and isinstance(workflow.get("channel_configs"), dict)
            else workflow
            for workflow in workflows
        ]
    servers = snapshot_data.get("mcp_servers")
    if isinstance(servers, list):
        redacted["mcp_servers"] = [
            {**server, "auth_config": redact_auth_config(server["auth_config"])}
            if isinstance(server, dict) and server.get("auth_config")
            else server
            for server in servers
        ]
    return redacted


def is_redaction_marker(auth_config: Any) -> bool:
    """Return True for the whole-object marker ``{"redacted": true}``."""
    return isinstance(auth_config, dict) and auth_config.get("redacted") is True


def merge_auth_config(incoming: Any, stored: Any) -> Any:
    """Apply write-only semantics to an incoming auth_config.

    - ``{"redacted": true}`` keeps the stored auth_config as is.
    - A value equal to ``REDACTED_STRING`` keeps the stored value for that key,
      or drops the key when nothing is stored for it.
    - Any other value replaces the stored one.

    Args:
        incoming: auth_config sent by the client.
        stored: auth_config currently stored (None on create).

    Returns:
        The auth_config to persist.
    """
    if is_redaction_marker(incoming):
        return stored
    if not isinstance(incoming, dict):
        return incoming
    stored_dict = stored if isinstance(stored, dict) else {}
    merged: Dict[str, Any] = {}
    for key, value in incoming.items():
        if value == REDACTED_STRING:
            if key in stored_dict:
                merged[key] = stored_dict[key]
            continue
        if isinstance(value, dict) and isinstance(stored_dict.get(key), dict):
            merged[key] = merge_auth_config(value, stored_dict[key])
        else:
            merged[key] = merge_auth_config(value, None)
    return merged


def validate_agent_key_header(value: str) -> str:
    """Keep credentials out of routing, framing and identity headers."""
    name = value.lower()
    if name.startswith(
        ("mcp-", "x-preloop-", "proxy-", "sec-", "x-forwarded-", "content-")
    ) or name in {
        "host",
        "connection",
        "transfer-encoding",
        "te",
        "trailer",
        "upgrade",
        "cookie",
        "set-cookie",
        "user-agent",
        "accept",
        "accept-encoding",
        "origin",
        "referer",
        "forwarded",
        "expect",
        "keep-alive",
        "via",
    }:
        raise ValueError("Choose a dedicated authentication header.")
    return "Authorization" if name == "authorization" else value


AgentKeyHeader = Annotated[
    str,
    Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$", max_length=128),
    AfterValidator(validate_agent_key_header),
]


class MCPServerBase(RouteFields):
    """Base schema for MCP server configuration."""

    agent_key_header: AgentKeyHeader = Field(
        "Authorization",
        description=(
            "Dedicated keys on OAuth servers use Bearer for Authorization "
            "or the raw key for a custom header."
        ),
    )
    connection_mode: Literal["shared", "per_member"] = "shared"
    name: Optional[str] = Field(
        None, description="User-defined name for this MCP server"
    )
    url: Optional[str] = Field(None, description="URL of the external MCP server")
    transport: Optional[str] = Field(
        "http-streaming", description="Transport protocol (default: http-streaming)"
    )
    auth_type: Optional[str] = Field(
        "none",
        description=(
            "Authentication type: 'none', 'bearer', 'api_key', 'oauth', or "
            "'basic' for a REST API"
        ),
    )
    auth_config: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "JSON configuration for authentication. Secret values are "
            "write-only: responses return them as '***REDACTED***'. Sending "
            'that marker (or {"redacted": true}) keeps the stored value.'
        ),
    )
    status: Optional[str] = Field(
        "active", description="Server status: 'active', 'error', 'disabled'"
    )
    tool_prefix: Optional[str] = Field(
        None,
        description=(
            "Optional explicit prefix. When set, this server's tools are "
            "exposed as '<prefix>_<tool>' for listing, routing, policy and "
            "configuration. Lowercase [a-z0-9_], at most 32 characters. "
            "Never set automatically. Send null or an empty string to clear."
        ),
    )

    @field_validator("tool_prefix")
    @classmethod
    def _validate_tool_prefix(cls, value: Optional[str]) -> Optional[str]:
        from preloop.services.mcp_tool_collisions import validate_tool_prefix

        return validate_tool_prefix(value)

    @field_validator("auth_config")
    @classmethod
    def validate_introspection(
        cls, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Validate nested grant configuration without changing write-only secrets."""
        from preloop.models.schemas.external_approval import (
            validate_scope_approval_config,
        )

        value = validate_scope_approval_config(value)
        if value and value.get("introspection") is not None:
            IntrospectionConfig.model_validate(value["introspection"])
        return value

    @field_validator("auth_config")
    @classmethod
    def validate_identity_header_flags(
        cls, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """``send_identity_headers``/``send_instance_id`` must be booleans."""
        from preloop.services.upstream_identity import IDENTITY_FLAG_KEYS

        for key in sorted(IDENTITY_FLAG_KEYS):
            if value and key in value and not isinstance(value[key], bool):
                raise ValueError(f"auth_config.{key} must be true or false")
        return value

    @field_validator("auth_config")
    @classmethod
    def validate_authorization_params(
        cls, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Extra OAuth authorize parameters must not override the PKCE flow."""
        from preloop.services.upstream_mcp_oauth import (
            OAuthError,
            validate_authorization_params,
        )

        if value and "authorization_params" in value:
            try:
                validate_authorization_params(value["authorization_params"])
            except OAuthError as error:
                raise ValueError(f"auth_config.authorization_params: {error}")
        return value

    @model_validator(mode="after")
    def introspection_requires_delegated_auth(self) -> "MCPServerBase":
        """A grant check only applies to the bearer or OAuth token we forward."""
        config = self.auth_config or {}
        if config.get("introspection") is None:
            return self
        if self.auth_type not in ("bearer", "oauth"):
            raise ValueError("introspection requires bearer or oauth authentication")
        return self


class MCPServerCreate(MCPServerBase):
    """Schema for creating an MCP server.

    Note: account_id is not included here as it's extracted from
    the authenticated user in the endpoint handler.
    """

    name: str
    url: str

    only_me: bool = False


class ReviewedMCPServerCreate(MCPServerCreate, extra="forbid"):
    """Require the sign-in choices confirmed in the guided server review."""

    connection_mode: Literal["shared", "per_member"] = Field(...)
    auth_type: Literal["none", "bearer", "api_key", "oauth"] = Field(...)
    auth_config: dict[str, Any] | None = Field(
        None, json_schema_extra={"writeOnly": True}
    )


class MCPServerUpdate(MCPServerBase):
    """Schema for updating an MCP server."""

    expected_grant_revision: UUID | None = None
    expected_connection_review: str | None = Field(None, pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def introspection_requires_delegated_auth(self) -> "MCPServerUpdate":
        """Check the pair only when the update names the authentication type.

        An omitted ``auth_type`` keeps the stored one, so the field default
        ("none") says nothing about the server. The endpoint checks the
        merged values; see ``introspection_auth_error``.
        """
        if "auth_type" not in self.model_fields_set:
            return self
        error = introspection_auth_error(self.auth_type, self.auth_config)
        if error:
            raise ValueError(error)
        return self


class ReviewedMCPServerUpdate(MCPServerUpdate, extra="forbid"):
    """Match the server revision and review any reset of individual access."""

    expected_grant_revision: UUID = Field(...)
    expected_connection_review: str | None = Field(
        None,
        pattern="^[0-9a-f]{64}$",
        description="Digest from mode-change, required to switch modes or reset individual grants.",
    )


def introspection_auth_error(auth_type: Any, auth_config: Any) -> Optional[str]:
    """Explain why a stored server would carry introspection it cannot use.

    Args:
        auth_type: Authentication type the server will have.
        auth_config: auth_config the server will have.

    Returns:
        The validation message, or None when the pair is consistent.
    """
    if not isinstance(auth_config, dict) or auth_config.get("introspection") is None:
        return None
    if auth_type in ("bearer", "oauth"):
        return None
    return "introspection requires bearer or oauth authentication"


ConnectionState = Literal[
    "disconnected", "connecting", "connected", "reconnect_required"
]


class RestApiSummary(BaseModel):
    """State of a REST API service, for server lists."""

    read_only: bool
    pending_review: int = Field(
        description="New, changed and removed operations that wait for a review."
    )


class MCPServerResponse(MCPServerBase):
    """Schema for MCP server response."""

    rest_api: RestApiSummary | None = Field(
        None, description="Only for a REST API service (transport 'rest-api')."
    )

    @field_validator("agent_key_header", mode="before")
    @classmethod
    def default_unflushed_header(cls, value: str | None) -> str:
        """Supply the SQL default on servers that have not been flushed yet."""
        return "Authorization" if value is None else value

    @field_validator("connection_mode", mode="before")
    @classmethod
    def default_unflushed_mode(cls, value: str | None) -> str:
        """SQLAlchemy applies its shared default when the server is flushed."""
        return "shared" if value is None else value

    id: UUID
    account_id: UUID
    last_scan_at: Optional[str] = None
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    grant_revision: UUID | None = None
    owner_user_id: UUID | None = None
    runner_id: UUID | None = None
    runner_local_name: str | None = None
    runner_name: str | None = None
    runner_owner: bool | None = None
    runner_online: bool | None = None
    hidden: bool = False
    only_me: bool | None = False
    runner_shared: bool | None = None
    added_by: str | None = Field(None, description="Recorded server creator")
    connection_state: ConnectionState | None = Field(
        None,
        description="OAuth state: disconnected, connecting, connected, reconnect_required",
    )
    member_connection_state: ConnectionState | None = Field(
        None,
        description="Signed-in member's personal state for a per-member server.",
    )
    member_sign_in_error: str | None = Field(
        None, description="Safe OAuth error code for the member's unfinished sign-in."
    )
    warnings: List[str] = Field(
        default_factory=list,
        description=(
            "Tool name collisions and invalid tool names for this server: "
            "shadowed tools are hidden from agents because an older server "
            "owns the same name. For one REST API also a base URL whose host "
            "its OpenAPI document does not name."
        ),
    )

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("id", "account_id")
    def serialize_uuids(self, value: UUID) -> str:
        """Serialize UUID fields to strings."""
        return str(value)

    @field_serializer("auth_config")
    def serialize_auth_config(
        self, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Never return stored secrets; mask them on every read."""
        return cast(dict[str, Any] | None, redact_auth_config(value))

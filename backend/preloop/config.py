"""Configuration for Preloop."""

import logging
import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import urlsplit
from typing import List, Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from preloop import normalize_release_version

logger = logging.getLogger(__name__)

# Public JWT signing-key strings shipped as helm/docs/compose defaults.
# Using any of them in production lets anyone forge access tokens. Compared
# case-insensitively with hyphens and underscores stripped so
# CHANGE_THIS_IN_PRODUCTION matches change-this-in-production.
_PLACEHOLDER_JWT_SECRETS = frozenset(
    {
        "changethisinproduction",
        "developmentsecretkeydonotuseinproduction",
        "replaceme",
        "replacethis",
        "replacethisinproduction",
        "yourjwtsecret",
        "yoursecrethere",
        "changeme",
    }
)
_PLACEHOLDER_JWT_SECRET_MARKERS = (
    "changethis",
    "donotuseinproduction",
)
_PLACEHOLDER_SIGNING_KEY_ADVISORY = (
    "the configured signing key is a published placeholder. Anyone "
    "who can read the Helm chart or this repository can forge access "
    "tokens. Set a unique value with `openssl rand -hex 32` and pass it "
    "as environment.jwtSecret."
)


def _normalize_jwt_secret(secret: str) -> str:
    """Lowercase ``secret`` and drop hyphen/underscore so placeholder shapes match."""
    return "".join(ch for ch in secret.strip().lower() if ch not in "-_")


def is_placeholder_jwt_secret(secret: str) -> bool:
    """Return True if ``secret`` is a known public JWT signing-key placeholder.

    Args:
        secret: Candidate JWT signing key.

    Returns:
        True when the value is a documented placeholder, not a real secret.
    """
    normalized = _normalize_jwt_secret(secret)
    if not normalized:
        return False
    if normalized in _PLACEHOLDER_JWT_SECRETS:
        return True
    return any(marker in normalized for marker in _PLACEHOLDER_JWT_SECRET_MARKERS)


def _log_insecure_placeholder_jwt_banner() -> None:
    """Emit the CRITICAL placeholder-JWT banner without the signing key.

    The text is a string literal (not a SECRET-named constant) so CodeQL
    py/clear-text-logging does not treat the banner as a credential.
    """
    logger.critical(
        "============================================================\n"
        "INSECURE JWT CONFIGURATION: the configured signing key is a "
        "published placeholder. Anyone who can read the Helm chart or this "
        "repository can forge access tokens. Set a unique value with "
        "`openssl rand -hex 32` and pass it as environment.jwtSecret.\n"
        "============================================================"
    )


def warn_or_reject_placeholder_jwt_secret(secret: str, *, environment: str) -> None:
    """Reject placeholder JWT secrets in production; warn loudly otherwise.

    The Helm chart fails closed on the same placeholder list at install time
    (templates/secret.yaml mirrors it); this startup gate is the backstop
    for non-Helm deployments and for installs that predate the chart guard.
    ENVIRONMENT=production already fails closed when SECRET_KEY is missing;
    the same gate rejects these public placeholders. Development, test, and
    unset ENVIRONMENT (the chart default) log a CRITICAL banner instead of
    refusing to start.

    Args:
        secret: Configured JWT signing key.
        environment: Value of ENVIRONMENT (defaults to development).

    Raises:
        ValueError: Placeholder secret while ``environment`` is production.
    """
    if not is_placeholder_jwt_secret(secret):
        return
    if environment.strip().lower() == "production":
        raise ValueError(_PLACEHOLDER_SIGNING_KEY_ADVISORY)
    # Log a canned banner in a helper that does not take the signing key, so
    # the key never reaches a logging sink (CodeQL py/clear-text-logging).
    _log_insecure_placeholder_jwt_banner()


def warn_default_database_credentials(database_url: str) -> None:
    """Warn when the database URL carries the development default credentials.

    The development docker compose stack defaults ``POSTGRES_PASSWORD`` to
    ``postgres``, which is fine on a laptop and must never face the internet.
    The warning message contains no part of the URL, so no credential (not
    even the public default) reaches a logging sink.

    Args:
        database_url: The resolved ``DATABASE_URL`` value.
    """
    try:
        parsed = urlsplit(database_url)
        username, password = parsed.username, parsed.password
    except ValueError:
        return
    if username == "postgres" and password == "postgres":
        logger.warning(
            "DATABASE_URL authenticates with the development default "
            "postgres credentials. Set POSTGRES_PASSWORD (docker compose) "
            "or a real DATABASE_URL for any deployment that leaves this "
            "machine."
        )


def _load_release_version(
    default: str = "0.8.0", version_file: Path | None = None
) -> str:
    """Load the release version.

    Uses package metadata when installed via pip (importlib.metadata).
    Falls back to the VERSION file for Docker and local dev.
    """
    try:
        return normalize_release_version(version("preloop"))
    except PackageNotFoundError:
        pass

    if version_file is None:
        version_file = Path(__file__).resolve().parents[2] / "VERSION"
    try:
        v = version_file.read_text(encoding="utf-8").strip()
        if v:
            return v
    except OSError:
        logger.warning("Could not read %s, using fallback version", version_file)

    return default


def _load_product_version(server_version: str, manifest: Path | None = None) -> str:
    """The installed product release.

    An edition image ships its release manifest at ``/app/EE-RELEASE.json``
    next to the bundled open-source package; its ``version`` is what the
    operator installed. Without a readable manifest this is the package
    version. Client compatibility keeps ``SERVER_VERSION``. An Enterprise
    installation compares updates with this version.

    Args:
        server_version: The open-source package version.
        manifest: Manifest path; defaults to ``EE-RELEASE.json`` in the
            project root.

    Returns:
        The manifest's version string, else ``server_version``.
    """
    import json

    if manifest is None:
        manifest = Path(__file__).resolve().parents[2] / "EE-RELEASE.json"
    try:
        value = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return server_version
    return value.strip() if isinstance(value, str) and value.strip() else server_version


# Versioning
SERVER_VERSION = _load_release_version()
PRODUCT_VERSION = _load_product_version(SERVER_VERSION)

# 1.0.0 and newer are accepted. An empty maximum means no upper bound.
MIN_CLIENT_VERSION = "1.0.0"
MAX_CLIENT_VERSION = ""


class DatabaseSettings(BaseModel):
    """Database configuration."""

    url: str = Field(..., description="Database URL")
    pool_size: int = Field(
        10,
        description=(
            "Database connection pool size per worker process. With default "
            "max_overflow this allows up to 30 concurrent connections per pool "
            "(pool_size + max_overflow), and a process builds two pools plus a "
            "one-connection health engine. Reduce both values on small Postgres "
            "instances or when running many workers."
        ),
    )
    max_overflow: int = Field(
        20,
        description=(
            "Maximum overflow connections beyond pool_size for each worker. "
            "Total peak connections per worker is pool_size + max_overflow."
        ),
    )
    pool_timeout: int = Field(
        5,
        description=(
            "Seconds a request waits for a pooled connection before failing "
            "with 503. Short on purpose: a saturated pool should shed load "
            "rather than hold requests open."
        ),
    )
    pool_recycle: int = Field(1800, description="Pool recycle time in seconds")


class SecuritySettings(BaseModel):
    """Security configuration."""

    secret_key: str = Field(..., description="Secret key for JWT tokens")
    encryption_key: str = Field(
        "",
        description="Fernet encryption key for sensitive data (32 url-safe base64-encoded bytes). "
        "Generate with: python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'",
    )
    # NOTE: Access-token TTL is actually enforced in preloop/api/auth/jwt.py,
    # which reads the ACCESS_TOKEN_EXPIRE_MINUTES env var directly (default
    # 1440 = 24h). This setting mirrors that default for documentation and
    # future consumers; changing it here alone does NOT change live token
    # lifetimes.
    token_expire_minutes: int = Field(
        1440, description="Access token expiration time in minutes (24h default)"
    )
    algorithm: str = Field("HS256", description="JWT algorithm")


class ServerSettings(BaseModel):
    """Server configuration."""

    host: str = Field("0.0.0.0", description="Server host")
    port: int = Field(8000, description="Server port")
    debug: bool = Field(False, description="Debug mode")
    allowed_origins: list[str] = Field(["*"], description="Allowed CORS origins")


class GitHubAppSettings(BaseModel):
    """GitHub App OAuth configuration (SaaS only).

    These settings are required for GitHub App OAuth integration.
    When configured, enables "Connect with GitHub" flow for tracker creation.
    """

    app_id: str = Field("", description="GitHub App ID")
    client_id: str = Field("", description="GitHub App Client ID")
    client_secret: str = Field("", description="GitHub App Client Secret")
    private_key: str = Field(
        "", description="GitHub App Private Key (PEM format, base64 encoded)"
    )
    webhook_secret: str = Field(
        "", description="GitHub App Webhook Secret for signature verification"
    )
    slug: str = Field(
        "", description="GitHub App slug (e.g., 'preloop' or 'preloop-staging')"
    )

    @property
    def is_configured(self) -> bool:
        """Check if GitHub App is fully configured."""
        return bool(
            self.app_id
            and self.client_id
            and self.client_secret
            and self.private_key
            and self.webhook_secret
            and self.slug
        )


class GoogleOAuthSettings(BaseModel):
    """Google OAuth configuration for sign-in/sign-up."""

    client_id: str = Field("", description="Google OAuth Client ID")
    client_secret: str = Field("", description="Google OAuth Client Secret")


class GitLabOAuthSettings(BaseModel):
    """GitLab OAuth configuration for sign-in/sign-up.

    Works with GitLab.com by default. For self-hosted GitLab, set
    GITLAB_OAUTH_BASE_URL to your instance URL (e.g. https://gitlab.example.com).
    """

    client_id: str = Field("", description="GitLab OAuth Application ID")
    client_secret: str = Field("", description="GitLab OAuth Application Secret")
    base_url: str = Field(
        "https://gitlab.com",
        description="GitLab instance URL (for self-hosted)",
    )


class OtlpSettings(BaseModel):
    """Optional OTLP export for gateway and MCP telemetry.

    Disabled by default. When enabled, Preloop exports GenAI spans (and
    duration metrics) to the configured collector or vendor OTLP endpoint.
    """

    enabled: bool = Field(False, description="Enable OTLP export")
    endpoint: str = Field(
        "",
        description=(
            "OTLP endpoint. HTTP protocols append /v1/traces (and /v1/metrics) "
            "when those suffixes are missing. gRPC uses host:port."
        ),
    )
    protocol: str = Field(
        "http/protobuf",
        description="OTLP protocol: http/protobuf or grpc",
    )
    headers: str = Field(
        "",
        description=(
            "OTLP headers as key=value pairs separated by commas "
            "(vendor ingest keys, for example Langfuse Basic auth or a "
            "Datadog API key header)"
        ),
    )
    service_name: str = Field("preloop", description="Resource service.name")
    service_namespace: str = Field("", description="Resource service.namespace")
    deployment_environment: str = Field(
        "",
        description="Resource deployment.environment (falls back to ENVIRONMENT)",
    )
    sampler_ratio: float = Field(
        1.0,
        description=(
            "Parent-based TraceIdRatioBased sampler ratio in [0, 1]. "
            "Use a lower ratio or collector-side sampling when volume is high."
        ),
    )


class VaultKVV2Settings(BaseModel):
    """Vault/OpenBao-compatible KV v2 secret backend settings."""

    enabled: bool = Field(
        False, description="Enable the vault-compatible secret backend"
    )
    url: str = Field("", description="Base URL for Vault/OpenBao")
    token: str = Field("", description="Access token for the secret backend")
    namespace: str = Field("", description="Optional Vault/OpenBao namespace")
    mount: str = Field("secret", description="KV v2 mount name")
    path_prefix: str = Field("", description="Optional path prefix under the mount")
    verify_tls: bool = Field(True, description="Verify TLS certificates")
    ca_cert_path: str = Field("", description="Optional CA certificate path")
    timeout_seconds: int = Field(5, description="HTTP timeout when resolving secrets")

    @property
    def is_configured(self) -> bool:
        """Check if the vault-compatible backend is usable."""
        return bool(self.enabled and self.url and self.token and self.mount)


class Settings(BaseSettings):
    """Application settings."""

    app_name: str = Field("Preloop", description="Application name")
    version: str = Field(SERVER_VERSION, description="Application version")
    environment: str = Field(
        "development", description="Environment (development, production)"
    )
    log_level: str = Field("INFO", description="Log level")
    product_team_email: str = Field("", description="Product team email address")
    plugin_status_operator_token: SecretStr = Field(
        default=SecretStr(""),
        description="Dedicated read-only operator credential for plugin fleet status",
    )
    nats_url: str = Field("nats://localhost:4222", description="NATS server URL")
    runner_model_idle_seconds: float = Field(
        60,
        ge=30,
        allow_inf_nan=False,
        description="Runner liveness limit; request keepalives arrive every 10 seconds",
    )
    runner_model_silent_seconds: float = Field(
        600,
        gt=0,
        allow_inf_nan=False,
        description="Local model silence limit before headers and between response bytes",
    )
    runner_model_total_seconds: float = Field(
        3600,
        gt=0,
        allow_inf_nan=False,
        description="Total runner model request limit, capped by remaining flow time",
    )
    preloop_url: str = Field("http://localhost:8000", description="Preloop URL")
    claude_org_auto_bootstrap_pilot: str = Field(
        "", description="Claude organization UUID for the automatic installation pilot"
    )
    model_endpoint_allowed_cidrs: str = Field(
        "",
        description=(
            "Comma-separated CIDRs a model api_endpoint may use beyond the "
            "public internet (MODEL_ENDPOINT_ALLOWED_CIDRS). Empty refuses "
            "loopback and private addresses, including hostnames that resolve "
            "there. Link-local and unspecified addresses are always refused, "
            "even if listed. Preloop Cloud leaves this empty. A self-hosted "
            "install that reaches a model server on the LAN, or on localhost "
            "for a native single-host setup, adds that range, for example "
            "192.168.1.0/24 or 127.0.0.0/8."
        ),
    )
    rest_api_allowed_cidrs: str = Field(
        "",
        description=(
            "Comma-separated CIDRs a REST API service or its OpenAPI address "
            "may use beyond the public internet (REST_API_ALLOWED_CIDRS). Empty "
            "refuses loopback and private addresses, including hostnames that "
            "resolve there. Plain http is accepted only for a listed range. "
            "Link-local addresses, which include cloud metadata services, are "
            "always refused. Preloop Cloud leaves this empty."
        ),
    )
    PROMPTS_FILE: str = Field(
        "backend/preloop/prompts.yaml",
        description="Path to the prompts YAML file",
    )

    # Feature flags for self-hosted deployments
    registration_altcha_enabled: bool = Field(
        False, description="Require a local ALTCHA proof for public registration."
    )
    registration_enabled: bool = Field(
        True,
        description="Enable self-registration. Set to False to require admin invitation.",
    )
    bootstrap_token: str = Field(
        "",
        description=(
            "First-user setup token (PRELOOP_BOOTSTRAP_TOKEN). While the "
            "instance has zero users and this is set, /register requires the "
            "token regardless of registration_enabled. Ignored once any user "
            "exists."
        ),
    )
    require_email_verification: bool = Field(
        False,
        description=(
            "Require a verified email address before a password user may "
            "sign in (REQUIRE_EMAIL_VERIFICATION). Default false, which is "
            "today's behaviour: an unverified user signs in normally. When "
            "true, login and refresh answer 403 with code "
            "'email_not_verified' until the address is verified, and the "
            "login page offers a resend. Only password (local) users are "
            "gated: OAuth/SSO users and users created from a completed "
            "checkout are verified by construction."
        ),
    )
    email_verification_resend_limit: int = Field(
        3,
        description=(
            "Verification emails a single client IP or a single address may "
            "request per window (EMAIL_VERIFICATION_RESEND_LIMIT). Protects "
            "the mail sender, not one handler."
        ),
    )
    email_verification_resend_window_seconds: int = Field(
        900,
        description=(
            "Length of the verification resend budget window in seconds "
            "(EMAIL_VERIFICATION_RESEND_WINDOW)."
        ),
    )
    disable_rbac: bool = Field(
        False,
        description=(
            "Disable proprietary RBAC permission checks and plugin loading. "
            "Set via DISABLE_RBAC=true for OSS / unrestricted access."
        ),
    )
    api_key_scope_enforcement: Literal["enforce", "audit", "off"] = Field(
        "enforce",
        description=(
            "How API keys whose only scopes are MCP scopes (flow execution and "
            "runtime session tokens) are treated on REST routes: 'enforce' "
            "denies them with 403, 'audit' logs and allows, 'off' allows. "
            "Set via API_KEY_SCOPE_ENFORCEMENT; unknown values mean 'enforce'."
        ),
    )

    database: DatabaseSettings
    security: SecuritySettings
    server: ServerSettings
    github_app: GitHubAppSettings = Field(
        default_factory=GitHubAppSettings,
        description="GitHub App OAuth settings (SaaS only)",
    )
    google_oauth: GoogleOAuthSettings = Field(
        default_factory=GoogleOAuthSettings,
        description="Google OAuth settings for sign-in/sign-up",
    )
    gitlab_oauth: GitLabOAuthSettings = Field(
        default_factory=GitLabOAuthSettings,
        description="GitLab OAuth settings for sign-in/sign-up",
    )
    vault_kv_v2: VaultKVV2Settings = Field(
        default_factory=VaultKVV2Settings,
        description="Optional Vault/OpenBao-compatible secret backend settings",
    )
    otlp: OtlpSettings = Field(
        default_factory=OtlpSettings,
        description="Optional OTLP export for gateway and MCP telemetry",
    )
    model_gateway_capture_content: bool = Field(
        True,
        description="Whether model gateway events may include redacted content previews",
    )
    model_gateway_auto_index_interactions: bool = Field(
        True,
        description=(
            "Whether completed model gateway interactions may be automatically indexed "
            "into the gateway semantic-search corpus"
        ),
    )
    desktop_views_enabled: bool = Field(
        False,
        description=(
            "Enable brokered live desktop views (#870): desktop endpoints, "
            "view creation and the viewer/endpoint WebSockets. Off by default."
        ),
    )
    desktop_view_max_seconds: int = Field(
        3600,
        ge=60,
        description="Longest allowed desktop view, in seconds.",
    )
    session_search_index_enabled: bool = Field(
        True,
        description=(
            "Whether session content (gateway interactions, transcript "
            "messages, tool calls, operator notes, summaries, flow logs) is "
            "chunked into the session search corpus as it is written"
        ),
    )
    session_embedding_enabled: bool = Field(
        True,
        description=(
            "Deployment kill switch for embedding session search chunks "
            "(SESSION_EMBEDDING_ENABLED). Turning this off stops embedding "
            "only; keyword indexing into the corpus keeps running. Accounts "
            "must still opt in individually, so the shipped default embeds "
            "nothing."
        ),
    )
    session_embedding_batch_size: int = Field(
        32,
        ge=1,
        le=512,
        description=(
            "Chunks embedded per provider call and per purpose-tagged usage "
            "row (SESSION_EMBEDDING_BATCH_SIZE)."
        ),
    )
    session_embedding_queue_max_pending: int = Field(
        128,
        ge=1,
        description=(
            "Accounts the in-process embedding queue may hold before new "
            "submissions are dropped (SESSION_EMBEDDING_QUEUE_MAX_PENDING). "
            "Dropping is the correct failure: the backlog is durable in the "
            "corpus and the next write picks it up."
        ),
    )
    session_embedding_queue_worker_enabled: bool = Field(
        True,
        description=(
            "Whether a process may start the background embedding worker "
            "thread (SESSION_EMBEDDING_QUEUE_WORKER_ENABLED). TESTING=true "
            "always disables the thread even when this is true."
        ),
    )
    session_embedding_daily_cap_usd: float = Field(
        2.0,
        ge=0.0,
        description=(
            "Default per-account daily ceiling on embedding spend in USD "
            "(SESSION_EMBEDDING_DAILY_CAP_USD). An account may set a lower or "
            "higher cap of its own. Reaching it is a degraded state, not an "
            "error: the chunks stay pending."
        ),
    )
    session_embedding_max_attempts: int = Field(
        3,
        ge=1,
        description=(
            "Provider attempts one chunk may cost before it is retired as "
            "failed (SESSION_EMBEDDING_MAX_ATTEMPTS), so one unembeddable "
            "chunk cannot starve the oldest-first queue behind it."
        ),
    )
    session_embedding_timeout_seconds: float = Field(
        30.0,
        gt=0.0,
        description=(
            "Timeout for one embeddings call from the worker "
            "(SESSION_EMBEDDING_TIMEOUT_SECONDS)."
        ),
    )
    session_embedding_api_key: str | None = Field(
        None,
        description=(
            "Credential for an OpenAI-compatible embeddings endpoint "
            "(SESSION_EMBEDDING_API_KEY). Sent only when the account's "
            "base_url is listed in SESSION_EMBEDDING_API_KEY_BASE_URLS. "
            "Left unset for self-hosted endpoints that need no key. Never "
            "attached to an account-chosen URL that the operator did not "
            "allow-list."
        ),
    )
    session_search_query_embedding_ttl_seconds: float = Field(
        300.0,
        ge=0.0,
        description=(
            "How long a search query's vector stays in the process cache "
            "(SESSION_SEARCH_QUERY_EMBEDDING_TTL_SECONDS). Paging a result "
            "set sends the same query with a new offset, and re-embedding it "
            "per page multiplies the cost of one search by the pages a user "
            "scrolls. Zero disables the cache."
        ),
    )
    session_search_query_embedding_cache_size: int = Field(
        256,
        ge=1,
        description=(
            "Query vectors one process may cache "
            "(SESSION_SEARCH_QUERY_EMBEDDING_CACHE_SIZE). The entry closest "
            "to expiry is evicted when the cache is full."
        ),
    )
    session_embedding_api_key_base_urls: str = Field(
        "",
        description=(
            "Comma-separated https base URLs that may receive "
            "SESSION_EMBEDDING_API_KEY (SESSION_EMBEDDING_API_KEY_BASE_URLS). "
            "Empty (the shipped default) means the shared key is never sent. "
            "Compare after stripping a trailing slash."
        ),
    )
    session_search_backfill_enabled: bool = Field(
        False,
        description=(
            "Run the scheduled backfill that indexes existing session history "
            "into the session search corpus. Off by default: walking every "
            "account's retained history is a decision an operator makes, not "
            "something an upgrade starts (SESSION_SEARCH_BACKFILL_ENABLED)."
        ),
    )
    session_search_backfill_interval_seconds: int = Field(
        900,
        ge=60,
        description="Seconds between session search backfill passes.",
    )
    session_search_backfill_max_rows_per_pass: int = Field(
        2000,
        ge=1,
        description=(
            "Corpus rows one backfill pass may write in total. The backlog is "
            "drained across passes rather than in one long transaction."
        ),
    )
    session_search_backfill_max_rows_per_account: int = Field(
        500,
        ge=1,
        description=(
            "Corpus rows one backfill pass may write for a single account, so "
            "one large account cannot consume the whole pass budget."
        ),
    )
    session_search_backfill_max_seconds: int = Field(
        120,
        ge=1,
        description=(
            "Wall-clock budget for one backfill pass. The pass stops cleanly "
            "at the budget and resumes from its watermark on the next tick."
        ),
    )
    session_search_backfill_max_age_days: int = Field(
        183,
        ge=0,
        description=(
            "How far back the backfill walks, in days. The default matches "
            "the 183 day retention floor, which is the oldest history a "
            "deployment is required to still hold. 0 means no age bound "
            "(SESSION_SEARCH_BACKFILL_MAX_AGE_DAYS)."
        ),
    )
    model_gateway_auto_index_failed_interactions: bool = Field(
        False,
        description=(
            "Whether failed model gateway interactions may be automatically indexed "
            "when automatic gateway indexing is enabled"
        ),
    )
    gateway_usage_index_queue_max_pending: int = Field(
        256,
        ge=1,
        description=(
            "Pending search-index documents a process may hold before new "
            "ones are dropped. The corpus is opt-in; dropping is the correct "
            "failure under memory pressure "
            "(GATEWAY_USAGE_INDEX_QUEUE_MAX_PENDING)."
        ),
    )
    gateway_usage_index_queue_enabled: bool = Field(
        True,
        description=(
            "Whether a process may start a background thread that writes "
            "queued search documents "
            "(GATEWAY_USAGE_INDEX_QUEUE_ENABLED). TESTING=true always "
            "disables the thread even when this is true."
        ),
    )
    session_summary_failure_threshold: int = Field(
        5,
        ge=1,
        description=(
            "Failed session summary attempts in a row, across one account's "
            "sessions, that switch its summaries off "
            "(SESSION_SUMMARY_FAILURE_THRESHOLD)."
        ),
    )
    session_summary_timeout_seconds: float = Field(
        20.0,
        gt=0,
        description=(
            "Longest a single session summary attempt may take, retries "
            "included (SESSION_SUMMARY_TIMEOUT_SECONDS)."
        ),
    )
    model_gateway_upstream_backend: str = Field(
        "litellm",
        description=(
            "Upstream transport implementation used by the model gateway. "
            "Current supported value: litellm"
        ),
    )
    model_gateway_upstream_retry_max_attempts: int = Field(
        3,
        description=(
            "Total attempts (1 initial + retries) the gateway makes for ONE "
            "upstream model call when the provider fails transiently: "
            "mid-stream disconnect, provider_unavailable, network error, "
            "overload, or a non-terminal 429. Auth, quota and request errors "
            "are never retried. Set to 1 to disable."
        ),
    )
    model_gateway_upstream_retry_base_seconds: float = Field(
        0.2,
        description=(
            "Base backoff between upstream retry attempts. Doubles per "
            "attempt and carries jitter; a provider Retry-After hint raises "
            "it, capped by MODEL_GATEWAY_UPSTREAM_RETRY_AFTER_CAP_SECONDS."
        ),
    )
    model_gateway_upstream_retry_after_cap_seconds: float = Field(
        8.0,
        description=(
            "Ceiling applied to a provider Retry-After hint, so one hostile "
            "or mistaken header cannot stall a gateway worker."
        ),
    )
    runtime_session_idle_timeout_minutes: int = Field(
        720,
        description=(
            "Idle window after which a gateway runtime session is considered "
            "finished, so the next request opens a NEW session row instead of "
            "appending to a stale one. This is the honest fallback for agents "
            "that put no session id on the wire (Gemini CLI, Hermes, OpenClaw's "
            "Anthropic transport): without it their sessions grow forever. It is "
            "a safety net only — a native session id always wins, so agents that "
            "do identify their conversation (Claude Code, Codex, OpenCode, and "
            "anything sending X-Preloop-Session-Id or prompt_cache_key) are "
            "split by that id and are unaffected by this timeout. Set to 0 to "
            "disable the closer entirely and restore the previous "
            "never-ending-session behavior."
        ),
    )
    model_gateway_claude_family_autoregister_enabled: bool = Field(
        True,
        description=(
            "When an Anthropic-protocol gateway request over a Claude Code "
            "subscription-OAuth credential asks for a claude-* model the "
            "account has not registered (e.g. a new dated snapshot shipped "
            "by a Claude Code update, or a family the onboarding import "
            "missed), auto-register the model against the same OAuth "
            "credential and bind it to the requesting managed agent instead "
            "of answering 404 model_not_authorized. Anthropic itself remains "
            "the authorization boundary for what the subscription may use; "
            "subject-scoped allowed_models checks still apply afterwards. "
            "Native Anthropic API keys require a bound older release in the "
            "same family and a successful upstream verification."
        ),
    )
    model_gateway_claude_family_autoregister_verify_upstream: bool = Field(
        True,
        description=(
            "Before the Claude family autoregister mints a catalog row for an "
            "unknown claude-* identifier, verify that Anthropic actually "
            "serves it (GET /v1/models/{identifier} with the template model's "
            "subscription-OAuth access token). A 404 means the id is not "
            "registered: the row is not created and the gateway answers 404 "
            "instead of advertising a typo or a guessed snapshot date as a "
            "real model. A 200 proceeds as today; any other status or a "
            "transport error is 'unknown' and also proceeds as today, so an "
            "Anthropic outage never blocks a model that used to work. Results "
            "are cached in process (positive 24h, negative 10min). Disable "
            "this to keep the previous behaviour and skip the extra call when "
            "an egress policy forbids it."
        ),
    )
    codex_upstream_websocket: bool = Field(
        False,
        description=(
            "Send Codex OAuth (ChatGPT subscription) gateway calls to "
            "chatgpt.com over a warm Responses WebSocket per (account, "
            "session-id), relaying only new items with previous_response_id "
            "when the thread just grew (#1454). Clients still talk HTTP and "
            "every gateway hook still sees the full body. Off = the HTTP path. "
            "An account can override this either way with the boolean "
            "'codex_upstream_websocket' key in its meta_data, and an "
            "openai-codex model's own 'codex_upstream_websocket' meta_data "
            "key overrides both (#1524)."
        ),
    )
    codex_upstream_websocket_max_sockets: int = Field(
        256, description="Per-pod cap on warm Codex upstream sockets (LRU)."
    )
    codex_upstream_websocket_idle_seconds: float = Field(
        600.0, description="Close a warm Codex upstream socket after this idle time."
    )
    codex_upstream_websocket_http_only_seconds: float = Field(
        600.0,
        description=(
            "After a refused Codex WebSocket handshake, use HTTP for that "
            "(account, session) for this long."
        ),
    )
    model_gateway_codex_family_autoregister_enabled: bool = Field(
        True,
        description=(
            "When an OpenAI-protocol gateway request over a Codex ChatGPT "
            "subscription-OAuth credential asks for a gpt-*/o-series/"
            "chatgpt-* model the account has not registered (e.g. gpt-6-astra "
            "after a Codex CLI update), auto-register the model against the "
            "same OAuth credential and bind it to the requesting managed "
            "agent instead of answering 404. OpenAI itself remains the "
            "authorization boundary for what the subscription may use; "
            "subject-scoped allowed_models checks still apply afterwards. "
            "preloop models sync cannot cover this path: those credentials "
            "cannot authenticate server-side listing."
        ),
    )
    model_price_live_lookup_enabled: bool = Field(
        True,
        description=(
            "Fetch the live upstream price map: on startup and every "
            "MODEL_PRICE_MAP_TTL_SECONDS in the background (merged over the "
            "vendored snapshot), and once when a gateway request records an "
            "unpriced model, re-pricing that row. Unknown models are "
            "negative-cached for a day so repeated traffic never re-triggers "
            "lookups. Disable for air-gapped deployments."
        ),
    )
    model_price_refresh_url: str = Field(
        "",
        description=(
            "Trusted HTTPS URL of a reviewed price feed; empty disables refresh. "
            "Refreshes supported current estimates in every API/gateway/worker "
            "process without an application deployment. Never re-prices history."
        ),
    )
    model_price_refresh_allowed_models: list[str] = Field(
        default_factory=list,
        description=(
            "Exact catalog keys or supported Alibaba regional scopes "
            "(alibaba/singapore-international/*, alibaba/united-states/*) "
            "the reviewed feed may update; required when enabled."
        ),
    )
    model_price_refresh_interval_seconds: int = Field(
        21600,
        ge=60,
        description="Reviewed price feed polling interval (default six hours).",
    )
    model_catalog_sync_scheduled_enabled: bool = Field(
        False,
        description=(
            "Schedule the automatic model-catalog sync (the scheduled "
            "equivalent of 'preloop models sync'): periodically discover "
            "newly released provider models with stored API-key credentials "
            "and add them to each account catalog. Principal-bound "
            "subscription-OAuth credentials (Claude Code / Codex) are never "
            "used. Default off so self-hosted catalogs never change on "
            "upgrade without an explicit opt-in; set "
            "MODEL_CATALOG_SYNC_SCHEDULED_ENABLED=true (helm: "
            "config.modelCatalogSync.scheduledEnabled) to enable."
        ),
    )
    model_catalog_sync_interval_hours: int = Field(
        24,
        description=(
            "How often the scheduled model-catalog sync runs, in hours. "
            "Only meaningful when model_catalog_sync_scheduled_enabled is "
            "true (helm: config.modelCatalogSync.intervalHours)."
        ),
    )
    provider_billing_sync_enabled: bool = Field(
        True,
        description=(
            "Schedule the daily provider-billing ingestion task (cost "
            "reconciliation). The task no-ops unless the Enterprise billing "
            "plugin and at least one provider connection are configured."
        ),
    )
    copilot_usage_sync_enabled: bool = Field(
        True,
        description=(
            "Schedule the daily GitHub Copilot usage import (seats, "
            "premium-request spend, usage metrics). The task no-ops unless an "
            "account has configured a Copilot connection on the Cost page."
        ),
    )
    anthropic_usage_sync_enabled: bool = Field(
        True,
        description=(
            "Schedule the daily Claude Code Analytics import from the "
            "Anthropic Admin API. The task no-ops unless an account has "
            "configured an Anthropic connection on the Cost page."
        ),
    )
    provider_billing_drift_alert_pct: float = Field(
        10.0,
        description=(
            "Absolute percentage drift between provider-reported cost and "
            "Preloop's estimated cost (per provider, per day) above which a "
            "reconciliation drift alert is sent to the account owner. "
            "Set to 0 or a negative value to disable drift alerting."
        ),
    )
    provider_billing_drift_alert_min_usd: float = Field(
        1.0,
        description=(
            "Minimum provider-reported daily cost (USD) required before a "
            "reconciliation drift alert may fire; avoids noisy alerts on "
            "penny-sized spend where drift percentages are meaningless."
        ),
    )
    flow_artifact_expanded_max_bytes: int = Field(2 * 1024**3, ge=1)
    flow_artifact_account_quota_bytes: int = Field(4 * 1024**3, ge=1)
    flow_native_session_retention_hours: int = Field(168, ge=0)
    flow_checkpoint_interval_seconds: int = Field(300, ge=30)
    flow_artifact_direct_upload: bool = False
    flow_evidence_log_plaintext: bool = Field(
        True,
        description=(
            "Emit result.json, the evidence pack, and the workspace snapshot "
            "as base64 on the Kubernetes pod log when no direct-upload token "
            "is present. The default true keeps today's behavior. Set false "
            "to disable that plaintext log channel. Turning it off without "
            "FLOW_ARTIFACT_DIRECT_UPLOAD makes evidence unavailable by design: "
            "the wrapper writes no artifact bytes and an honest "
            "plaintext_disabled marker."
        ),
    )
    flow_evidence_max_bytes: int = Field(
        32 * 1024 * 1024,
        ge=1,
        description=(
            "Compressed cap for durable evidence packs (tar.gz of "
            "/workspace/evidence plus result.json). Applies to the "
            "authenticated upload path gated by FLOW_ARTIFACT_DIRECT_UPLOAD. "
            "The Kubernetes log channel remains capped at 2 MiB."
        ),
    )
    flow_evidence_retention_hours: int = Field(
        720,
        ge=0,
        description=(
            "How long durable evidence artifacts are retained before cleanup "
            "removes ciphertext, in hours. 0 expires on the next janitor pass. "
            "This is operational retention, not legal hold or object-lock."
        ),
    )
    runtime_session_screenshot_max_bytes: int = Field(
        2 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session screenshot. "
            "Larger payloads are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_screenshots_per_session_max: int = Field(
        500,
        ge=1,
        description=(
            "Maximum available screenshots per runtime session. Past it, the "
            "oldest screenshots (by browser step time) lose their image bytes "
            "and keep their metadata, marked evicted. Screenshots under legal "
            "hold are not evicted."
        ),
    )
    mcp_playwright_derive_browser_steps: bool = Field(
        True,
        description=(
            "Whether the MCP firewall derives a browser_step activity from "
            "each proxied Playwright MCP tool call (@playwright/mcp browser_* "
            "tools) on a runtime session, attaching the output of "
            "browser_take_screenshot as the step's screenshot. What is "
            "returned to the agent does not change. Off records those calls "
            "as plain tool_call rows only."
        ),
    )
    runtime_session_recording_max_bytes: int = Field(
        512 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session recording. "
            "Larger payloads are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_screencast_max_bytes: int = Field(
        64 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session screencast (video/webm or video/mp4 frame sequence). "
            "Kept low while artifacts are stored in Postgres. Larger payloads "
            "are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_audio_max_bytes: int = Field(
        25 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session audio artifact. "
            "Kept low while artifacts are stored in Postgres. Larger payloads "
            "are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_transcript_max_bytes: int = Field(
        5 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session transcript (plain text, WebVTT, SRT or JSON segments). "
            "Kept low while artifacts are stored in Postgres. Larger payloads "
            "are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_document_max_bytes: int = Field(
        10 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session document (text, markdown, JSON or PDF). "
            "Kept low while artifacts are stored in Postgres. Larger payloads "
            "are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_generated_file_max_bytes: int = Field(
        10 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session generated file. "
            "Kept low while artifacts are stored in Postgres. Larger payloads "
            "are rejected before they are encrypted or stored."
        ),
    )
    runtime_session_trace_max_bytes: int = Field(
        25 * 1024**2,
        ge=1,
        description=(
            "Maximum plaintext size in bytes for a runtime-session trace archive (for example a Playwright trace.zip). "
            "Kept low while artifacts are stored in Postgres. Larger payloads "
            "are rejected before they are encrypted or stored."
        ),
    )
    # TODO: per-account override of this budget. Global setting only for now.
    runtime_session_artifact_account_max_bytes: int = Field(
        5 * 1024**3,
        ge=1,
        description=(
            "Per-account plaintext budget for runtime-session artifacts of "
            "every kind. A store that would exceed it evicts the oldest "
            "unheld artifacts before inserting. There is no per-account "
            "override yet."
        ),
    )
    flow_environment_profiles_file: str = ""

    # Record retention, legal hold and the purge job
    # (docs/guide/flows/evidence-storage.md). These govern how long *records*
    # are kept (audit rows, approvals, evidence pack rows, runtime sessions,
    # usage), which is a different question from how long the encrypted
    # evidence payload is kept (FLOW_EVIDENCE_RETENTION_HOURS above).
    retention_default_days: int = Field(
        365,
        ge=1,
        description=(
            "Default retention per record class, in days, for accounts that "
            "set nothing. Twelve months. Resolved values are clamped up to "
            "the effective floor, so a shorter default cannot take effect "
            "(RETENTION_DEFAULT_DAYS)."
        ),
    )
    retention_floor_days: int = Field(
        183,
        ge=1,
        description=(
            "Deployment floor for any retention setting, in days. The "
            "absolute floor of 183 days (six months, AI Act Art. 26(6)) is a "
            "module constant in preloop.services.retention_policy: this "
            "setting can only raise it, never lower it "
            "(RETENTION_FLOOR_DAYS)."
        ),
    )
    ticket_readiness_enabled: bool = Field(
        False,
        description="Opt-in sampled ticket readiness observation and console settings.",
    )
    issue_cost_rebuild_enabled: bool = Field(
        True,
        description=(
            "Run the scheduled per-issue cost rebuild: record finished "
            "executions that no terminal hook recorded, and re-read issue "
            "estimates from synced issues. Idempotent and additive "
            "(ISSUE_COST_REBUILD_ENABLED)."
        ),
    )
    issue_cost_rebuild_interval_seconds: int = Field(
        3600,
        ge=60,
        description="Seconds between scheduled issue cost rebuild passes.",
    )
    issue_cost_rebuild_lookback_hours: int = Field(
        72,
        ge=1,
        le=2208,
        description=(
            "How far back, by execution start, a scheduled rebuild looks for "
            "unrecorded executions. Older history is backfilled with the "
            "rebuild endpoint."
        ),
    )
    issue_cost_rebuild_max_executions_per_account: int = Field(
        500,
        ge=1,
        le=2000,
        description=(
            "Executions one scheduled pass records for a single account; the "
            "rest are picked up by the next pass."
        ),
    )
    retention_purge_enabled: bool = Field(
        False,
        description=(
            "Run the scheduled retention purge. Off by default on purpose: a "
            "job that starts deleting an account's audit history on upgrade "
            "is not something an operator should discover afterwards. Turn it "
            "on deliberately (RETENTION_PURGE_ENABLED)."
        ),
    )
    retention_purge_dry_run: bool = Field(
        False,
        description=(
            "Count and audit what the purge would delete without deleting "
            "anything. Audit rows are written with action "
            "'retention_purge_preview' (RETENTION_PURGE_DRY_RUN)."
        ),
    )
    retention_purge_high_volume_enabled: bool = Field(
        False,
        description=(
            "Also purge the high-volume operational tables that are not a "
            "record class of their own: flow execution log lines (governed by "
            "the account's evidence retention; the execution summary row is "
            "kept) and account events (governed by usage retention). Needs "
            "RETENTION_PURGE_ENABLED as well. A separate switch so a "
            "deployment that already runs the purge does not start deleting "
            "these on upgrade (RETENTION_PURGE_HIGH_VOLUME_ENABLED)."
        ),
    )
    classifier_keep_warm_interval_seconds: int = Field(
        240,
        ge=60,
        le=3600,
        description=(
            "Seconds between keep-warm pings of local classifier models. Keep "
            "it below the model server's unload timeout (Ollama unloads after "
            "5 minutes by default) (CLASSIFIER_KEEP_WARM_INTERVAL_SECONDS)."
        ),
    )
    retention_purge_interval_seconds: int = Field(
        3600,
        ge=60,
        description="Seconds between retention purge passes.",
    )
    retention_purge_batch_size: int = Field(
        1000,
        ge=1,
        le=100000,
        description=(
            "Rows deleted per statement. Each batch is its own transaction so "
            "the purge never holds a long lock."
        ),
    )
    retention_purge_max_batches: int = Field(
        50,
        ge=1,
        description=(
            "Maximum batches per record class per account per pass. The "
            "backlog is drained across passes rather than in one long "
            "transaction."
        ),
    )
    retention_purge_max_seconds: int = Field(
        300,
        ge=1,
        description=(
            "Wall-clock budget for one purge pass. The pass stops cleanly at "
            "the budget and resumes on the next tick."
        ),
    )
    retention_purge_window_utc: str = Field(
        "1-5",
        description=(
            "Off-peak UTC hour window the purge may run in, as 'start-end' "
            "(half open, so '1-5' means 01:00 to 04:59 UTC). Empty string "
            "means any hour (RETENTION_PURGE_WINDOW_UTC)."
        ),
    )
    retention_export_max_artifact_bytes: int = Field(
        2 * 1024 * 1024 * 1024,
        ge=1,
        description=(
            "Maximum total artifact bytes one period export may carry. Above "
            "it the export is refused with export_too_large, naming the count "
            "and the bytes, so the caller narrows the range or the session "
            "(RETENTION_EXPORT_MAX_ARTIFACT_BYTES)."
        ),
    )
    retention_export_max_rows: int = Field(
        100000,
        ge=1,
        description=(
            "Maximum rows per record class in one period export. Exceeding it "
            "is an error telling the caller to narrow the period; a compliance "
            "export is never silently truncated (RETENTION_EXPORT_MAX_ROWS)."
        ),
    )

    # Audit hash chain and record signing (issue #558,
    # docs/guide/flows/evidence-storage.md). The chain gives audit rows an
    # order and makes a later edit or deletion visible; the signing key lets
    # evidence that has left the platform be checked by someone who does not
    # trust the platform's copy of it.
    audit_chain_enabled: bool = Field(
        True,
        description=(
            "Seal audit rows into the per-account hash chain. On by default: "
            "unlike the retention purge this only adds hashes, it never "
            "removes a record, so an upgrade cannot lose anything by running "
            "it (AUDIT_CHAIN_ENABLED)."
        ),
    )
    audit_chain_seal_interval_seconds: int = Field(
        60,
        ge=5,
        description=(
            "Seconds between sealing passes. Rows written since the last pass "
            "are not in the chain yet; this is the size of that window "
            "(AUDIT_CHAIN_SEAL_INTERVAL_SECONDS)."
        ),
    )
    audit_chain_seal_lag_seconds: int = Field(
        60,
        ge=0,
        description=(
            "How far behind now the sealer stays, so a transaction that "
            "started before the pass can still commit its audit row in "
            "timestamp order (AUDIT_CHAIN_SEAL_LAG_SECONDS)."
        ),
    )
    audit_chain_seal_batch_size: int = Field(
        500,
        ge=1,
        le=10000,
        description=(
            "Rows sealed per transaction. Each batch commits on its own so a "
            "backlog never holds a long lock on audit_log."
        ),
    )
    audit_chain_seal_max_batches: int = Field(
        20,
        ge=1,
        description=(
            "Batch ceiling per account per pass. A backlog is drained across "
            "passes rather than in one long transaction."
        ),
    )
    audit_chain_seal_max_seconds: int = Field(
        60,
        ge=1,
        description=(
            "Wall-clock budget for one sealing pass. The pass stops cleanly "
            "at the budget and resumes on the next tick."
        ),
    )
    audit_chain_checkpoint_interval: int = Field(
        1000,
        ge=1,
        description=(
            "Sealed rows between signed checkpoints. A checkpoint is the "
            "anchor a customer can keep off the platform "
            "(AUDIT_CHAIN_CHECKPOINT_INTERVAL)."
        ),
    )
    audit_chain_verify_max_rows: int = Field(
        50000,
        ge=1,
        description=(
            "Maximum rows one verification request walks. Over the bound the "
            "response is truncated and says so, so the caller can continue "
            "from the last sequence it checked."
        ),
    )

    # Outbound event webhooks (docs/guide/webhooks.md). Every default is
    # usable as-is; a deployment only tunes these when a receiver is slow or
    # an account produces a lot of events.
    webhook_delivery_enabled: bool = Field(
        True,
        description=(
            "Run the outbound webhook delivery worker. Off means events are "
            "still recorded in the outbox but nothing is posted."
        ),
    )
    webhook_delivery_poll_seconds: int = Field(
        5,
        ge=1,
        description="Seconds between outbox polls by the delivery worker.",
    )
    webhook_delivery_batch_size: int = Field(
        50,
        ge=1,
        description="Maximum deliveries claimed per worker pass.",
    )
    webhook_delivery_concurrency: int = Field(
        8,
        ge=1,
        description="Maximum concurrent outbound POSTs per worker pass.",
    )
    webhook_delivery_timeout_seconds: float = Field(
        10.0,
        gt=0,
        description="HTTP timeout for one outbound webhook attempt.",
    )
    webhook_max_pending_per_account: int = Field(
        10000,
        ge=1,
        description=(
            "Bound on undelivered rows per account. Enqueue is refused past "
            "this point (logged, and stamped on the endpoint) so a dead "
            "receiver cannot grow the outbox without limit."
        ),
    )
    webhook_circuit_failure_threshold: int = Field(
        10,
        ge=1,
        description=(
            "Consecutive failed attempts that open an endpoint's circuit "
            "breaker. While open the endpoint is not attempted."
        ),
    )
    webhook_circuit_cooldown_seconds: int = Field(
        900,
        ge=1,
        description=(
            "How long an open circuit stays open before one probe delivery "
            "is allowed through."
        ),
    )
    webhook_delivery_retention_days: int = Field(
        14,
        ge=1,
        description=(
            "How long delivered and dead-lettered rows are kept before the "
            "worker purges them."
        ),
    )
    outbound_block_private_targets: bool = Field(
        False,
        description=(
            "Keep the backend away from internal addresses "
            "(OUTBOUND_BLOCK_PRIVATE_TARGETS). Applies to every request to an "
            "address an account member can choose: MCP servers and their "
            "sign-in, model endpoints, trackers, identity providers, webhooks "
            "and git reads. Includes webhook_block_private_targets and "
            "tracker_block_private_targets. Off by default because self-hosted "
            "installations connect to private servers on purpose; turn it on "
            "for any instance where strangers can sign up."
        ),
    )
    outbound_allowed_cidrs: str = Field(
        "",
        description=(
            "Comma-separated networks that stay reachable while internal "
            "addresses are blocked (OUTBOUND_ALLOWED_CIDRS), for example "
            "10.20.0.0/16. Link-local, cloud metadata and unspecified addresses "
            "are refused even inside a listed network."
        ),
    )
    webhook_block_private_targets: bool = Field(
        False,
        description=(
            "Refuse webhook URLs that resolve to loopback, link-local, "
            "private, site-local, reserved or otherwise non-global address "
            "space. Off by default because self-hosted "
            "deployments legitimately post to internal collectors."
        ),
    )
    tracker_block_private_targets: bool = Field(
        False,
        description=(
            "Refuse tracker URLs given to the tracker test, list and register "
            "endpoints that are cluster-internal names or resolve to "
            "loopback, private, unique-local, reserved or otherwise "
            "non-global address space (TRACKER_BLOCK_PRIVATE_TARGETS). "
            "Link-local and cloud metadata addresses are refused either way. "
            "Off by default because self-hosted deployments legitimately "
            "connect to a private GitLab or Jira; turn it on for any "
            "multi-tenant instance. Saved trackers are not affected."
        ),
    )
    gateway_idp_allow_private_issuers: bool = Field(
        False,
        description=(
            "Self-hosted only (GATEWAY_IDP_ALLOW_PRIVATE_ISSUERS). Lets an "
            "Anthropic gateway identity provider marked "
            "allow_private_network_issuer fetch its discovery document and "
            "JWKS from loopback or private addresses, for an IdP on the same "
            "private network. Leave off on any multi-tenant instance."
        ),
    )
    gateway_idp_ca_bundle: str = Field(
        "",
        description=(
            "Self-hosted only (GATEWAY_IDP_CA_BUNDLE). Path to a PEM CA bundle "
            "trusted, instead of the public roots, when fetching an Anthropic "
            "gateway identity provider's discovery document and JWKS, for an "
            "IdP behind a private CA. Empty uses the public roots."
        ),
    )

    workspace_snapshot_max_bytes: int = Field(
        512 * 1024 * 1024,
        description=(
            "Cap on the workspace snapshot (tar.gz of /workspace) captured at "
            "the end of every hosted flow run so an execution that failed "
            "before pushing can be restored. Workspaces larger than this are "
            "skipped with a logged reason. Direct HTTP checkpoints use this "
            "limit on Docker and Kubernetes. Without FLOW_ARTIFACT_DIRECT_UPLOAD, "
            "the legacy Kubernetes pod-log channel is additionally capped at "
            "2 MiB (K8S_WORKSPACE_STREAM_MAX_BYTES)."
        ),
    )
    workspace_snapshot_ttl_hours: int = Field(
        24,
        description=(
            "How long captured workspace snapshots (and Docker "
            "agent-workspace-* volumes) are retained before the janitor "
            "deletes them, in hours. 0 disables retention: snapshots are "
            "deleted on the next janitor pass "
            "(WORKSPACE_SNAPSHOT_TTL_HOURS)."
        ),
    )
    preloop_pending_enrollment_ttl_hours: int = Field(
        72,
        ge=1,
        description=(
            "How long a managed-agent enrollment may wait in "
            "pending_local_config (onboarding printed the config change for "
            "the user to apply by hand) before the hourly sweep expires it "
            "and removes what that onboarding created, in hours "
            "(PRELOOP_PENDING_ENROLLMENT_TTL_HOURS)."
        ),
    )
    cost_digest_enabled: bool = Field(
        True,
        description=(
            "Schedule the cost digest for Monday 09:00 UTC. A scheduler "
            "restart does not send one. The task no-ops unless the "
            "Enterprise billing plugin is installed."
        ),
    )
    governance_review_enabled: bool = Field(
        True,
        description=(
            "Schedule the deterministic weekly governance review and the "
            "optional hourly session digest sweep. Review: Monday 07:00 UTC. A scheduler "
            "restart does not run either. Both tasks no-op unless an "
            "Enterprise handler is registered."
        ),
    )
    governance_review_model_analysis_enabled: bool = Field(
        False,
        description=(
            "Enable optional session analysis, AI usage policy summaries and "
            "exception synthesis. Off by default; planned to return in 1.1.0. "
            "Deterministic weekly reports do not require model analysis."
        ),
    )
    model_gateway_max_preview_chars: int = Field(
        32768,
        description=(
            "Maximum characters retained per message of a model gateway call, "
            "in live events and in the stored content. Lists show at most 2000 "
            "characters per message and read the rest from the stored content "
            "when a message is opened. Tune via "
            "MODEL_GATEWAY_MAX_PREVIEW_CHARS; the tradeoff is storage."
        ),
    )
    model_gateway_activity_max_body_chars: int = Field(
        8192,
        description=(
            "Maximum characters retained per string inside the request and "
            "response bodies of live gateway events. The stored bodies in "
            "gateway_call_body keep the larger of this and "
            "MODEL_GATEWAY_MAX_PREVIEW_CHARS, because an opened message is "
            "read from them. Tune via MODEL_GATEWAY_ACTIVITY_MAX_BODY_CHARS."
        ),
    )
    model_gateway_activity_max_stored_bytes: int = Field(
        8388608,
        description=(
            "Guard, in bytes of JSON, against a runaway payload on one "
            "model_gateway_call row in runtime_session_activity or "
            "flow_execution_log; not a size budget. Each row keeps only the "
            "messages new to that call (replayed history is already on the session's earlier "
            "rows). A call still larger than this keeps its response, its new "
            "messages and the last user message: tool definitions are reduced "
            "to names, tool_activity and tools entries are dropped, then long "
            "strings are cut in the middle (request context, then the new "
            "messages, then the response). 0 disables the byte cap. Tune via "
            "MODEL_GATEWAY_ACTIVITY_MAX_STORED_BYTES."
        ),
    )
    model_gateway_activity_truncate_keep_chars: int = Field(
        2048,
        description=(
            "Characters kept at the start and at the end of a string that is "
            "cut in the middle to fit MODEL_GATEWAY_ACTIVITY_MAX_STORED_BYTES. "
            "The response keeps four times as many at its start. Tune via "
            "MODEL_GATEWAY_ACTIVITY_TRUNCATE_KEEP_CHARS."
        ),
    )
    gateway_activity_compaction_enabled: bool = Field(
        True,
        description=(
            "Run the hourly maintenance pass that rewrites model_gateway_call "
            "rows stored before slim storage into the slim form "
            "(GATEWAY_ACTIVITY_COMPACTION_ENABLED)."
        ),
    )
    flow_log_gateway_compaction_enabled: bool = Field(
        False,
        description=(
            "Also rewrite model_gateway_call rows of flow_execution_log stored "
            "before slim storage, in the same hourly maintenance pass. Off by "
            "default because it drops replayed history from existing rows "
            "(FLOW_LOG_GATEWAY_COMPACTION_ENABLED)."
        ),
    )
    gateway_activity_body_retention_enabled: bool = Field(
        False,
        description=(
            "Remove the message content of model gateway calls older than "
            "the account's plan history window (flow executions: its evidence "
            "retention), in the same hourly pass. "
            "Token counts, cost and timing are kept. Off by default because "
            "it is irreversible (GATEWAY_ACTIVITY_BODY_RETENTION_ENABLED)."
        ),
    )
    gateway_activity_size_backfill_enabled: bool = Field(
        True,
        description=(
            "Fill runtime_session_activity.metadata_bytes for model_gateway_call "
            "rows written before the column existed, in the same hourly pass "
            "(GATEWAY_ACTIVITY_SIZE_BACKFILL_ENABLED)."
        ),
    )
    gateway_activity_maintenance_batch_size: int = Field(
        200,
        description=(
            "Rows per transaction in the gateway activity maintenance pass "
            "(GATEWAY_ACTIVITY_MAINTENANCE_BATCH_SIZE)."
        ),
    )
    gateway_activity_maintenance_max_batches: int = Field(
        50,
        description=(
            "Batches per scheduled gateway activity maintenance pass; a "
            "backlog drains across passes "
            "(GATEWAY_ACTIVITY_MAINTENANCE_MAX_BATCHES)."
        ),
    )
    flow_execution_max_wait_seconds: int = Field(
        3600,
        description="Maximum wall-clock time to wait for one flow execution before failing it",
    )
    approval_default_window_seconds: int = Field(
        86400, description="Default approval window when the account inherits."
    )
    approval_timeout_auto_approve_min_seconds: int = Field(
        120, ge=60, description="Minimum window for a route that approves at timeout"
    )
    approval_max_window_seconds: int = Field(
        2592000,
        description=(
            "Deployment ceiling for any approval window (30 days). An account "
            "may lower it via meta_data.approval_window_max_seconds. Nothing "
            "raises it: a request that never expires is a governance object "
            "nobody ever closes."
        ),
    )
    approval_park_after_seconds: int = Field(
        90,
        description=(
            "How long a gated tool call waits in-process before the flow "
            "execution is parked (WAITING_FOR_HUMAN), the container released "
            "and the run resumed on the decision. Below this, waiting in "
            "place is cheaper than a park/resume round trip."
        ),
    )
    native_review_automatic_recoveries: int = Field(
        2,
        ge=0,
        description=(
            "How many times Preloop itself reruns a hosted GitHub App review "
            "that ended without a result because the runner failed (it never "
            "started the agent container, or the container was lost). Each "
            "rerun is a new execution with a fresh timeout budget and the "
            "same admission checks as an operator recovery. Operator "
            "recoveries of the same review count toward the limit. Set to 0 "
            "to leave recovery to operators."
        ),
    )
    flow_execution_max_attempts: int = Field(
        2,
        description=(
            "Maximum agent attempts per flow execution. Attempts beyond the "
            "first are only made when the failure was a transient upstream "
            "model-provider error (timeout, overload, throttling) and the "
            "failed attempt produced no external side effects. Set to 1 to "
            "disable flow-level retries."
        ),
    )
    flow_execution_retry_backoff_seconds: int = Field(
        15,
        description=(
            "Base backoff before retrying a flow execution attempt. Doubles "
            "per attempt, giving an overloaded provider time to recover."
        ),
    )
    agent_job_create_max_attempts: int = Field(
        3,
        description=(
            "Attempts to create the Kubernetes agent Job before failing the "
            "execution. Covers 409 AlreadyExists (a leftover Job from an "
            "earlier session of the same execution, or a duplicate dispatch) "
            "and 429/5xx from the API server. Set to 1 to disable."
        ),
    )
    agent_job_create_retry_base_seconds: float = Field(
        0.5,
        description=(
            "Base backoff before re-attempting Kubernetes agent Job "
            "creation. Doubles per attempt and carries jitter, so concurrent "
            "dispatchers do not retry in lockstep."
        ),
    )
    flow_confirmation_nudge_max_tokens: int = Field(
        4096,
        description=(
            "Token ceiling for the one-shot confirmation round (layer 2 of "
            "the completion contract). Bounds the prior-context excerpt "
            "embedded in the nudge prompt (~4 chars/token) and is passed to "
            "the nudge session as model_parameters.max_output_tokens for "
            "runtimes that honor it. The nudge only asks the agent to "
            "confirm or deny completion, so it should stay small."
        ),
    )
    flow_confirmation_nudge_timeout_seconds: int = Field(
        300,
        description=(
            "Maximum wall-clock time to wait for the one-shot confirmation "
            "round before failing closed with the standard "
            "missing-confirmation message."
        ),
    )
    flow_completion_nudge_enabled: bool = Field(
        True,
        description=(
            "When true, agent scripts carry the in-place completion nudge: "
            "after a clean harness exit with no completion signal, the same "
            "container re-invokes the same harness session once with a short "
            "reminder to write result.json and print the sentinel. Runs "
            "before the container's post-execution git block, so it can "
            "never re-run a push. Set to false to disable fleet-wide."
        ),
    )
    flow_completion_nudge_timeout_seconds: int = Field(
        300,
        description=(
            "Wall clock for the in-place completion nudge round inside the "
            "agent container. The round is one short reminder, so this "
            "should stay small; when it expires the run falls back to the "
            "standard missing-confirmation handling."
        ),
    )
    flow_execution_worker_enabled: bool = Field(
        False,
        description=(
            "When true, flow orchestration runs on sync workers via JetStream "
            "(execute_flow / resume_flow_execution) instead of asyncio.create_task "
            "in the API or webhook worker process."
        ),
    )
    flow_execution_claim_stale_seconds: int = Field(
        120,
        description=(
            "Seconds after the last orchestrator heartbeat before another worker "
            "may reclaim an active flow execution."
        ),
    )
    flow_execution_reclaim_interval_seconds: int = Field(
        30,
        description=(
            "How often flow-execution workers re-dispatch stale/unclaimed "
            "active executions (deploy handoff safety net)."
        ),
    )
    flow_execution_max_inflight: int = Field(
        10,
        description=(
            "How many execute_flow / resume_flow_execution handlers one "
            "flow-execution worker process may run at once. The monitor is "
            "wait-bound; the cap is a semaphore, not one NATS fetch."
        ),
    )
    flow_execution_max_running_per_account: int = Field(
        5,
        description=(
            "How many flow executions one account may have admitted at once "
            "on hosted compute, across the whole instance. Enforced at claim "
            "time, so retries and resumes respect it too. Further executions "
            "stay PENDING with queued_reason set. Work assigned to one of the "
            "account's own private runners is bounded by that runner's "
            "concurrency instead and is not counted here. An account may "
            "override this through "
            "account.meta_data['flow_execution_max_running_per_account']."
        ),
    )
    agent_warm_workspaces_max: int = Field(
        2,
        ge=0,
        description=(
            "How many unused Preloop agent workspaces may wait at once on "
            "this instance. One starts when a person focuses the chat box, so "
            "the first answer does not wait for a container. It stops after "
            "two minutes without a message, uses a hosted slot while it "
            "waits, and is refused when the account or a worker is nearly "
            "full. Set 0 to start every workspace on Send."
        ),
    )
    flow_execution_redispatch_backoff_max_seconds: int = Field(
        900,
        description=(
            "Longest gap the stale-claim reaper leaves between two "
            "re-dispatches of the same execution. The gap doubles from the "
            "reclaim interval (30s, 60s, 2m, ...) up to this cap, so an "
            "execution nothing can claim is republished a handful of times "
            "an hour instead of on every pass."
        ),
    )
    flow_delegation_max_depth: int = Field(
        2,
        description=(
            "How deep a delegation tree may grow: the maximum "
            "flow_execution.delegation_depth a run_flow call may create. A "
            "root run is depth 0, its child 1, its grandchild 2, so the "
            "default refuses a great grandchild and keeps a runaway tree "
            "three levels wide instead of unbounded. Set 0 to disable "
            "delegation on an instance."
        ),
    )
    flow_delegation_max_children: int = Field(
        25,
        description=(
            "How many direct children one execution may start through "
            "run_flow. Defaults to the matrix fan out ceiling "
            "(MATRIX_MAX_ENTRIES) so both ways of fanning out cost an "
            "account the same at most."
        ),
    )
    flow_delegation_max_tree_usd: float = Field(
        50.0,
        description=(
            "How much one delegation tree may commit, in USD: the spend of "
            "the run that started it plus the ceilings of everything it "
            "delegated. A child that does not fit is refused before it "
            "starts rather than killed mid run. Defaults to the default per "
            "child ceiling times the fan out ceiling, so a full fan out of "
            "default sized children is exactly affordable. Set 0 for no "
            "instance ceiling, leaving only the per entry ceilings on each "
            "flow's callable_flows allowlist."
        ),
    )
    flow_delegation_default_child_usd: float = Field(
        2.0,
        description=(
            "Cost ceiling in USD for a delegated child whose call named no "
            "max_cost_usd and whose allowlist entry sets no "
            "max_usd_per_child. Without it a silent child would reserve "
            "nothing and a fan out could commit the tree allowance many "
            "times over. Set 0 to let an unnamed ceiling mean unbounded."
        ),
    )
    flow_delegation_wait_seconds: int = Field(
        90,
        description=(
            "How long run_flow(wait) waits in process before the calling "
            "execution is parked (WAITING_FOR_CHILDREN), the container "
            "released and the run resumed when its children finish. Below "
            "this, waiting in place is cheaper than a park/resume round "
            "trip; the same threshold and the same reasoning as "
            "approval_park_after_seconds. Set 0 to park immediately."
        ),
    )
    flow_delegation_child_wait_seconds: int = Field(
        21600,
        description=(
            "How long a parked parent waits for its children before it is "
            "resumed anyway, with an expired record for each child that has "
            "not finished (6 hours by default). A parent that waits forever "
            "is a run nobody ever gets a report from; a parent resumed early "
            "still writes one, naming the coverage it reached."
        ),
    )
    flow_delegation_result_max_bytes: int = Field(
        16384,
        description=(
            "Largest result payload, in bytes, that get_execution returns "
            "whole to a calling agent. A larger result comes back truncated "
            "and flagged, with the path that still serves the whole "
            "document, so one read cannot fill the caller's context window."
        ),
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    stripe_secret_key: str = Field(
        "",
        description="Stripe secret key",
    )
    stripe_webhook_secret: str = Field(
        "",
        description="Stripe webhook secret",
    )
    billing_trial_days: int = Field(
        14,
        description="Default Stripe trial length in days for paid SaaS plans",
    )
    billing_trial_requires_payment_method: bool = Field(
        True,
        description="Whether Stripe Checkout must collect a payment method before starting a trial",
    )
    billing_trial_hosted_model_hard_cap_usd: float = Field(
        2.0,
        description="Maximum built-in hosted model spend allowed during trialing subscriptions",
    )
    billing_session_optimization_daily_cap_usd: float = Field(
        0.5,
        description="Maximum daily per-account spend on session optimization model calls",
    )
    billing_session_title_daily_cap_usd: float = Field(
        0.25,
        description="Maximum daily per-account spend on session title generation model calls",
    )
    billing_default_extra_credit_price_per_usd: float = Field(
        1.0,
        description="Customer-facing fallback price for each additional USD of hosted-model usage",
    )
    billing_prepaid_credits_enabled: bool = Field(
        False,
        description="Enable prepaid hosted-model credit purchases (EE only)",
    )
    billing_enforce_entitlements: bool = Field(
        True,
        description=(
            "Gate premium (LLM-spend) features behind an entitled subscription. "
            "Disable on self-hosted EE deployments that run the billing plugin "
            "without a SaaS paywall."
        ),
    )
    billing_subscription_reconcile_hours: int = Field(
        6,
        description=(
            "How often the sync role refreshes Stripe-linked subscriptions so "
            "a missed webhook self-heals, in hours. The task reads from "
            "Stripe only, and no-ops without the Enterprise billing plugin or "
            "a configured Stripe key."
        ),
    )
    billing_budget_notification_workers: int = Field(
        4,
        description=(
            "Thread-pool size for async budget-limit notification delivery "
            "(BILLING_BUDGET_NOTIFICATION_WORKERS)"
        ),
    )
    billing_budget_notification_queue_size: int = Field(
        32,
        description=(
            "Max in-flight + queued budget notifications before new ones are "
            "dropped (BILLING_BUDGET_NOTIFICATION_QUEUE_SIZE)"
        ),
    )
    billing_free_hosted_model_hard_cap_usd: float = Field(
        1.0,
        description=(
            "Maximum built-in hosted model spend per calendar month for "
            "accounts with no subscription (card-free free tier)"
        ),
    )

    # Notification webhooks for admin alerts
    slack_webhook_url: str = Field(
        "",
        description="Slack webhook URL for admin notifications",
    )
    mattermost_webhook_url: str = Field(
        "",
        description="Mattermost webhook URL for admin notifications",
    )
    operator_account_ids: List[str] = Field(
        default_factory=list,
        description=(
            "Accounts the instance operator runs itself. Their scheduled "
            "Delivery Report failures also reach the admin alert channels."
        ),
    )
    installer_audit_account_id: str = Field(
        "",
        description="Account ID used to store public installer download audit events",
    )
    agent_control_command_ttl_seconds: int = Field(
        3600,
        description=(
            "Seconds an undelivered Agent Control command stays pending "
            "(eligible for redelivery on agent reconnect) before the expiry "
            "pass marks it expired"
        ),
    )
    agent_control_allow_query_token: bool = Field(
        True,
        description=(
            "Allow Agent Control WebSockets to authenticate via ?token= "
            "(leaks into access logs). Set false in production once clients "
            "send Authorization: Bearer."
        ),
    )
    gateway_hosted_reasoning_max_output_tokens: int = Field(
        8192,
        ge=256,
        le=32768,
        description=(
            "Default output allowance for hosted Alibaba DeepSeek Responses "
            "requests without an explicit limit; included in budget preflight"
        ),
    )
    billing_budget_default_estimated_output_tokens: int = Field(
        1024,
        description=(
            "Default estimated completion tokens used for gateway budget "
            "preflight when the request omits max_tokens"
        ),
    )
    billing_budget_chars_per_token: float = Field(
        4.0,
        description=(
            "Chars-per-token heuristic divisor for gateway budget preflight "
            "input estimates"
        ),
    )

    @classmethod
    def from_env(cls) -> "Settings":
        """Create settings from environment variables.

        Returns:
            Settings: Application settings.
        """
        # Load required settings
        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            database_url = "postgresql+psycopg://postgres:postgres@localhost/preloop"
            logger.warning(
                "DATABASE_URL not set, using default: "
                "postgresql+psycopg://postgres:***@localhost/preloop"
            )
        warn_default_database_credentials(database_url)

        secret_key = os.getenv("SECRET_KEY")
        env = os.getenv("ENVIRONMENT", "development")
        if not secret_key:
            if env == "production":
                raise ValueError(
                    "SECRET_KEY environment variable is required in production"
                )
            secret_key = "development_secret_key_do_not_use_in_production"
            logger.warning("SECRET_KEY not set, using default development key")
        warn_or_reject_placeholder_jwt_secret(secret_key, environment=env)

        # Create database settings
        database = DatabaseSettings(
            url=database_url,
            # Keep in sync with models/db/session.py, the actual consumer.
            pool_size=int(os.getenv("DATABASE_POOL_SIZE", "10")),
            max_overflow=int(os.getenv("DATABASE_MAX_OVERFLOW", "20")),
            pool_timeout=int(os.getenv("DATABASE_POOL_TIMEOUT", "5")),
            pool_recycle=int(os.getenv("DATABASE_POOL_RECYCLE", "1800")),
        )

        # Create security settings
        security = SecuritySettings(
            secret_key=secret_key,
            encryption_key=os.getenv("SECURITY__ENCRYPTION_KEY", ""),
            # Keep in sync with preloop/api/auth/jwt.py, the actual consumer
            # of ACCESS_TOKEN_EXPIRE_MINUTES (env default 1440 there too).
            token_expire_minutes=int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440")),
            algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
        )

        # Create server settings
        server = ServerSettings(
            host=os.getenv("SERVER_HOST", "0.0.0.0"),
            port=int(os.getenv("SERVER_PORT", "8000")),
            debug=os.getenv("DEBUG", "False").lower() in ("true", "1", "t"),
            allowed_origins=os.getenv("ALLOWED_ORIGINS", "*").split(","),
        )

        prompts_file = os.getenv("PROMPTS_PATH", "backend/preloop/prompts.yaml")

        # Stripe configuration - no default keys for security
        # Self-hosted deployments must supply their own keys if billing is enabled
        stripe_secret_key = os.getenv("STRIPE_SECRET_KEY", "")
        stripe_webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")

        # Feature flags
        registration_enabled = os.getenv("REGISTRATION_ENABLED", "true").lower() in (
            "true",
            "1",
            "t",
            "yes",
        )
        disable_rbac = os.getenv("DISABLE_RBAC", "false").lower() in (
            "true",
            "1",
            "t",
            "yes",
        )
        api_key_scope_enforcement = (
            os.getenv("API_KEY_SCOPE_ENFORCEMENT", "enforce").strip().lower()
        )
        if api_key_scope_enforcement not in ("enforce", "audit", "off"):
            # Fail closed: a typo must not silently switch enforcement off.
            api_key_scope_enforcement = "enforce"
        bootstrap_token = os.getenv("PRELOOP_BOOTSTRAP_TOKEN", "")
        require_email_verification = os.getenv(
            "REQUIRE_EMAIL_VERIFICATION", "false"
        ).lower() in (
            "true",
            "1",
            "t",
            "yes",
        )

        # GitHub App OAuth settings (SaaS only)
        github_app = GitHubAppSettings(
            app_id=os.getenv("GITHUB_APP_ID", ""),
            client_id=os.getenv("GITHUB_APP_CLIENT_ID", ""),
            client_secret=os.getenv("GITHUB_APP_CLIENT_SECRET", ""),
            private_key=os.getenv("GITHUB_APP_PRIVATE_KEY", ""),
            webhook_secret=os.getenv("GITHUB_APP_WEBHOOK_SECRET", ""),
            slug=os.getenv("GITHUB_APP_SLUG", ""),
        )

        # Google OAuth settings
        google_oauth = GoogleOAuthSettings(
            client_id=os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
            client_secret=os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", ""),
        )

        # GitLab OAuth settings
        gitlab_oauth = GitLabOAuthSettings(
            client_id=os.getenv("GITLAB_OAUTH_CLIENT_ID", ""),
            client_secret=os.getenv("GITLAB_OAUTH_CLIENT_SECRET", ""),
            base_url=os.getenv("GITLAB_OAUTH_BASE_URL", "https://gitlab.com"),
        )
        vault_kv_v2 = VaultKVV2Settings(
            enabled=os.getenv("VAULT_KV_V2_ENABLED", "false").lower()
            in ("true", "1", "t", "yes"),
            url=os.getenv("VAULT_KV_V2_URL", ""),
            token=os.getenv("VAULT_KV_V2_TOKEN", ""),
            namespace=os.getenv("VAULT_KV_V2_NAMESPACE", ""),
            mount=os.getenv("VAULT_KV_V2_MOUNT", "secret"),
            path_prefix=os.getenv("VAULT_KV_V2_PATH_PREFIX", ""),
            verify_tls=os.getenv("VAULT_KV_V2_VERIFY_TLS", "true").lower()
            in ("true", "1", "t", "yes"),
            ca_cert_path=os.getenv("VAULT_KV_V2_CA_CERT_PATH", ""),
            timeout_seconds=int(os.getenv("VAULT_KV_V2_TIMEOUT_SECONDS", "5")),
        )
        otlp_ratio_raw = os.getenv("OTLP_SAMPLER_RATIO", "1.0")
        try:
            otlp_sampler_ratio = float(otlp_ratio_raw)
        except ValueError:
            otlp_sampler_ratio = 1.0
        otlp = OtlpSettings(
            enabled=os.getenv("OTLP_ENABLED", "false").lower()
            in ("true", "1", "t", "yes"),
            endpoint=os.getenv("OTLP_ENDPOINT")
            or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
            protocol=os.getenv("OTLP_PROTOCOL")
            or os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf"),
            headers=os.getenv("OTLP_HEADERS")
            or os.getenv("OTEL_EXPORTER_OTLP_HEADERS", ""),
            service_name=os.getenv("OTLP_SERVICE_NAME")
            or os.getenv("OTEL_SERVICE_NAME", "preloop"),
            service_namespace=os.getenv("OTLP_SERVICE_NAMESPACE", ""),
            deployment_environment=os.getenv("OTLP_DEPLOYMENT_ENVIRONMENT", ""),
            sampler_ratio=otlp_sampler_ratio,
        )

        try:
            gateway_usage_index_queue_max_pending = max(
                1,
                int(os.getenv("GATEWAY_USAGE_INDEX_QUEUE_MAX_PENDING", "256")),
            )
        except ValueError:
            gateway_usage_index_queue_max_pending = 256

        def _positive_int(name: str, fallback: int) -> int:
            try:
                return max(1, int(os.getenv(name, str(fallback))))
            except ValueError:
                return fallback

        def _positive_float(name: str, fallback: float) -> float:
            try:
                value = float(os.getenv(name, str(fallback)))
            except ValueError:
                return fallback
            return value if value > 0 else fallback

        session_embedding_batch_size = min(
            512, _positive_int("SESSION_EMBEDDING_BATCH_SIZE", 32)
        )
        # Verification resend budget. Parsed through the same forgiving
        # helper as every other int knob: a typo in a rate-limit value falls
        # back to the default instead of refusing to start the server.
        email_verification_resend_limit = _positive_int(
            "EMAIL_VERIFICATION_RESEND_LIMIT", 3
        )
        email_verification_resend_window_seconds = _positive_int(
            "EMAIL_VERIFICATION_RESEND_WINDOW", 900
        )

        session_embedding_queue_max_pending = _positive_int(
            "SESSION_EMBEDDING_QUEUE_MAX_PENDING", 128
        )
        session_embedding_max_attempts = _positive_int(
            "SESSION_EMBEDDING_MAX_ATTEMPTS", 3
        )
        session_embedding_timeout_seconds = _positive_float(
            "SESSION_EMBEDDING_TIMEOUT_SECONDS", 30.0
        )
        try:
            # Zero is a real choice here: "never cache a query vector", which
            # costs one provider call per page and leaks nothing between them.
            session_search_query_embedding_ttl_seconds = max(
                0.0,
                float(os.getenv("SESSION_SEARCH_QUERY_EMBEDDING_TTL_SECONDS", "300")),
            )
        except ValueError:
            session_search_query_embedding_ttl_seconds = 300.0
        session_search_query_embedding_cache_size = _positive_int(
            "SESSION_SEARCH_QUERY_EMBEDDING_CACHE_SIZE", 256
        )
        try:
            # A cap of exactly zero is a real choice: "priced, but spend
            # nothing", which leaves the backlog pending and degraded.
            session_embedding_daily_cap_usd = max(
                0.0, float(os.getenv("SESSION_EMBEDDING_DAILY_CAP_USD", "2.0"))
            )
        except ValueError:
            session_embedding_daily_cap_usd = 2.0

        return cls(
            app_name=os.getenv("APP_NAME", "Preloop"),
            environment=env,
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            product_team_email=os.getenv("PRODUCT_TEAM_EMAIL", ""),
            nats_url=os.getenv("NATS_URL", "nats://localhost:4222"),
            PROMPTS_FILE=prompts_file,
            registration_enabled=registration_enabled,
            bootstrap_token=bootstrap_token,
            require_email_verification=require_email_verification,
            email_verification_resend_limit=email_verification_resend_limit,
            email_verification_resend_window_seconds=(
                email_verification_resend_window_seconds
            ),
            disable_rbac=disable_rbac,
            api_key_scope_enforcement=api_key_scope_enforcement,
            database=database,
            security=security,
            server=server,
            github_app=github_app,
            google_oauth=google_oauth,
            gitlab_oauth=gitlab_oauth,
            vault_kv_v2=vault_kv_v2,
            otlp=otlp,
            model_gateway_capture_content=os.getenv(
                "MODEL_GATEWAY_CAPTURE_CONTENT", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            model_gateway_auto_index_interactions=os.getenv(
                "MODEL_GATEWAY_AUTO_INDEX_INTERACTIONS", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            desktop_views_enabled=os.getenv(
                "PRELOOP_DESKTOP_VIEWS_ENABLED", "false"
            ).lower()
            in ("true", "1", "yes"),
            desktop_view_max_seconds=max(
                60, int(os.getenv("PRELOOP_DESKTOP_VIEW_MAX_SECONDS", "3600"))
            ),
            session_search_index_enabled=os.getenv(
                "SESSION_SEARCH_INDEX_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            session_embedding_enabled=os.getenv(
                "SESSION_EMBEDDING_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            session_embedding_queue_worker_enabled=os.getenv(
                "SESSION_EMBEDDING_QUEUE_WORKER_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            session_embedding_batch_size=session_embedding_batch_size,
            session_embedding_queue_max_pending=session_embedding_queue_max_pending,
            session_embedding_daily_cap_usd=session_embedding_daily_cap_usd,
            session_embedding_max_attempts=session_embedding_max_attempts,
            session_embedding_timeout_seconds=session_embedding_timeout_seconds,
            session_search_query_embedding_ttl_seconds=(
                session_search_query_embedding_ttl_seconds
            ),
            session_search_query_embedding_cache_size=(
                session_search_query_embedding_cache_size
            ),
            session_embedding_api_key=os.getenv("SESSION_EMBEDDING_API_KEY") or None,
            session_embedding_api_key_base_urls=(
                os.getenv("SESSION_EMBEDDING_API_KEY_BASE_URLS") or ""
            ).strip(),
            session_search_backfill_enabled=os.getenv(
                "SESSION_SEARCH_BACKFILL_ENABLED", "false"
            ).lower()
            in ("true", "1", "t", "yes"),
            model_gateway_auto_index_failed_interactions=os.getenv(
                "MODEL_GATEWAY_AUTO_INDEX_FAILED_INTERACTIONS", "false"
            ).lower()
            in ("true", "1", "t", "yes"),
            model_gateway_max_preview_chars=int(
                os.getenv("MODEL_GATEWAY_MAX_PREVIEW_CHARS", "32768")
            ),
            model_gateway_activity_max_body_chars=int(
                os.getenv("MODEL_GATEWAY_ACTIVITY_MAX_BODY_CHARS", "8192")
            ),
            model_gateway_activity_max_stored_bytes=int(
                os.getenv("MODEL_GATEWAY_ACTIVITY_MAX_STORED_BYTES", "8388608")
            ),
            model_gateway_activity_truncate_keep_chars=int(
                os.getenv("MODEL_GATEWAY_ACTIVITY_TRUNCATE_KEEP_CHARS", "2048")
            ),
            gateway_activity_compaction_enabled=os.getenv(
                "GATEWAY_ACTIVITY_COMPACTION_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            flow_log_gateway_compaction_enabled=os.getenv(
                "FLOW_LOG_GATEWAY_COMPACTION_ENABLED", "false"
            ).lower()
            in ("true", "1", "t", "yes"),
            gateway_activity_body_retention_enabled=os.getenv(
                "GATEWAY_ACTIVITY_BODY_RETENTION_ENABLED", "false"
            ).lower()
            in ("true", "1", "t", "yes"),
            gateway_activity_size_backfill_enabled=os.getenv(
                "GATEWAY_ACTIVITY_SIZE_BACKFILL_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            gateway_activity_maintenance_batch_size=int(
                os.getenv("GATEWAY_ACTIVITY_MAINTENANCE_BATCH_SIZE", "200")
            ),
            gateway_activity_maintenance_max_batches=int(
                os.getenv("GATEWAY_ACTIVITY_MAINTENANCE_MAX_BATCHES", "50")
            ),
            flow_execution_max_wait_seconds=int(
                os.getenv("FLOW_EXECUTION_MAX_WAIT_SECONDS", "3600")
            ),
            approval_default_window_seconds=int(
                os.getenv("APPROVAL_DEFAULT_WINDOW_SECONDS", "86400")
            ),
            approval_timeout_auto_approve_min_seconds=int(
                os.getenv("APPROVAL_TIMEOUT_AUTO_APPROVE_MIN_SECONDS", "120")
            ),
            approval_max_window_seconds=int(
                os.getenv("APPROVAL_MAX_WINDOW_SECONDS", "2592000")
            ),
            approval_park_after_seconds=int(
                os.getenv("APPROVAL_PARK_AFTER_SECONDS", "90")
            ),
            flow_execution_max_attempts=int(
                os.getenv("FLOW_EXECUTION_MAX_ATTEMPTS", "2")
            ),
            flow_execution_retry_backoff_seconds=int(
                os.getenv("FLOW_EXECUTION_RETRY_BACKOFF_SECONDS", "15")
            ),
            agent_job_create_max_attempts=int(
                os.getenv("AGENT_JOB_CREATE_MAX_ATTEMPTS", "3")
            ),
            agent_job_create_retry_base_seconds=float(
                os.getenv("AGENT_JOB_CREATE_RETRY_BASE_SECONDS", "0.5")
            ),
            model_gateway_upstream_retry_max_attempts=int(
                os.getenv("MODEL_GATEWAY_UPSTREAM_RETRY_MAX_ATTEMPTS", "3")
            ),
            model_gateway_upstream_retry_base_seconds=float(
                os.getenv("MODEL_GATEWAY_UPSTREAM_RETRY_BASE_SECONDS", "0.2")
            ),
            model_gateway_upstream_retry_after_cap_seconds=float(
                os.getenv("MODEL_GATEWAY_UPSTREAM_RETRY_AFTER_CAP_SECONDS", "8.0")
            ),
            flow_confirmation_nudge_max_tokens=int(
                os.getenv("FLOW_CONFIRMATION_NUDGE_MAX_TOKENS", "4096")
            ),
            flow_confirmation_nudge_timeout_seconds=int(
                os.getenv("FLOW_CONFIRMATION_NUDGE_TIMEOUT_SECONDS", "300")
            ),
            flow_completion_nudge_enabled=os.getenv(
                "FLOW_COMPLETION_NUDGE_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            flow_completion_nudge_timeout_seconds=int(
                os.getenv("FLOW_COMPLETION_NUDGE_TIMEOUT_SECONDS", "300")
            ),
            flow_execution_worker_enabled=os.getenv(
                "FLOW_EXECUTION_WORKER_ENABLED", "false"
            ).lower()
            in ("true", "1", "t", "yes"),
            flow_execution_claim_stale_seconds=int(
                os.getenv("FLOW_EXECUTION_CLAIM_STALE_SECONDS", "120")
            ),
            flow_execution_reclaim_interval_seconds=int(
                os.getenv("FLOW_EXECUTION_RECLAIM_INTERVAL_SECONDS", "30")
            ),
            flow_execution_max_inflight=int(
                os.getenv("FLOW_EXECUTION_MAX_INFLIGHT", "10")
            ),
            flow_execution_max_running_per_account=int(
                os.getenv("FLOW_EXECUTION_MAX_RUNNING_PER_ACCOUNT", "5")
            ),
            flow_execution_redispatch_backoff_max_seconds=int(
                os.getenv("FLOW_EXECUTION_REDISPATCH_BACKOFF_MAX_SECONDS", "900")
            ),
            flow_delegation_max_depth=int(os.getenv("FLOW_DELEGATION_MAX_DEPTH", "2")),
            flow_delegation_max_children=int(
                os.getenv("FLOW_DELEGATION_MAX_CHILDREN", "25")
            ),
            flow_delegation_max_tree_usd=float(
                os.getenv("FLOW_DELEGATION_MAX_TREE_USD", "50.0")
            ),
            flow_delegation_default_child_usd=float(
                os.getenv("FLOW_DELEGATION_DEFAULT_CHILD_USD", "2.0")
            ),
            flow_delegation_wait_seconds=int(
                os.getenv("FLOW_DELEGATION_WAIT_SECONDS", "90")
            ),
            flow_delegation_child_wait_seconds=int(
                os.getenv("FLOW_DELEGATION_CHILD_WAIT_SECONDS", "21600")
            ),
            flow_delegation_result_max_bytes=int(
                os.getenv("FLOW_DELEGATION_RESULT_MAX_BYTES", "16384")
            ),
            stripe_secret_key=stripe_secret_key,
            stripe_webhook_secret=stripe_webhook_secret,
            billing_trial_days=int(os.getenv("BILLING_TRIAL_DAYS", "14")),
            billing_trial_requires_payment_method=os.getenv(
                "BILLING_TRIAL_REQUIRES_PAYMENT_METHOD", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            billing_trial_hosted_model_hard_cap_usd=float(
                os.getenv("BILLING_TRIAL_HOSTED_MODEL_HARD_CAP_USD", "2.0")
            ),
            billing_session_optimization_daily_cap_usd=float(
                os.getenv("BILLING_SESSION_OPTIMIZATION_DAILY_CAP_USD", "0.5")
            ),
            billing_session_title_daily_cap_usd=float(
                os.getenv("BILLING_SESSION_TITLE_DAILY_CAP_USD", "0.25")
            ),
            billing_default_extra_credit_price_per_usd=float(
                os.getenv("BILLING_DEFAULT_EXTRA_CREDIT_PRICE_PER_USD", "1.0")
            ),
            billing_prepaid_credits_enabled=os.getenv(
                "BILLING_PREPAID_CREDITS_ENABLED", "false"
            ).lower()
            in ("true", "1", "t", "yes"),
            billing_enforce_entitlements=os.getenv(
                "BILLING_ENFORCE_ENTITLEMENTS", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            billing_subscription_reconcile_hours=int(
                os.getenv("BILLING_SUBSCRIPTION_RECONCILE_HOURS", "6")
            ),
            billing_budget_notification_workers=int(
                os.getenv("BILLING_BUDGET_NOTIFICATION_WORKERS", "4")
            ),
            billing_budget_notification_queue_size=int(
                os.getenv("BILLING_BUDGET_NOTIFICATION_QUEUE_SIZE", "32")
            ),
            billing_free_hosted_model_hard_cap_usd=float(
                os.getenv("BILLING_FREE_HOSTED_MODEL_HARD_CAP_USD", "1.0")
            ),
            operator_account_ids=[
                value.strip()
                for value in os.getenv("OPERATOR_ACCOUNT_IDS", "").split(",")
                if value.strip()
            ],
            installer_audit_account_id=os.getenv("INSTALLER_AUDIT_ACCOUNT_ID", ""),
            agent_control_command_ttl_seconds=int(
                os.getenv("AGENT_CONTROL_COMMAND_TTL_SECONDS", "3600")
            ),
            agent_control_allow_query_token=os.getenv(
                "AGENT_CONTROL_ALLOW_QUERY_TOKEN", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
            gateway_hosted_reasoning_max_output_tokens=int(
                os.getenv("GATEWAY_HOSTED_REASONING_MAX_OUTPUT_TOKENS", "8192")
            ),
            billing_budget_default_estimated_output_tokens=int(
                os.getenv("BILLING_BUDGET_DEFAULT_ESTIMATED_OUTPUT_TOKENS", "1024")
            ),
            billing_budget_chars_per_token=float(
                os.getenv("BILLING_BUDGET_CHARS_PER_TOKEN", "4.0")
            ),
            gateway_usage_index_queue_max_pending=gateway_usage_index_queue_max_pending,
            session_summary_failure_threshold=_positive_int(
                "SESSION_SUMMARY_FAILURE_THRESHOLD", 5
            ),
            session_summary_timeout_seconds=_positive_float(
                "SESSION_SUMMARY_TIMEOUT_SECONDS", 20.0
            ),
            gateway_usage_index_queue_enabled=os.getenv(
                "GATEWAY_USAGE_INDEX_QUEUE_ENABLED", "true"
            ).lower()
            in ("true", "1", "t", "yes"),
        )


def get_settings() -> Settings:
    """Get application settings.

    Returns:
        Settings: Application settings.
    """
    return Settings.from_env()


# Create settings instance
settings = get_settings()

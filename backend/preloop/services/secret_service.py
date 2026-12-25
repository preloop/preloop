"""Provider-agnostic secret resolution service."""

from __future__ import annotations

from base64 import urlsafe_b64decode
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import hmac
from typing import Any, Callable, Dict, Optional, Protocol
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models.crud.provider_subscription import stage_device_hint
from preloop.models.crud.secret_reference import crud_secret_reference
from preloop.models.models.secret_reference import (
    UPSTREAM_AUTH_REJECTION_KEY,
    UPSTREAM_BILLING_REJECTION_KEY,
)
from preloop.models import models

from preloop.utils.encryption import decrypt_value, encrypt_value

AIModel = models.AIModel
SecretReference = models.SecretReference

logger = logging.getLogger(__name__)


LOCAL_ENCRYPTED_BACKEND = "local_encrypted"
VAULT_KV_V2_BACKEND = "vault_kv_v2"
OPENBAO_KV_V2_BACKEND = "openbao_kv_v2"
AI_MODEL_API_KEY_SECRET_KIND = "ai_model_api_key"
AI_MODEL_CREDENTIALS_SECRET_KIND = "ai_model_credentials"
# Provider ORGANIZATION admin keys (OpenAI Admin key / Anthropic Admin key)
# used to fetch billing/usage actuals — distinct from inference credentials.
PROVIDER_ADMIN_CREDENTIALS_SECRET_KIND = "provider_admin_credentials"
OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE = "oauth_openai_codex"
ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE = "oauth_anthropic_claude_code"
# Credential types bound to a human principal's subscription (Claude Code /
# Codex OAuth). They only authorize that principal's own interactive traffic,
# so Preloop must never auto-select them for server-side generation.
PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES = frozenset(
    {
        OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
        ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
    }
)
TERMINAL_OAUTH_REFRESH_CODES = frozenset(
    {
        "invalid_grant",
        "refresh_token_reused",
        "refresh_token_expired",
        "invalid_refresh_token",
        "revoked",
        "token_revoked",
    }
)
CLAUDE_LOCAL_RECONNECT_CODES = frozenset({"setup_token_expired"})
CLAUDE_RENEWAL_GUIDANCE_AFTER_MS = 30_000
SAFE_OAUTH_ERROR_CODES = TERMINAL_OAUTH_REFRESH_CODES | frozenset(
    {"invalid_client", "invalid_request", "invalid_scope", "unauthorized_client"}
)
# Hashes identify consumed tokens without retaining plaintext token history.
OAUTH_CONSUMED_REFRESH_HASHES = "consumed_refresh_token_hashes"
OAUTH_REFRESH_HISTORY_LIMIT = 64
OPENAI_CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
OPENAI_CODEX_TOKEN_URL = "https://auth.openai.com/oauth/token"
OPENAI_CODEX_JWT_CLAIM_PATH = "https://api.openai.com/auth"
# The gateway refreshes 10 minutes before expiry, ahead of the clients' own
# 5-minute window plus the CLI's 2-minute marker poll, so a holder that pulls
# Preloop's rotated bundle never refreshes the consumed token itself.
OPENAI_CODEX_REFRESH_SKEW_MS = 600_000
ANTHROPIC_CLAUDE_CODE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
ANTHROPIC_CLAUDE_CODE_TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
ANTHROPIC_CLAUDE_CODE_REFRESH_SKEW_MS = 600_000
# platform.claude.com sits behind Cloudflare, which rejects requests whose
# signature does not look like the real Claude Code client with HTTP 403
# "error code: 1010" (browser-signature ban) — BEFORE the OAuth handler runs.
# A bare urllib form-POST is blocked; sending a JSON body plus a Claude
# Code-style User-Agent passes. Keep this UA in sync with a plausible
# Claude Code release string.
ANTHROPIC_CLAUDE_CODE_USER_AGENT = "claude-cli/2.1.168 (external, cli)"


@dataclass
class ResolvedSecret:
    """Resolved secret value plus non-sensitive metadata."""

    value: str
    backend_type: str
    secret_reference_id: Optional[UUID] = None


@dataclass
class ResolvedModelCredentials:
    """Resolved model credentials with logical type information."""

    credential_type: str
    backend_type: str
    value: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    secret_reference_id: Optional[UUID] = None


class CredentialRefreshError(ValueError):
    """Raised when provider-managed OAuth credentials cannot be refreshed."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: Optional[int] = None,
        code: Optional[str] = None,
        copied_expiry_ms: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.code = code
        self.copied_expiry_ms = copied_expiry_ms

    def safe_summary(self) -> str:
        """Return a DB-safe summary that never embeds provider response bodies."""
        status = self.status_code if self.status_code is not None else "?"
        code = self.code or "unknown"
        return f"{self.provider} refresh failed (status={status}, code={code})"

    def recovery_message(self) -> str:
        """Explain provider re-authorization separately from transient failures."""
        prefix = "Model credentials could not be refreshed. "
        if self.claude_login_renewing:
            if (
                self.copied_expiry_ms is not None
                and int(datetime.now(timezone.utc).timestamp() * 1000)
                >= self.copied_expiry_ms + CLAUDE_RENEWAL_GUIDANCE_AFTER_MS
            ):
                return (
                    "Preloop is still waiting for the renewed Claude Code login. "
                    "Open Claude Code on the enrolled machine to renew the local login. "
                    "On macOS, if Keychain is unavailable, unlock this Mac's Keychain. "
                    'For a dedicated token, run `preloop agents reconnect "Claude Code" --setup-token`.'
                )
            return "The Claude Code subscription login is being renewed. Retrying shortly may succeed."
        if self.claude_reconnect_required:
            dedicated = " --setup-token" if self.code == "setup_token_expired" else ""
            return (
                prefix + "The subscription authorization is no longer valid. "
                f'Run `preloop agents reconnect "Claude Code"{dedicated}`.'
            )
        if self.code not in TERMINAL_OAUTH_REFRESH_CODES:
            return (
                prefix
                + "The provider refresh failed; retry later. Your enrollment is preserved."
            )
        if self.provider == "openai":
            agent, login = "Codex CLI", "codex login"
        else:
            return (
                prefix
                + "Reconnect the subscription authorization. Your enrollment is preserved."
            )
        return (
            prefix
            + "The subscription authorization is no longer valid. If the local "
            + "login is still signed in, run `preloop agents sync-credentials "
            + f'"{agent}"` first. Otherwise run `{login}`, '
            + f'then `preloop agents reconnect "{agent}" --from-local` '
            + "with an updated Preloop CLI. Your enrollment is preserved."
        )

    @property
    def claude_login_renewing(self) -> bool:
        """A copied access token is waiting for Claude Code to renew it."""
        return self.provider == "anthropic" and self.code == "missing_refresh_token"

    @property
    def claude_reconnect_required(self) -> bool:
        """Report whether this Claude subscription needs a replacement grant."""
        return self.provider == "anthropic" and (
            self.code in TERMINAL_OAUTH_REFRESH_CODES
            or self.code in CLAUDE_LOCAL_RECONNECT_CODES
        )


class SecretBackend(Protocol):
    """Interface for secret backend adapters."""

    backend_type: str

    def validate_reference(
        self,
        *,
        external_ref: Optional[str],
        meta_data: Optional[dict],
    ) -> None:
        """Validate a backend-specific reference before storing it."""

    def resolve(self, secret_ref: SecretReference) -> str:
        """Resolve the secret value from the backend."""


class LocalEncryptedSecretBackend:
    """Local encrypted secret backend stored in the database."""

    backend_type = LOCAL_ENCRYPTED_BACKEND

    def validate_reference(
        self,
        *,
        external_ref: Optional[str],
        meta_data: Optional[dict],
    ) -> None:
        if external_ref:
            raise ValueError("local_encrypted backend does not accept external_ref")

    def resolve(self, secret_ref: SecretReference) -> str:
        if not secret_ref.encrypted_value:
            return ""
        return decrypt_value(secret_ref.encrypted_value)


class VaultKVV2SecretBackend:
    """Vault/OpenBao-compatible KV v2 secret backend."""

    def __init__(self, backend_type: str = VAULT_KV_V2_BACKEND) -> None:
        self.backend_type = backend_type

    def validate_reference(
        self,
        *,
        external_ref: Optional[str],
        meta_data: Optional[dict],
    ) -> None:
        if not settings.vault_kv_v2.is_configured:
            raise ValueError(
                f"{self.backend_type} backend is not configured on this Preloop instance"
            )
        if not external_ref:
            raise ValueError(f"{self.backend_type} requires credentials_external_ref")
        field = (meta_data or {}).get("field")
        if field is not None and not isinstance(field, str):
            raise ValueError("credentials_meta_data.field must be a string")
        self._normalize_external_ref(external_ref)

    def resolve(self, secret_ref: SecretReference) -> str:
        self.validate_reference(
            external_ref=secret_ref.external_ref,
            meta_data=secret_ref.meta_data,
        )
        path = self._build_secret_path(secret_ref.external_ref or "")
        payload = self._read_secret(path, secret_ref.meta_data or {})
        data = payload.get("data", {}).get("data", {})
        field = (secret_ref.meta_data or {}).get("field", "value")
        value = data.get(field)
        if value is None:
            raise ValueError(
                f"Secret field '{field}' not found for backend {self.backend_type}"
            )
        return str(value)

    def _build_secret_path(self, external_ref: str) -> str:
        raw_ref = self._normalize_external_ref(external_ref)
        prefix = settings.vault_kv_v2.path_prefix.strip().strip("/")
        path = f"{prefix}/{raw_ref}" if prefix else raw_ref
        return f"{settings.vault_kv_v2.mount.strip('/')}/data/{path}"

    @staticmethod
    def _normalize_external_ref(external_ref: str) -> str:
        raw_ref = external_ref.strip()
        if not raw_ref:
            raise ValueError("credentials_external_ref must not be empty")
        if raw_ref != urllib_parse.unquote(raw_ref):
            raise ValueError(
                "credentials_external_ref must not contain percent-encoded characters"
            )

        normalized_parts: list[str] = []
        for part in raw_ref.split("/"):
            normalized_part = part.strip()
            if normalized_part in {"", ".", ".."}:
                raise ValueError(
                    "credentials_external_ref must be a relative secret path "
                    "without empty or traversal segments"
                )
            if "\\" in normalized_part:
                raise ValueError(
                    "credentials_external_ref must use forward slashes only"
                )
            if any(ord(char) < 32 for char in normalized_part):
                raise ValueError(
                    "credentials_external_ref must not contain control characters"
                )
            normalized_parts.append(normalized_part)

        return "/".join(normalized_parts)

    def _read_secret(self, path: str, meta_data: dict) -> dict:
        base_url = settings.vault_kv_v2.url.rstrip("/")
        params = {}
        if meta_data.get("version") is not None:
            params["version"] = str(meta_data["version"])
        query = f"?{urllib_parse.urlencode(params)}" if params else ""
        url = f"{base_url}/v1/{path}{query}"
        req = urllib_request.Request(
            url,
            headers=self._build_headers(),
            method="GET",
        )
        ssl_context = None
        if not settings.vault_kv_v2.verify_tls:
            import ssl

            ssl_context = ssl._create_unverified_context()
        elif settings.vault_kv_v2.ca_cert_path:
            import ssl

            ssl_context = ssl.create_default_context(
                cafile=settings.vault_kv_v2.ca_cert_path
            )

        try:
            with urllib_request.urlopen(
                req,
                timeout=settings.vault_kv_v2.timeout_seconds,
                context=ssl_context,
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            raise ValueError(
                f"{self.backend_type} secret lookup failed with status {exc.code}"
            ) from exc
        except urllib_error.URLError as exc:
            raise ValueError(
                f"{self.backend_type} secret lookup failed: {exc.reason}"
            ) from exc

    def _build_headers(self) -> dict[str, str]:
        headers = {"X-Vault-Token": settings.vault_kv_v2.token}
        if settings.vault_kv_v2.namespace:
            headers["X-Vault-Namespace"] = settings.vault_kv_v2.namespace
        return headers


class SecretService:
    """Secret storage and resolution service."""

    def __init__(self, *, claude_token_url: str | None = None) -> None:
        self._claude_token_url = claude_token_url
        self._backends: dict[str, SecretBackend] = {
            LOCAL_ENCRYPTED_BACKEND: LocalEncryptedSecretBackend(),
        }
        if settings.vault_kv_v2.is_configured:
            self._backends[VAULT_KV_V2_BACKEND] = VaultKVV2SecretBackend(
                VAULT_KV_V2_BACKEND
            )
            self._backends[OPENBAO_KV_V2_BACKEND] = VaultKVV2SecretBackend(
                OPENBAO_KV_V2_BACKEND
            )

    def create_local_secret_reference(
        self,
        db: Session,
        *,
        account_id: Optional[UUID],
        name: str,
        secret_kind: str,
        secret_value: str,
        existing_secret_id: Optional[UUID] = None,
        meta_data: Optional[dict] = None,
        preserve_healthy_oauth: bool = False,
        identity_hint: dict[str, str] | None = None,
    ) -> SecretReference:
        """Create or update a locally encrypted secret reference."""
        if (payload := self._copied_claude_payload(secret_value)) is not None:
            payload.pop("refresh", None)
            secret_value = json.dumps(payload)
        encrypted_value = encrypt_value(secret_value)
        now = datetime.now(timezone.utc)

        if existing_secret_id:
            secret_ref = crud_secret_reference.get_for_update(
                db, secret_id=existing_secret_id, account_id=account_id
            )
            if secret_ref:
                if secret_ref.subscription_return_started is True:
                    raise ValueError("Subscription login is being handed back")
                if preserve_healthy_oauth and not self.oauth_repair_required(
                    secret_ref
                ):
                    return secret_ref
                history = self._validate_oauth_replacement(secret_ref, secret_value)
                if self._older_healthy_oauth_import(secret_ref, secret_value):
                    if payload is not None:
                        self._drop_legacy_claude_refresh_at_equal_expiry(
                            db, secret_ref, payload, now
                        )
                    return secret_ref
                standing_rejection = self._rejection_of_same_login(
                    secret_ref, secret_value
                )
                secret_ref.name = name
                secret_ref.backend_type = LOCAL_ENCRYPTED_BACKEND
                secret_ref.secret_kind = secret_kind
                secret_ref.encrypted_value = encrypted_value
                secret_ref.status = "active"
                secret_ref.last_verified_at = now
                self._mark_rotated(secret_ref, now)
                secret_ref.meta_data = {**(meta_data or {}), **standing_rejection}
                if history:
                    secret_ref.meta_data = {
                        **secret_ref.meta_data,
                        OAUTH_CONSUMED_REFRESH_HASHES: history,
                    }
                db.add(secret_ref)
                if identity_hint:
                    stage_device_hint(db, secret_ref, identity_hint)
                db.commit()
                db.refresh(secret_ref)
                return secret_ref
            if preserve_healthy_oauth:
                raise ValueError(
                    "Shared subscription credential could not be locked for repair"
                )

        secret_ref = crud_secret_reference.create(
            db,
            commit=not identity_hint,
            obj_in={
                "account_id": account_id,
                "name": name,
                "backend_type": LOCAL_ENCRYPTED_BACKEND,
                "secret_kind": secret_kind,
                "encrypted_value": encrypted_value,
                "status": "active",
                "last_verified_at": now,
                "meta_data": meta_data or {},
                "created_at": now,
                "updated_at": now,
            },
        )
        if identity_hint:
            stage_device_hint(db, secret_ref, identity_hint)
            db.commit()
            db.refresh(secret_ref)
        return secret_ref

    @staticmethod
    def _copied_claude_payload(value: str) -> Optional[Dict[str, Any]]:
        """Identify a native Claude login whose refresh stays on the client."""
        try:
            payload = json.loads(value)
        except (ValueError, TypeError):
            return None
        if (
            isinstance(payload, dict)
            and payload.get("type") == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
            and payload.get("refresh_owner") != "gateway"
            and payload.get("setup_token") is not True
        ):
            return payload
        return None

    @staticmethod
    def _rejection_of_same_login(
        secret_ref: SecretReference, value: str
    ) -> Dict[str, Any]:
        """Keep a rejection when a sync uploads the refused login again.

        Claude Code's hook uploads the local login whenever it runs. Dropping
        the rejection each time would announce one expired login repeatedly.
        """
        rejection = (secret_ref.meta_data or {}).get(UPSTREAM_AUTH_REJECTION_KEY)
        if not isinstance(rejection, dict) or not secret_ref.encrypted_value:
            return {}
        try:
            stored = json.loads(decrypt_value(secret_ref.encrypted_value))
            incoming = json.loads(value)
        except (ValueError, TypeError):
            return {}
        if (
            isinstance(stored, dict)
            and isinstance(incoming, dict)
            and stored.get("access")
            and stored.get("access") == incoming.get("access")
        ):
            return {UPSTREAM_AUTH_REJECTION_KEY: rejection}
        return {}

    @staticmethod
    def _older_healthy_oauth_import(secret_ref: SecretReference, value: str) -> bool:
        """Keep a healthy stored grant ahead of an older local reconnect or sync."""
        if not secret_ref.encrypted_value:
            return False
        try:
            current_value = decrypt_value(secret_ref.encrypted_value)
            if (
                stored := SecretService._copied_claude_payload(current_value)
            ) is not None:
                incoming_copy = SecretService._copied_claude_payload(value)
                if incoming_copy is None:
                    return False
                stored_expiry = (
                    SecretService._coerce_epoch_millis(stored.get("expires")) or 0
                )
                incoming_expiry = (
                    SecretService._coerce_epoch_millis(incoming_copy.get("expires"))
                    or 0
                )
                return incoming_expiry < stored_expiry or (
                    0 < incoming_expiry == stored_expiry
                    and stored.get("access") != incoming_copy.get("access")
                )
            incoming = json.loads(value)
            current = json.loads(current_value)
            return (
                secret_ref.status == "active"
                and isinstance(incoming, dict)
                and isinstance(current, dict)
                and incoming.get("type") in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
                and incoming.get("type") == current.get("type")
                and bool(current.get("refresh"))
                and int(incoming.get("expires") or 0)
                <= int(current.get("expires") or 0)
            )
        except (ValueError, TypeError):
            return False

    def _drop_legacy_claude_refresh_at_equal_expiry(
        self,
        db: Session,
        secret_ref: SecretReference,
        incoming: Dict[str, Any],
        now: datetime,
    ) -> None:
        """Keep the stored access token and discard its legacy refresh grant."""
        stored = self._copied_claude_payload(
            decrypt_value(secret_ref.encrypted_value or "")
        )
        if (
            stored is None
            or not stored.get("refresh")
            or self._coerce_epoch_millis(stored.get("expires"))
            != self._coerce_epoch_millis(incoming.get("expires"))
        ):
            return
        stored.pop("refresh")
        crud_secret_reference.update(
            db,
            db_obj=secret_ref,
            obj_in={
                "encrypted_value": encrypt_value(json.dumps(stored)),
                "version": (secret_ref.version or 1) + 1,
                "rotated_at": now,
            },
        )

    @staticmethod
    def oauth_repair_required(secret_ref: SecretReference) -> bool:
        """Identify a subscription lineage the provider has permanently rejected."""
        metadata = secret_ref.meta_data or {}
        return secret_ref.status == "revoked" or (
            secret_ref.status == "error"
            and metadata.get("last_refresh_code")
            in TERMINAL_OAUTH_REFRESH_CODES | CLAUDE_LOCAL_RECONNECT_CODES
        )

    @staticmethod
    def subscription_repair_message(credential_type: str) -> str:
        """Give older clients an actionable repair without requiring an upgrade."""
        agent = (
            "Claude Code"
            if credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
            else "Codex CLI"
        )
        return (
            "The shared subscription credential is no longer valid. "
            f'Run `preloop agents reconnect "{agent}" --from-local` '
            "from a working local login, then retry onboarding. "
            "The existing enrollment is preserved."
        )

    @staticmethod
    def _consumed_refresh_hashes(secret_ref: SecretReference) -> list[str]:
        """Read the bounded history of provider-consumed refresh tokens."""
        metadata = secret_ref.meta_data or {}
        history = metadata.get(OAUTH_CONSUMED_REFRESH_HASHES, [])
        return (
            [value for value in history if isinstance(value, str)][
                -OAUTH_REFRESH_HISTORY_LIMIT:
            ]
            if isinstance(history, list)
            else []
        )

    @staticmethod
    def _refresh_token_fingerprint(refresh_token: str) -> str:
        """Fingerprint a provider token without exposing an unkeyed verifier."""
        return hmac.digest(
            (settings.security.encryption_key or settings.security.secret_key).encode(),
            b"preloop/oauth-refresh/v1/" + refresh_token.encode(),
            "sha256",
        ).hex()

    def _validate_oauth_replacement(
        self, secret_ref: SecretReference, secret_value: str
    ) -> list[str]:
        """Reject a previously consumed local token under the credential row lock."""
        try:
            incoming = json.loads(secret_value)
        except (ValueError, TypeError):
            return []
        if (
            not isinstance(incoming, dict)
            or incoming.get("type") not in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
        ):
            return []
        history = self._consumed_refresh_hashes(secret_ref)
        refresh = str(incoming.get("refresh") or "").strip()
        if secret_ref.encrypted_value:
            try:
                stored = json.loads(decrypt_value(secret_ref.encrypted_value))
            except (TypeError, ValueError):
                stored = {}
            if (
                isinstance(stored, dict)
                and stored.get("refresh_owner") == "gateway"
                and incoming.get("refresh_owner") != "gateway"
            ):
                raise ValueError(
                    "Hand back the dedicated gateway login before replacing it with a local login"
                )
        # Existing installations have no token history yet. A terminal failure
        # still proves that the currently stored refresh token cannot be reused.
        if self.oauth_repair_required(secret_ref) and secret_ref.encrypted_value:
            try:
                current = json.loads(decrypt_value(secret_ref.encrypted_value))
            except (TypeError, ValueError):
                current = None
            if isinstance(current, dict):
                failed_refresh = str(current.get("refresh") or "").strip()
                if failed_refresh:
                    failed_hash = self._refresh_token_fingerprint(failed_refresh)
                    if failed_hash not in history:
                        history.append(failed_hash)
        if refresh and self._refresh_token_fingerprint(refresh) in history:
            raise ValueError(
                "This subscription refresh token has already been consumed or revoked. "
                "Sign in again and run preloop agents reconnect with --from-local; "
                "the existing enrollment is preserved."
            )
        return history[-OAUTH_REFRESH_HISTORY_LIMIT:]

    def _record_consumed_refresh(
        self, secret_ref: SecretReference, old_refresh: str, new_refresh: str
    ) -> None:
        """Remember rotation so later imports cannot roll back the live grant."""
        if not old_refresh or old_refresh == new_refresh:
            return
        history = self._consumed_refresh_hashes(secret_ref)
        fingerprint = self._refresh_token_fingerprint(old_refresh)
        if fingerprint not in history:
            history.append(fingerprint)
        secret_ref.meta_data = {
            **(secret_ref.meta_data or {}),
            OAUTH_CONSUMED_REFRESH_HASHES: history[-OAUTH_REFRESH_HISTORY_LIMIT:],
        }

    @staticmethod
    def _clear_refresh_failure_metadata(secret_ref: SecretReference) -> None:
        """A successful refresh must not keep displaying an old failure."""
        failure_keys = {
            "last_refresh_error",
            "last_refresh_status_code",
            "last_refresh_code",
            "last_refresh_failed_at",
        }
        secret_ref.meta_data = {
            key: value
            for key, value in (secret_ref.meta_data or {}).items()
            if key not in failure_keys
        }

    @staticmethod
    def _raise_terminal_refresh_error(
        secret_ref: SecretReference, provider: str
    ) -> None:
        """Do not repeatedly submit a grant the provider already rejected."""
        metadata = secret_ref.meta_data or {}
        code = metadata.get("last_refresh_code")
        if SecretService.oauth_repair_required(secret_ref):
            raise CredentialRefreshError(
                "Subscription authorization must be reconnected",
                provider=provider,
                status_code=metadata.get("last_refresh_status_code"),
                code=code or "revoked",
            )

    def create_external_secret_reference(
        self,
        db: Session,
        *,
        account_id: Optional[UUID],
        name: str,
        secret_kind: str,
        backend_type: str,
        external_ref: str,
        meta_data: Optional[dict] = None,
        existing_secret_id: Optional[UUID] = None,
    ) -> SecretReference:
        """Create or update a secret reference backed by an external secret store."""
        backend = self._backends.get(backend_type)
        if not backend:
            raise ValueError(f"Unsupported secret backend: {backend_type}")
        backend.validate_reference(external_ref=external_ref, meta_data=meta_data)
        now = datetime.now(timezone.utc)

        if existing_secret_id:
            secret_ref = crud_secret_reference.get_for_update(
                db, secret_id=existing_secret_id, account_id=account_id
            )
            if secret_ref:
                if secret_ref.subscription_return_started is True:
                    raise ValueError("Subscription login is being handed back")
                secret_ref.name = name
                secret_ref.backend_type = backend_type
                secret_ref.secret_kind = secret_kind
                secret_ref.encrypted_value = None
                secret_ref.external_ref = external_ref
                secret_ref.status = "active"
                secret_ref.last_verified_at = now
                self._mark_rotated(secret_ref, now)
                secret_ref.meta_data = meta_data or {}
                db.add(secret_ref)
                db.commit()
                db.refresh(secret_ref)
                return secret_ref

        return crud_secret_reference.create(
            db,
            obj_in={
                "account_id": account_id,
                "name": name,
                "backend_type": backend_type,
                "secret_kind": secret_kind,
                "encrypted_value": None,
                "external_ref": external_ref,
                "status": "active",
                "last_verified_at": now,
                "meta_data": meta_data or {},
                "created_at": now,
                "updated_at": now,
            },
        )

    @staticmethod
    def _mark_rotated(secret_ref: SecretReference, now: datetime) -> None:
        """Record that the stored material or reference was replaced.

        A provider rejection recorded for the previous material says nothing
        about the new one, so it is dropped here.
        """
        secret_ref.version = (secret_ref.version or 1) + 1
        secret_ref.rotated_at = now
        if isinstance(secret_ref.meta_data, dict) and (
            set(secret_ref.meta_data)
            & {UPSTREAM_AUTH_REJECTION_KEY, UPSTREAM_BILLING_REJECTION_KEY}
        ):
            secret_ref.meta_data = {
                key: value
                for key, value in secret_ref.meta_data.items()
                if key
                not in {UPSTREAM_AUTH_REJECTION_KEY, UPSTREAM_BILLING_REJECTION_KEY}
            }

    def rotate_secret_reference(
        self,
        db: Session,
        *,
        secret_id: UUID,
        account_id: Optional[UUID],
        secret_value: Optional[str] = None,
        external_ref: Optional[str] = None,
    ) -> SecretReference:
        """Replace a secret's material in place and bump its rotation metadata.

        Every model that shares the reference picks up the new material on its
        next just-in-time resolution. The new material is verified before the
        write: a local value must round-trip through the configured encryption
        key, and an external reference must validate and resolve through its
        backend. On any failure nothing is written, so the previous material
        and version stay in force.

        Args:
            db: Database session; committed on success.
            secret_id: The secret reference to rotate.
            account_id: Owning account; other accounts' secrets are not found.
            secret_value: New plaintext for a ``local_encrypted`` API key.
            external_ref: New path for an external (Vault/OpenBao) reference.

        Returns:
            The rotated secret reference.

        Raises:
            LookupError: If the secret does not exist for this account.
            ValueError: If the input does not fit the secret's backend or kind,
                or verification of the new material fails.
        """
        secret_ref = crud_secret_reference.get_for_update(
            db, secret_id=secret_id, account_id=account_id
        )
        if secret_ref is None:
            raise LookupError("Credential secret not found")
        try:
            if secret_ref.secret_kind != "ai_model_api_key":
                raise ValueError(
                    "Only API-key credentials can be rotated here; "
                    "update structured or subscription credentials instead"
                )
            if secret_ref.backend_type == LOCAL_ENCRYPTED_BACKEND:
                if external_ref or not secret_value:
                    raise ValueError("A new api_key is required for this credential")
                encrypted_value = encrypt_value(secret_value)
                if decrypt_value(encrypted_value) != secret_value:
                    raise ValueError("Credential encryption verification failed")
                secret_ref.encrypted_value = encrypted_value
            else:
                backend = self._backends.get(secret_ref.backend_type)
                if backend is None:
                    raise ValueError(
                        f"Unsupported secret backend: {secret_ref.backend_type}"
                    )
                if secret_value or not external_ref:
                    raise ValueError(
                        "A new external_ref is required for an external credential"
                    )
                meta_data = dict(secret_ref.meta_data or {})
                backend.validate_reference(
                    external_ref=external_ref, meta_data=meta_data
                )
                previous_ref = secret_ref.external_ref
                secret_ref.external_ref = external_ref
                try:
                    if not backend.resolve(secret_ref):
                        raise ValueError("External credential resolved empty")
                except Exception as exc:
                    secret_ref.external_ref = previous_ref
                    raise ValueError(
                        "External credential reference could not be resolved"
                    ) from exc
        except Exception:
            db.rollback()
            raise
        now = datetime.now(timezone.utc)
        secret_ref.status = "active"
        secret_ref.last_verified_at = now
        self._mark_rotated(secret_ref, now)
        db.add(secret_ref)
        db.commit()
        db.refresh(secret_ref)
        return secret_ref

    def resolve_secret_reference(self, secret_ref: SecretReference) -> ResolvedSecret:
        """Resolve a secret from its backend."""
        backend = self._backends.get(secret_ref.backend_type)
        if not backend:
            raise ValueError(f"Unsupported secret backend: {secret_ref.backend_type}")

        value = backend.resolve(secret_ref)
        return ResolvedSecret(
            value=value,
            backend_type=secret_ref.backend_type,
            secret_reference_id=secret_ref.id,
        )

    def resolve_ai_model_credentials(
        self,
        ai_model: AIModel,
        *,
        db: Optional[Session] = None,
        allow_refresh: bool = False,
        rejected_access: Optional[str] = None,
    ) -> Optional[ResolvedModelCredentials]:
        """Resolve typed credentials for an AI model."""
        if ai_model.credentials_secret:
            if ai_model.credentials_secret.subscription_return_started is True:
                return None
            resolved = self.resolve_secret_reference(ai_model.credentials_secret)
            secret_kind = (
                (ai_model.credentials_secret.secret_kind or "").strip().lower()
            )
            if secret_kind == AI_MODEL_CREDENTIALS_SECRET_KIND:
                return self._resolve_structured_ai_model_credentials(
                    ai_model,
                    resolved,
                    db=db,
                    allow_refresh=allow_refresh,
                    rejected_access=rejected_access,
                )
            return ResolvedModelCredentials(
                credential_type="api_key",
                backend_type=resolved.backend_type,
                value=resolved.value,
                secret_reference_id=resolved.secret_reference_id,
            )

        return None

    def resolve_ai_model_api_key(self, ai_model: AIModel) -> Optional[ResolvedSecret]:
        """Resolve the API key for an AI model."""
        resolved_credentials = self.resolve_ai_model_credentials(ai_model)
        if (
            not resolved_credentials
            or resolved_credentials.credential_type != "api_key"
        ):
            return None
        return ResolvedSecret(
            value=resolved_credentials.value or "",
            backend_type=resolved_credentials.backend_type,
            secret_reference_id=resolved_credentials.secret_reference_id,
        )

    def _resolve_structured_ai_model_credentials(
        self,
        ai_model: AIModel,
        resolved_secret: ResolvedSecret,
        *,
        db: Optional[Session] = None,
        allow_refresh: bool = False,
        rejected_access: Optional[str] = None,
    ) -> Optional[ResolvedModelCredentials]:
        try:
            payload = json.loads(resolved_secret.value or "")
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("AI model credential payload is not valid JSON") from exc

        if not isinstance(payload, dict):
            raise ValueError("AI model credential payload must be a JSON object")

        credential_type = str(payload.get("type") or "").strip()
        if not credential_type:
            raise ValueError("AI model credential payload is missing type")

        if (
            credential_type == OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
            and allow_refresh
            and self._openai_codex_refresh_required(payload, rejected_access)
        ):
            if db is None:
                raise CredentialRefreshError(
                    "Subscription refresh requires a database lock", provider="openai"
                )
            payload = self._refresh_openai_codex_ai_model_credentials(
                ai_model,
                payload,
                db=db,
                rejected_access=rejected_access,
            )

        if (
            credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
            and allow_refresh
            and self._anthropic_claude_code_refresh_required(payload)
        ):
            if db is None:
                raise CredentialRefreshError(
                    "Subscription refresh requires a database lock",
                    provider="anthropic",
                )
            from preloop.models.crud import crud_ai_model

            with crud_secret_reference.refresh_session(db) as refresh_db:
                current = crud_ai_model.get(refresh_db, id=ai_model.id)
                if current is None or current.credentials_secret is None:
                    return None
                if (
                    current.credentials_secret_id != resolved_secret.secret_reference_id
                    or current.credential_type != credential_type
                ):
                    return self.resolve_ai_model_credentials(current)
                payload = self._refresh_anthropic_claude_code_ai_model_credentials(
                    current, payload, db=refresh_db
                )

        if credential_type == "api_key":
            api_key = str(payload.get("api_key") or payload.get("value") or "").strip()
            return ResolvedModelCredentials(
                credential_type=credential_type,
                backend_type=resolved_secret.backend_type,
                value=api_key or None,
                payload=payload,
                secret_reference_id=resolved_secret.secret_reference_id,
            )

        if credential_type == OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE:
            access_token = str(payload.get("access") or "").strip()
            return ResolvedModelCredentials(
                credential_type=credential_type,
                backend_type=resolved_secret.backend_type,
                value=access_token or None,
                payload=payload,
                secret_reference_id=resolved_secret.secret_reference_id,
            )

        if credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE:
            access_token = str(payload.get("access") or "").strip()
            return ResolvedModelCredentials(
                credential_type=credential_type,
                backend_type=resolved_secret.backend_type,
                value=access_token or None,
                payload=payload,
                secret_reference_id=resolved_secret.secret_reference_id,
            )

        return ResolvedModelCredentials(
            credential_type=credential_type,
            backend_type=resolved_secret.backend_type,
            payload=payload,
            secret_reference_id=resolved_secret.secret_reference_id,
        )

    def _openai_codex_refresh_required(
        self, payload: Dict[str, Any], rejected_access: Optional[str] = None
    ) -> bool:
        if (
            rejected_access
            and rejected_access == str(payload.get("access") or "").strip()
        ):
            return True
        expires_raw = payload.get("expires")
        expires_ms = self._coerce_epoch_millis(expires_raw)
        if expires_ms is None:
            return False
        return (
            expires_ms
            <= int(datetime.now(timezone.utc).timestamp() * 1000)
            + OPENAI_CODEX_REFRESH_SKEW_MS
        )

    def _anthropic_claude_code_refresh_required(
        self, payload: Dict[str, Any], *, proactive: bool = False
    ) -> bool:
        expires_raw = payload.get("expires")
        expires_ms = self._coerce_epoch_millis(expires_raw)
        if expires_ms is None:
            return False
        skew = (
            ANTHROPIC_CLAUDE_CODE_REFRESH_SKEW_MS
            if proactive or payload.get("refresh_owner") == "gateway"
            else 0
        )
        return expires_ms <= int(datetime.now(timezone.utc).timestamp() * 1000) + skew

    def _lock_and_reload_oauth_payload(
        self,
        db: Session,
        secret_ref: SecretReference,
        *,
        refresh_required: Callable[[Dict[str, Any]], bool],
        provider: str = "openai",
    ) -> Dict[str, Any]:
        """Serialize OAuth refreshes on the secret row across workers.

        Provider refresh tokens are single-use: two gateway workers refreshing
        concurrently burn the same token, and the provider's reuse detection
        can invalidate the whole grant. Lock the row (released on the commit
        that persists the rotated bundle), then re-read — if another worker
        already rotated the bundle while we waited, callers must use its
        result instead of refreshing again.
        """

        def inspect(locked: Optional[SecretReference]) -> tuple[Dict[str, Any], bool]:
            if locked is None or locked.subscription_return_started is True:
                raise CredentialRefreshError(
                    "Subscription login unavailable", provider="subscription"
                )
            try:
                payload = json.loads(decrypt_value(locked.encrypted_value or ""))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid stored subscription")
            except (TypeError, ValueError):
                raise CredentialRefreshError(
                    "Subscription login unavailable", provider="subscription"
                ) from None
            due = refresh_required(payload)
            copied_claude = (
                provider == "anthropic"
                and payload.get("refresh_owner") != "gateway"
                and payload.get("setup_token") is not True
            )
            if due and not copied_claude:
                self._raise_terminal_refresh_error(locked, provider)
            needs_refresh = (
                due
                and not copied_claude
                and (
                    bool(str(payload.get("refresh") or "").strip())
                    or payload.get("setup_token") is True
                )
            )
            return payload, needs_refresh

        return crud_secret_reference.inspect_for_refresh(
            db, secret_id=secret_ref.id, inspect=inspect
        )

    def _refresh_openai_codex_ai_model_credentials(
        self,
        ai_model: AIModel,
        payload: Dict[str, Any],
        *,
        db: Optional[Session] = None,
        rejected_access: Optional[str] = None,
    ) -> Dict[str, Any]:
        # Check the rejected token again under lock. A concurrent request
        # may already have rotated this single-use grant.
        def refresh_required(current: Dict[str, Any]) -> bool:
            return self._openai_codex_refresh_required(current, rejected_access)

        if (
            db is not None
            and ai_model.credentials_secret is not None
            and ai_model.credentials_secret.backend_type == LOCAL_ENCRYPTED_BACKEND
        ):
            payload = self._lock_and_reload_oauth_payload(
                db,
                ai_model.credentials_secret,
                refresh_required=refresh_required,
            )
            if not refresh_required(payload):
                return payload

            self._raise_terminal_refresh_error(ai_model.credentials_secret, "openai")

        refresh_token = str(payload.get("refresh") or "").strip()
        if not refresh_token:
            return payload

        try:
            refreshed = self._refresh_openai_codex_token(refresh_token)
        except CredentialRefreshError as exc:
            if (
                db is not None
                and ai_model.credentials_secret is not None
                and ai_model.credentials_secret.backend_type == LOCAL_ENCRYPTED_BACKEND
            ):
                ai_model.credentials_secret.status = "error"
                ai_model.credentials_secret.meta_data = {
                    **(
                        ai_model.credentials_secret.meta_data
                        if isinstance(ai_model.credentials_secret.meta_data, dict)
                        else {}
                    ),
                    "credential_type": OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
                    "last_refresh_error": exc.safe_summary(),
                    "last_refresh_status_code": exc.status_code,
                    "last_refresh_code": exc.code,
                    "last_refresh_failed_at": datetime.now(timezone.utc).isoformat(),
                }
                db.add(ai_model.credentials_secret)
                db.commit()
            raise

        account_id = refreshed.get("account_id") or payload.get("account_id")
        next_payload = {
            "type": OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
            "access": refreshed["access"],
            "refresh": refreshed["refresh"],
            "expires": refreshed["expires"],
        }
        if account_id:
            next_payload["account_id"] = account_id

        if (
            db is not None
            and ai_model.credentials_secret is not None
            and ai_model.credentials_secret.backend_type == LOCAL_ENCRYPTED_BACKEND
        ):
            self._record_consumed_refresh(
                ai_model.credentials_secret, refresh_token, refreshed["refresh"]
            )
            ai_model.credentials_secret.encrypted_value = encrypt_value(
                json.dumps(next_payload)
            )
            now = datetime.now(timezone.utc)
            self._mark_rotated(ai_model.credentials_secret, now)
            ai_model.credentials_secret.last_verified_at = now
            ai_model.credentials_secret.meta_data = {
                **(
                    ai_model.credentials_secret.meta_data
                    if isinstance(ai_model.credentials_secret.meta_data, dict)
                    else {}
                ),
                "credential_type": OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
            }
            ai_model.credentials_secret.status = "active"
            self._clear_refresh_failure_metadata(ai_model.credentials_secret)
            crud_secret_reference.record_subscription_event(
                db, secret=ai_model.credentials_secret, action="refreshed"
            )
            db.add(ai_model.credentials_secret)
            db.commit()
            db.refresh(ai_model.credentials_secret)

        return next_payload

    def _refresh_anthropic_claude_code_ai_model_credentials(
        self,
        ai_model: AIModel,
        payload: Dict[str, Any],
        *,
        db: Optional[Session] = None,
        proactive: bool = False,
    ) -> Dict[str, Any]:
        secret = ai_model.credentials_secret
        if (
            db is None
            or secret is None
            or secret.backend_type != LOCAL_ENCRYPTED_BACKEND
        ):
            raise CredentialRefreshError(
                "Claude subscription refresh requires a stored credential lock",
                provider="anthropic",
            )
        payload = self._lock_and_reload_oauth_payload(
            db,
            secret,
            provider="anthropic",
            refresh_required=lambda current: (
                self._anthropic_claude_code_refresh_required(
                    current, proactive=proactive
                )
            ),
        )
        if not self._anthropic_claude_code_refresh_required(
            payload, proactive=proactive
        ):
            return payload
        if (
            payload.get("refresh_owner") != "gateway"
            and payload.get("setup_token") is not True
        ):
            if self._anthropic_claude_code_refresh_required(payload):
                raise CredentialRefreshError(
                    "Waiting for Claude Code to renew the stored login",
                    provider="anthropic",
                    code="missing_refresh_token",
                    copied_expiry_ms=self._coerce_epoch_millis(payload.get("expires")),
                )
            return payload
        self._raise_terminal_refresh_error(secret, "anthropic")

        refresh_token = str(payload.get("refresh") or "").strip()
        try:
            if refresh_token:
                refreshed = self._refresh_anthropic_claude_code_token(refresh_token)
            elif payload.get("setup_token") is True:
                raise CredentialRefreshError(
                    "Stored dedicated subscription token has expired",
                    provider="anthropic",
                    code="setup_token_expired",
                )
            else:
                return payload
        except CredentialRefreshError as exc:
            failure = {
                "last_refresh_error": exc.safe_summary(),
                "last_refresh_status_code": exc.status_code,
                "last_refresh_code": exc.code,
                "last_refresh_failed_at": datetime.now(timezone.utc).isoformat(),
            }
            crud_secret_reference.record_subscription_event(
                db, secret=secret, action="refresh_failed", failure=failure
            )
            crud_secret_reference.update(
                db,
                db_obj=secret,
                obj_in={
                    "status": "error",
                    "meta_data": {
                        **(secret.meta_data or {}),
                        "credential_type": ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
                        **failure,
                    },
                },
            )
            raise

        next_payload = {
            **payload,
            "type": ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
            "access": refreshed["access"],
            "refresh": refreshed["refresh"],
            "expires": refreshed["expires"],
        }
        now = datetime.now(timezone.utc)
        self._record_consumed_refresh(secret, refresh_token, refreshed["refresh"])
        self._mark_rotated(secret, now)
        self._clear_refresh_failure_metadata(secret)
        secret.status = "active"
        crud_secret_reference.record_subscription_event(
            db, secret=secret, action="refreshed"
        )
        crud_secret_reference.update(
            db,
            db_obj=secret,
            obj_in={
                "encrypted_value": encrypt_value(json.dumps(next_payload)),
                "last_verified_at": now,
                "meta_data": {
                    **secret.meta_data,
                    "credential_type": ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
                },
            },
        )

        return next_payload

    def _refresh_anthropic_claude_code_token(
        self, refresh_token: str
    ) -> Dict[str, Any]:
        # Match the real Claude Code client: JSON body + a Claude Code
        # User-Agent. A form-encoded POST without a User-Agent is blocked by
        # Cloudflare with HTTP 403 "error code: 1010" before reaching the
        # OAuth handler (see ANTHROPIC_CLAUDE_CODE_USER_AGENT).
        body = json.dumps(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": ANTHROPIC_CLAUDE_CODE_CLIENT_ID,
            }
        ).encode("utf-8")
        req = urllib_request.Request(
            self._claude_token_url or ANTHROPIC_CLAUDE_CODE_TOKEN_URL,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "anthropic-beta": "oauth-2025-04-20",
                "User-Agent": ANTHROPIC_CLAUDE_CODE_USER_AGENT,
            },
            method="POST",
        )
        try:
            with urllib_request.urlopen(req, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")
            code = self._extract_oauth_error_code(
                detail, allowed=SAFE_OAUTH_ERROR_CODES
            )
            logger.warning("Anthropic OAuth refresh failed: status=%s", exc.code)
            raise CredentialRefreshError(
                f"Anthropic Claude Code OAuth token refresh failed with status "
                f"{exc.code}",
                provider="anthropic",
                status_code=exc.code,
                code=code,
            ) from exc
        except (urllib_error.URLError, TimeoutError) as exc:
            raise CredentialRefreshError(
                "Anthropic Claude Code OAuth token refresh could not reach the provider",
                provider="anthropic",
            ) from exc
        except (UnicodeError, ValueError):
            payload = None

        if not isinstance(payload, dict):
            raise CredentialRefreshError(
                "Anthropic Claude Code OAuth token refresh returned invalid JSON",
                provider="anthropic",
            )
        access = str(payload.get("access_token") or "").strip()
        refresh = str(payload.get("refresh_token") or refresh_token).strip()
        expires_in = payload.get("expires_in")
        if not access or not refresh or not isinstance(expires_in, (int, float)):
            raise CredentialRefreshError(
                "Anthropic Claude Code OAuth token refresh response missing fields",
                provider="anthropic",
            )
        return {
            "access": access,
            "refresh": refresh,
            "expires": int(datetime.now(timezone.utc).timestamp() * 1000)
            + int(expires_in * 1000),
        }

    @staticmethod
    def _extract_oauth_error_code(
        detail: str, *, allowed: frozenset[str] = TERMINAL_OAUTH_REFRESH_CODES
    ) -> Optional[str]:
        try:
            payload = json.loads(detail)
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            # OpenAI nests the machine-readable code inside an ``error``
            # object (e.g. {"error": {"code": "refresh_token_reused", ...}}).
            nested = payload.get("error")
            if isinstance(nested, dict):
                payload = nested
            for key in ("code", "error_code", "error"):
                value = payload.get(key)
                if isinstance(value, str) and value in allowed:
                    return value
        return None

    def _refresh_openai_codex_token(self, refresh_token: str) -> Dict[str, Any]:
        body = urllib_parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": OPENAI_CODEX_CLIENT_ID,
            }
        ).encode("utf-8")
        req = urllib_request.Request(
            OPENAI_CODEX_TOKEN_URL,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib_request.urlopen(req, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")
            code = self._extract_oauth_error_code(detail)
            logger.warning("OpenAI OAuth refresh failed: status=%s", exc.code)
            raise CredentialRefreshError(
                f"OpenAI Codex token refresh failed with status {exc.code}",
                provider="openai",
                status_code=exc.code,
                code=code,
            ) from exc
        except urllib_error.URLError as exc:
            raise CredentialRefreshError(
                f"OpenAI Codex token refresh failed: {exc.reason}",
                provider="openai",
            ) from exc

        access = str(payload.get("access_token") or "").strip()
        refresh = str(payload.get("refresh_token") or "").strip()
        expires_in = payload.get("expires_in")
        if not access or not refresh or not isinstance(expires_in, (int, float)):
            raise CredentialRefreshError(
                "OpenAI Codex token refresh response missing fields",
                provider="openai",
            )
        return {
            "access": access,
            "refresh": refresh,
            "expires": int(datetime.now(timezone.utc).timestamp() * 1000)
            + int(expires_in * 1000),
            "account_id": self._extract_openai_codex_account_id(access),
        }

    def _extract_openai_codex_account_id(self, access_token: str) -> Optional[str]:
        parts = access_token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1]
        padding = "=" * (-len(payload) % 4)
        try:
            decoded = json.loads(
                urlsafe_b64decode((payload + padding).encode("utf-8")).decode("utf-8")
            )
        except (ValueError, json.JSONDecodeError):
            return None
        auth = decoded.get(OPENAI_CODEX_JWT_CLAIM_PATH)
        if not isinstance(auth, dict):
            return None
        account_id = auth.get("chatgpt_account_id")
        return str(account_id).strip() if account_id else None

    @staticmethod
    def _coerce_epoch_millis(value: Any) -> Optional[int]:
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            try:
                return int(float(value))
            except ValueError:
                return None

        return None


_secret_service: Optional[SecretService] = None


def get_secret_service() -> SecretService:
    """Get or create the singleton secret service."""
    global _secret_service
    if _secret_service is None:
        _secret_service = SecretService()
    return _secret_service

"""Atomic upstream OAuth state consumption, credential rotation and invalidation.

Lock order is always MCP server, connection, transaction/secret. Network I/O
never holds a database lock. A lost refresh lease requires reauthorization,
not replay of a possibly consumed token. Completion compares version and lease.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from uuid import UUID, uuid4

from sqlalchemy import select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.upstream_identity import (
    IDENTITY_FLAG_KEYS,
    without_identity_flags,
)
from preloop.services.upstream_mcp_oauth import (
    PROTOCOL_ERRORS,
    REGISTERED_CLIENT,
    client_metadata_url,
)
from preloop.utils.encryption import decrypt_value, encrypt_value


if TYPE_CHECKING:
    from preloop.models.schemas.mcp_server import ConnectionState


logger = logging.getLogger(__name__)

INCOMPLETE_SIGN_IN = "Sign-in not completed."


# A refused refresh keeps its own code: the member did not leave a sign-in open.
_REFRESH_ERRORS = frozenset("refresh_" + code for code in (*PROTOCOL_ERRORS, "refused"))

# The fields that identify a client to the provider.
_CLIENT_FIELDS = ("client_id", "client_secret", "token_endpoint_auth_method")


def authorization_error(error: str | None) -> str:
    """Return a fixed protocol diagnostic on both writes and legacy reads."""
    if error and (error in PROTOCOL_ERRORS or error in _REFRESH_ERRORS):
        return error
    return "authorization_failed"


ACCOUNT_CALL_OPTIONS = (
    *IDENTITY_FLAG_KEYS,
    "approval_workflow",
    "on_insufficient_scope",
    "introspection",
)


def clear_sign_in_error(server: models.MCPServer) -> None:
    """Clear only the replaced attempt, preserving unrelated scan failures."""
    if (server.last_error or "").startswith(INCOMPLETE_SIGN_IN):
        if server.status == "error":
            server.status = "active"
        server.last_error = None


class OAuthContextError(ValueError):
    """Expired, stale or mismatched upstream authorization context.

    Attributes:
        reason: Recovery hint for member dispatch (``sign_in_required``,
            ``authorization_incomplete``, ``reconnect_required`` or
            ``retry_later``), or None when unknown.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class OAuthSnapshot:
    """Internal credential snapshot; never serialize or log its config."""

    server_id: UUID
    account_id: UUID
    version: int
    url: str
    transport: str
    config: dict[str, Any] = field(repr=False)
    lease_id: UUID | None = None
    verifier: str | None = field(default=None, repr=False)
    connection_id: UUID | None = None
    switch_shared: bool = False
    agent_id: UUID | None = None
    api_key_id: UUID | None = None
    assignment_id: str | None = None
    initiator_id: UUID | None = None
    auth_generation: int | None = None
    fallback_metadata: dict[str, Any] | None = field(default=None, repr=False)
    discovery_only: bool = False
    #: Set while this sign-in replaces a grant that is still in use.
    attempt_id: UUID | None = None
    #: The provider no longer knows a client that Preloop registered itself.
    client_rejected: bool = False


class AuditedServer(NamedTuple):
    """What an audit row needs once the server's lock is released."""

    account_id: UUID
    id: UUID
    name: str


def audited(server: models.MCPServer) -> AuditedServer:
    """Copy the audited fields before a commit expires the instance."""
    return AuditedServer(server.account_id, server.id, server.name)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def server_digest(server: models.MCPServer) -> str:
    """Detect replacement even by policy rollback or a writer outside this CRUD."""
    return digest(
        json.dumps(
            [
                server.url,
                server.transport,
                server.auth_type,
                # Header preferences do not change the credential binding.
                without_identity_flags(server.auth_config),
                server.status == "disabled",
            ],
            sort_keys=True,
            default=str,
        )
    )


def client_digest(server: models.MCPServer, client_id: Any) -> str | None:
    """Name a client at this server's URL without storing either again."""
    if not client_id:
        return None
    return digest(json.dumps([server.url, client_id], default=str))


def public_auth_config(value: Any) -> Any:
    """Strip nested secret fields before any JSONB write or autoflush."""
    from preloop.models.schemas.mcp_server import _is_secret_auth_key

    if isinstance(value, dict):
        return {
            key: public_auth_config(item)
            for key, item in value.items()
            if not _is_secret_auth_key(key)
        }
    if isinstance(value, list):
        return [public_auth_config(item) for item in value]
    return value


def _check_server_access(
    db: Session, server: models.MCPServer, actor: models.User
) -> None:
    """Recheck the issuing member's edit rights before exchange and attachment."""
    from preloop.utils.permissions import user_holds_permission
    from .tool_sets import can_manage

    from preloop.services.runner_mcp import can_use

    if not can_use(server, actor):
        raise OAuthContextError("Server unavailable.")
    if server.connection_mode == "per_member" and not can_manage(db, actor):
        raise OAuthContextError(
            "An account administrator must authorize this connection."
        )
    if user_holds_permission(db, actor, "edit_mcp_servers"):
        return
    if server.owner_user_id != actor.id or not user_holds_permission(
        db, actor, "manage_own_mcp_servers"
    ):
        raise OAuthContextError("Server edit permission required.")


def _check_service_access(
    db: Session,
    server: models.MCPServer,
    row: models.UpstreamConnection,
    actor: models.User,
) -> None:
    """Recheck visibility and the exact assignment before exchanging a code."""
    from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, filter_viewable
    from . import upstream_connections as connections
    from .tool_sets import can_manage

    if (
        not can_manage(db, actor)
        or not filter_viewable(db, actor, VISIBLE_MCP_SERVER, [server])
        or (row.agent_id and not connections.visible_agent(db, actor, row.agent_id))
    ):
        raise OAuthContextError("Service connection unavailable.")
    try:
        selector, _, personal = connections.principal(
            db, server, row.agent_id, row.api_key_id
        )
    except connections.ConnectionUnavailableError:
        raise OAuthContextError("Service connection unavailable.") from None
    if (
        personal
        or not db.query(models.UpstreamAssignment.id)
        .filter_by(
            server_id=server.id, connection_id=row.id, mode="service", **selector
        )
        .first()
    ):
        raise OAuthContextError("Service connection unavailable.")


class CRUDUpstreamMCPOAuth:
    """All upstream OAuth persistence, including encrypted reference ownership."""

    def _server(
        self, db: Session, server_id: UUID, account_id: UUID | None = None
    ) -> models.MCPServer:
        query = db.query(models.MCPServer).filter(models.MCPServer.id == server_id)
        if account_id is not None:
            query = query.filter(models.MCPServer.account_id == account_id)
        server = query.populate_existing().with_for_update().one_or_none()
        if server is None or server.auth_type != "oauth" or server.status == "disabled":
            raise OAuthContextError(
                "OAuth server is unavailable. Check its configuration."
            )
        return server

    def _connection(
        self, db: Session, server: models.MCPServer
    ) -> models.UpstreamMCPOAuthConnection:
        row = (
            db.query(models.UpstreamMCPOAuthConnection)
            .filter_by(server_id=server.id, account_id=server.account_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            row = models.UpstreamMCPOAuthConnection(
                server_id=server.id,
                account_id=server.account_id,
                version=1,
                config_digest=server_digest(server),
                state="connected"
                if (server.auth_config or {}).get("access_token")
                else "disconnected",
            )
            db.add(row)
            db.flush()
        elif row.config_digest != server_digest(server):
            self.invalidate(db, server.id)
            row.config_digest = server_digest(server)
            row.state = (
                "connected"
                if (server.auth_config or {}).get("access_token")
                else "disconnected"
            )
        return row

    def _selected(
        self, db: Session, server: models.MCPServer, connection_id: UUID | None
    ) -> models.UpstreamConnection | models.UpstreamMCPOAuthConnection:
        """Resolve the precise grant bound to the browser or runtime snapshot."""
        if connection_id is None:
            return self._connection(db, server)
        if server.connection_mode == "per_member":
            row = (
                db.query(models.UpstreamConnection)
                .filter_by(server_id=server.id, id=connection_id)
                .populate_existing()
                .with_for_update()
                .one_or_none()
            )
            if row and not row.is_service_key:
                return row
        raise OAuthContextError("Connection unavailable. Start sign-in again.")

    def _config(
        self,
        db: Session,
        server: models.MCPServer,
        row: models.UpstreamMCPOAuthConnection | models.UpstreamConnection,
    ) -> dict[str, Any]:
        if isinstance(row, models.UpstreamConnection):
            from .upstream_connections import credentials

            config = credentials(row)
            public = server.auth_config or {}
            # The introspection client secret lives in the encrypted server
            # registration. Read only enforcement options into the member grant.
            options = (
                self.config_for_edit(db, server)
                if public.get("introspection") is not None
                else public
            )
            for key in ACCOUNT_CALL_OPTIONS:
                config.pop(key, None)
                if key in options:
                    config[key] = options[key]
            return config
        config = {}
        if row.secret_id:
            secret = (
                db.query(models.SecretReference)
                .filter_by(
                    id=row.secret_id,
                    account_id=server.account_id,
                    secret_kind="upstream_mcp_oauth",
                )
                .one_or_none()
            )
            if secret is None:
                raise OAuthContextError(
                    "OAuth credentials are unavailable. Reconnect the account."
                )
            from preloop.services.secret_service import get_secret_service

            config = json.loads(
                get_secret_service().resolve_secret_reference(secret).value
            )

        def overlay(stored: dict[str, Any], public: dict[str, Any]) -> dict[str, Any]:
            merged = dict(stored)
            for key, value in public.items():
                merged[key] = (
                    overlay(merged[key], value)
                    if isinstance(value, dict) and isinstance(merged.get(key), dict)
                    else value
                )
            return merged

        return overlay(config, server.auth_config or {})

    def _store(
        self,
        db: Session,
        server: models.MCPServer,
        row: models.UpstreamMCPOAuthConnection | models.UpstreamConnection,
        config: dict[str, Any],
    ) -> None:
        if isinstance(row, models.UpstreamConnection):
            credential = {
                key: value
                for key, value in config.items()
                if key not in ACCOUNT_CALL_OPTIONS
            }
            row.encrypted_config = encrypt_value(json.dumps(credential))
            row.provider_identity = config.get("provider_identity")
            return
        secret = None
        if row.secret_id:
            secret = (
                db.query(models.SecretReference)
                .filter_by(
                    id=row.secret_id,
                    account_id=server.account_id,
                    secret_kind="upstream_mcp_oauth",
                )
                .with_for_update()
                .one_or_none()
            )
            if secret is None:
                raise OAuthContextError("OAuth credential ownership mismatch.")
        if secret is None:
            secret = models.SecretReference(
                account_id=server.account_id,
                name="Upstream MCP OAuth",
                backend_type="local_encrypted",
                secret_kind="upstream_mcp_oauth",
                status="active",
            )
            db.add(secret)
        # Header preferences edited after this snapshot was taken (they do not
        # bump the version) must survive: the server row's current values win.
        current = server.auth_config or {}
        config = {
            **without_identity_flags(config),
            **{key: current[key] for key in IDENTITY_FLAG_KEYS if key in current},
        }
        secret.encrypted_value = encrypt_value(json.dumps(config))
        db.flush()
        row.secret_id = secret.id
        # Keep the API's non-secret setup editable. Tokens and client secrets
        # live only in SecretReference; no ciphertext in config or snapshots.
        server.auth_config = public_auth_config(config)
        row.config_digest = server_digest(server)

    def _registration(
        self,
        db: Session,
        server: models.MCPServer,
        row: models.UpstreamMCPOAuthConnection,
    ) -> tuple[dict[str, Any], str | None, bool]:
        """Read the client a new sign-in must use.

        Args:
            db: Database session.
            server: The locked server.
            row: The server's own connection.

        Returns:
            The configuration, the client's origin (``dcr``, ``manual`` or None
            when unknown), and whether the provider has refused that client.
        """
        config = self._config(db, server, row)
        config.pop(REGISTERED_CLIENT, None)
        saved = client_digest(server, config.get("client_id"))
        origin = row.client_origin if saved and row.client_digest == saved else None
        if saved and row.replaced_client_digest == saved and row.replacement_encrypted:
            for key in _CLIENT_FIELDS:
                config.pop(key, None)
            # Empty when the provider reads our public document instead.
            config.update(json.loads(decrypt_value(row.replacement_encrypted)))
            origin = "dcr"
        current = client_digest(server, config.get("client_id"))
        if origin == "dcr" and current:
            config[REGISTERED_CLIENT] = True
        return (
            config,
            origin,
            current is not None and row.rejected_client_digest == current,
        )

    def _reject_client(
        self, db: Session, server: models.MCPServer, client_id: Any
    ) -> None:
        """Remember a refused client, unless new sign-ins already use another."""
        row = self._connection(db, server)
        config, _, _ = self._registration(db, server, row)
        if client_id and config.get("client_id") == client_id:
            row.rejected_client_digest = client_digest(server, client_id)

    @staticmethod
    def note_client(
        row: models.UpstreamMCPOAuthConnection,
        server: models.MCPServer,
        client_id: Any,
        origin: str,
    ) -> None:
        """Record who chose the saved client, so a manual one is never replaced."""
        row.client_digest = client_digest(server, client_id)
        row.client_origin = origin if row.client_digest else None

    def claim_client(
        self, db: Session, server_id: UUID, account_id: UUID, *, forced: bool = False
    ) -> datetime | None:
        """Reserve one registration across workers without holding a lock.

        Args:
            db: Database session.
            server_id: OAuth server whose client needs replacing.
            account_id: Owning account.
            forced: An administrator asked for it, so an unknown origin is fine.

        Returns:
            The claim to pass to ``replace_client``, or None when another request
            holds it or has already replaced the client.

        Raises:
            OAuthContextError: If the client was entered by an administrator, or
                there is no saved client to replace.
        """
        server = self._server(db, server_id, account_id)
        row = self._connection(db, server)
        config, origin, rejected = self._registration(db, server, row)
        now = datetime.now(timezone.utc)
        if forced and origin == "manual":
            raise OAuthContextError(
                "This client ID was entered by an administrator. "
                "Change it under Edit connection.",
                "manual_client",
            )
        if forced and not config.get("client_id"):
            raise OAuthContextError(
                "No registered client is saved. Start sign-in again.", "no_client"
            )
        claim = None
        if (forced or (rejected and origin == "dcr")) and not (
            row.registration_until and row.registration_until > now
        ):
            claim = row.registration_until = now + timedelta(seconds=45)
        db.commit()
        return claim

    def replace_client(
        self,
        db: Session,
        server_id: UUID,
        account_id: UUID,
        claim: datetime,
        config: dict[str, Any] | None,
        *,
        user_id: UUID,
        automatic: bool = True,
    ) -> bool:
        """Save the new client for every later sign-in, or release the claim.

        Grants already issued keep the client they were issued to.

        Args:
            db: Database session.
            server_id: OAuth server.
            account_id: Owning account.
            claim: Value returned by ``claim_client``.
            config: The new client's configuration, or None if registration failed.
            user_id: Person whose request registered the client.
            automatic: False when an administrator asked for it.

        Returns:
            Whether the client was saved. A configuration change in the meantime
            drops the claim.
        """
        server = self._server(db, server_id, account_id)
        row = self._connection(db, server)
        if row.registration_until != claim:
            db.commit()
            return False
        row.registration_until = None
        if config is not None:
            replacement = (
                {key: config[key] for key in _CLIENT_FIELDS if key in config}
                if config.get(REGISTERED_CLIENT)
                else {}
            )
            row.replaced_client_digest = client_digest(
                server, self._config(db, server, row).get("client_id")
            )
            row.replacement_encrypted = encrypt_value(json.dumps(replacement))
            # Not refused yet, even if the provider returned the same identifier.
            row.rejected_client_digest = None
            self._commit_and_audit(
                db,
                audited(server),
                "mcp_client_registered",
                user_id,
                {"automatic": automatic},
            )
            return True
        db.commit()
        return False

    @staticmethod
    def _audit(
        db: Session,
        server: AuditedServer,
        action: str,
        user_id: UUID | None,
        details: dict[str, Any],
        status: str = "success",
    ) -> None:
        """Add one row to the caller's transaction. Never pass a URL, code or token."""
        from preloop.models.crud import crud_audit_log

        crud_audit_log.log_action(
            db,
            account_id=server.account_id,
            user_id=user_id,
            action=action,
            resource_type="mcp_server",
            resource_id=str(server.id),
            status=status,
            details={
                "mcp_server_id": str(server.id),
                "server_name": server.name,
                **details,
            },
            commit=False,
        )

    def _commit_and_audit(self, db: Session, *args: Any, **kwargs: Any) -> None:
        """Commit, then audit without holding the server lock.

        The audit row takes a share lock on the account, which server edits lock
        before the server. Waiting for it here under the server lock could
        deadlock. A failed audit write never undoes the sign-in it describes.
        """
        db.commit()
        try:
            self._audit(db, *args, **kwargs)
            db.commit()
        except SQLAlchemyError as error:
            db.rollback()
            logger.error("Could not audit an MCP sign-in: %s", type(error).__name__)

    @staticmethod
    def _purpose(row: Any) -> str:
        """Say whose connection a sign-in was for, without naming a credential."""
        if not isinstance(row, models.UpstreamConnection):
            return "server"
        return "member" if row.user_id else "service"

    def record_failure(
        self,
        db: Session,
        server_id: UUID,
        account_id: UUID,
        user_id: UUID | None,
        *,
        stage: str,
        reason: str,
        purpose: str,
    ) -> None:
        """Audit a sign-in that ended with an error, from fixed codes only.

        Args:
            db: Database session.
            server_id: OAuth server.
            account_id: Owning account.
            user_id: Person who started the sign-in.
            stage: Where it ended, such as ``discovery`` or ``token_exchange``.
            reason: Fixed code, never provider text.
            purpose: ``member``, ``service`` or ``server``.
        """
        server = (
            db.query(models.MCPServer)
            .filter_by(id=server_id, account_id=account_id)
            .one_or_none()
        )
        if server is not None:
            self._commit_and_audit(
                db,
                audited(server),
                "mcp_sign_in_failed",
                user_id,
                {"connection": purpose, "stage": stage, "reason": reason},
                "failed",
            )

    def record_refused_callback(self, db: Session, state: str) -> None:
        """Audit a return that failed its checks, such as one in another browser."""
        attempt = (
            db.query(
                models.UpstreamMCPOAuthTransaction.server_id,
                models.UpstreamMCPOAuthTransaction.account_id,
                models.UpstreamMCPOAuthTransaction.user_id,
                models.UpstreamMCPOAuthTransaction.connection_id,
                models.UpstreamConnection.user_id.label("member_id"),
            )
            .outerjoin(
                models.UpstreamConnection,
                models.UpstreamConnection.id
                == models.UpstreamMCPOAuthTransaction.connection_id,
            )
            .filter(models.UpstreamMCPOAuthTransaction.state_hash == digest(state))
            .one_or_none()
        )
        if attempt is not None:
            self.record_failure(
                db,
                attempt.server_id,
                attempt.account_id,
                attempt.user_id,
                stage="callback",
                reason="context_mismatch",
                purpose="server"
                if attempt.connection_id is None
                else "member"
                if attempt.member_id
                else "service",
            )

    def setup(self, db: Session, server_id: UUID, account_id: UUID) -> OAuthSnapshot:
        """Read the server's own registration for an administrator sign-in."""
        server = self._server(db, server_id, account_id)
        row = self._connection(db, server)
        config, origin, rejected = self._registration(db, server, row)
        snapshot = OAuthSnapshot(
            server.id,
            server.account_id,
            row.version,
            server.url,
            server.transport,
            config,
            discovery_only=server.connection_mode == "per_member",
            client_rejected=rejected and origin == "dcr",
        )
        db.commit()
        return snapshot

    @staticmethod
    def _service_binding(
        db: Session,
        server: models.MCPServer,
        row: models.UpstreamConnection,
        expected: str | None,
    ) -> str:
        """Reject a superseded assignment even if its grant still exists."""
        from .upstream_connections import service_assignment_id

        binding = service_assignment_id(db, server, row)
        if binding is None or (expected is not None and str(binding) != expected):
            raise OAuthContextError("Service assignment changed. Start sign-in again.")
        return str(binding)

    def member_setup(
        self,
        db: Session,
        server_id: UUID,
        account_id: UUID,
        user_id: UUID,
        service_id: UUID | None = None,
        *,
        assignment_id: str | None = None,
        expected_grant_revision: str | None = None,
    ) -> OAuthSnapshot:
        """Start from the server registration without copying its discovery grant."""
        from . import upstream_connections as connections

        server = self._server(db, server_id, account_id)
        if server.connection_mode != "per_member":
            raise OAuthContextError("Member sign-in is unavailable.")
        if expected_grant_revision is not None and expected_grant_revision != str(
            server.grant_revision
        ):
            raise OAuthContextError("Server settings changed. Start sign-in again.")
        actor = connections.member(db, server, user_id)
        from preloop.services.runner_mcp import can_use

        if not can_use(server, actor):
            raise OAuthContextError("Server unavailable.")
        # Loading the registration can create or invalidate a connection.
        row: models.UpstreamConnection | models.UpstreamMCPOAuthConnection | None = None
        if service_id is not None:
            row = self._selected(db, server, service_id)
            if (
                not isinstance(row, models.UpstreamConnection)
                or row.user_id is not None
            ):
                raise OAuthContextError("Service connection unavailable.")
            assignment_id = self._service_binding(db, server, row, assignment_id)
            _check_service_access(db, server, row, actor)
        shared = self._connection(db, server)
        registration, origin, rejected = self._registration(db, server, shared)
        config = {
            k: v
            for k, v in registration.items()
            if k
            in {
                "client_id",
                "client_secret",
                "authorization_endpoint",
                "token_endpoint",
                "issuer",
                "scopes",
                "scope",
                "authorization_params",
                "resource",
                "token_endpoint_auth_method",
                REGISTERED_CLIENT,
            }
        }
        if service_id is None:
            row = connections.owned(db, server, {"user_id": user_id}, create=True)
        assert row is not None
        snapshot = OAuthSnapshot(
            server.id,
            server.account_id,
            row.version,
            server.url,
            server.transport,
            config,
            connection_id=row.id,
            assignment_id=assignment_id,
            client_rejected=rejected and origin == "dcr",
        )
        db.commit()
        return snapshot

    def cleanup(self, db: Session) -> int:
        """Remove expired handshakes and audit each as a sign-in nobody finished.

        Called when a sign-in starts and by the periodic pass. Every lock is
        taken without waiting, so this cannot deadlock with a worker that locks
        in another order. What a worker holds is left for the next pass, and
        each expiry is recorded once.

        Returns:
            How many handshakes were removed.
        """
        transaction, connection = (
            models.UpstreamMCPOAuthTransaction,
            models.UpstreamConnection,
        )
        expired = db.execute(
            select(
                transaction.id,
                transaction.server_id,
                transaction.account_id,
                transaction.user_id,
                transaction.connection_id,
            )
            .where(transaction.expires_at <= datetime.now(timezone.utc))
            .order_by(transaction.id)
            .with_for_update(skip_locked=True)
        ).all()
        if not expired:
            return 0

        def referenced(model: Any, ids: set[UUID]) -> set[UUID]:
            """Hold the rows an audit entry refers to, skipping busy ones."""
            return set(
                db.scalars(
                    select(model.id)
                    .where(model.id.in_(ids))
                    .with_for_update(read=True, key_share=True, skip_locked=True)
                )
            )

        accounts = referenced(models.Account, {row.account_id for row in expired})
        users = referenced(models.User, {row.user_id for row in expired})
        callers = {
            row.id: row
            for row in db.query(connection)
            .filter(
                connection.id.in_(
                    {row.connection_id for row in expired if row.connection_id}
                )
            )
            .populate_existing()
            .with_for_update(skip_locked=True)
        }
        expired = [
            row
            for row in expired
            if row.account_id in accounts
            and row.user_id in users
            and (row.connection_id is None or row.connection_id in callers)
        ]
        names = {
            row.id: row.name
            for row in db.execute(
                select(models.MCPServer.id, models.MCPServer.name).where(
                    models.MCPServer.id.in_({row.server_id for row in expired})
                )
            )
        }
        for row in expired:
            caller = callers.get(row.connection_id)
            if caller is not None:
                caller.expired_attempts += 1
            logger.warning(
                "The provider did not return an MCP sign-in within 10 minutes "
                "(server %s)",
                row.server_id,
            )
            self._audit(
                db,
                AuditedServer(
                    row.account_id, row.server_id, names.get(row.server_id, "")
                ),
                "mcp_sign_in_expired",
                row.user_id,
                {"connection": self._purpose(caller)},
                "expired",
            )
        db.flush()
        db.query(transaction).filter(
            transaction.id.in_([row.id for row in expired])
        ).delete(synchronize_session=False)
        return len(expired)

    def setup_failed(self, db: Session, snapshot: OAuthSnapshot, reason: str) -> None:
        """Record a fixed setup diagnostic only for an unconnected server."""
        if snapshot.connection_id is not None:
            return
        server = self._server(db, snapshot.server_id, snapshot.account_id)
        row = self._connection(db, server)
        if row.version == snapshot.version and row.state in {
            "disconnected",
            "reconnect_required",
        }:
            server.status = "error"
            server.last_error = f"{INCOMPLETE_SIGN_IN} {reason}"
        db.commit()

    @staticmethod
    def _initiator(
        db: Session, server: models.MCPServer, user_id: UUID, generation: int | None
    ) -> models.User:
        """Read current membership and identity even if the session has cached them."""
        user = (
            db.query(models.User)
            .join(models.Account, models.User.account_id == models.Account.id)
            .join(models.Person, models.User.person_id == models.Person.id)
            .filter(
                models.User.id == user_id,
                models.User.account_id == server.account_id,
                models.User.is_active,
                models.Account.is_active,
                models.Person.identity_status == "active",
            )
            .populate_existing()
            .one_or_none()
        )
        if user is None or (
            generation is not None and (user.auth_generation or 0) != generation
        ):
            raise OAuthContextError("OAuth initiating principal is unavailable.")
        return user

    def _check_grant(
        self,
        db: Session,
        server: models.MCPServer,
        row: models.UpstreamConnection | models.UpstreamMCPOAuthConnection,
        user: models.User,
        assignment_id: str | None,
    ) -> None:
        """Check the same purpose and authority at each browser grant boundary."""
        from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, filter_viewable

        if not isinstance(row, models.UpstreamConnection):
            _check_server_access(db, server, user)
        elif row.user_id is not None:
            if row.user_id != user.id or not filter_viewable(
                db, user, VISIBLE_MCP_SERVER, [server]
            ):
                raise OAuthContextError("Member connection unavailable.")
        else:
            if not assignment_id:
                raise OAuthContextError(
                    "Service assignment missing. Start sign-in again."
                )
            _check_service_access(db, server, row, user)
            self._service_binding(db, server, row, assignment_id)

    def check_registration_retry(self, db: Session, snapshot: OAuthSnapshot) -> None:
        """Recheck a rejected exchange before registration, releasing locks for I/O."""
        server = self._server(db, snapshot.server_id, snapshot.account_id)
        row = self._selected(db, server, snapshot.connection_id)
        self._check_callback(db, server, row, snapshot)
        db.commit()

    @staticmethod
    def _holds_attempt(
        row: models.UpstreamConnection | models.UpstreamMCPOAuthConnection,
        snapshot: OAuthSnapshot,
    ) -> bool:
        """Check that no newer sign-in or disconnect has replaced this one."""
        if snapshot.attempt_id is not None:
            # The old grant can refresh, or be refused, while the person signs in.
            return row.attempt_id == snapshot.attempt_id
        return (
            row.version == snapshot.version
            and row.lease_id == snapshot.lease_id
            and row.state == "connecting"
        )

    def _check_callback(
        self,
        db: Session,
        server: models.MCPServer,
        row: models.UpstreamConnection | models.UpstreamMCPOAuthConnection,
        snapshot: OAuthSnapshot,
    ) -> models.User:
        """Reject superseded browser results, including changes during registration."""
        per_member = (
            snapshot.connection_id is not None
            or snapshot.discovery_only
            or snapshot.switch_shared
        )
        if (
            snapshot.initiator_id is None
            or snapshot.auth_generation is None
            or not self._holds_attempt(row, snapshot)
            or (server.connection_mode == "per_member") != per_member
        ):
            raise OAuthContextError("OAuth authorization context changed.")
        user = self._initiator(
            db, server, snapshot.initiator_id, snapshot.auth_generation
        )
        self._check_grant(db, server, row, user, snapshot.assignment_id)
        return user

    def begin(
        self,
        db: Session,
        snapshot: OAuthSnapshot,
        *,
        user_id: UUID,
        state: str,
        browser_nonce: str,
        verifier: str,
        config: dict[str, Any],
        switch_shared: bool = False,
        server_url: str | None = None,
        fallback_metadata: dict[str, Any] | None = None,
        auth_generation: int | None = None,
    ) -> None:
        """Start consent or atomically replace a consumed document attempt once."""
        # Record this caller's own expired attempt before replacing it below.
        self.cleanup(db)
        # Always release its locks, also on attempts it had to skip: another
        # sign-in may hold the server while it waits for one of them.
        db.commit()
        server = self._server(db, snapshot.server_id, snapshot.account_id)
        row = self._selected(db, server, snapshot.connection_id)
        if snapshot.attempt_id is None and row.version != snapshot.version:
            raise OAuthContextError(
                "OAuth configuration changed. Start authorization again."
            )
        if snapshot.initiator_id is not None:
            if (
                not snapshot.fallback_metadata
                or fallback_metadata is not None
                or user_id != snapshot.initiator_id
                or switch_shared != snapshot.switch_shared
                or server_url != snapshot.url
                or config["issuer"] != snapshot.config["issuer"]
                or config["redirect_uri"] != snapshot.config["redirect_uri"]
            ):
                raise OAuthContextError("OAuth registration context changed.")
            user = self._check_callback(db, server, row, snapshot)
        else:
            user = self._initiator(db, server, user_id, auth_generation)
            if (switch_shared and not snapshot.discovery_only) or (
                snapshot.connection_id is None
                and snapshot.discovery_only != (server.connection_mode == "per_member")
            ):
                raise OAuthContextError("Connection mode changed. Start sign-in again.")
            self._check_grant(db, server, row, user, snapshot.assignment_id)
        if server_url and server_url != server.url:
            # Member consent must never change the account's transport.
            if snapshot.connection_id is not None:
                raise OAuthContextError(
                    "Ask an administrator to reconnect without the trailing slash."
                )
            base, separator, query = server.url.partition("?")
            if not base.endswith("/") or server_url != base[:-1] + separator + query:
                raise OAuthContextError("Invalid OAuth transport change.")
        db.query(models.UpstreamMCPOAuthTransaction).filter_by(
            server_id=server.id, connection_id=snapshot.connection_id
        ).delete(synchronize_session=False)
        attempt_id: UUID | None = None
        if row.state == "connected":
            # Consent can be abandoned at the provider. Keep serving calls with
            # the working grant until the new one arrives.
            attempt_id = uuid4()
        else:
            row.version += 1
            row.sign_in_error = None
            if isinstance(row, models.UpstreamConnection):
                row.authorization_id = uuid4()
                row.provider_identity = None
            else:
                # The provider may never redirect back. Save the outcome before
                # leaving the console, in the same commit as the pending grant.
                if config.get("client_id") == client_metadata_url(
                    config["redirect_uri"]
                ):
                    method = "Client metadata document (CIMD)."
                elif config.get(REGISTERED_CLIENT):
                    method = "Dynamic registration (DCR)."
                else:
                    method = "Saved client ID."
                server.status = "error"
                server.last_error = f"{INCOMPLETE_SIGN_IN} {method}"
            row.state = "connecting"
            row.lease_id = row.lease_until = row.retry_at = None
        row.attempt_id = attempt_id
        # Exclude any old grant from this new authorization transaction.
        context = {
            key: value
            for key, value in config.items()
            if key not in {"access_token", "refresh_token", "expires_at"}
        }
        db.add(
            models.UpstreamMCPOAuthTransaction(
                server_id=server.id,
                account_id=server.account_id,
                user_id=user.id,
                connection_id=snapshot.connection_id,
                auth_generation=user.auth_generation or 0,
                version=row.version,
                state_hash=digest(state),
                browser_hash=digest(browser_nonce),
                issuer=config["issuer"],
                redirect_uri=config["redirect_uri"],
                context_encrypted=encrypt_value(
                    json.dumps(
                        {
                            "config": context,
                            "verifier": verifier,
                            "switch_shared": switch_shared,
                            "connection_mode": server.connection_mode,
                            "server_url": server_url,
                            "assignment_id": snapshot.assignment_id,
                            "fallback_metadata": fallback_metadata,
                            "attempt_id": str(attempt_id) if attempt_id else None,
                        }
                    )
                ),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
        )
        self._commit_and_audit(
            db,
            audited(server),
            "mcp_sign_in_started",
            user.id,
            {"connection": self._purpose(row), "replaces_grant": bool(attempt_id)},
        )

    def consume(
        self,
        db: Session,
        *,
        state: str,
        browser_nonce: str,
        redirect_uri: str,
        issuer: str | None = None,
        account_id: UUID | None = None,
        server_id: UUID | None = None,
    ) -> OAuthSnapshot:
        """Consume once across workers before token exchange, checking every binding."""
        transaction = (
            db.query(models.UpstreamMCPOAuthTransaction)
            .filter_by(state_hash=digest(state))
            .one_or_none()
        )
        if transaction is None:
            raise OAuthContextError(
                "Invalid or expired OAuth state. Start authorization again."
            )
        server = self._server(db, transaction.server_id, transaction.account_id)
        row = self._selected(db, server, transaction.connection_id)
        transaction = (
            db.query(models.UpstreamMCPOAuthTransaction)
            .filter_by(state_hash=digest(state))
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if transaction is None:
            raise OAuthContextError("OAuth state has already been consumed.")
        context = json.loads(decrypt_value(transaction.context_encrypted))
        attempt = context.get("attempt_id")
        current = (
            str(row.attempt_id) == attempt
            if attempt
            else transaction.version == row.version and row.state == "connecting"
        )
        if (
            (
                context["config"].get("authorization_response_iss_parameter_supported")
                is True
                and issuer is None
            )
            or transaction.expires_at <= datetime.now(timezone.utc)
            or not hmac.compare_digest(transaction.browser_hash, digest(browser_nonce))
            or transaction.redirect_uri != redirect_uri
            or not current
            or context.get("connection_mode", server.connection_mode)
            != server.connection_mode
            or (
                context.get("switch_shared")
                and (
                    server.connection_mode != "per_member"
                    or transaction.connection_id is not None
                )
            )
            or (issuer is not None and issuer != transaction.issuer)
            or (account_id is not None and transaction.account_id != account_id)
            or (server_id is not None and transaction.server_id != server_id)
        ):
            raise OAuthContextError(
                "OAuth authorization context is expired or mismatched."
            )
        user = self._initiator(
            db, server, transaction.user_id, transaction.auth_generation
        )
        binding = context.get("assignment_id")
        self._check_grant(db, server, row, user, binding)
        # Consuming the one-use transaction precedes network I/O. Give the
        # exchange a bounded lease so open tabs keep watching until it finishes.
        # A replacement leaves the lease to refreshes of the grant in use.
        if isinstance(row, models.UpstreamConnection) and not attempt:
            row.lease_id = uuid4()
            row.lease_until = datetime.now(timezone.utc) + timedelta(seconds=30)
        snapshot = OAuthSnapshot(
            server.id,
            server.account_id,
            row.version,
            context.get("server_url") or server.url,
            server.transport,
            context["config"],
            verifier=context["verifier"],
            fallback_metadata=context.get("fallback_metadata"),
            lease_id=None if attempt else row.lease_id,
            attempt_id=UUID(attempt) if attempt else None,
            connection_id=transaction.connection_id,
            assignment_id=binding,
            initiator_id=user.id,
            auth_generation=transaction.auth_generation,
            switch_shared=context.get("switch_shared") is True,
            agent_id=row.agent_id
            if isinstance(row, models.UpstreamConnection)
            else None,
            api_key_id=row.api_key_id
            if isinstance(row, models.UpstreamConnection)
            else None,
            discovery_only=(
                server.connection_mode == "per_member"
                and transaction.connection_id is None
                and not context.get("switch_shared")
            ),
        )
        db.delete(transaction)
        if isinstance(row, models.UpstreamConnection):
            row.expired_attempts = 0
        self._commit_and_audit(
            db,
            audited(server),
            "mcp_sign_in_returned",
            user.id,
            {"connection": self._purpose(row)},
        )
        return snapshot

    def complete(
        self, db: Session, snapshot: OAuthSnapshot, config: dict[str, Any]
    ) -> bool:
        """CAS both tokens and expiry in the same commit; stale results lose."""
        server = self._server(db, snapshot.server_id, snapshot.account_id)
        row = self._selected(db, server, snapshot.connection_id)
        if (
            row.attempt_id != snapshot.attempt_id
            if snapshot.attempt_id is not None
            else row.version != snapshot.version or row.lease_id != snapshot.lease_id
        ):
            db.commit()
            return False
        if snapshot.initiator_id is not None:
            self._check_callback(db, server, row, snapshot)
        config = dict(config)
        registered = config.pop(REGISTERED_CLIENT, False)
        if snapshot.connection_id is None:
            server.status = "active"
            server.last_error = None
            # Keep the document used for refresh distinct from a pinned client.
            # Reconnect and member setup must discover the client again.
            config.pop("cimd_client_id", None)
            if (
                not (server.auth_config or {}).get("client_id")
                and isinstance(config.get("redirect_uri"), str)
                and config.get("client_id")
                == client_metadata_url(config["redirect_uri"])
                and config.get("token_endpoint_auth_method") == "none"
            ):
                config["cimd_client_id"] = config.pop("client_id")
        if snapshot.switch_shared:
            if snapshot.connection_id or server.connection_mode != "per_member":
                raise OAuthContextError(
                    "Connection mode changed. Start authorization again."
                )
            server.connection_mode = "shared"
        if snapshot.switch_shared or (
            snapshot.connection_id is None and snapshot.url != server.url
        ):
            # A transport change invalidates grants bound to the old URL.
            server.url = snapshot.url
            db.query(models.UpstreamConnection).filter_by(server_id=server.id).delete(
                synchronize_session=False
            )
            server.grant_revision = uuid4()
        self._store(db, server, row, config)
        if isinstance(row, models.UpstreamMCPOAuthConnection) and snapshot.verifier:
            if registered:
                self.note_client(row, server, config.get("client_id"), "dcr")
            if row.rejected_client_digest == client_digest(
                server, config.get("client_id")
            ):
                # The provider has just accepted it.
                row.rejected_client_digest = None
            if row.replaced_client_digest != client_digest(
                server, config.get("client_id")
            ):
                # The replacement is now the saved client.
                row.replaced_client_digest = row.replacement_encrypted = None
        row.version += 1
        # A browser might silently reuse an administrator's personal session.
        # Only the initial exchange needs review, never a routine refresh.
        row.state = (
            "confirmation_required"
            if (
                isinstance(row, models.UpstreamConnection)
                and not row.user_id
                and snapshot.verifier is not None
            )
            else "connected"
        )
        row.sign_in_error = None
        row.lease_id = row.lease_until = row.retry_at = None
        if snapshot.attempt_id is not None:
            row.attempt_id = None
            if isinstance(row, models.UpstreamConnection):
                # The person may have chosen another provider account.
                row.authorization_id = uuid4()
        db.commit()
        return True

    def prepare(
        self,
        db: Session,
        server_id: UUID,
        *,
        force_version: int | None = None,
        connection_id: UUID | None = None,
    ) -> OAuthSnapshot | None:
        """Read current credentials or claim one 30s lease. None means busy."""
        server = self._server(db, server_id)
        row = self._selected(db, server, connection_id)
        now = datetime.now(timezone.utc)
        config = self._config(db, server, row)
        document = config.pop("cimd_client_id", None)
        if (
            connection_id is None
            and document
            and not config.get("client_id")
            and config.get("token_endpoint_auth_method") == "none"
            and isinstance(config.get("redirect_uri"), str)
            and document == client_metadata_url(config["redirect_uri"])
        ):
            config["client_id"] = document
        if row.lease_id and row.state != "connecting":
            if row.lease_until and row.lease_until > now:
                db.commit()
                return None
            # The worker may have died after rotating upstream. Never reuse it.
            row.lease_id = row.lease_until = None
            row.state = "reconnect_required"
        if row.state in {
            "confirmation_required",
            "connecting",
            "reconnect_required",
            "disconnected",
        } or not config.get("access_token"):
            db.commit()
            raise OAuthContextError(
                "OAuth account must be connected or reconnected in Tools setup.",
                "authorization_incomplete"
                if row.state == "connecting"
                else "sign_in_required"
                if row.state == "disconnected"
                else "reconnect_required",
            )
        if row.retry_at and row.retry_at > now:
            db.commit()
            raise OAuthContextError(
                "OAuth provider rate limited refresh. Try again later.", "retry_later"
            )
        expires = config.get("expires_at")
        try:
            needs_refresh = (
                expires is not None and float(expires) <= time.time() + 60
            ) or force_version == row.version
        except (ValueError, TypeError):
            needs_refresh = True
        if needs_refresh:
            if not all(
                config.get(key)
                for key in ("refresh_token", "token_endpoint", "client_id")
            ):
                row.state = "reconnect_required"
                db.commit()
                raise OAuthContextError(
                    "OAuth token expired without refresh credentials. Reconnect the account.",
                    "reconnect_required",
                )
            row.lease_id = uuid4()
            row.lease_until = now + timedelta(seconds=30)
            config.setdefault("resource", server.url)
            config.setdefault(
                "token_endpoint_auth_method",
                "client_secret_post" if config.get("client_secret") else "none",
            )
        snapshot = OAuthSnapshot(
            server.id,
            server.account_id,
            row.version,
            server.url,
            server.transport,
            config,
            lease_id=row.lease_id,
            connection_id=connection_id,
        )
        db.commit()
        return snapshot

    def fail(
        self,
        db: Session,
        snapshot: OAuthSnapshot,
        *,
        retry_after: float | None = None,
        provider_error: str | None = None,
    ) -> None:
        """Release a lease without making an ambiguous token reusable.

        Args:
            db: Database session.
            snapshot: The refresh or sign-in that failed.
            retry_after: Cooldown in seconds for a rate-limited refresh.
            provider_error: Protocol code from the provider. Stored only if known.
        """
        server = self._server(db, snapshot.server_id, snapshot.account_id)
        row = self._selected(db, server, snapshot.connection_id)
        if provider_error == "invalid_client":
            self._reject_client(db, server, snapshot.config.get("client_id"))
        if snapshot.attempt_id is not None:
            # The grant in use is unaffected by a replacement that failed.
            if row.attempt_id == snapshot.attempt_id:
                row.attempt_id = None
            db.commit()
            return
        if snapshot.connection_id is not None:
            retry_after = None
        if row.version == snapshot.version and row.lease_id == snapshot.lease_id:
            if row.state != "connecting":
                code = "refresh_" + (provider_error or "")
                row.sign_in_error = code if code in _REFRESH_ERRORS else None
                if row.sign_in_error:
                    logger.warning(
                        "The provider refused an MCP token refresh (server %s, %s)",
                        server.id,
                        row.sign_in_error,
                    )
            elif isinstance(row, models.UpstreamConnection):
                row.sign_in_error = (
                    provider_error
                    if provider_error in PROTOCOL_ERRORS
                    else "authorization_failed"
                )
            row.lease_id = row.lease_until = None
            row.state = (
                "connected"
                if retry_after is not None
                and snapshot.lease_id
                and snapshot.connection_id is None
                else "reconnect_required"
            )
            row.retry_at = (
                datetime.now(timezone.utc) + timedelta(seconds=retry_after)
                if retry_after is not None
                else None
            )
        db.commit()

    def invalidate(self, db: Session, server_id: UUID) -> None:
        """Invalidate under the caller's server lock, without committing it."""
        row = (
            db.query(models.UpstreamMCPOAuthConnection)
            .filter_by(server_id=server_id)
            .with_for_update()
            .one_or_none()
        )
        if row is not None:
            row.version += 1
            row.state = "disconnected"
            row.lease_id = row.lease_until = row.retry_at = None
            row.attempt_id = row.registration_until = row.sign_in_error = None
            if row.secret_id:
                secret = (
                    db.query(models.SecretReference)
                    .filter_by(
                        id=row.secret_id,
                        account_id=row.account_id,
                        secret_kind="upstream_mcp_oauth",
                    )
                    .one_or_none()
                )
                row.secret_id = None
                if secret:
                    db.delete(secret)
            db.query(models.UpstreamMCPOAuthTransaction).filter_by(
                server_id=server_id, connection_id=None
            ).delete(synchronize_session=False)

    def disconnect(self, db: Session, server_id: UUID, account_id: UUID) -> None:
        """Clear local grants and transactions; retain encrypted client registration."""
        server = self._server(db, server_id, account_id)
        row = self._connection(db, server)
        config = self._config(db, server, row)
        for key in ("access_token", "refresh_token", "expires_at", "token_type"):
            config.pop(key, None)
        self.invalidate(db, server_id)
        clear_sign_in_error(server)
        self._store(db, server, row, config)
        db.commit()

    def config_for_edit(self, db: Session, server: models.MCPServer) -> dict[str, Any]:
        """Internal write-only merge input; response serialization redacts it."""
        row = (
            db.query(models.UpstreamMCPOAuthConnection)
            .filter_by(server_id=server.id, account_id=server.account_id)
            .one_or_none()
        )
        if row is None or row.config_digest != server_digest(server):
            return dict(server.auth_config or {})
        return self._config(db, server, row)

    def protect_config(
        self,
        db: Session,
        server: models.MCPServer,
        config: dict[str, Any],
        *,
        manual_client: bool = False,
    ) -> None:
        """Persist newly configured OAuth secrets without plaintext JSON storage.

        Args:
            db: Database session.
            server: The locked server.
            config: Configuration including its secrets.
            manual_client: The client ID was just entered, so it is never replaced.
        """
        row = self._connection(db, server)
        self._store(db, server, row, config)
        if manual_client:
            self.note_client(row, server, config.get("client_id"), "manual")
        row.state = "connected" if config.get("access_token") else "disconnected"

    def state(self, db: Session, server: models.MCPServer) -> ConnectionState | None:
        """Public connection state; expired handshakes never remain connecting."""
        return self.states_for_servers(db, [server])[server.id]

    def states_for_servers(
        self, db: Session, servers: list[models.MCPServer]
    ) -> dict[UUID, ConnectionState | None]:
        """Read public states in one query without loading encrypted credentials."""
        oauth_servers = {s.id: s for s in servers if s.auth_type == "oauth"}
        states: dict[UUID, ConnectionState | None] = {
            s.id: (
                (
                    "connected"
                    if (s.auth_config or {}).get("access_token")
                    else "disconnected"
                )
                if s.auth_type == "oauth"
                else None
            )
            for s in servers
        }
        if not oauth_servers:
            return states
        connection = models.UpstreamMCPOAuthConnection
        transaction = models.UpstreamMCPOAuthTransaction
        pending = (
            select(transaction.id)
            .where(
                transaction.connection_id.is_(None),
                transaction.server_id == connection.server_id,
                transaction.account_id == connection.account_id,
                transaction.version == connection.version,
                transaction.expires_at > datetime.now(timezone.utc),
            )
            .correlate(connection)
            .exists()
        )
        rows = db.query(connection, pending).filter(
            tuple_(connection.server_id, connection.account_id).in_(
                [(s.id, s.account_id) for s in oauth_servers.values()]
            )
        )
        for row, has_pending in rows:
            if row.config_digest != server_digest(oauth_servers[row.server_id]):
                continue
            states[row.server_id] = (
                "reconnect_required"
                if row.state == "connecting" and not has_pending
                else cast("ConnectionState", row.state)
            )
        return states


crud_upstream_mcp_oauth = CRUDUpstreamMCPOAuth()

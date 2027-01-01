"""CRUD operations for MCPServer model."""

import re
from datetime import UTC, datetime
from typing import Any, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

from sqlalchemy import Row, String, cast, or_, select, update
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_directory
from .. import models
from preloop.services.upstream_identity import without_identity_flags

from .base import CRUDBase


class MCPServerAuthConfigError(ValueError):
    """The update would leave an auth_type and auth_config that cannot work."""


class ConnectionReviewRequiredError(ValueError):
    """The proposed update would reset individual access without review."""


#: ``last_error`` of a server a real call or a scan could not reach. The time
#: is the first failure in a row, so it tells since when the server is gone.
_UNREACHABLE = re.compile(r"unavailable(?: since (\S+))?:")


def unreachable_since(last_error: str | None) -> tuple[bool, str | None]:
    """Tell whether the last contact failed, and since when it does.

    Rows written before times were recorded are unreachable without a time.
    """
    match = _UNREACHABLE.match(last_error or "")
    return match is not None, match.group(1) if match else None


def is_call_error(last_error: str | None) -> bool:
    """True for a failure a call recorded, which a later answer disproves."""
    return isinstance(last_error, str) and last_error.startswith(
        ("unavailable", "http_401:", "http_403:")
    )


#: The secret field of each authentication type with one shared credential.
_SHARED_SECRETS = {"bearer": "token", "api_key": "api_key", "basic": "password"}

#: Every place a REST API service may keep a secret, by authentication type.
_REST_SECRETS = {
    "bearer": ("token",),
    "api_key": ("api_key",),
    "basic": ("password", "basic_credentials"),
}


def is_rest(transport: Any) -> bool:
    """Whether the server row is a REST API service."""
    from preloop.models.schemas.rest_api import REST_TRANSPORT

    return bool(transport == REST_TRANSPORT)


def _member_auth_types(rest: bool) -> set[str]:
    """Authentication types a member can supply their own credential for."""
    return {"bearer", "api_key", "basic" if rest else "oauth"}


def check_rest_settings(transport: Any, auth_type: Any, config: Any) -> bool:
    """Keep REST-only settings off MCP servers and the reverse.

    Args:
        transport: Transport the server will have.
        auth_type: Authentication type it will have.
        config: Authentication settings it will have.

    Returns:
        Whether this is a REST API service.

    Raises:
        MCPServerAuthConfigError: If the combination cannot work.
    """
    from preloop.models.schemas.rest_api import REST_AUTH_TYPES, is_blocked_header

    config = config if isinstance(config, dict) else {}
    if not is_rest(transport):
        if auth_type == "basic" or config.get("key_in") == "query":
            raise MCPServerAuthConfigError(
                "Basic authentication and query keys work only with a REST API."
            )
        return False
    if (auth_type or "none") not in REST_AUTH_TYPES:
        raise MCPServerAuthConfigError(
            "A REST API uses no authentication, a bearer token, an API key or basic."
        )
    if config.get("introspection") is not None:
        raise MCPServerAuthConfigError(
            "Grant introspection is not available for a REST API."
        )
    if auth_type == "api_key":
        where = config.get("key_in", "header")
        name = config.get("key_name", "X-API-Key")
        if where not in {"header", "query"}:
            raise MCPServerAuthConfigError("key_in must be header or query.")
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z0-9_][A-Za-z0-9_.\[\]-]{0,127}"
            if where == "query"
            else r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}",
            name,
        ):
            raise MCPServerAuthConfigError("Enter a valid name for the API key.")
        if (
            where == "header"
            and name.lower() != "authorization"
            and is_blocked_header(name)
        ):
            raise MCPServerAuthConfigError("Choose a dedicated authentication header.")
    return True


class CRUDMCPServer(CRUDBase[models.MCPServer]):
    """CRUD operations for MCPServer model."""

    def __init__(self) -> None:
        """Initialize with the MCPServer model."""
        super().__init__(model=models.MCPServer)

    def record_unreachable(self, db: Session, *, server_id: Any, reason: str) -> None:
        """Remember the first of several failures in a row, with its time.

        Contact is an observation, not a change to the server: ``updated_at``
        names the reviewed configuration and stays as it is.
        """
        server = self.model
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute(
            update(server)
            .where(
                server.id == server_id,
                or_(
                    server.last_error.is_(None),
                    server.last_error.not_like("unavailable since %"),
                ),
            )
            .values(
                last_error=f"unavailable since {stamp}: {reason}"[:2000],
                updated_at=server.updated_at,
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()

    def record_answer(self, db: Session, *, server_id: Any) -> None:
        """The server answered a call: drop the failure an earlier call left."""
        server = self.model
        db.execute(
            update(server)
            .where(
                server.id == server_id,
                or_(
                    server.last_error.like("unavailable%"),
                    server.last_error.like("http_401:%"),
                    server.last_error.like("http_403:%"),
                ),
            )
            .values(last_error=None, updated_at=server.updated_at)
            .execution_options(synchronize_session=False)
        )
        db.commit()

    def creators(
        self, db: Session, *, account_id: UUID, server_ids: list[UUID]
    ) -> dict[str, str]:
        """Read recorded creators for visible servers in one account-scoped query."""
        if not server_ids:
            return {}
        audit, user = models.AuditLog, member_directory([account_id])
        server = models.MCPServer
        creator = (
            select(audit.user_id)
            .where(
                audit.account_id == account_id,
                audit.resource_type == "configuration",
                audit.resource_id == "mcp_server",
                audit.action == "configuration_change",
                audit.status == "success",
                audit.details["action"].astext == "created",
                audit.details["new_value"]["id"].astext == cast(server.id, String),
            )
            .order_by(audit.timestamp.desc(), audit.id.desc())
            .limit(1)
            .correlate(server)
            .scalar_subquery()
        )
        rows = db.execute(
            select(server.id, user.c.display_name)
            .join(user, user.c.id == creator)
            .where(server.account_id == account_id, server.id.in_(server_ids))
        )
        return {str(key): name for key, name in rows}

    def create(
        self, db: Session, *, obj_in: dict[str, Any], commit: bool = True
    ) -> models.MCPServer:
        """Create with OAuth material protected by the existing secret backend."""
        values = dict(obj_in)
        if values.get("transport") == "runner" and not values.get("runner_generation"):
            raise MCPServerAuthConfigError("Register local servers from the runner.")
        rest = check_rest_settings(
            values.get("transport"), values.get("auth_type"), values.get("auth_config")
        )
        if rest:
            from preloop.services.rest_api.errors import RestApiError
            from preloop.services.rest_api.network import normalize_base_url

            try:
                values["url"] = normalize_base_url(values["url"])
            except RestApiError as error:
                raise MCPServerAuthConfigError(str(error)) from None
        if values.get("connection_mode") == "per_member" and values.get(
            "auth_type"
        ) not in _member_auth_types(rest):
            raise MCPServerAuthConfigError(
                "Choose OAuth, bearer token or API key for member sign-in."
            )
        oauth_config = (
            values.get("auth_config") if values.get("auth_type") == "oauth" else None
        )
        if oauth_config:
            from .upstream_mcp_oauth import public_auth_config

            values["auth_config"] = public_auth_config(oauth_config)
        server = super().create(db, obj_in=values, commit=False)
        if oauth_config:
            from .upstream_mcp_oauth import crud_upstream_mcp_oauth

            crud_upstream_mcp_oauth.protect_config(
                db, server, dict(oauth_config), manual_client=True
            )
        if commit:
            db.commit()
            db.refresh(server)
        return server

    def replace_runner_settings(
        self, db: Session, server: models.MCPServer, generation: str, local_name: str
    ) -> UUID:
        """Invalidate prior approvals and require a scan on the locked binding."""
        revision = uuid4()
        server.runner_generation = generation
        server.runner_local_name = local_name
        server.runner_revision = server.grant_revision = revision
        server.last_scan_at = None
        server.last_error = "Local settings changed. Scan tools to resume calls."
        if server.status != "disabled":
            server.status = "error"
        db.commit()
        return revision

    def update(
        self,
        db: Session,
        *,
        db_obj: models.MCPServer,
        obj_in: dict[str, Any],
        commit: bool = True,
        allow_connection_reset: bool = True,
    ) -> models.MCPServer:
        """Serialize configuration replacement with callbacks and refresh results."""
        from .upstream_mcp_oauth import (
            clear_sign_in_error,
            crud_upstream_mcp_oauth,
            public_auth_config,
        )
        from preloop.models.schemas.mcp_server import (
            introspection_auth_error,
            merge_auth_config,
        )
        from preloop.utils.redaction import REDACTED_STRING

        server = (
            db.query(self.model)
            .filter_by(id=db_obj.id, account_id=db_obj.account_id)
            .populate_existing()
            .with_for_update()
            .one()
        )
        inline_secrets = public_auth_config(server.auth_config) != server.auth_config
        old_url, old_type = server.url, server.auth_type
        old_transport, old_disabled = server.transport, server.status == "disabled"
        config = (
            crud_upstream_mcp_oauth.config_for_edit(db, server)
            if old_type == "oauth"
            else server.auth_config
        )
        changes = dict(obj_in)
        if server.transport == "runner":
            if "name" in changes:
                if (
                    not changes["name"]
                    or not changes["name"].strip()
                    or len(changes["name"]) > 255
                ):
                    raise MCPServerAuthConfigError(
                        "Enter a server name of up to 255 characters."
                    )
                if not server.runner_local_name and re.fullmatch(
                    r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,62}", server.name
                ):
                    server.runner_local_name = server.name
            immutable = {
                "transport",
                "url",
                "auth_type",
                "auth_config",
                "connection_mode",
                "runner_id",
                "owner_user_id",
                "runner_generation",
                "runner_local_name",
                "runner_revision",
            }
            if any(
                changes[k] != getattr(server, k) for k in changes.keys() & immutable
            ):
                raise MCPServerAuthConfigError("A runner binding cannot be changed.")
        elif changes.get("transport") == "runner" or "runner_shared" in changes:
            raise MCPServerAuthConfigError("Register local servers from the runner.")
        old_mode = server.connection_mode
        old_header = server.agent_key_header
        mode = changes.get("connection_mode", old_mode)
        auth_type = changes.get("auth_type", old_type)
        transport = changes.get("transport") or old_transport
        rest = is_rest(transport)
        if rest != is_rest(old_transport):
            raise MCPServerAuthConfigError(
                "A REST API service and an MCP server cannot be converted into each "
                "other. Add a new one instead."
            )
        if mode == "per_member" and auth_type not in _member_auth_types(rest):
            raise MCPServerAuthConfigError(
                "Choose OAuth, bearer token or API key for member sign-in."
            )
        if old_mode == "per_member" and mode == "shared":
            if auth_type == "oauth":
                raise MCPServerAuthConfigError(
                    "Complete administrator OAuth sign-in to switch to Shared connection."
                )
            field = _SHARED_SECRETS.get(auth_type)
            explicit = merge_auth_config(changes.get("auth_config"), None) or {}
            if not field or not explicit.get(field):
                raise MCPServerAuthConfigError(
                    "Supply a new shared credential to switch to Shared connection."
                )
            config = None
        incoming = changes.pop("auth_config", config)
        next_config = merge_auth_config(incoming, config)
        if (
            old_type == "oauth"
            and isinstance(incoming, dict)
            and incoming.get("access_token") == REDACTED_STRING
        ):
            for key in ("expires_at", "token_type"):
                next_config.pop(key, None)
                if key in (config or {}):
                    next_config[key] = config[key]
        # Check the server as it will be, under the row lock: omitted fields
        # keep their stored values, so a concurrent edit or a policy that
        # leaves out auth_type cannot strand stored introspection.
        invalid = introspection_auth_error(
            changes.get("auth_type", server.auth_type), next_config
        )
        if invalid:
            raise MCPServerAuthConfigError(invalid)
        if rest or "auth_type" in obj_in or "auth_config" in obj_in:
            check_rest_settings(transport, auth_type, next_config)
        if rest:
            next_config = self._without_other_secrets(auth_type, next_config)
            if "url" in changes:
                changes["url"] = self._check_rest_address(
                    old_url,
                    changes["url"],
                    mode,
                    auth_type,
                    obj_in.get("auth_config"),
                    config,
                )
        # A new discovery token does not change a member's provider account.
        binding_fields = (
            "issuer",
            "authorization_endpoint",
            "token_endpoint",
            "client_id",
            "client_secret",
            "scope",
            "scopes",
            "resource",
            "key_in",
            "key_name",
            "authorization_params",
            "token_endpoint_auth_method",
        )
        member_binding_changed = any(
            (next_config or {}).get(key) != (config or {}).get(key)
            for key in binding_fields
        )
        destination_changed = (
            old_url != changes.get("url", old_url)
            or old_type != auth_type
            or old_transport != changes.get("transport", old_transport)
        )
        disabled = changes.get("status", server.status) == "disabled"
        reset_connections = (
            old_mode != mode
            or destination_changed
            or disabled
            or member_binding_changed
        )
        if (
            reset_connections
            and not allow_connection_reset
            and (old_mode == "per_member" or mode == "per_member")
        ):
            raise ConnectionReviewRequiredError(
                "Review affected callers before saving."
            )
        new_name = changes.get("name", server.name)
        new_prefix = changes.get("tool_prefix", server.tool_prefix)
        if (new_name, new_prefix) != (server.name, server.tool_prefix):
            from .mcp_tool_references import rename_references

            rename_references(db, server, new_name, new_prefix)
        for key, value in changes.items():
            setattr(server, key, value)
        changed = (
            destination_changed
            or old_disabled != disabled
            # Header preferences are not part of the credential binding.
            or without_identity_flags(next_config) != without_identity_flags(config)
        )
        if reset_connections:
            db.query(models.UpstreamConnection).filter_by(server_id=server.id).delete(
                synchronize_session=False
            )
        if changed or old_mode != mode or old_header != server.agent_key_header:
            server.grant_revision = uuid4()
        if changed:
            crud_upstream_mcp_oauth.invalidate(db, server.id)
            if old_type == "oauth":
                clear_sign_in_error(server)
        if server.auth_type == "oauth":
            next_config = next_config or {}
            # Consent/client changes require a new grant; name/prefix edits and
            # unchanged fields submitted by the form preserve the connection.
            binding_changed = old_url != server.url or any(
                next_config.get(key) != (config or {}).get(key)
                for key in ("issuer", "client_id", "token_endpoint", "scope", "scopes")
            )
            # Disabling drops the grant, so the server reads as disconnected
            # and a re-enabled server needs a fresh consent.
            if binding_changed or server.status == "disabled":
                next_config = {
                    key: value
                    for key, value in next_config.items()
                    if key not in {"access_token", "refresh_token", "expires_at"}
                }
            server.auth_config = public_auth_config(next_config)
            if changed or inline_secrets:
                crud_upstream_mcp_oauth.protect_config(
                    db,
                    server,
                    next_config,
                    # An unchanged ID keeps its recorded origin.
                    manual_client=next_config.get("client_id")
                    != (config or {}).get("client_id"),
                )
        elif old_type == "oauth":
            # The OAuth grant and client secret live only in the encrypted store:
            # resolve echoed markers against the public fields, never the secrets.
            server.auth_config = (
                merge_auth_config(incoming, public_auth_config(config))
                if "auth_config" in obj_in
                else None
            )
        elif rest or "auth_config" in obj_in:
            server.auth_config = next_config
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(server)
        return server

    @staticmethod
    def _without_other_secrets(auth_type: str | None, config: Any) -> Any:
        """Forget secrets that the authentication type does not use.

        A secret that stayed behind would skip the address check below and come
        back into use when the type is changed back.
        """
        if not isinstance(config, dict):
            return config
        used = _REST_SECRETS.get(auth_type or "none", ())
        unused = {
            field for fields in _REST_SECRETS.values() for field in fields
        }.difference(used)
        return {key: value for key, value in config.items() if key not in unused}

    @staticmethod
    def _check_rest_address(
        old_url: str,
        url: str,
        mode: str,
        auth_type: str,
        incoming: Any,
        stored: Any,
    ) -> str:
        """Require the credential again when a REST API moves to another host.

        Someone who may edit the service but not read its credential could
        otherwise have it sent to an address of their choice.

        Args:
            old_url: Address the service has.
            url: Address it will have.
            mode: Connection mode it will have.
            auth_type: Authentication type it will have.
            incoming: Authentication settings of the request, if any.
            stored: Authentication settings it has.

        Returns:
            The normalized new address.

        Raises:
            MCPServerAuthConfigError: If the address is refused or a stored
                secret would be used with it.
        """
        from preloop.services.rest_api.errors import RestApiError
        from preloop.services.rest_api.network import normalize_base_url, origin

        try:
            url = normalize_base_url(url)
            moved = origin(url) != origin(old_url)
        except RestApiError as error:
            raise MCPServerAuthConfigError(str(error)) from None
        fields = _REST_SECRETS.get(auth_type, ())
        if (
            not moved
            or mode != "shared"
            or not any((stored or {}).get(field) for field in fields)
        ):
            return url
        from preloop.utils.redaction import REDACTED_STRING

        sent = incoming if isinstance(incoming, dict) else {}
        values = [sent[field] for field in fields if sent.get(field)]
        if not values or REDACTED_STRING in values:
            raise MCPServerAuthConfigError(
                "Enter the credential again to use it with another address."
            )
        return url

    def get(
        self,
        db: Session,
        id: UUID,
        account_id: Optional[str] = None,
        *,
        for_update: bool = False,
    ) -> Optional[models.MCPServer]:
        """Retrieve an MCP server by its ID.

        Args:
            db: The database session.
            id: The ID of the MCP server to retrieve.
            account_id: The ID of the account associated with the server. Optional.

        Returns:
            The MCP server object if found, otherwise None.
        """
        query = db.query(self.model).filter(self.model.id == id)

        if account_id:
            query = query.filter(self.model.account_id == account_id)

        if for_update:
            query = query.populate_existing().with_for_update()
        return query.first()

    def get_by_name(
        self, db: Session, account_id: str, name: str, *, owner_id: Any = None
    ) -> Optional[models.MCPServer]:
        """Retrieve an MCP server by name and account.

        Args:
            db: The database session.
            name: The name of the MCP server.
            account_id: The ID of the account.

        Returns:
            The MCP server object if found, otherwise None.
        """
        from .server_access import private_sql

        permitted = ~private_sql(self.model)
        if owner_id:
            permitted = permitted | (self.model.owner_user_id == owner_id)
        return (
            db.query(self.model)
            .filter(
                permitted,
                self.model.account_id == account_id,
                self.model.name == name,
            )
            .order_by(private_sql(self.model), self.model.id)
            .first()
        )

    def get_multi_by_account(
        self,
        db: Session,
        account_id: str,
        skip: int = 0,
        limit: Optional[int] = 100,
    ) -> List[models.MCPServer]:
        """Retrieve MCP servers for a specific account.

        Args:
            db: The database session.
            account_id: The ID of the account.
            skip: Number of records to skip.
            limit: Maximum number of records to return; ``None`` returns all.

        Returns:
            List of MCP server objects.
        """
        return (
            db.query(self.model)
            .filter(self.model.account_id == account_id)
            .offset(skip)
            .limit(limit)
            .all()
        )

    def get_active_by_account(
        self,
        db: Session,
        account_id: str,
    ) -> List[models.MCPServer]:
        """Retrieve active MCP servers for a specific account.

        Args:
            db: The database session.
            account_id: The ID of the account.

        Returns:
            List of active MCP server objects.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.status == "active",
            )
            .order_by(self.model.created_at, self.model.id)
            .all()
        )

    def get_active_visible_by_account(
        self,
        db: Session,
        account_id: str,
    ) -> List[models.MCPServer]:
        """Active MCP servers the account may call tools on.

        The account's own servers, then servers another account shares with
        it (account hook H3). Without a visibility provider this is exactly
        ``get_active_by_account``. Tool discovery and tool calls use it, and
        so does the apply check of ``sensitive_data`` scope servers, which
        match at call time. Other policy and configuration code stays on
        the own servers.
        """
        from preloop.plugins.account_hooks import (
            VISIBLE_MCP_SERVER,
            extra_visible_ids,
        )

        own = self.get_active_by_account(db, account_id=account_id)
        shared_ids = extra_visible_ids(db, account_id, VISIBLE_MCP_SERVER)
        if not shared_ids:
            return own
        own_ids = {server.id for server in own}
        shared = (
            db.query(self.model)
            .filter(
                self.model.id.in_(shared_ids),
                self.model.status == "active",
            )
            .order_by(self.model.created_at, self.model.id)
            .all()
        )
        return own + [server for server in shared if server.id not in own_ids]

    def runner_machines(
        self, db: Session, *, account_id: UUID, server_ids: list[UUID]
    ) -> dict[UUID, models.FlowRunner]:
        """Resolve current runner bindings for a visible page in one query."""
        if not server_ids:
            return {}
        from preloop.services.runner_mcp import generation

        server, runner, owner = self.model, models.FlowRunner, models.User
        rows = db.execute(
            select(server.id, server.runner_generation, runner)
            .select_from(server)
            .join(runner, server.runner_id == runner.id)
            .join(owner, server.owner_user_id == owner.id)
            .where(
                server.id.in_(server_ids),
                server.account_id == account_id,
                server.transport == "runner",
                owner.account_id == account_id,
                owner.is_active.is_(True),
                runner.account_id == account_id,
                runner.registered_by_user_id == owner.id,
                runner.retired_at.is_(None),
            )
        )
        return {
            key: row
            for key, digest, row in rows
            if row.token_hash and generation(row.token_hash) == digest
        }

    def get_active_visible_routes(
        self, db: Session, *, account_id: str
    ) -> Sequence[Row[Any]]:
        """Listing columns of ``get_active_visible_by_account``, same order.

        Credentials are neither read nor decrypted.

        Args:
            db: The database session.
            account_id: The ID of the account.

        Returns:
            One row per server, named like the fields of
            ``preloop.services.mcp_catalogue.CatalogueServer``.
        """
        from preloop.plugins.account_hooks import (
            VISIBLE_MCP_SERVER,
            extra_visible_ids,
        )

        columns = select(
            self.model.id,
            self.model.name,
            self.model.tool_prefix,
            self.model.connection_mode,
            self.model.auth_type,
            self.model.transport,
            self.model.account_id,
            self.model.owner_user_id,
            self.model.runner_shared,
            self.model.only_me,
        ).where(self.model.status == "active")
        order = (self.model.created_at, self.model.id)
        own = db.execute(
            columns.where(self.model.account_id == account_id).order_by(*order)
        ).all()
        shared_ids = extra_visible_ids(db, account_id, VISIBLE_MCP_SERVER)
        if not shared_ids:
            return own
        own_ids = {row.id for row in own}
        shared = db.execute(
            columns.where(self.model.id.in_(shared_ids)).order_by(*order)
        ).all()
        return [*own, *(row for row in shared if row.id not in own_ids)]

    def get_active_visible_for_tool(
        self,
        db: Session,
        *,
        account_id: str,
        tool_name: str,
    ) -> List[Tuple[models.MCPServer, bool]]:
        """Active visible servers exposing ``tool_name``, in first-wins order.

        ``tool_name`` is the name agents see: ``<tool_prefix>_<tool>`` for a
        server with a prefix, the upstream name otherwise. One query (plus
        the account hook's shared ids), used to route a proxied call at call
        time without a full tool discovery. Same visibility as
        ``get_active_visible_by_account``.

        Order is the owner order of #1135: own servers first, then shared
        ones, each by ``created_at`` and then ``id``. The first row owns the
        name. Each row carries whether the MCP tool configuration for that
        server leaves the tool enabled, so a disabled owner hides the name
        instead of handing it to a newer server.
        """
        from sqlalchemy import and_, case, func, or_

        from preloop.plugins.account_hooks import (
            VISIBLE_MCP_SERVER,
            extra_visible_ids,
        )

        shared_ids = list(extra_visible_ids(db, account_id, VISIBLE_MCP_SERVER))
        own = self.model.account_id == UUID(str(account_id))
        visible = or_(own, self.model.id.in_(shared_ids)) if shared_ids else own
        config = models.ToolConfiguration
        # Same rule as ``exposed_tool_name``: NULL or "" means no prefix.
        exposed = case(
            (func.coalesce(self.model.tool_prefix, "") == "", models.MCPTool.name),
            else_=self.model.tool_prefix + "_" + models.MCPTool.name,
        )
        rows = (
            db.query(self.model, config.is_enabled)
            .join(models.MCPTool, models.MCPTool.mcp_server_id == self.model.id)
            .outerjoin(
                config,
                and_(
                    config.account_id == UUID(str(account_id)),
                    config.tool_source == "mcp",
                    config.upstream_name == models.MCPTool.name,
                    config.mcp_server_id == self.model.id,
                ),
            )
            .filter(
                visible,
                self.model.status == "active",
                exposed == tool_name,
            )
            .order_by(case((own, 0), else_=1), self.model.created_at, self.model.id)
            .all()
        )
        ordered: List[models.MCPServer] = []
        enabled_by_id: dict = {}
        for server, enabled in rows:
            if server.id not in enabled_by_id:
                ordered.append(server)
                enabled_by_id[server.id] = True
            if enabled is False:
                enabled_by_id[server.id] = False
        return [(server, enabled_by_id[server.id]) for server in ordered]

    def get_all_by_account(
        self, db: Session, account_id: str
    ) -> List[models.MCPServer]:
        """Every MCP server the account owns, any status, in first-wins order."""
        return (
            db.query(self.model)
            .filter(self.model.account_id == UUID(str(account_id)))
            .order_by(self.model.created_at, self.model.id)
            .all()
        )

    def get_visible(
        self, db: Session, id: UUID, account_id: str
    ) -> Optional[models.MCPServer]:
        """An MCP server the account owns, or one shared with it (hook H3).

        The server row carries its owner's credentials, which the caller
        uses on the server side to connect and never returns to a client.
        """
        own = self.get(db, id=id, account_id=account_id)
        if own is not None:
            return own
        from preloop.plugins.account_hooks import (
            VISIBLE_MCP_SERVER,
            extra_visible_ids,
        )

        shared_ids = {
            str(shared)
            for shared in extra_visible_ids(db, account_id, VISIBLE_MCP_SERVER)
        }
        if str(id) not in shared_ids:
            return None
        return self.get(db, id=id)

    def remove(
        self, db: Session, *, id: UUID, account_id: str
    ) -> Optional[models.MCPServer]:
        """Remove an MCP server by its ID.

        Args:
            db: The database session.
            id: The ID of the MCP server to remove.
            account_id: The ID of the account.

        Returns:
            The removed MCP server object if found and deleted, otherwise None.
        """
        db_server = (
            db.query(self.model)
            .filter(
                self.model.id == id,
                self.model.account_id == account_id,
            )
            .with_for_update()
            .first()
        )
        if db_server:
            from .upstream_mcp_oauth import crud_upstream_mcp_oauth

            crud_upstream_mcp_oauth.invalidate(db, db_server.id)
            db.delete(db_server)
            db.commit()
        return db_server

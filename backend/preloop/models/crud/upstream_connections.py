"""Resolve upstream grants from authenticated principals under a server lock."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import case, event, false, func, inspect, or_, select
from sqlalchemy.orm import Query, Session, load_only

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.utils.encryption import decrypt_value, encrypt_value


if TYPE_CHECKING:
    from preloop.models.schemas.mcp_server import ConnectionState


class AssignmentConflictError(ValueError):
    """A dedicated assignment would be replaced without review."""


class ConnectionUnavailableError(ValueError):
    """The requested server, principal or connection is unavailable.

    Attributes:
        reason: Why no grant was selected. One of ``sign_in_required`` (no
            grant), ``authorization_incomplete`` (the provider handshake has not
            finished), ``reconnect_required`` (the grant was rejected, expired or
            revoked), ``consent_required`` (a member assignment awaits its
            owner's consent), ``assignment_required`` (a machine principal has no
            explicit assignment) or ``member_unavailable`` (the grant owner is no
            longer an active member). Only ``sign_in_required``,
            ``authorization_incomplete`` and ``reconnect_required`` can be fixed
            by the caller signing in.
    """

    def __init__(
        self, message: str, reason: str = "sign_in_required", *, personal: bool = False
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.personal = personal


def _state_reason(row: models.UpstreamConnection | None) -> str:
    """Map a non-connected grant to the recovery the caller needs."""
    if row is None or row.state == "disconnected":
        return "sign_in_required"
    if row.state == "connecting":
        return "authorization_incomplete"
    return "reconnect_required"


def record_use(db: Session, row: models.UpstreamConnection) -> None:
    """Record the last dispatch through this credential."""
    row.last_used_at = datetime.now(timezone.utc)
    db.commit()


def mark_rejected(
    db: Session,
    server_id: UUID,
    connection_id: UUID,
    version: int,
    grant_revision: UUID | None = None,
) -> None:
    """A stale 401 cannot invalidate a credential the member already replaced."""
    if grant_revision is not None:
        revision = db.scalar(
            select(models.MCPServer.grant_revision)
            .filter_by(id=server_id)
            .with_for_update()
        )
        if grant_revision != revision:
            return
    db.query(models.UpstreamConnection).filter_by(
        server_id=server_id, id=connection_id, version=version
    ).update({"state": "reconnect_required"})
    db.commit()


def locked_server(db: Session, server_id: UUID, account_id: UUID) -> models.MCPServer:
    """Serialize connection edits with mode and destination changes."""
    server = (
        db.query(models.MCPServer)
        .filter_by(id=server_id, account_id=account_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    if (
        server is None
        or server.connection_mode != "per_member"
        or server.status == "disabled"
    ):
        raise ConnectionUnavailableError(
            "Member connections are unavailable for this server."
        )
    return server


def member(db: Session, server: models.MCPServer, user_id: UUID) -> models.User:
    """Require a current active member of the server's own account."""
    user = (
        db.query(models.User)
        .filter_by(id=user_id, account_id=server.account_id, is_active=True)
        .one_or_none()
    )
    if user is None:
        raise ConnectionUnavailableError("Member unavailable.", "member_unavailable")
    return user


def _eligible_keys(db: Session, account_id: UUID) -> Query[models.ApiKey]:
    """Select valid MCP keys without reading their fingerprints."""
    key = models.ApiKey
    return (
        db.query(key)
        .options(
            load_only(
                key.id,
                key.user_id,
                key.name,
                key.context_data,
                key.tool_set_id,
                key.scopes,
                key.credential_type,
            )
        )
        .filter(
            key.account_id == account_id,
            ~key.managed_agent_credential.has(),
            key.is_active.is_(True),
            or_(
                key.expires_at.is_(None),
                key.expires_at > datetime.now(timezone.utc).replace(tzinfo=None),
            ),
            or_(
                key.credential_type == "restricted_runtime",
                (key.credential_type == "legacy")
                & key.credential_version.is_(None)
                & key.ci_principal_id.is_(None)
                & key.ci_actions.is_(None),
            ),
        )
    )


def _standalone_key(key: models.ApiKey) -> bool:
    """Apply the same binding and call-scope checks to management and dispatch."""
    from preloop.api.auth.key_scopes import is_single_purpose_api_key, mcp_scope_allowed

    context = key.context_data if key.context_data is not None else {}
    if not isinstance(context, dict):
        return False
    runtime = context.get("runtime_principal")
    if (
        context.get("managed_agent_id")
        or context.get("agent_access")
        or context.get("credential_kind") == "managed_agent_durable"
        or (isinstance(runtime, dict) and runtime.get("type") == "managed_agent")
        or context.get("read_only_review") is True
        or is_single_purpose_api_key(key)
        or not mcp_scope_allowed(key.scopes, "mcp:write")
    ):
        return False
    if "interactive_member_id" in context:
        return bool(
            _personal_key(key)
            and not context.get("flow_execution_id")
            and not context.get("runtime_session_id")
            and key.credential_type == "legacy"
        )
    return True


def preview_key_candidates(db: Session, user: models.User) -> list[models.ApiKey]:
    """List active owned key metadata, excluding stale machine bindings.

    Standalone eligibility is checked in bulk. Managed credentials still
    need the active agent and management permission checks at the endpoint.
    Neither fingerprint nor prefix is needed for selection.
    """
    key = models.ApiKey
    rows = (
        db.query(key, key.managed_agent_credential.has())
        .options(
            load_only(
                key.id,
                key.name,
                key.user_id,
                key.account_id,
                key.tool_set_id,
                key.scopes,
                key.context_data,
                key.is_active,
                key.expires_at,
                key.credential_type,
                key.credential_version,
                key.ci_principal_id,
                key.ci_actions,
            )
        )
        .filter(
            key.account_id == user.account_id,
            key.user_id == user.id,
            key.is_active.is_(True),
            key.credential_type == "legacy",
            or_(
                key.expires_at.is_(None),
                key.expires_at > datetime.now(timezone.utc).replace(tzinfo=None),
            ),
        )
        .order_by(key.name)
        .all()
    )
    return [
        item
        for item, linked in rows
        if (not linked and _standalone_key(item))
        or (
            linked
            and isinstance(item.context_data, dict)
            and item.context_data.get("managed_agent_id")
        )
    ]


def _personal_key(key: models.ApiKey) -> bool:
    """Only console-bound interactive keys act as a member."""
    return bool(
        key.user_id
        and (key.context_data or {}).get("interactive_member_id") == str(key.user_id)
    )


def principal(
    db: Session,
    server: models.MCPServer,
    agent_id: UUID | None,
    key_id: UUID | None,
    *,
    lock: bool = False,
) -> tuple[dict[str, UUID], UUID | None, bool]:
    """Resolve a machine and its current owner within the server's account.

    Lock the principal for edits so a concurrent revocation cannot leave a
    freshly assigned grant behind after the revocation transaction completes.
    """
    if agent_id is not None:
        agents = db.query(models.ManagedAgent).filter_by(
            id=agent_id, account_id=server.account_id, lifecycle_state="active"
        )
        agent = (
            (agents.with_for_update() if lock else agents)
            .populate_existing()
            .one_or_none()
        )
        if agent:
            return {"agent_id": agent.id}, agent.owner_user_id, False
    elif key_id is not None:
        return standalone_principal(db, server.account_id, key_id, lock=lock)
    raise ConnectionUnavailableError(
        "Machine principal unavailable.", "assignment_required"
    )


def standalone_principal(
    db: Session, account_id: UUID, key_id: UUID, *, lock: bool = False
) -> tuple[dict[str, UUID], UUID | None, bool]:
    """Resolve an independent key against current account and credential metadata."""
    keys = _eligible_keys(db, account_id).filter_by(id=key_id)
    key = (keys.with_for_update() if lock else keys).populate_existing().one_or_none()
    if key and _standalone_key(key):
        return {"api_key_id": key.id}, key.user_id, _personal_key(key)
    raise ConnectionUnavailableError(
        "Machine principal unavailable.", "assignment_required"
    )


def owned(
    db: Session,
    server: models.MCPServer,
    owner: dict[str, UUID],
    *,
    create: bool = False,
) -> models.UpstreamConnection | None:
    """Read or initialize one connection while holding the server lock."""
    row = (
        db.query(models.UpstreamConnection)
        .filter_by(server_id=server.id, **owner)
        .populate_existing()
        .one_or_none()
    )
    if row is None and create:
        row = models.UpstreamConnection(server_id=server.id, **owner)
        db.add(row)
        db.flush()
    return row


def service_assignment_id(
    db: Session, server: models.MCPServer, row: models.UpstreamConnection
) -> UUID | None:
    """Find the current dedicated binding under the server lifecycle lock."""
    if (
        row.user_id is not None
        or server.connection_mode != "per_member"
        or server.status == "disabled"
    ):
        return None
    try:
        _, _, personal = principal(db, server, row.agent_id, row.api_key_id)
    except ConnectionUnavailableError:
        return None
    if personal:
        return None
    binding_id: UUID | None = (
        db.query(models.UpstreamAssignment.id)
        .filter_by(
            server_id=server.id,
            mode="service",
            connection_id=row.id,
            agent_id=row.agent_id,
            api_key_id=row.api_key_id,
        )
        .scalar()
    )
    return binding_id


def credentials(row: models.UpstreamConnection) -> dict[str, Any]:
    """Decrypt only the explicitly selected credential."""
    return (
        json.loads(decrypt_value(row.encrypted_config)) if row.encrypted_config else {}
    )


def _token_field(auth_type: str, service_key: bool, value: str) -> str:
    """Validate a replacement before clearing the current connection."""
    field = (
        "api_key"
        if service_key
        else {
            "bearer": "token",
            "api_key": "api_key",
            "basic": "basic_credentials",
        }.get(auth_type)
    )
    if field == "basic_credentials" and not value.partition(":")[2]:
        raise ConnectionUnavailableError("Enter the credential as user:password.")
    if (
        not field
        or not value.strip()
        or "\r" in value
        or "\n" in value
        or (
            service_key
            and (
                not value.isascii() or not value.isprintable() or value != value.strip()
            )
        )
    ):
        raise ConnectionUnavailableError(
            "Supply a valid token for this authentication type."
        )
    return field


def write_token(
    server: models.MCPServer, row: models.UpstreamConnection, value: str
) -> None:
    """Replace a bearer or API key. The caller commits the transaction."""
    service_key = server.auth_type == "oauth" and bool(row.agent_id or row.api_key_id)
    field = _token_field(server.auth_type, service_key, value)
    row.is_service_key = service_key
    row.encrypted_config = encrypt_value(json.dumps({field: value}))
    row.state = "connected"
    row.sign_in_error = row.attempt_id = None
    row.version += 1
    row.authorization_id = uuid4()


def machine_reason(
    selector: dict[str, UUID],
    owner: UUID | None,
    assignment: models.UpstreamAssignment | None,
    row: models.UpstreamConnection | None,
    active_member: bool,
    state: str | None,
) -> str | None:
    """Check grant ownership and consent before considering credential state."""
    if not assignment or not row:
        return "assignment_required"
    if assignment.mode == "service":
        if any(
            str(getattr(row, field)) != str(value) for field, value in selector.items()
        ):
            return "assignment_required"
    elif assignment.mode in {"member", "owner"} and row.user_id:
        if not active_member:
            return "member_unavailable"
        if assignment.mode == "owner" and owner != row.user_id:
            return "assignment_required"
        if assignment.mode == "member" and not assignment.consented_at:
            return "consent_required"
    else:
        return "assignment_required"
    if state == "connected":
        return None
    if state in {"connecting", "confirmation_required"}:
        return "authorization_incomplete"
    return "reconnect_required"


def resolve(
    db: Session, server: models.MCPServer, caller: Any
) -> tuple[models.UpstreamConnection, models.UpstreamAssignment | None]:
    """Choose one grant, never inheriting a machine creator's identity."""
    if caller is None or str(server.account_id) != str(caller.account_id):
        raise ConnectionUnavailableError("No upstream connection.")
    from preloop.services.runner_mcp import can_use, private

    if private(server) and not can_use(server, caller):
        raise ConnectionUnavailableError("No upstream connection.")
    agent = caller.managed_agent_id
    if caller.runtime_principal_type == "managed_agent":
        if not caller.runtime_principal_id or (
            agent and str(agent) != str(caller.runtime_principal_id)
        ):
            raise ConnectionUnavailableError(
                "Agent unavailable.", "assignment_required"
            )
        agent = caller.runtime_principal_id
    if agent or caller.api_key_id:
        selector, owner, personal_key = principal(db, server, agent, caller.api_key_id)
        if personal_key:
            if (
                not owner
                or str(owner) != str(caller.user_id)
                or caller.flow_execution_id
                or caller.runtime_session_id
                or caller.credential_type != "legacy"
            ):
                raise ConnectionUnavailableError(
                    "Member key is unavailable for this caller.", "assignment_required"
                )
            try:
                member(db, server, owner)
            except ConnectionUnavailableError as error:
                error.personal = True
                raise
            personal = owned(db, server, {"user_id": owner})
            if personal and personal.state == "connected":
                return personal, None
            raise ConnectionUnavailableError(
                "Sign-in required.", _state_reason(personal), personal=True
            )
        assignment = (
            db.query(models.UpstreamAssignment)
            .filter_by(server_id=server.id, **selector)
            .one_or_none()
        )
        row = (
            db.query(models.UpstreamConnection)
            .filter_by(id=assignment.connection_id, server_id=server.id)
            .one_or_none()
            if assignment
            else None
        )
        if private(server) and row and row.user_id != server.owner_user_id:
            raise ConnectionUnavailableError("No upstream connection.")
        if row and row.user_id:
            member(db, server, row.user_id)
        reason = machine_reason(
            selector, owner, assignment, row, True, row.state if row else None
        )
        if reason or not row:
            raise ConnectionUnavailableError(
                "Connection unavailable.", reason or "assignment_required"
            )
        return row, assignment
    else:
        if (
            not caller.user_id
            or caller.flow_execution_id
            or caller.runtime_session_id
            or caller.credential_type != "legacy"
        ):
            raise ConnectionUnavailableError(
                "An assigned machine connection is required.", "assignment_required"
            )
        row = owned(db, server, {"user_id": caller.user_id})
    if row is not None and row.user_id:
        # Membership is checked before state so a removed member never receives
        # a sign-in prompt that could not help.
        member(db, server, row.user_id)
    if row is None or row.state != "connected":
        raise ConnectionUnavailableError("Sign-in required.", _state_reason(row))
    return row, None


def clear_machine(db: Session, **selector: UUID) -> None:
    """Remove a machine's selections and grants without deleting a member grant."""
    if not (selector.get("api_key_id") or selector.get("agent_id")):
        raise ValueError("A machine ID is required.")
    for model in (models.UpstreamAssignment, models.UpstreamConnection):
        db.query(model).filter_by(**selector).delete(synchronize_session=False)


def assign(
    db: Session,
    server: models.MCPServer,
    *,
    agent_id: UUID | None,
    key_id: UUID | None,
    mode: str,
    user_id: UUID | None,
    token: str | None,
    assignment_checked: bool = False,
) -> UUID | None:
    """Replace a machine assignment and reset consent on every reassignment.

    Set assignment_checked only after comparing the expected assignment ID
    under the server lock. An explicit null means the caller was unassigned.
    """
    selector, owner, personal_key = principal(db, server, agent_id, key_id, lock=True)
    if personal_key:
        raise ConnectionUnavailableError(
            "This interactive MCP client key uses its member's own connection."
        )
    if token is not None and mode != "service":
        raise ConnectionUnavailableError("Only a dedicated connection takes a token.")
    # Older consoles save before starting OAuth, even on a retry. The server
    # revision alone cannot identify the assignment the administrator saw.
    if (
        mode == "service"
        and server.auth_type == "oauth"
        and token is None
        and not assignment_checked
    ):
        existing = db.scalar(
            select(models.UpstreamAssignment.id).filter_by(
                server_id=server.id, mode="service", **selector
            )
        )
        if existing is not None:
            raise AssignmentConflictError(
                "Refresh and review the dedicated connection in the updated console "
                "before retrying sign-in or replacing it."
            )
    if mode in {"owner", "member"}:
        target = owner if mode == "owner" else user_id
        if not target:
            raise ConnectionUnavailableError("Choose a member with an active account.")
        member(db, server, target)
        mode = "member"
        connection_owner = {"user_id": target}
    elif mode == "service":
        if server.auth_type != "oauth" and token is None:
            raise ConnectionUnavailableError("Supply a restricted credential.")
        if token is not None:
            _token_field(server.auth_type, server.auth_type == "oauth", token)
        connection_owner = selector
    elif mode != "unassigned":
        raise ConnectionUnavailableError("Unknown assignment mode.")
    # Validate the target and credential before removing even an orphaned grant.
    clear_machine(db, server_id=server.id, **selector)
    if mode == "unassigned":
        return None
    row = owned(db, server, connection_owner, create=True)
    assert row is not None
    if token is not None and mode == "service":
        write_token(server, row, token)
    assignment = models.UpstreamAssignment(
        server_id=server.id, connection_id=row.id, mode=mode, **selector
    )
    db.add(assignment)
    db.flush()
    return assignment.id


def consent(
    db: Session, server: models.MCPServer, assignment_id: UUID, user_id: UUID
) -> None:
    """Only the grant owner may consent to this specific assignment."""
    row = (
        db.query(models.UpstreamAssignment)
        .join(
            models.UpstreamConnection,
            models.UpstreamAssignment.connection_id == models.UpstreamConnection.id,
        )
        .filter(
            models.UpstreamAssignment.id == assignment_id,
            models.UpstreamAssignment.server_id == server.id,
            models.UpstreamAssignment.mode == "member",
            models.UpstreamConnection.user_id == user_id,
            models.UpstreamConnection.server_id == server.id,
        )
        .one_or_none()
    )
    if row is None:
        raise ConnectionUnavailableError("Assignment unavailable.")
    row.consented_at = datetime.now(timezone.utc)


def _display_state() -> Any:
    """An abandoned OAuth handshake becomes actionable at expiry."""
    connection = models.UpstreamConnection
    transaction = models.UpstreamMCPOAuthTransaction
    now = datetime.now(timezone.utc)
    pending = (
        select(transaction.id)
        .where(
            transaction.connection_id == connection.id,
            transaction.version == connection.version,
            transaction.expires_at > now,
        )
        .correlate(connection)
        .exists()
    )
    exchange_finished = connection.lease_until.is_(None) | (
        connection.lease_until <= now
    )
    return case(
        (
            (connection.state == "connecting") & ~pending & exchange_finished,
            "reconnect_required",
        ),
        else_=connection.state,
    )


class SignIn(NamedTuple):
    """Public grant state and a diagnostic only for unfinished authorizations."""

    state: ConnectionState
    sign_in_error: str | None = None


def _sign_in_fields() -> tuple[Any, ...]:
    """Select the pending transaction once, without fetching grant secrets."""
    connection = models.UpstreamConnection
    return (
        _display_state().label("state"),
        connection.state.label("stored_state"),
        connection.sign_in_error,
    )


def _sign_in(row: Any) -> SignIn:
    """Distinguish expired attempts from revoked or rejected credentials."""
    if row.state != "reconnect_required":
        return SignIn(row.state)
    from .upstream_mcp_oauth import authorization_error

    if row.stored_state == "connecting":
        return SignIn(row.state, "expired")
    return SignIn(
        row.state, authorization_error(row.sign_in_error) if row.sign_in_error else None
    )


def member_states(
    db: Session, user: models.User, server_ids: list[UUID]
) -> dict[UUID, SignIn]:
    """Read one member's display states for visible servers without loading secrets."""
    if (
        not isinstance(user, models.User)
        or getattr(user, "_auth_api_key", None) is not None
    ):
        return {}
    states = dict.fromkeys(server_ids, SignIn("disconnected"))
    if states:
        connection = models.UpstreamConnection
        rows = db.query(connection.server_id, *_sign_in_fields()).filter(
            connection.server_id.in_(states.keys()), connection.user_id == user.id
        )
        states.update({row.server_id: _sign_in(row) for row in rows})
    return states


def member_metadata(
    db: Session, server: models.MCPServer, user_id: UUID
) -> dict[str, Any]:
    """Read display fields without loading the upstream secret."""
    connection = models.UpstreamConnection
    row = (
        db.query(
            *_sign_in_fields(),
            connection.provider_identity,
            connection.last_used_at,
        )
        .filter(connection.server_id == server.id, connection.user_id == user_id)
        .one_or_none()
    )
    if row is None:
        return {"state": "disconnected"}
    return {
        **_sign_in(row)._asdict(),
        "provider_identity": row.provider_identity
        if row.state == "connected"
        else None,
        "last_used_at": row.last_used_at,
    }


def roster(db: Session, server: models.MCPServer) -> list[dict[str, Any]]:
    """Include members who have never created a credential."""
    rows = (
        db.query(
            models.User.id,
            models.User.username,
            member_label(models.User).label("display_name"),
            _display_state().label("state"),
            models.UpstreamConnection.last_used_at,
            models.UpstreamConnection.expired_attempts,
        )
        .outerjoin(
            models.UpstreamConnection,
            (models.UpstreamConnection.user_id == models.User.id)
            & (models.UpstreamConnection.server_id == server.id),
        )
        .filter(
            models.User.account_id == server.account_id, models.User.is_active.is_(True)
        )
        .order_by(func.lower(member_label(models.User)), models.User.id)
    )
    return [
        {
            "user_id": row.id,
            "username": row.username,
            "display_name": row.display_name,
            "state": row.state or "disconnected",
            "last_used_at": row.last_used_at,
            "expired_attempts": row.expired_attempts or 0,
        }
        for row in rows
    ]


def revoke(db: Session, server: models.MCPServer, user_id: UUID) -> None:
    """Removing the credential also removes pending sign-ins and assignments."""
    row = owned(db, server, {"user_id": user_id})
    if row:
        db.delete(row)


def revoke_member(db: Session, server: models.MCPServer, user_id: UUID) -> None:
    """Retain the sign-in notice and last use, discard all authority and secrets."""
    row = owned(db, server, {"user_id": user_id})
    if row is None:
        return
    db.query(models.UpstreamMCPOAuthTransaction).filter_by(connection_id=row.id).delete(
        synchronize_session=False
    )
    db.query(models.UpstreamAssignment).filter_by(connection_id=row.id).delete(
        synchronize_session=False
    )
    row.encrypted_config = row.provider_identity = None
    row.sign_in_error = row.attempt_id = None
    row.lease_id = row.lease_until = row.retry_at = None
    row.version += 1
    row.authorization_id = uuid4()
    row.state = "reconnect_required"


def assignments(
    db: Session, server: models.MCPServer, **filters: Any
) -> list[dict[str, Any]]:
    """Return only assignment metadata for the selected machine or member."""
    query = (
        db.query(
            models.UpstreamAssignment,
            *_sign_in_fields(),
            models.UpstreamConnection.user_id,
            models.ManagedAgent.display_name,
            models.ApiKey.name,
        )
        .outerjoin(
            models.ManagedAgent,
            models.ManagedAgent.id == models.UpstreamAssignment.agent_id,
        )
        .outerjoin(
            models.ApiKey, models.ApiKey.id == models.UpstreamAssignment.api_key_id
        )
        .join(
            models.UpstreamConnection,
            models.UpstreamConnection.id == models.UpstreamAssignment.connection_id,
        )
        .filter(models.UpstreamAssignment.server_id == server.id)
    )
    if "user_id" in filters:
        query = query.filter(
            models.UpstreamConnection.user_id == filters.pop("user_id")
        )
    for key, value in filters.items():
        query = query.filter(getattr(models.UpstreamAssignment, key) == value)
    return [
        {
            "id": row.UpstreamAssignment.id,
            "mode": row.UpstreamAssignment.mode,
            "agent_id": row.UpstreamAssignment.agent_id,
            "api_key_id": row.UpstreamAssignment.api_key_id,
            "user_id": row.user_id,
            "consented_at": row.UpstreamAssignment.consented_at,
            "principal_name": row.display_name or row.name,
            **(
                _sign_in(row)._asdict()
                if row.UpstreamAssignment.mode == "service"
                else {}
            ),
        }
        for row in query
    ]


def clear_keys(db: Session, key_ids: list[Any], *, account_id: Any) -> None:
    """Remove grants in the same transaction as bulk revocation."""
    for model in (models.UpstreamAssignment, models.UpstreamConnection):
        db.query(model).filter(
            model.api_key_id.in_(key_ids),
            model.server_id.in_(
                select(models.MCPServer.id).filter_by(account_id=account_id)
            ),
        ).delete(synchronize_session=False)


@event.listens_for(Session, "after_flush")
def _clear_revoked_keys(db: Session, flush_context: Any) -> None:
    """Cover single-key, runtime and offboarding revocations in their transaction."""
    revoked: dict[UUID, list[Any]] = {}
    for key in db.dirty:
        if (
            isinstance(key, models.ApiKey)
            and False in inspect(key).attrs.is_active.history.added
        ):
            revoked.setdefault(key.account_id, []).append(key.id)
    for account_id, ids in revoked.items():
        clear_keys(db, ids, account_id=account_id)


def visible_agent(db: Session, user: models.User, agent_id: UUID) -> bool:
    """Check agent visibility on management requests and OAuth returns."""
    from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable

    agent = (
        db.query(models.ManagedAgent)
        .filter_by(account_id=user.account_id, id=agent_id)
        .one_or_none()
    )
    return bool(agent and filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent]))


def machine_roster(
    db: Session,
    server: models.MCPServer,
    user: models.User,
    *,
    kind: str | None = None,
    principal_id: UUID | None = None,
    include_bindings: bool = False,
) -> list[dict[str, Any]]:
    """Apply the dispatch checks to metadata, including never-used callers."""
    from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable

    if user.account_id != server.account_id:
        return []
    agents = db.query(models.ManagedAgent).filter_by(
        account_id=server.account_id, lifecycle_state="active"
    )
    # A linked transport cannot become a standalone caller when its context
    # goes stale or its agent is hidden from the operator.
    keys = _eligible_keys(db, server.account_id).populate_existing()
    if principal_id:
        agents = agents.filter_by(id=principal_id)
        keys = keys.filter_by(id=principal_id)
    callers = []
    flow_limits: dict[UUID, set[str]] = {}
    if kind != "key":
        for agent in filter_viewable(db, user, VISIBLE_MANAGED_AGENT, agents.all()):
            callers.append(
                (
                    "agent",
                    agent.id,
                    agent.display_name,
                    agent.owner_user_id,
                    False,
                    agent.tool_set_id,
                )
            )
    if kind != "agent":
        for item in keys:
            if not _standalone_key(item):
                continue
            context = item.context_data or {}
            personal = _personal_key(item)
            if include_bindings and context.get("allowed_mcp_tools") is not None:
                from preloop.services.dynamic_fastmcp import (
                    flow_allowed_tool_names,
                    flow_tool_names,
                )

                flow_limits[item.id] = flow_allowed_tool_names(
                    flow_tool_names(context["allowed_mcp_tools"])
                )
            callers.append(
                ("key", item.id, item.name, item.user_id, personal, item.tool_set_id)
            )
    if not callers:
        return []
    active = set(
        db.scalars(
            select(models.User.id).filter_by(
                account_id=server.account_id, is_active=True
            )
        )
    )
    choices = db.query(models.UpstreamAssignment).filter_by(server_id=server.id)
    grants_query = db.query(models.UpstreamConnection, _display_state()).filter(
        models.UpstreamConnection.server_id == server.id
    )
    if principal_id:
        field = "agent_id" if kind == "agent" else "api_key_id"
        choices = choices.filter_by(**{field: principal_id})
        owner = callers[0][3]
        grants_query = grants_query.filter(
            or_(
                models.UpstreamConnection.id.in_(
                    choices.with_entities(models.UpstreamAssignment.connection_id)
                ),
                models.UpstreamConnection.user_id == owner
                if owner and callers[0][4]
                else false(),
            )
        )
    assignments_by_id = {(a.agent_id, a.api_key_id): a for a in choices}
    grants = {r.id: (r, state) for r, state in grants_query}
    members = {r.user_id: (r, state) for r, state in grants.values() if r.user_id}
    result = []
    for caller_kind, uid, name, owner, personal, binding in callers:
        agent_id, key_id = (uid, None) if caller_kind == "agent" else (None, uid)
        assignment = assignments_by_id.get((agent_id, key_id))
        row, state = (
            grants.get(assignment.connection_id, (None, None))
            if assignment
            else (None, None)
        )
        mode = assignment.mode if assignment else "unassigned"
        if personal:
            row, state = members.get(owner, (None, "disconnected"))
            mode = "personal"
            if owner not in active:
                state = "member_unavailable"
        else:
            selector = {"agent_id" if agent_id else "api_key_id": uid}
            reason = machine_reason(
                selector,
                owner,
                assignment,
                row,
                bool(row and row.user_id in active),
                state,
            )
            if reason == "assignment_required":
                state = "assignment_required" if assignment else "disconnected"
                row = None
            elif reason in {"member_unavailable", "consent_required"}:
                state = reason
        result.append(
            dict(
                kind=caller_kind,
                principal_id=uid,
                principal_name=name,
                mode=mode,
                credential_kind=(
                    "key"
                    if row.is_service_key or server.auth_type != "oauth"
                    else "oauth"
                )
                if row and mode == "service"
                else None,
                state=state or "disconnected",
                sign_in_error=(
                    "expired" if row.state == "connecting" else row.sign_in_error
                )
                if row and mode == "service" and state == "reconnect_required"
                else None,
                user_id=owner if personal else row.user_id if row else None,
                id=assignment.id if assignment else None,
                consented_at=assignment.consented_at if assignment else None,
                agent_id=agent_id,
                api_key_id=key_id,
                last_used_at=row.last_used_at if row else None,
                provider_identity=row.provider_identity
                if row
                and mode == "service"
                and not row.is_service_key
                and server.auth_type == "oauth"
                and state in {"connected", "confirmation_required"}
                else None,
                authorization_id=row.authorization_id
                if row and not row.is_service_key and state == "confirmation_required"
                else None,
                **(
                    {
                        "tool_set_id": binding,
                        "caller_user_id": owner,
                        "flow_tools": flow_limits.get(key_id) if key_id else None,
                    }
                    if include_bindings
                    else {}
                ),
            )
        )
    return sorted(result, key=lambda r: r["principal_name"].casefold())


def mode_change(db: Session, server_id: UUID, user: models.User) -> dict[str, Any]:
    """Simulate both sides of the mode switch without loading credentials.

    Both update paths discard all individual grants on a mode change. Hence
    the per-member side is empty when switching away from shared.
    """
    from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, filter_viewable
    from . import oauth_mcp_connection, tool_sets

    model = models.MCPServer
    server = (
        db.query(model)
        .options(
            load_only(
                model.id,
                model.account_id,
                model.connection_mode,
                model.name,
                model.tool_prefix,
                model.grant_revision,
                model.auth_type,
            )
        )
        .filter_by(id=server_id, account_id=user.account_id)
        .one_or_none()
    )
    if not server or not filter_viewable(db, user, VISIBLE_MCP_SERVER, [server]):
        raise ConnectionUnavailableError("Server unavailable.")
    prefix = f"{server.tool_prefix}_" if server.tool_prefix else ""
    tool, config = models.MCPTool, models.ToolConfiguration
    disabled = (
        select(config.id)
        .where(
            config.account_id == server.account_id,
            config.mcp_server_id == server_id,
            config.tool_source == "mcp",
            config.managed_agent_id.is_(None),
            config.is_enabled.is_(False),
            or_(
                config.upstream_name == tool.name,
                config.upstream_name.is_(None)
                & (config.tool_name == prefix + tool.name),
            ),
        )
        .exists()
    )
    inventory = db.execute(
        select(tool.name, tool.shadowed | disabled).where(
            tool.mcp_server_id == server_id
        )
    ).all()
    tools = {name for name, unavailable in inventory if not unavailable}
    callers: list[dict[str, Any]] = []

    def reaches_server(
        surface: tool_sets.ToolSurface | None,
        agent_id: UUID | None,
        flow_tools: set[str] | None,
    ) -> bool:
        """Use explicit selections until discovery supplies tools and read hints."""
        candidates = (
            None
            if flow_tools is None
            else {
                name.removeprefix(prefix)
                for name in flow_tools
                if name.startswith(prefix)
            }
        )
        if inventory:
            eligible = tools if candidates is None else tools & candidates
            return (
                bool(eligible)
                if surface is None
                else any(surface.allows(server_id, name) for name in eligible)
            )
        if surface is None:
            return candidates is None or bool(candidates)
        # Missing inventory is not evidence that access is impossible. Intersect
        # named selections, treating a whole-server selection as a wildcard.
        denied: set[str] = set()
        # A private ceiling includes only reads with a current positive hint.
        # Before discovery, retain its reviewed names as possible impact only.
        pending_reads: set[str] = set()
        if agent_id:
            selection = db.scalar(
                select(models.AgentAccess.selection).filter_by(
                    account_id=user.account_id, agent_id=agent_id
                )
            )
            if selection:
                pending_reads = {
                    name
                    for sid, name in [
                        *selection["reads"],
                        *selection.get("treat_as_read", []),
                    ]
                    if UUID(sid) == server_id
                }
        layers = [surface]
        while layers:
            layer = layers.pop()
            layers.extend(layer.inherited)
            if not layer.enabled:
                return False
            denied.update(
                name
                for (sid, name), rule in layer.rules.items()
                if sid == server_id and name and rule == "deny"
            )
            if (server_id, None) in layer.members:
                continue
            names = {name for sid, name in layer.members if sid == server_id and name}
            if layer is surface:
                names.update(pending_reads)
            candidates = names if candidates is None else candidates & names
        return candidates is None or bool(candidates - denied)

    def include(
        kind: str,
        name: str,
        state: str,
        uid: UUID | None = None,
        binding: UUID | None = None,
        member_id: UUID | None = None,
        flow_tools: set[str] | None = None,
    ) -> None:
        """Exclude callers whose assigned tool sets prevent reaching this server."""
        agent_id = uid if kind == "agent" else None
        try:
            surface = tool_sets.resolve(
                db, user.account_id, binding, None, user_id=member_id, agent_id=agent_id
            )
        except LookupError:
            return
        if not reaches_server(surface, agent_id, flow_tools):
            return
        callers.append(
            dict(
                kind=kind,
                name=name,
                principal_id=uid,
                state=state
                if server.connection_mode == "per_member"
                else "disconnected",
            )
        )

    members = roster(db, server)
    states = {m["user_id"]: m["state"] for m in members}
    for m in members:
        include("member", m["display_name"], m["state"], member_id=m["user_id"])
    for machine in machine_roster(db, server, user, include_bindings=True):
        personal = machine["mode"] == "personal"
        include(
            "client" if personal else machine["kind"],
            machine["principal_name"],
            machine["state"],
            machine["principal_id"],
            machine["tool_set_id"],
            machine["caller_user_id"],
            machine["flow_tools"],
        )
    # The directory retains disconnected clients to preserve their ceilings.
    clients = oauth_mcp_connection.connection_query(
        account_id=user.account_id, user_id=None, include_status=True
    )
    for client in db.execute(clients).mappings():
        if client["usable"] and client["user_id"] in states:
            include(
                "client",
                f"{client['client_name'] or 'OAuth client'} ({client['user_name']})",
                states[client["user_id"]],
                binding=client["tool_set_id"],
                member_id=client["user_id"],
            )

    def bindings(model: Any) -> list[str]:
        """Get stable IDs for the rows that changing the binding would remove."""
        query = select(model.id).filter_by(server_id=server_id)
        if model is models.UpstreamMCPOAuthTransaction:
            query = query.filter(model.connection_id.is_not(None))
        return sorted(str(uid) for uid in db.scalars(query))

    grants = bindings(models.UpstreamConnection)
    assignments = bindings(models.UpstreamAssignment)
    pending = bindings(models.UpstreamMCPOAuthTransaction)
    review = json.dumps(
        [
            server.grant_revision,
            grants,
            assignments,
            pending,
            sorted(json.dumps(c, default=str, sort_keys=True) for c in callers),
        ],
        default=str,
    )
    return dict(
        callers=callers,
        grants=len(grants),
        assignments=len(assignments),
        pending=len(pending),
        review=hashlib.sha256(review.encode()).hexdigest(),
    )

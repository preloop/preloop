"""Resolve upstream grants from authenticated principals under a server lock."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.utils.encryption import decrypt_value, encrypt_value


if TYPE_CHECKING:
    from preloop.models.schemas.mcp_server import ConnectionState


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

    def __init__(self, message: str, reason: str = "sign_in_required") -> None:
        super().__init__(message)
        self.reason = reason


def _state_reason(row: models.UpstreamConnection | None) -> str:
    """Map a non-connected grant to the recovery the caller needs."""
    if row is None or row.state == "disconnected":
        return "sign_in_required"
    if row.state == "connecting":
        return "authorization_incomplete"
    return "reconnect_required"


class UnassignedKeyError(ConnectionUnavailableError):
    """An ordinary API key needs an explicit connection assignment."""

    def __init__(self, key_id: UUID) -> None:
        super().__init__("No upstream connection assigned.", "assignment_required")
        self.key_id = key_id


def record_use(db: Session, row: models.UpstreamConnection) -> None:
    """Record the last dispatch through this credential."""
    row.last_used_at = datetime.now(timezone.utc)
    db.commit()


def mark_rejected(
    db: Session, server_id: UUID, connection_id: UUID, version: int
) -> None:
    """A stale 401 cannot invalidate a credential the member already replaced."""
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


def principal(
    db: Session, server: models.MCPServer, agent_id: UUID | None, key_id: UUID | None
) -> tuple[dict[str, UUID], UUID | None, bool]:
    """Resolve a machine and its current owner within the server's account."""
    if agent_id is not None:
        agent = (
            db.query(models.ManagedAgent)
            .filter_by(id=agent_id, account_id=server.account_id)
            .one_or_none()
        )
        if agent:
            return {"agent_id": agent.id}, agent.owner_user_id, False
    elif key_id is not None:
        key = (
            db.query(models.ApiKey)
            .filter_by(id=key_id, account_id=server.account_id, is_active=True)
            .one_or_none()
        )
        if key:
            personal = bool(
                key.user_id
                and (key.context_data or {}).get("interactive_member_id")
                == str(key.user_id)
            )
            return {"api_key_id": key.id}, key.user_id, personal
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
    if row.api_key_id is not None:
        key = (
            db.query(models.ApiKey)
            .filter_by(id=row.api_key_id, account_id=server.account_id)
            .populate_existing()
            .one_or_none()
        )
        if not key or not key.is_valid():
            return None
        context = key.context_data or {}
        runtime = context.get("runtime_principal") or {}
        if (
            context.get("managed_agent_id")
            or (isinstance(runtime, dict) and runtime.get("type") == "managed_agent")
            or (
                key.user_id and context.get("interactive_member_id") == str(key.user_id)
            )
        ):
            return None
    elif (
        not db.query(models.ManagedAgent.id)
        .filter_by(
            id=row.agent_id, account_id=server.account_id, lifecycle_state="active"
        )
        .first()
    ):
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


def write_token(
    server: models.MCPServer, row: models.UpstreamConnection, value: str
) -> None:
    """Replace a bearer or API key. The caller commits the transaction."""
    field = {"bearer": "token", "api_key": "api_key"}.get(server.auth_type)
    if not field or not value.strip() or "\r" in value or "\n" in value:
        raise ConnectionUnavailableError(
            "Supply a valid token for this authentication type."
        )
    row.encrypted_config = encrypt_value(json.dumps({field: value}))
    row.state = "connected"
    row.sign_in_error = None
    row.version += 1
    row.authorization_id = uuid4()


def resolve(
    db: Session, server: models.MCPServer, caller: Any
) -> models.UpstreamConnection:
    """Choose one grant, never inheriting a machine creator's identity."""
    if caller is None or str(server.account_id) != str(caller.account_id):
        raise ConnectionUnavailableError("No upstream connection.")
    agent = caller.managed_agent_id
    if caller.runtime_principal_type == "managed_agent":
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
            member(db, server, owner)
            personal = owned(db, server, {"user_id": owner})
            if personal and personal.state == "connected":
                return personal
            raise ConnectionUnavailableError(
                "Sign-in required.", _state_reason(personal)
            )
        assignment = (
            db.query(models.UpstreamAssignment)
            .filter_by(server_id=server.id, **selector)
            .one_or_none()
        )
        if assignment is None:
            if "api_key_id" in selector:
                raise UnassignedKeyError(selector["api_key_id"])
            raise ConnectionUnavailableError(
                "No upstream connection assigned.", "assignment_required"
            )
        row = (
            db.query(models.UpstreamConnection)
            .filter_by(id=assignment.connection_id, server_id=server.id)
            .one_or_none()
        )
        if row is not None and row.user_id:
            # Removal wins over consent: a removed member can never consent.
            member(db, server, row.user_id)
        if (
            row is not None
            and assignment.mode == "member"
            and row.user_id
            and not assignment.consented_at
        ):
            raise ConnectionUnavailableError(
                "Connection assignment requires consent.", "consent_required"
            )
        if row is None or not (
            (
                assignment.mode == "service"
                and (
                    (agent and str(row.agent_id) == str(agent))
                    or (not agent and str(row.api_key_id) == str(caller.api_key_id))
                )
            )
            or (assignment.mode == "owner" and owner and owner == row.user_id)
            or (assignment.mode == "member" and row.user_id and assignment.consented_at)
        ):
            raise ConnectionUnavailableError(
                "Connection assignment is unavailable.", "assignment_required"
            )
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
        if row is not None and not row.user_id:
            # A machine grant is repaired by an administrator, not the caller.
            raise ConnectionUnavailableError(
                "Assigned connection is not connected.", "assignment_required"
            )
        raise ConnectionUnavailableError("Sign-in required.", _state_reason(row))
    return row


def assign(
    db: Session,
    server: models.MCPServer,
    *,
    agent_id: UUID | None,
    key_id: UUID | None,
    mode: str,
    user_id: UUID | None,
    token: str | None,
) -> None:
    """Replace a machine assignment and reset consent on every reassignment."""
    selector, owner, personal_key = principal(db, server, agent_id, key_id)
    if personal_key:
        raise ConnectionUnavailableError(
            "This interactive MCP client key uses its member's own connection."
        )
    previous = (
        db.query(models.UpstreamAssignment)
        .filter_by(server_id=server.id, **selector)
        .one_or_none()
    )
    if previous:
        db.delete(previous)
        db.flush()
    if mode == "unassigned":
        return
    if mode in {"owner", "member"}:
        target = owner if mode == "owner" else user_id
        if not target:
            raise ConnectionUnavailableError("Choose a member with an active account.")
        member(db, server, target)
        connection_owner = {"user_id": target}
    elif mode == "service":
        connection_owner = selector
    else:
        raise ConnectionUnavailableError("Unknown assignment mode.")
    row = owned(db, server, connection_owner, create=True)
    assert row is not None
    if token and mode == "service":
        write_token(server, row, token)
    db.add(
        models.UpstreamAssignment(
            server_id=server.id, connection_id=row.id, mode=mode, **selector
        )
    )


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
            _display_state().label("state"),
            models.UpstreamConnection.last_used_at,
        )
        .outerjoin(
            models.UpstreamConnection,
            (models.UpstreamConnection.user_id == models.User.id)
            & (models.UpstreamConnection.server_id == server.id),
        )
        .filter(
            models.User.account_id == server.account_id, models.User.is_active.is_(True)
        )
        .order_by(models.User.username)
    )
    return [
        {
            "user_id": row.id,
            "username": row.username,
            "state": row.state or "disconnected",
            "last_used_at": row.last_used_at,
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
    row.sign_in_error = None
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

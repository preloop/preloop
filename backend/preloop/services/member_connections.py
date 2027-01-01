"""Public refusal and dispatch-time checks for upstream identities."""

import os
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import upstream_connections as connections


# Recovery copy per refusal reason. Only the first three are fixed by the caller
# signing in, so only those carry a connect link. Messages name the server, never
# a person, credential or provider account.
_RECOVERY = {
    "sign_in_required": "Connect your {name} account: {link}",
    "authorization_incomplete": (
        "Sign-in to {name} was started but the provider has not finished "
        "authorizing it. Complete or restart the sign-in at {link}"
    ),
    "reconnect_required": (
        "Your {name} sign-in was rejected, expired or revoked. Reconnect at {link}"
    ),
    "retry_later": (
        "A {name} sign-in refresh is already in progress. Try again shortly; "
        "reconnecting is not needed."
    ),
    "consent_required": (
        "This caller is assigned to a member's {name} connection, but that member "
        "has not consented to the assignment yet."
    ),
    "member_unavailable": (
        "The {name} connection selected for this call belongs to someone who is "
        "no longer an active member of this account."
    ),
}


class SignInRequiredError(Exception):
    """Client-safe recovery information for an unavailable connection.

    Args:
        server_id: Upstream MCP server id.
        server_name: Display name of the server.
        key_id: API key that lacks an explicit assignment, if any.
        agent_id: Managed agent responsible for the call, if any.
        reason: A ``ConnectionUnavailableError.reason`` or ``retry_later``.
    """

    def __init__(
        self,
        server_id: str,
        server_name: str,
        *,
        key_id: UUID | None = None,
        agent_id: UUID | None = None,
        reason: str = "sign_in_required",
    ) -> None:
        self.server_id = server_id
        base = os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
        machine = key_id is not None or agent_id is not None
        if machine and reason == "sign_in_required":
            reason = "assignment_required"
        if reason not in _RECOVERY and reason != "assignment_required":
            reason = "assignment_required" if machine else "sign_in_required"
        self.reason = reason
        self.link: str | None = None
        self.identity = {"mode": "per_member", "state": reason}
        self.details: dict[str, Any] = {
            "code": f"upstream_{reason}",
            "server_id": server_id,
        }
        if reason == "assignment_required":
            if agent_id:
                self.link = f"{base}/console/agents/{agent_id}?tab=credentials&assign={server_id}"
            elif key_id:
                self.link = (
                    f"{base}/console/settings/api-keys/{key_id}?assign={server_id}"
                )
            message = f"Ask an admin to connect this caller to {server_name}."
            if self.link:
                self.details["assignment_url"] = self.link
                message += f" {self.link}"
            super().__init__(message)
            return
        if machine and reason != "retry_later":
            recovery = {
                "consent_required": f"Waiting for the member to allow this caller on {server_name}.",
                "member_unavailable": "The member is no longer active. Ask an admin to reassign this caller.",
                "authorization_incomplete": f"Sign-in to {server_name} is incomplete. Ask an admin or the member to finish sign-in.",
                "reconnect_required": f"The credential for {server_name} expired or was rejected. Ask an admin or the member to reconnect.",
            }
            super().__init__(recovery[reason])
            return
        if reason in {
            "sign_in_required",
            "authorization_incomplete",
            "reconnect_required",
        }:
            self.link = f"{base}/console/tools?connect={server_id}"
            self.details["connect_url"] = self.link
        else:
            self.link = None
        super().__init__(_RECOVERY[reason].format(name=server_name, link=self.link))


def select_connection(
    db: Session, server: models.MCPServer, caller: Any
) -> tuple[dict[str, Any], dict[str, str], int]:
    """Build the outbound configuration from just this principal's grant."""
    agent = getattr(caller, "managed_agent_id", None)
    if getattr(caller, "runtime_principal_type", None) == "managed_agent":
        agent = caller.runtime_principal_id
    key = getattr(caller, "api_key_id", None) if not agent else None
    try:
        row, assignment = connections.resolve(db, server, caller)
    except connections.ConnectionUnavailableError as exc:
        raise SignInRequiredError(
            str(server.id),
            server.name,
            reason=exc.reason,
            agent_id=agent,
            key_id=None if exc.personal else key,
        ) from None
    auth = connections.credentials(row)
    required = {
        "basic": "basic_credentials",
        "bearer": "token",
        "api_key": "api_key",
        "oauth": "access_token",
    }.get(server.auth_type)
    if row.is_service_key:
        if (
            server.auth_type != "oauth"
            or not assignment
            or assignment.mode != "service"
            or row.user_id
        ):
            raise SignInRequiredError(
                str(server.id),
                server.name,
                reason="assignment_required",
                agent_id=agent,
                key_id=key,
            )
        required = "api_key"
    if not required or not auth.get(required):
        # A "connected" row without a token means the provider never completed
        # the grant, which is distinct from never having signed in.
        raise SignInRequiredError(
            str(server.id),
            server.name,
            reason="authorization_incomplete",
            agent_id=agent,
            key_id=key if assignment else None,
        )
    # Connection-wide options also govern member calls. Tokens come exclusively
    # from the selected row, even when the discovery grant has the same type.
    config = server.auth_config or {}
    if row.is_service_key and config.get("introspection") is not None:
        # The introspection secret is encrypted with the server registration.
        from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth

        config = crud_upstream_mcp_oauth.config_for_edit(db, server)
    options = {
        k: v
        for k, v in config.items()
        if k
        in {
            "introspection",
            "key_in",
            "key_name",
            "send_identity_headers",
            "send_instance_id",
            "approval_workflow",
            "on_insufficient_scope",
        }
    }
    identity = {
        "mode": "member" if row.user_id else "service",
        "connection_id": str(row.id),
        "authorization_id": str(row.authorization_id),
    }
    if row.user_id:
        identity["user_id"] = str(row.user_id)
        identity["source"] = "assigned_member" if assignment else "member"
        identity["owner_kind"] = "member"
        identity["owner_id"] = str(row.user_id)
    else:
        identity["source"] = "agent_owned" if row.agent_id else "key_owned"
        identity["owner_kind"] = "agent" if row.agent_id else "key"
        identity["owner_id"] = str(row.agent_id or row.api_key_id)
    if row.is_service_key:
        identity["credential_kind"] = "key"
        if server.agent_key_header == "Authorization":
            auth = {"token": auth["api_key"]}
        else:
            auth = {"api_key": auth["api_key"]}
            options["key_name"] = server.agent_key_header
    if assignment:
        identity["assignment_id"] = str(assignment.id)
        identity["assignment_mode"] = assignment.mode
    return {**auth, **options}, identity, row.version


def check_dispatch(
    db: Session, snapshot: Any, caller: Any, *, touch: bool = False
) -> bool:
    """Revalidate mode, assignment and revocation after connection or approval waits."""
    server = crud.crud_mcp_server.get_visible(
        db, id=UUID(snapshot.client_config["server_id"]), account_id=snapshot.account_id
    )
    if (
        server is None
        or server.status != "active"
        or str(server.grant_revision) != snapshot.grant_revision
    ):
        return False
    from preloop.services.runner_mcp import private
    from preloop.models.crud.server_access import dispatch_allowed

    if private(server) and not dispatch_allowed(db, server, caller):
        return False
    if server.connection_mode == "shared":
        return bool(snapshot.identity.get("mode") == "shared")
    try:
        row, assignment = connections.resolve(db, server, caller)
    except connections.ConnectionUnavailableError:
        return False
    if (
        (str(assignment.id) if assignment else None)
        != snapshot.identity.get("assignment_id")
        or str(row.authorization_id) != snapshot.identity.get("authorization_id")
        or str(row.id) != snapshot.identity.get("connection_id")
        or (
            (server.auth_type != "oauth" or row.is_service_key)
            and row.version != snapshot.connection_version
        )
    ):
        return False
    if touch:
        connections.record_use(db, row)
    return True


def matches_approval(identity: dict[str, str], approved: dict[str, str] | None) -> bool:
    """Compare older approvals using their original grant fields and live checks."""
    if not approved:
        return identity.get("mode") == "shared"
    if "source" in approved:
        return identity == approved
    return {
        k: v
        for k, v in identity.items()
        if k
        not in {"source", "owner_kind", "owner_id", "assignment_id", "assignment_mode"}
    } == approved


def machine_recovery(identity: dict[str, str], caller: Any) -> dict[str, Any]:
    """Route refresh and provider errors to the original machine caller."""
    if not identity.get("assignment_id"):
        return {}
    agent = caller.managed_agent_id
    if caller.runtime_principal_type == "managed_agent":
        agent = caller.runtime_principal_id
    return {"agent_id": agent} if agent else {"key_id": caller.api_key_id}

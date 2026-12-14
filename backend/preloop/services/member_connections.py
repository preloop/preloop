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
        "{name} is temporarily refusing to refresh this sign-in. Try again later; "
        "reconnecting is not needed."
    ),
    "consent_required": (
        "This key is assigned to a member's {name} connection, but that member "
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
        reason: A ``ConnectionUnavailableError.reason`` or ``retry_later``.
    """

    def __init__(
        self,
        server_id: str,
        server_name: str,
        *,
        key_id: UUID | None = None,
        reason: str = "sign_in_required",
    ) -> None:
        self.server_id = server_id
        base = os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
        if key_id is not None:
            reason = "assignment_required"
        if reason not in _RECOVERY and reason != "assignment_required":
            reason = "sign_in_required"
        self.reason = reason
        self.link: str | None = None
        self.identity = {"mode": "per_member", "state": reason}
        self.details: dict[str, Any] = {
            "code": f"upstream_{reason}",
            "server_id": server_id,
        }
        if reason == "assignment_required":
            if key_id is not None:
                self.link = (
                    f"{base}/console/settings/api-keys/{key_id}?assign={server_id}"
                )
                self.details["assignment_url"] = self.link
                super().__init__(
                    f"This key has no connection assigned for {server_name}. "
                    f"An administrator can assign one at {self.link}"
                )
            else:
                self.link = None
                super().__init__(
                    f"This caller has no usable {server_name} connection assigned. "
                    "A personal sign-in never authorizes an agent or another key; "
                    "an administrator must assign one explicitly."
                )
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
    try:
        row = connections.resolve(db, server, caller)
    except connections.UnassignedKeyError as exc:
        raise SignInRequiredError(
            str(server.id), server.name, key_id=exc.key_id
        ) from None
    except connections.ConnectionUnavailableError as exc:
        raise SignInRequiredError(
            str(server.id), server.name, reason=exc.reason
        ) from None
    auth = connections.credentials(row)
    required = {"bearer": "token", "api_key": "api_key", "oauth": "access_token"}.get(
        server.auth_type
    )
    if not required or not auth.get(required):
        # A "connected" row without a token means the provider never completed
        # the grant, which is distinct from never having signed in.
        raise SignInRequiredError(
            str(server.id),
            server.name,
            reason="authorization_incomplete" if row.user_id else "assignment_required",
        )
    # Connection-wide options also govern member calls. Tokens come exclusively
    # from the selected row, even when the discovery grant has the same type.
    options = {
        k: v
        for k, v in (server.auth_config or {}).items()
        if k
        in {
            "introspection",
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
    if server.connection_mode == "shared":
        return snapshot.identity == {"mode": "shared"}
    try:
        row = connections.resolve(db, server, caller)
    except connections.ConnectionUnavailableError:
        return False
    if (
        str(row.authorization_id) != snapshot.identity.get("authorization_id")
        or str(row.id) != snapshot.identity.get("connection_id")
        or (server.auth_type != "oauth" and row.version != snapshot.connection_version)
    ):
        return False
    if touch:
        connections.record_use(db, row)
    return True

"""Public refusal and dispatch-time checks for upstream identities."""

import os
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import upstream_connections as connections


class SignInRequiredError(Exception):
    """Client-safe recovery information for an unavailable connection."""

    def __init__(
        self, server_id: str, server_name: str, *, key_id: UUID | None = None
    ) -> None:
        self.server_id = server_id
        base = os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
        self.identity = {"mode": "per_member", "state": "sign_in_required"}
        if key_id is not None:
            self.link = f"{base}/console/settings/api-keys/{key_id}?assign={server_id}"
            self.identity["state"] = "assignment_required"
            self.details = {
                "code": "upstream_assignment_required",
                "server_id": server_id,
                "assignment_url": self.link,
            }
            super().__init__(
                f"This key has no connection assigned for {server_name}. "
                f"An administrator can assign one at {self.link}"
            )
            return
        self.link = f"{base}/console/tools?connect={server_id}"
        self.details = {
            "code": "upstream_sign_in_required",
            "server_id": server_id,
            "connect_url": self.link,
        }
        super().__init__(f"Connect your {server_name} account: {self.link}")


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
    except connections.ConnectionUnavailableError:
        raise SignInRequiredError(str(server.id), server.name) from None
    auth = connections.credentials(row)
    required = {"bearer": "token", "api_key": "api_key", "oauth": "access_token"}.get(
        server.auth_type
    )
    if not required or not auth.get(required):
        raise SignInRequiredError(str(server.id), server.name)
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

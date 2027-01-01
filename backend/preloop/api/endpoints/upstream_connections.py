"""Member sign-in, connection metadata and explicit machine assignments."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import crud, models
from preloop.models.crud import tool_sets, upstream_connections as connections
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, filter_viewable

router = APIRouter(tags=["Upstream connections"])


def interactive(
    current_user: models.User = Depends(get_current_active_user),
) -> models.User:
    """Require the member's console sign-in to change or delegate credentials."""
    if (
        not isinstance(current_user, models.User)
        or getattr(current_user, "_auth_api_key", None) is not None
    ):
        raise HTTPException(
            403, "Sign in to the console to manage upstream connections."
        )
    return current_user


def require_admin(db: Session, user: models.User) -> None:
    """Connection assignments require account administration in all editions."""

    interactive(user)
    if not tool_sets.can_manage(db, user):
        raise HTTPException(403, "An account administrator is required.")


def server_for_member(
    server_id: UUID,
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> models.MCPServer:
    """Read the visible server under the connection lifecycle lock."""
    try:
        server = connections.locked_server(db, server_id, current_user.account_id)
    except connections.ConnectionUnavailableError:
        raise HTTPException(404, "Server unavailable.") from None
    from preloop.services.runner_mcp import can_use

    if not can_use(server, current_user) or not filter_viewable(
        db, current_user, VISIBLE_MCP_SERVER, [server]
    ):
        raise HTTPException(404, "Server unavailable.")
    return server


class TokenInput(BaseModel):
    """Write-only upstream secret."""

    token: SecretStr


class AssignmentInput(BaseModel):
    """Select the connection to use for a managed agent or API key."""

    mode: Literal["unassigned", "owner", "member", "service"]
    # Omitted by older clients. Explicit null requires an unassigned caller.
    expected_assignment_id: UUID | None = None
    expected_grant_revision: UUID | None = None
    user_id: UUID | None = None
    token: SecretStr | None = None


class ReviewedAssignmentInput(AssignmentInput, extra="forbid"):
    """Match both the server revision and the caller's previous assignment."""

    expected_assignment_id: UUID | None = Field(
        ..., description="Send null only for a caller with no assignment."
    )
    expected_grant_revision: UUID = Field(...)


class ReviewedServiceStart(BaseModel, extra="forbid"):
    """Start sign-in for the specific OAuth assignment just reviewed."""

    expected_assignment_id: UUID
    expected_grant_revision: UUID


class ServiceAuthorization(BaseModel):
    """Short-lived ticket for the reviewed service sign-in."""

    authorize_token: str


@router.get("/upstream-connections")
def list_connections(
    server_id: UUID | None = None,
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> list[dict[str, Any]]:
    """Include disconnected servers on the first visit after a mode switch."""

    if server_id is not None:
        server = crud.crud_mcp_server.get(
            db, id=server_id, account_id=str(current_user.account_id)
        )
        servers = [server] if server else []
    else:
        servers = crud.crud_mcp_server.get_multi_by_account(
            db, str(current_user.account_id), limit=None
        )
    admin = tool_sets.can_manage(db, current_user)
    result = []
    from preloop.services.runner_mcp import can_use

    for server in filter_viewable(db, current_user, VISIBLE_MCP_SERVER, servers):
        if not can_use(server, current_user):
            continue
        if server.connection_mode == "per_member" and server.status != "disabled":
            result.append(
                {
                    "server_id": server.id,
                    "name": server.name,
                    "auth_type": server.auth_type,
                    "can_administer": admin,
                    "grant_revision": server.grant_revision if admin else None,
                    "agent_key_header": server.agent_key_header if admin else None,
                    **connections.member_metadata(db, server, current_user.id),
                    "assignments": connections.assignments(
                        db, server, user_id=current_user.id
                    ),
                }
            )
    return result


@router.put("/upstream-connections/{server_id}/token", status_code=204)
def connect_token(
    payload: TokenInput,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """Replace the current member's own token."""
    row = connections.owned(db, server, {"user_id": current_user.id}, create=True)
    assert row is not None
    try:
        connections.write_token(server, row, payload.token.get_secret_value())
    except connections.ConnectionUnavailableError as error:
        raise HTTPException(422, str(error)) from None
    db.commit()


@router.delete("/upstream-connections/{server_id}", status_code=204)
def disconnect(
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """Disconnect the current identity and invalidate its assignments."""
    connections.revoke(db, server, current_user.id)
    db.commit()


@router.get("/upstream-connections/{server_id}/members")
def list_members(
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> list[dict[str, Any]]:
    """Return membership and usage metadata to the administrator."""
    require_admin(db, current_user)
    return connections.roster(db, server)


@router.delete("/upstream-connections/{server_id}/members/{user_id}", status_code=204)
def revoke_member(
    user_id: UUID,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """Revoke one grant without accessing its secret."""
    require_admin(db, current_user)
    connections.revoke_member(db, server, user_id)
    db.commit()


@router.post(
    "/upstream-connections/{server_id}/consent/{assignment_id}", status_code=204
)
def record_consent(
    assignment_id: UUID,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """The named member confirms a specific machine's use of their connection."""
    try:
        connections.consent(db, server, assignment_id, current_user.id)
    except connections.ConnectionUnavailableError as error:
        raise HTTPException(404, str(error)) from None
    db.commit()


@router.get("/upstream-connections/{server_id}/assignments/{kind}/{principal_id}")
def get_assignment(
    kind: Literal["agent", "key"],
    principal_id: UUID,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Show the assignment for one machine."""
    require_admin(db, current_user)
    rows = connections.machine_roster(
        db, server, current_user, kind=kind, principal_id=principal_id
    )
    if not rows:
        raise HTTPException(404, "Caller unavailable.")
    return rows[0]


@router.get("/upstream-connections/{server_id}/machines")
def list_machines(
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> list[dict[str, Any]]:
    """Show every eligible caller, including unassigned agents and keys."""
    require_admin(db, current_user)
    return connections.machine_roster(db, server, current_user)


@router.get("/upstream-connections/{server_id}/mode-change")
def preview_mode_change(
    server_id: UUID,
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Explain a switch to the other connection mode without changing it."""
    require_admin(db, current_user)
    try:
        return connections.mode_change(db, server_id, current_user)
    except connections.ConnectionUnavailableError as error:
        raise HTTPException(404, str(error)) from None


_ASSIGNMENT_RESPONSES: dict[int | str, dict[str, Any]] = {
    204: {
        "headers": {
            "X-Assignment-Id": {
                "description": "Fresh binding identifier when assigning a caller.",
                "schema": {"type": "string", "format": "uuid"},
            }
        }
    }
}


@router.put(
    "/upstream-connections/{server_id}/assignments/{kind}/{principal_id}/reviewed",
    status_code=204,
    responses={
        **_ASSIGNMENT_RESPONSES,
        409: {"description": "Assignment or server revision changed."},
    },
)
def set_reviewed_assignment(
    kind: Literal["agent", "key"],
    principal_id: UUID,
    payload: ReviewedAssignmentInput,
    response: Response,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """Replace or remove only the reviewed assignment, or return 409 on change."""
    set_assignment(kind, principal_id, payload, response, server, current_user, db)


@router.put(
    "/upstream-connections/{server_id}/assignments/{kind}/{principal_id}",
    status_code=204,
    responses=_ASSIGNMENT_RESPONSES,
)
def set_assignment(
    kind: Literal["agent", "key"],
    principal_id: UUID,
    payload: AssignmentInput,
    response: Response,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """Assign a member or dedicated service connection to one machine."""
    require_admin(db, current_user)
    if kind == "agent" and not connections.visible_agent(
        db, current_user, principal_id
    ):
        raise HTTPException(404, "Caller unavailable.")
    if (
        payload.expected_grant_revision is not None
        and payload.expected_grant_revision != server.grant_revision
    ):
        raise HTTPException(409, "Server settings changed. Review them again.")
    has_expected_assignment = "expected_assignment_id" in payload.model_fields_set
    if has_expected_assignment:
        # server_for_member holds the same server lock through the commit.
        current = get_assignment(kind, principal_id, server, current_user, db)
        if current["id"] != payload.expected_assignment_id:
            raise HTTPException(409, "Assignment changed. Refresh before editing.")
    try:
        assignment_id = connections.assign(
            db,
            server,
            agent_id=principal_id if kind == "agent" else None,
            key_id=principal_id if kind == "key" else None,
            mode=payload.mode,
            user_id=payload.user_id,
            token=payload.token.get_secret_value()
            if payload.token is not None
            else None,
            assignment_checked=has_expected_assignment,
        )
    except connections.AssignmentConflictError as error:
        raise HTTPException(409, str(error)) from None
    except connections.ConnectionUnavailableError as error:
        raise HTTPException(422, str(error)) from None
    db.commit()
    # Keep the 204 contract while binding subsequent sign-in to this exact write.
    if assignment_id:
        response.headers["X-Assignment-Id"] = str(assignment_id)


@router.post("/upstream-connections/{server_id}/authorize-token")
def authorize_member(
    request: Request,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
) -> dict[str, str]:
    """Mint a short-lived sign-in code bound to this member's grant."""
    from .mcp_servers import mint_authorize_token

    return mint_authorize_token(request, current_user, str(server.id), "member")


@router.post("/upstream-connections/{server_id}/shared-authorize-token")
def authorize_shared(
    request: Request,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> dict[str, str]:
    """Activate Shared connection only after a fresh administrator sign-in."""
    from .mcp_servers import mint_authorize_token

    require_admin(db, current_user)
    return mint_authorize_token(request, current_user, str(server.id), "switch_shared")


@router.post(
    "/upstream-connections/{server_id}/assignments/{kind}/{principal_id}"
    "/reviewed/authorize-token",
    response_model=ServiceAuthorization,
    responses={409: {"description": "Assignment or server revision changed."}},
)
def authorize_reviewed_service(
    request: Request,
    kind: Literal["agent", "key"],
    principal_id: UUID,
    payload: ReviewedServiceStart,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> dict[str, str]:
    """Start dedicated OAuth without replacing the reviewed assignment."""
    return _service_token(
        request, kind, principal_id, server, current_user, db, payload
    )


@router.post(
    "/upstream-connections/{server_id}/assignments/{kind}/{principal_id}/authorize-token"
)
def authorize_service(
    request: Request,
    kind: Literal["agent", "key"],
    principal_id: UUID,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> dict[str, str]:
    """Bind the service provider sign-in to the dedicated machine grant."""
    return _service_token(request, kind, principal_id, server, current_user, db)


def _service_token(
    request: Request,
    kind: Literal["agent", "key"],
    principal_id: UUID,
    server: models.MCPServer,
    current_user: models.User,
    db: Session,
    review: ReviewedServiceStart | None = None,
) -> dict[str, str]:
    """Check the selected assignment and its connection under the server lock."""
    from .mcp_servers import mint_authorize_token

    assignment = get_assignment(kind, principal_id, server, current_user, db)
    if review and (
        review.expected_grant_revision != server.grant_revision
        or review.expected_assignment_id != assignment["id"]
    ):
        raise HTTPException(409, "Connection changed. Review it again.")
    if assignment["mode"] != "service" or assignment["credential_kind"] != "oauth":
        raise HTTPException(404, "Service connection unavailable.")
    selector = {"agent_id" if kind == "agent" else "api_key_id": principal_id}
    row = connections.owned(db, server, selector)
    binding = connections.service_assignment_id(db, server, row) if row else None
    if not row or row.is_service_key or not binding or binding != assignment["id"]:
        raise HTTPException(404, "Assign a service connection before signing in.")
    if review:
        return mint_authorize_token(
            request,
            current_user,
            str(server.id),
            "reviewed_service",
            row.id,
            binding,
            grant_revision=review.expected_grant_revision,
        )
    return mint_authorize_token(
        request, current_user, str(server.id), "service", row.id, binding
    )


class Confirmation(BaseModel):
    """The specific provider account the administrator has just reviewed."""

    authorization_id: UUID


@router.post(
    "/upstream-connections/{server_id}/assignments/{kind}/{principal_id}/confirm",
    status_code=204,
)
def confirm_service(
    payload: Confirmation,
    kind: Literal["agent", "key"],
    principal_id: UUID,
    server: models.MCPServer = Depends(server_for_member),
    current_user: models.User = Depends(interactive),
    db: Session = Depends(get_db_session),
) -> None:
    """Enable only the reviewed OAuth grant, under the server lock."""
    assignment = get_assignment(kind, principal_id, server, current_user, db)
    if (
        assignment["mode"] != "service"
        or assignment["credential_kind"] != "oauth"
        or assignment["authorization_id"] != payload.authorization_id
    ):
        raise HTTPException(
            422, "Review the current provider account before confirming."
        )
    selector = {"agent_id" if kind == "agent" else "api_key_id": principal_id}
    row = connections.owned(db, server, selector)
    if (
        not row
        or row.is_service_key
        or row.state != "confirmation_required"
        or row.authorization_id != payload.authorization_id
    ):
        raise HTTPException(422, "Provider sign-in unavailable.")
    row.state = "connected"
    db.commit()

"""List and revoke MCP clients authorized by sign-in."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    agent_directory,
    crud_user,
    crud_account,
    oauth_mcp_connection,
    tool_sets,
)
from preloop.models.db.session import get_db_session
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MCP_CLIENTS,
    normalize_subject_governance_store,
)
from preloop.services.harness_inventory import viewer_is_account_admin

router = APIRouter(prefix="/connected-mcp-clients", tags=["Connected MCP clients"])


class InheritedSet(BaseModel):
    """A set that applies to a client through its member or teams."""

    source: str
    label: str
    name: str


class ClientRestriction(BaseModel):
    """Minimal details for a policy manager reviewing an existing restriction."""

    id: UUID
    tool: str
    action: str
    condition: str
    enabled: bool


class ConnectedClient(BaseModel):
    """A signed-in client and activity observed on the MCP endpoint."""

    client_id: str
    client_name: str | None
    user_id: UUID
    user_name: str
    first_use: datetime | None
    last_use: datetime | None
    tool_set_id: UUID | None = None
    tool_set_name: str | None = None
    scoped_rules: list[ClientRestriction] | None = None
    tool_calls: int
    #: Sets reaching this client through its member and teams. They apply even
    #: when the client itself has no binding.
    inherited_tool_sets: list[InheritedSet] = Field(default_factory=list)

    @field_validator("first_use", "last_use")
    @classmethod
    def utc_use_time(cls, value: datetime | None) -> datetime | None:
        """Expose the database's UTC timestamps with an explicit timezone."""
        return (
            value.replace(tzinfo=timezone.utc) if value and not value.tzinfo else value
        )


@router.get("", response_model=list[ConnectedClient])
def list_clients(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[ConnectedClient]:
    """List the caller's clients, or the account's clients for administrators."""
    own_id = None if viewer_is_account_admin(db, current_user) else current_user.id
    rows = oauth_mcp_connection.list_connections(
        db, account_id=current_user.account_id, user_id=own_id
    )
    from preloop.api.endpoints.console_rules import may, may_write_rules

    clients = None
    if (
        rows
        and may(db, current_user, "view_policies")
        and may_write_rules(db, current_user)
    ):
        account = crud_account.get(db, id=current_user.account_id)
        clients = normalize_subject_governance_store(
            account.meta_data if account else None
        )[SUBJECT_TYPE_MCP_CLIENTS]
    sources = tool_sets.member_assignment_sources(
        db, current_user.account_id, {row["user_id"] for row in rows}
    )
    names = tool_sets.set_names(
        db,
        current_user.account_id,
        {s.tool_set_id for found in sources.values() for s in found}
        | {r["tool_set_id"] for r in rows if r["tool_set_id"]},
    )
    return [
        ConnectedClient.model_validate(
            {
                **row,
                "scoped_rules": _restrictions(
                    clients, f"{row['user_id']}:{row['client_id']}"
                )
                if clients is not None
                else None,
                "tool_set_name": names.get(row["tool_set_id"]),
                "inherited_tool_sets": _inherited(sources[row["user_id"]], names),
            }
        )
        for row in rows
    ]


def _restrictions(clients: dict[str, Any], key: str) -> list[ClientRestriction]:
    """Project only rules on this visible connection."""
    return [
        ClientRestriction(
            id=rule["id"],
            tool=name,
            action=rule["action"],
            condition=rule["condition_expression"],
            enabled=rule.get("is_enabled", True),
        )
        for name, rules in clients.get(key, {}).get("tool_rules", {}).items()
        for rule in rules
    ]


def _inherited(
    sources: list[tool_sets.AssignmentSource], names: dict[UUID, str]
) -> list[dict[str, Any]]:
    """Label member and team sets without exposing other assignment details."""
    return [
        {"source": s.source, "label": s.label, "name": names.get(s.tool_set_id, "")}
        for s in sources
    ]


@router.delete("/{user_id}/{client_id}", status_code=204)
def revoke_client(
    user_id: UUID,
    client_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Revoke one membership's client, serialized with token issuance and rotation."""
    if user_id != current_user.id and not viewer_is_account_admin(db, current_user):
        raise HTTPException(status_code=404, detail="Connection not found")
    owner = crud_user.get(db, id=user_id)
    if owner is None or owner.account_id != current_user.account_id:
        raise HTTPException(status_code=404, detail="Connection not found")
    oauth_mcp_connection.revoke_connection(
        db, account_id=current_user.account_id, user_id=user_id, client_id=client_id
    )
    return Response(status_code=204)


# Registered with the literal discovery paths before /agents/{agent_id}.
directory_router = APIRouter()


@directory_router.get("/agents/connections")
def list_agent_connections(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    count: bool = False,
    limit: int = Query(50, ge=1, le=50),
    cursor: str | None = Query(None, max_length=8192),
    query: str = Query("", max_length=256),
    kind: str = "",
    state: str = "",
    sort: str = "-seen",
    seen: str = "",
    identify: str = "",
    agent: str = "",
    own: bool = False,
) -> dict[str, Any]:
    """Read connections or independent filtered totals within current authority."""
    from preloop.api.endpoints.upstream_connections import interactive

    interactive(current_user)
    try:
        return agent_directory.connections(
            db,
            current_user,
            admin=viewer_is_account_admin(db, current_user),
            count=count,
            cursor=cursor,
            limit=limit,
            query=query,
            kind=kind,
            state=state,
            sort=sort,
            seen=seen,
            identify=identify,
            agent=agent,
            own=own,
        )
    except ValueError as exc:
        raise HTTPException(400, "Invalid connection filter or cursor") from exc


@directory_router.get("/agents/connections/setup")
def connection_setup(
    response: Response,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    selection: UUID | None = None,
    connection: str = Query("", max_length=512),
) -> dict[str, Any]:
    """Check a member's currently usable tools-only setup without changing it."""
    from preloop.api.endpoints.upstream_connections import interactive

    interactive(current_user)
    response.headers["Cache-Control"] = "no-store"
    try:
        return agent_directory.setup(
            db, current_user, selection=selection, connection=connection
        )
    except (ValueError, LookupError) as exc:
        raise HTTPException(404, "Connection or tool set unavailable") from exc

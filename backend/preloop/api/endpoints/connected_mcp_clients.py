"""List and revoke MCP clients authorized by sign-in."""

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.models import models
from preloop.models.crud import crud_user, oauth_mcp_connection
from preloop.models.db.session import get_db_session
from preloop.services.harness_inventory import viewer_is_account_admin

router = APIRouter(prefix="/connected-mcp-clients", tags=["Connected MCP clients"])


class ConnectedClient(BaseModel):
    """A signed-in client and activity observed on the MCP endpoint."""

    client_id: str
    client_name: str | None
    user_id: UUID
    user_name: str
    first_use: datetime | None
    last_use: datetime | None
    tool_set_id: UUID | None = None
    tool_calls: int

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
    return [
        ConnectedClient.model_validate(row)
        for row in oauth_mcp_connection.list_connections(
            db, account_id=current_user.account_id, user_id=own_id
        )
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

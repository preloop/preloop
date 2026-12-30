"""Read and write the account note sent to agents when they connect over MCP."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.schemas.connection_note import (
    ConnectionNoteResponse,
    ConnectionNoteUpdate,
)
from preloop.services.connection_note import replace_note
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()
Db = Annotated[Session, Depends(get_db_session)]
User = Annotated[models.User, Depends(get_current_active_user)]
AccountOfUser = Annotated[models.Account, Depends(get_account_for_user)]


@router.get("/account/connection-note", response_model=ConnectionNoteResponse)
@require_permission("view_tools")
def get_connection_note(
    account: AccountOfUser, current_user: User, db: Db
) -> ConnectionNoteResponse:
    """Return the note MCP clients of this account receive when they connect."""
    ensure_permission_in_oss(db, current_user, "view_tools")
    return ConnectionNoteResponse(note=account.mcp_connection_note or "")


@router.put("/account/connection-note", response_model=ConnectionNoteResponse)
@require_permission("manage_tools")
def update_connection_note(
    payload: ConnectionNoteUpdate, account: AccountOfUser, current_user: User, db: Db
) -> ConnectionNoteResponse:
    """Replace the note. Clients read the new one when they next connect."""
    ensure_permission_in_oss(db, current_user, "manage_tools")
    return ConnectionNoteResponse(note=replace_note(db, current_user, payload))

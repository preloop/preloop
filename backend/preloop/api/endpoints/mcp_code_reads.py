"""Personal console controls for the account's script read allowlist."""

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.services.builtin_conversation import human
from preloop.services.mcp_code_reads import (
    CodeReadSelection,
    CodeReadSettings,
    SelectionConflictError,
    settings,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()


@router.get("/code-reads")
@require_permission("manage_tools")
def get_code_reads(
    response: Response,
    authorization: str = Header(default=""),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CodeReadSettings:
    """List the account's eligible reads for a signed-in tool manager."""
    human(current_user, authorization)
    ensure_permission_in_oss(db, current_user, "manage_tools")
    response.headers["Cache-Control"] = "no-store"
    return settings(db, current_user)


@router.put("/code-reads")
@require_permission("manage_tools")
def set_code_reads(
    selection: CodeReadSelection,
    response: Response,
    authorization: str = Header(default=""),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CodeReadSettings:
    """Replace only the active account's read choices."""
    human(current_user, authorization)
    ensure_permission_in_oss(db, current_user, "manage_tools")
    response.headers["Cache-Control"] = "no-store"
    try:
        return settings(db, current_user, selection)
    except SelectionConflictError:
        raise HTTPException(
            409, "Settings changed or are managed by the operator."
        ) from None
    except ValueError:
        raise HTTPException(
            422, "A selected tool is no longer an eligible read."
        ) from None

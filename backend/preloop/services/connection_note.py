"""One locked replacement and audit path for the console and MCP."""

from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account
from preloop.schemas.connection_note import ConnectionNoteUpdate
from preloop.utils.audit import log_config_change
from preloop.utils import permissions


class NoteChangedError(ValueError):
    """The note no longer matches the reviewed revision."""


def permitted_account(
    db: Session, user: models.User, permission: str
) -> models.Account | None:
    """Apply the account's own tool permissions, including its primary member."""
    account = crud_account.get(db, id=user.account_id)
    if (
        user.is_active
        and account
        and account.is_active
        and (
            user.is_superuser
            or account.primary_user_id == user.id
            or permissions.user_holds_permission(db, user, permission)
        )
    ):
        return account
    return None


def replace_note(
    db: Session,
    user: models.User,
    payload: ConnectionNoteUpdate,
    *,
    reviewed: tuple[str, UUID | None] | None = None,
    attribution: dict[str, str] | None = None,
    commit: bool = True,
) -> str:
    """Write exactly the reviewed replacement or reject an intervening edit."""
    locked = crud_account.lock_for_update(db, account_id=user.account_id)
    before = locked.mcp_connection_note or ""
    if reviewed is not None and reviewed != (before, locked.mcp_note_revision):
        raise NoteChangedError("The note changed during review. Read it and ask again.")
    if before == payload.note:
        return before
    crud_account.update(
        db,
        db_obj=locked,
        commit=commit,
        obj_in={
            "mcp_connection_note": payload.note or None,
            "mcp_note_revision": uuid4(),
        },
    )
    log_config_change(
        db,
        user=user,
        commit=commit,
        config_type="mcp_connection_note",
        action="updated",
        old_value={"note": before},
        new_value={"note": payload.note, **(attribution or {})},
    )
    return payload.note

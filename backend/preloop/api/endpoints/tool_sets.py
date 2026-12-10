"""Manage named tool surfaces and bind account callers."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.endpoints.tools import BUILTIN_TOOLS
from preloop.models import models
from preloop.models.crud import tool_sets
from preloop.models.db.session import get_db_session

router = APIRouter(prefix="/tool-sets", tags=["Tool sets"])


class Member(BaseModel):
    """Use a null tool name for a whole server and a null server for a built-in."""

    model_config = ConfigDict(from_attributes=True)
    mcp_server_id: UUID | None = None
    tool_name: str | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def check_identity(self) -> "Member":
        """Only recognized built-ins may be selected without a server."""
        if self.mcp_server_id is None and self.tool_name not in {
            tool["name"] for tool in BUILTIN_TOOLS
        }:
            raise ValueError("Select a server or a built-in tool")
        return self


class SetInput(BaseModel):
    """Full replacement form, committed in one transaction."""

    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(
        min_length=1, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
    )
    description: str = Field(default="", max_length=4000)
    enabled: bool = True
    include_builtins: bool = True
    members: list[Member] = Field(default_factory=list)


class SetView(SetInput):
    """Saved set and display names of callers that would prevent deletion."""

    id: UUID
    bound_callers: list[str]


class Binding(BaseModel):
    """A null identifier explicitly clears the credential ceiling."""

    tool_set_id: UUID | None


def admin(
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> models.User:
    """Only account administrators can change tool reachability."""
    if not tool_sets.can_manage(db, user):
        raise HTTPException(403, "Account administrator required")
    return user


@contextmanager
def _translate_errors(db: Session) -> Iterator[None]:
    """Report tenant-safe missing resources and recover from conflicts."""
    try:
        yield
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Slug in use or inventory changed") from exc


def _view(row: models.ToolSet, callers: list[str]) -> SetView:
    """Serialize only editable fields and non-secret display names."""
    return SetView(
        id=row.id,
        name=row.name,
        slug=row.slug,
        description=row.description,
        enabled=row.enabled,
        include_builtins=row.include_builtins,
        members=[Member.model_validate(m) for m in row.members],
        bound_callers=callers,
    )


@router.get("")
def list_sets(
    user: models.User = Depends(admin), db: Session = Depends(get_db_session)
) -> list[SetView]:
    """List the account's sets."""
    callers = tool_sets.bound_callers(db, user.account_id)
    return [
        _view(row, callers.get(row.id, []))
        for row in tool_sets.list_sets(db, user.account_id)
    ]


def _save(
    payload: SetInput, user: models.User, db: Session, set_id: UUID | None
) -> SetView:
    """Write all endpoint settings and members together."""
    with _translate_errors(db):
        row = tool_sets.save(
            db,
            user.account_id,
            user.id,
            set_id,
            **payload.model_dump(exclude={"members"}),
            members={(m.mcp_server_id, m.tool_name) for m in payload.members},
        )
    return _view(row, tool_sets.bound_callers(db, user.account_id).get(row.id, []))


@router.post("", status_code=201)
def create_set(
    payload: SetInput,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SetView:
    """Create a named tool set."""
    return _save(payload, user, db, None)


@router.put("/{set_id}")
def replace_set(
    set_id: UUID,
    payload: SetInput,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SetView:
    """Replace a set's selection and endpoint settings."""
    return _save(payload, user, db, set_id)


@router.delete("/{set_id}", status_code=204)
def delete_set(
    set_id: UUID,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> Response:
    """Delete an unbound set."""
    with _translate_errors(db):
        tool_sets.remove(db, user.account_id, set_id)
    return Response(status_code=204)


@router.put("/keys/{key_id}", status_code=204)
def bind_key(
    key_id: UUID,
    payload: Binding,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> Response:
    """Bind or unbind one account key."""
    with _translate_errors(db):
        tool_sets.bind_key(db, user.account_id, key_id, payload.tool_set_id)
    return Response(status_code=204)


@router.put("/clients/{user_id}/{client_id}", status_code=204)
def bind_client(
    user_id: UUID,
    client_id: str,
    payload: Binding,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> Response:
    """Bind or unbind one account sign-in connection."""
    with _translate_errors(db):
        tool_sets.bind_client(
            db, user.account_id, user_id, client_id, payload.tool_set_id
        )
    return Response(status_code=204)

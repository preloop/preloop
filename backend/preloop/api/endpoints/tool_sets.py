"""Manage named tool surfaces and bind account callers."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.endpoints.tools import BUILTIN_TOOLS
from preloop.models import models
from preloop.models.crud import agent_access, server_access, tool_sets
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


class SetRule(Member):
    """Match one exact upstream tool before account-wide rules."""

    tool_name: str = Field(min_length=1, max_length=255)
    decision: Literal["allow", "deny", "require_approval"]
    preset: Literal["code_writes", "code_no_delete", "treat_as_read"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_preset(self) -> "SetRule":
        """Conditional presets always fall back to requiring approval."""
        if self.preset == "treat_as_read":
            if self.decision != "allow" or self.mcp_server_id is None:
                raise ValueError("Only an allowed server tool can be treated as a read")
        elif self.preset and self.decision != "require_approval":
            raise ValueError("A code preset requires an approval fallback")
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
    read_only: bool = False
    approve_changes: bool = False
    rules: list[SetRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_rules(self) -> "SetInput":
        """Reject conflicting decisions for the same dispatch identity."""
        if len({(r.mcp_server_id, r.tool_name) for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate tool set rule")
        return self


class SetView(SetInput):
    """Saved set and display names of callers that would prevent deletion."""

    id: UUID
    bound_callers: list[str]
    private: bool = Field(
        False, description="One agent's own selection. Nobody else can use it."
    )


class Binding(BaseModel):
    """A null identifier explicitly clears the credential ceiling."""

    tool_set_id: UUID | None
    revision: str | None = None
    previous: UUID | None = None
    review: str | None = None

    def check(
        self,
        db: Session,
        account_id: UUID,
        kind: str,
        subject_id: str,
        user_id: UUID | None = None,
    ) -> None:
        """Reject a changed selection or reassignment during review."""
        if self.revision is None and not self.review:
            return
        if not self.revision:
            raise ValueError("Review this assignment before saving.")
        tool_sets.check_binding(
            db,
            account_id,
            self.tool_set_id,
            self.previous,
            self.revision,
            kind,
            subject_id,
            user_id,
        )
        if (
            self.review
            and self.review
            != tool_sets.project_assignment(
                db,
                account_id,
                kind=kind,
                subject_id=subject_id,
                user_id=user_id,
                previous=self.previous,
                target=self.tool_set_id,
            )["review"]
        ):
            raise ValueError("Access changed. Review this assignment again.")


class PrincipalBinding(Binding):
    """Existing clients can opt into a comparison from the grant dialog."""

    revision: str | None = None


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


def _view(row: models.ToolSet, callers: list[str], *, private: bool = False) -> SetView:
    """Serialize only editable fields and non-secret display names."""
    return SetView(
        id=row.id,
        name=row.name,
        slug=row.slug,
        description=row.description,
        enabled=row.enabled,
        include_builtins=row.include_builtins,
        read_only=row.read_only,
        approve_changes=row.approve_changes,
        rules=[SetRule.model_validate(r) for r in row.rules],
        members=[Member.model_validate(m) for m in row.members],
        bound_callers=callers,
        private=private,
    )


class MemberAssignment(BaseModel):
    """Public description of one source of the signed-in member's ceiling."""

    source: str
    label: str
    name: str
    slug: str
    enabled: bool


class MemberAccess(BaseModel):
    """Own assignments, without the account directory or management fields."""

    can_manage: bool
    assignments: list[MemberAssignment]


@router.get("/mine")
def member_access(
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MemberAccess:
    """Describe direct and inherited sets for this membership only."""
    sources = tool_sets.member_assignment_sources(db, user.account_id, {user.id})[
        user.id
    ]
    rows = (
        {row.id: row for row in tool_sets.list_sets(db, user.account_id)}
        if sources
        else {}
    )
    hidden = server_access.hidden_sets(db, user) if sources else set()
    return MemberAccess(
        can_manage=tool_sets.can_manage(db, user),
        assignments=[
            MemberAssignment(
                source=item.source,
                label=item.label if item.source == "team" else "Direct",
                name=row.name,
                slug=row.slug,
                enabled=row.enabled,
            )
            for item in sources
            if item.tool_set_id not in hidden and (row := rows.get(item.tool_set_id))
        ],
    )


@router.get("")
def list_sets(
    user: models.User = Depends(admin), db: Session = Depends(get_db_session)
) -> list[SetView]:
    """List the account's sets."""
    callers = tool_sets.bound_callers(db, user.account_id)
    private = agent_access.private_sets(db, user.account_id)
    hidden = server_access.hidden_sets(db, user)
    return [
        _view(row, callers.get(row.id, []), private=row.id in private)
        for row in tool_sets.list_sets(db, user.account_id)
        if row.id not in hidden
    ]


class DirectoryFilter(BaseModel):
    """Page assignments or summaries with independent counts."""

    callers: bool = False
    set_id: UUID | None = None
    state: str = Field("", max_length=24)
    query: str = Field("", max_length=255)
    count: bool = False
    sort: str = Field("name", max_length=24)
    cursor: str | None = Field(None, max_length=4096)
    limit: int = Field(50, ge=1, le=50)


@router.get("/directory")
def directory(
    filters: DirectoryFilter = Depends(),
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """List non-secret summary rows or count the exact same predicate."""
    if not tool_sets.can_manage(db, user):
        if filters.count:
            return {"can_manage": False, "matched": 0, "total": 0}
        return {"can_manage": False, "items": [], "nextCursor": None}
    try:
        return tool_sets.directory(
            db,
            user.account_id,
            hidden=server_access.hidden_sets(db, user),
            **filters.model_dump(),
        )
    except ValueError as exc:
        raise HTTPException(422, "Invalid directory cursor or sort") from exc


@router.get("/selection/{set_id}")
def selection(
    set_id: UUID,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Read one editable selection, keeping assignments separately paged."""
    row = tool_sets.get_set(db, user.account_id, set_id)
    if row is None or row.id in server_access.hidden_sets(db, user):
        raise HTTPException(404, "Tool set unavailable")
    return {
        **_view(
            row,
            [],
            private=bool(agent_access.private_owner(db, row.account_id, row.id)),
        ).model_dump(exclude={"bound_callers"}),
        "revision": tool_sets.revision(row),
        "sources": tool_sets.selection_sources(db, row),
    }


@router.get("/builtins")
def builtin_choices(user: models.User = Depends(admin)) -> list[dict[str, Any]]:
    """Return built-in route names and trusted hints, without schemas."""
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    return [
        {
            "name": t["name"],
            "read_hint": BUILTIN_TOOL_ANNOTATIONS.get(t["name"], {}).get("readOnlyHint")
            is True,
        }
        for t in BUILTIN_TOOLS
        if t["name"] != "get_approval_status"
    ]


class Projection(BaseModel):
    """Proposed selection or endpoint for a single visible caller."""

    kind: Literal["users", "agents", "teams", "keys", "clients"]
    subject_id: str = Field(min_length=1, max_length=1024)
    user_id: UUID | None = None
    previous: UUID | None
    target: UUID | None
    proposed: SetInput | None = None
    endpoint: str | None = Field(None, max_length=80)


@router.post("/projection")
def projection(
    payload: Projection,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview the strictest applicable set without changing the caller."""
    with _translate_errors(db):
        server_access.check_selection(
            db,
            user,
            payload.target,
            [*payload.proposed.members, *payload.proposed.rules]
            if payload.proposed
            else [],
        )
        server_access.check_selection(db, user, payload.previous, [])
        return tool_sets.project_assignment(db, user.account_id, **payload.model_dump())


@router.post("/review")
def review(
    payload: SetInput,
    approval_mode: bool = False,
    set_id: UUID | None = None,
    revision: str | None = None,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Inspect an unsaved selection using the same read hints as dispatch."""
    with _translate_errors(db):
        server_access.check_selection(
            db, user, set_id, [*payload.members, *payload.rules]
        )
        return tool_sets.review_selection(
            db,
            user.account_id,
            set_id,
            payload.model_dump(),
            expected=revision,
            approval_mode=approval_mode,
        )


def _save(
    payload: SetInput,
    user: models.User,
    db: Session,
    set_id: UUID | None,
    review: str | None,
) -> SetView:
    """Write all endpoint settings and members together."""
    with _translate_errors(db):
        server_access.check_selection(
            db, user, set_id, [*payload.members, *payload.rules]
        )
        if review is not None:
            checked = tool_sets.review_selection(
                db, user.account_id, set_id, payload.model_dump(), saving=True
            )
            if checked["review"] != review:
                raise ValueError(
                    "The selection, assignments or inventory changed. Review again."
                )
        row = tool_sets.save(
            db,
            user.account_id,
            user.id,
            set_id,
            **payload.model_dump(exclude={"members", "rules"}),
            presets={
                (r.mcp_server_id, r.tool_name): r.preset
                for r in payload.rules
                if r.preset
            },
            rules={(r.mcp_server_id, r.tool_name): r.decision for r in payload.rules},
            members={(m.mcp_server_id, m.tool_name) for m in payload.members},
        )
    return _view(
        row,
        tool_sets.bound_callers(db, user.account_id).get(row.id, []),
        private=bool(agent_access.private_owner(db, user.account_id, row.id)),
    )


@router.post("", status_code=201)
def create_set(
    payload: SetInput,
    review: str | None = None,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SetView:
    """Create a named tool set."""
    return _save(payload, user, db, None, review)


@router.put("/{set_id}")
def replace_set(
    set_id: UUID,
    payload: SetInput,
    review: str | None = None,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SetView:
    """Replace a set's selection and endpoint settings."""
    return _save(payload, user, db, set_id, review)


@router.delete("/{set_id}", status_code=204)
def delete_set(
    set_id: UUID,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> Response:
    """Delete an unbound set."""
    with _translate_errors(db):
        server_access.check_selection(db, user, set_id, [])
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
        server_access.check_selection(db, user, payload.tool_set_id, [])
        server_access.check_selection(db, user, payload.previous, [])
        payload.check(db, user.account_id, "keys", str(key_id))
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
        server_access.check_selection(db, user, payload.tool_set_id, [])
        server_access.check_selection(db, user, payload.previous, [])
        payload.check(db, user.account_id, "clients", client_id, user_id)
        tool_sets.bind_client(
            db, user.account_id, user_id, client_id, payload.tool_set_id
        )
    return Response(status_code=204)


class AssignmentChoice(BaseModel):
    """Safe display name and direct set assignment of a caller."""

    kind: Literal["users", "teams", "agents", "keys", "clients"]
    id: str
    name: str
    user_id: UUID | None = None
    tool_set_id: UUID | None = None


@router.get("/callers")
def list_callers(
    user: models.User = Depends(admin), db: Session = Depends(get_db_session)
) -> list[AssignmentChoice]:
    """List assignment choices within one account."""
    hidden = server_access.hidden_sets(db, user)
    return [
        AssignmentChoice(**row)
        for row in tool_sets.assignment_choices(db, user.account_id)
        if row["tool_set_id"] not in hidden
    ]


@router.put("/principals/{kind}/{subject_id}", status_code=204)
def bind_principal(
    kind: tool_sets.PrincipalKind,
    subject_id: UUID,
    payload: PrincipalBinding,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> Response:
    """Assign a member, team or managed agent to a tool set."""
    with _translate_errors(db):
        server_access.check_selection(db, user, payload.tool_set_id, [])
        server_access.check_selection(db, user, payload.previous, [])
        # Directory edits carry the prior binding (including an explicit null).
        # The grant wizard instead supplies the access comparison revision.
        if "previous" in payload.model_fields_set or payload.review is not None:
            payload.check(db, user.account_id, kind, str(subject_id))
        elif payload.revision is not None:
            from preloop.models.crud import access_request

            access_request.lock_account(db, user.account_id)
            action = "assign" if payload.tool_set_id else "clear"
            review = access_request.review(
                db, user, kind, subject_id, action, payload.tool_set_id, lock=True
            )
            if review["revision"] != payload.revision:
                raise ValueError("Access changed. Review the current limits again.")
        tool_sets.bind_principal(
            db, user.account_id, kind, subject_id, payload.tool_set_id
        )
    return Response(status_code=204)

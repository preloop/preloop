"""Preview a caller's effective access to one tool without calling it."""

from dataclasses import asdict
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from preloop.api.endpoints.tool_sets import SetInput, admin
from preloop.models import models
from preloop.models.crud import crud_mcp_server, crud_mcp_tool, tool_sets
from preloop.models.db.session import get_db_session
from preloop.services.effective_access import (
    PreviewNotFoundError,
    ProposedSet,
    preview_access,
)

router = APIRouter(prefix="/effective-access", tags=["Tool sets"])

MAX_ARGUMENT_BYTES = 65536


class Subject(BaseModel):
    """A member id, an agent id, or ``<member id>:<client id>``."""

    kind: Literal["member", "agent", "client"]
    id: str = Field(min_length=1, max_length=600)


class PreviewRequest(BaseModel):
    """One caller, one tool, sample arguments and an optional proposal.

    ``proposed`` replaces the saved settings of ``tool_set_id`` for this
    preview only. ``assign`` previews the subject directly assigned to
    ``tool_set_id`` (saved or proposed) in place of its current direct set.
    """

    subject: Subject
    tool_id: str = Field(min_length=3, max_length=600)
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool_set_id: UUID | None = None
    proposed: SetInput | None = None
    assign: bool = False

    @model_validator(mode="after")
    def check_scope(self) -> "PreviewRequest":
        """A proposal or assignment must name the set it changes."""
        if (self.proposed is not None or self.assign) and self.tool_set_id is None:
            raise ValueError("A proposed change needs tool_set_id")
        if len(repr(self.arguments)) > MAX_ARGUMENT_BYTES:
            raise ValueError("Arguments are too large to preview")
        return self


class StageView(BaseModel):
    """One runtime check."""

    key: str
    label: str
    outcome: Literal["pass", "approval", "block", "unknown"]
    detail: str


class PreviewView(BaseModel):
    """Decision explanation. Never contains arguments or credentials."""

    outcome: Literal["allowed", "approval_required", "blocked", "indeterminate"]
    scope: Literal["saved", "proposed"]
    controlling: StageView | None
    stages: list[StageView]
    assignments: list[dict[str, Any]]
    credential: dict[str, Any]
    approval_route: dict[str, Any] | None
    unknowns: list[str]


class Choice(BaseModel):
    """A selectable subject or tool, by display name."""

    kind: str
    id: str
    name: str
    detail: str = ""


class Choices(BaseModel):
    """Account-scoped subjects and tools an administrator can preview."""

    subjects: list[Choice]
    tools: list[Choice]


def _proposal(
    db: Session, account_id: UUID, payload: PreviewRequest
) -> ProposedSet | None:
    """Validate the proposal like a save, or take the saved set for an assignment."""
    if payload.tool_set_id is None:
        return None
    if payload.proposed is not None:
        members: set[tool_sets.Member] = {
            (m.mcp_server_id, m.tool_name) for m in payload.proposed.members
        }
        rules: dict[tool_sets.Member, str] = {
            (r.mcp_server_id, r.tool_name): r.decision for r in payload.proposed.rules
        }
        tool_sets.validate_proposal(db, account_id, members, rules)
        return ProposedSet(
            payload.tool_set_id,
            payload.proposed.name,
            payload.proposed.enabled,
            payload.proposed.include_builtins,
            payload.proposed.read_only,
            members,
            rules,
        )
    if not payload.assign:
        return None
    row = tool_sets.get_set(db, account_id, payload.tool_set_id)
    if row is None:
        raise PreviewNotFoundError("Tool set not found")
    return ProposedSet(
        row.id,
        row.name,
        row.enabled,
        row.include_builtins,
        row.read_only,
        {(m.mcp_server_id, m.tool_name) for m in row.members},
        {(r.mcp_server_id, r.tool_name): r.decision for r in row.rules},
    )


@router.post("/preview")
def preview(
    payload: PreviewRequest,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> PreviewView:
    """Explain the runtime decision for a caller and tool. Writes nothing."""
    try:
        proposal = _proposal(db, user.account_id, payload)
        result = preview_access(
            db,
            account_id=user.account_id,
            subject_kind=payload.subject.kind,
            subject_id=payload.subject.id,
            tool_id=payload.tool_id,
            arguments=payload.arguments,
            proposal=proposal,
            assign_proposal=payload.assign,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc) or "Not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return PreviewView.model_validate(asdict(result))


@router.get("/choices")
def choices(
    user: models.User = Depends(admin), db: Session = Depends(get_db_session)
) -> Choices:
    """List the account's members, agents, clients and discovered tools."""
    from preloop.services.dynamic_fastmcp import BUILTIN_TOOLS

    kinds = {"users": "member", "agents": "agent", "clients": "client"}
    subjects = []
    for row in tool_sets.assignment_choices(db, user.account_id):
        kind = kinds.get(row["kind"])
        if kind is None:
            continue
        subject_id = f"{row['user_id']}:{row['id']}" if kind == "client" else row["id"]
        subjects.append(Choice(kind=kind, id=subject_id, name=row["name"]))
    tools = [
        Choice(kind="builtin", id=f"builtin/{t['name']}", name=t["name"])
        for t in sorted(BUILTIN_TOOLS, key=lambda t: t["name"])
    ]
    servers = {
        server.id: server.name
        for server in crud_mcp_server.get_multi_by_account(
            db, account_id=str(user.account_id), limit=None
        )
    }
    for tool in sorted(
        crud_mcp_tool.get_by_servers_for_account(
            db, account_id=str(user.account_id), server_ids=list(servers)
        ),
        key=lambda t: (servers[t.mcp_server_id], t.name),
    ):
        tools.append(
            Choice(
                kind="mcp",
                id=f"{tool.mcp_server_id}/{tool.name}",
                name=tool.name,
                detail=servers[tool.mcp_server_id],
            )
        )
    return Choices(subjects=subjects, tools=tools)

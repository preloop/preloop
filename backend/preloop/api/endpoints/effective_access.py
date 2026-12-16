"""Preview a caller's effective access to one tool without calling it."""

import json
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
    MAX_SAMPLES,
    Invitee,
    PreviewNotFoundError,
    ProposedSet,
    preview_access,
    preview_samples,
)

router = APIRouter(prefix="/effective-access", tags=["Tool sets"])

MAX_ARGUMENT_BYTES = 65536


class Subject(BaseModel):
    """A member id, an agent id, ``<member id>:<client id>``, or ``invitee``.

    An invitee is a person who is not a member yet; their planned access is
    sent in ``invitee`` and nothing about them is stored.
    """

    kind: Literal["member", "agent", "client", "invitee"]
    id: str = Field(min_length=1, max_length=600)


class InviteeInput(BaseModel):
    """Planned access of an unsaved, account-scoped member."""

    tool_set_id: UUID | None = None
    no_tools: bool = False
    team_ids: list[UUID] = Field(default_factory=list, max_length=50)

    def to_invitee(self) -> Invitee:
        """Return the service value."""
        return Invitee(self.tool_set_id, self.no_tools, tuple(self.team_ids))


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
    invitee: InviteeInput | None = None

    @model_validator(mode="after")
    def check_scope(self) -> "PreviewRequest":
        """A proposal or assignment must name the set it changes."""
        if (self.proposed is not None or self.assign) and self.tool_set_id is None:
            raise ValueError("A proposed change needs tool_set_id")
        if (self.subject.kind == "invitee") != (self.invitee is not None):
            raise ValueError("An invitee subject needs its planned access")
        encoded = json.dumps(
            self.arguments, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(encoded) > MAX_ARGUMENT_BYTES:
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
    signin: list[dict[str, Any]] = Field(default_factory=list)
    if_signed_in: (
        Literal["allowed", "approval_required", "blocked", "indeterminate"] | None
    ) = None


class SamplesRequest(BaseModel):
    """One subject and the same optional proposal as a preview."""

    subject: Subject
    tool_set_id: UUID | None = None
    proposed: SetInput | None = None
    assign: bool = False
    invitee: InviteeInput | None = None

    @model_validator(mode="after")
    def check_scope(self) -> "SamplesRequest":
        """Apply the preview's rules to the shared fields."""
        if (self.proposed is not None or self.assign) and self.tool_set_id is None:
            raise ValueError("A proposed change needs tool_set_id")
        if (self.subject.kind == "invitee") != (self.invitee is not None):
            raise ValueError("An invitee subject needs its planned access")
        return self


class SampleView(BaseModel):
    """One example call; the tool and why it was chosen, never its inputs."""

    tool_id: str
    tool_name: str
    server_name: str
    reason: Literal["recent", "rule", "read", "write", "outside"]
    read_only: bool
    preview: PreviewView


class SamplesView(BaseModel):
    """At most five example calls in the shared order."""

    samples: list[SampleView] = Field(max_length=MAX_SAMPLES)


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
    db: Session, account_id: UUID, payload: "PreviewRequest | SamplesRequest"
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
            invitee=payload.invitee.to_invitee() if payload.invitee else None,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc) or "Not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return PreviewView.model_validate(asdict(result))


@router.post("/samples")
def samples(
    payload: SamplesRequest,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SamplesView:
    """Preview up to five example calls chosen for one subject. Writes nothing.

    Examples come from the subject's calls in the last thirty days, the
    account's tool rules and its inventory. Only tool names leave the
    service; past argument values never do.
    """
    try:
        proposal = _proposal(db, user.account_id, payload)
        rows = preview_samples(
            db,
            account_id=user.account_id,
            subject_kind=payload.subject.kind,
            subject_id=payload.subject.id,
            proposal=proposal,
            assign_proposal=payload.assign,
            invitee=payload.invitee.to_invitee() if payload.invitee else None,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc) or "Not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return SamplesView(
        samples=[
            SampleView(
                tool_id=r.tool_id,
                tool_name=r.tool_name,
                server_name=r.server_name,
                reason=r.reason,
                read_only=r.read_only,
                preview=PreviewView.model_validate(asdict(r.preview)),
            )
            for r in rows
        ]
    )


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

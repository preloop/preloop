"""Preview a caller's effective access to one tool without calling it."""

import hashlib
import json
import re
from dataclasses import asdict
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from preloop.api.auth.key_scopes import enforce_runtime_api_key_scope
from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints.tool_sets import SetInput, admin
from preloop.api.endpoints.tools import BUILTIN_TOOLS
from preloop.models import models
from preloop.models.crud import (
    access_samples,
    crud_api_key,
    crud_mcp_tool,
    agent_access,
    crud_tool_access_rule,
    managed_agent_auth,
    upstream_connections,
    tool_sets,
)
from preloop.models.db.session import get_db_session
from preloop.services.agent_guard import secret_field
from preloop.services.code_call_inspection import MAX_SOURCE
from preloop.services.code_call_profiles import JSProfileName, code_argument
from preloop.services.code_preview import CodePreview
from preloop.services.draft_access import Example
from preloop.services.effective_access import (
    MAX_SAMPLES,
    Invitee,
    IssuedKey,
    Outcome,
    Preview,
    PreviewNotFoundError,
    ProposedSet,
    parse_tool_id,
    preview_access,
    preview_samples,
)
from preloop.services.key_reveal import require_person

router = APIRouter(prefix="/effective-access", tags=["Tool sets"])

MAX_ARGUMENT_BYTES = 65536


class Subject(BaseModel):
    """A member id, an agent id, ``<member id>:<client id>``, or ``invitee``.

    An invitee is a person who is not a member yet; their planned access is
    sent in ``invitee`` and nothing about them is stored.
    """

    kind: Literal["member", "agent", "client", "invitee"]
    id: str = Field(min_length=1, max_length=600)


class KeySubject(BaseModel):
    """Only the key's public identifier. The server resolves its owner and set."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["key"]
    id: UUID


class InviteeInput(BaseModel):
    """Planned access of an unsaved, account-scoped member."""

    tool_set_id: UUID | None = None
    no_tools: bool = False
    team_ids: list[UUID] = Field(default_factory=list, max_length=50)

    def to_invitee(self) -> Invitee:
        """Return the service value."""
        return Invitee(self.tool_set_id, self.no_tools, tuple(self.team_ids))


class CallInput(BaseModel):
    """Bounded sample inputs, never persisted or included in results."""

    tool_id: str = Field(min_length=3, max_length=600)
    arguments: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_arguments(self) -> "CallInput":
        """Bound the encoded size of a custom call."""
        encoded = json.dumps(
            self.arguments, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(encoded) > MAX_ARGUMENT_BYTES:
            raise ValueError("Arguments are too large to preview")
        return self


class DraftCall(CallInput):
    """A custom call cannot replace the verified subject or the draft."""

    model_config = ConfigDict(extra="forbid")
    schema_revision: str = Field(min_length=64, max_length=64)


class PreviewRequest(CallInput):
    """One caller, one tool, sample arguments and an optional proposal.

    ``proposed`` replaces the saved settings of ``tool_set_id`` for this
    preview only. ``assign`` previews the subject directly assigned to
    ``tool_set_id`` (saved or proposed) in place of its current direct set.
    With ``key_binding`` a saved set further limits the caller instead.
    """

    subject: Subject | KeySubject
    schema_revision: str | None = Field(default=None, max_length=64)
    tool_set_id: UUID | None = None
    proposed: SetInput | None = None
    assign: bool = False
    key_binding: bool = False
    invitee: InviteeInput | None = None

    @model_validator(mode="after")
    def check_scope(self) -> "PreviewRequest":
        """A proposal or assignment must name the set it changes."""
        if (self.proposed is not None or self.assign) and self.tool_set_id is None:
            raise ValueError("A proposed change needs tool_set_id")
        if (self.subject.kind == "invitee") != (self.invitee is not None):
            raise ValueError("An invitee subject needs its planned access")
        return self


class StageView(BaseModel):
    """One runtime check."""

    key: str
    label: str
    outcome: Literal["pass", "approval", "block", "unknown"]
    detail: str


class PreviewRule(BaseModel):
    """Visible rule information only, without expressions or argument values."""

    id: UUID
    action: str
    priority: int
    description: str | None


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
    rule: PreviewRule | None = None
    signin: list[dict[str, Any]] = Field(default_factory=list)
    if_signed_in: (
        Literal["allowed", "approval_required", "blocked", "indeterminate"] | None
    ) = None


class SamplesRequest(BaseModel):
    """One subject and the same optional proposal as a preview."""

    subject: Subject | KeySubject
    tool_set_id: UUID | None = None
    proposed: SetInput | None = None
    assign: bool = False
    key_binding: bool = False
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


class DraftSample(BaseModel):
    """The same request evaluated against the current and proposed stops."""

    label: str
    reason: str
    preview: PreviewView
    before: Outcome | None = None


class DraftView(BaseModel):
    """Only administrators can receive tool data or edit examples."""

    samples: list[DraftSample] = Field(max_length=MAX_SAMPLES)
    can_test_tools: bool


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


class SampleField(BaseModel):
    """Safe input metadata. Example values and defaults never leave the server."""

    name: str
    types: list[str]
    required: bool
    minor_units: bool


class SampleSchema(BaseModel):
    """A missing field list means the tool needs the typed fallback editor."""

    fields: list[SampleField] | None
    additional: bool
    requires_secret: bool
    revision: str

    def accepts(self, arguments: dict[str, Any]) -> bool:
        """Check custom input against the projection, never untrusted schema code."""
        if self.requires_secret or any(secret_field(key) for key in arguments):
            return False
        for key, value in arguments.items():
            if (
                re.fullmatch("currency(_?code)?", key, re.I)
                and value is not None
                and not re.fullmatch("[a-zA-Z]{3}", str(value))
            ):
                return False
        if self.fields is None:
            return True
        if not self.additional and arguments.keys() - {f.name for f in self.fields}:
            return False
        for field in self.fields:
            if field.name not in arguments:
                if field.required:
                    return False
                continue
            value = arguments[field.name]
            if field.types and not any(
                Draft202012Validator.TYPE_CHECKER.is_type(value, kind)
                for kind in field.types
            ):
                return False
            if (
                value is not None
                and field.minor_units
                and not re.fullmatch(r"-?[0-9]+", str(value))
            ):
                return False
        return True


_INPUT_TYPES = ("string", "integer", "number", "boolean", "object", "array", "null")


def _field_types(spec: dict[str, Any]) -> list[str]:
    """Project primitive and nullable types without forwarding arbitrary metadata."""
    types = spec.get("type")
    if types is None:
        variants = spec.get("anyOf", spec.get("oneOf"))
        if isinstance(variants, list) and all(isinstance(v, dict) for v in variants):
            types = [v.get("type") for v in variants]
    if not isinstance(types, list):
        types = [types]
    if not all(t in _INPUT_TYPES for t in types):
        return []
    return [t for t in _INPUT_TYPES if t in types]


def _sample_schema(db: Session, user: models.User, tool_id: str) -> SampleSchema:
    """Resolve exactly one choice. Discard descriptions, defaults and credentials."""
    try:
        server_id, name = parse_tool_id(tool_id)
    except ValueError as exc:
        raise HTTPException(404, "Tool not found") from exc
    if server_id is None:
        builtin = next((t for t in BUILTIN_TOOLS if t["name"] == name), None)
        raw = (builtin.get("schema") or {}) if builtin else None
    else:
        raw = access_samples.tool_schema(
            db, user.account_id, server_id, name, viewer=user
        )
    if raw is None:
        raise HTTPException(404, "Tool not found")

    properties = raw.get("properties") if isinstance(raw, dict) else None
    if isinstance(raw, dict) and raw.get("additionalProperties") is False:
        properties = raw.get("properties", {})
    required = raw.get("required", []) if isinstance(raw, dict) else []
    fields: list[SampleField] | None = None
    requires_secret = False
    additional = True
    if (
        isinstance(properties, dict)
        and isinstance(required, list)
        and all(isinstance(key, str) and key in properties for key in required)
    ):
        fields = []
        additional = raw.get("additionalProperties") is not False
        for key, definition in properties.items():
            spec = definition if isinstance(definition, dict) else {}
            if (
                secret_field(key.replace("-", "_"))
                or key.startswith("_preloop_")
                or spec.get("writeOnly")
                or spec.get("format") in ("password", "secret")
            ):
                requires_secret |= key in required
                # Extra rows must not reintroduce a hidden field.
                additional = False
                continue
            hint = " ".join(
                str(spec.get(k, "")) for k in ("description", "title", "unit")
            )
            fields.append(
                SampleField(
                    name=key,
                    types=_field_types(spec),
                    required=key in required,
                    minor_units=bool(
                        re.search(r"minor[ _-]?units?|\bcents?\b|\bpence\b", hint, re.I)
                        or re.search(r"(?:minor(?:_units?)?|_cents|_pence)$", key, re.I)
                    ),
                )
            )
        fields.sort(key=lambda f: (not f.required, not f.minor_units))
    # Compare only the public input contract. A private default must never
    # influence a value a caller can observe.
    shape = [f.model_dump() for f in fields] if fields is not None else None
    revision = hashlib.sha256(
        json.dumps([shape, additional, requires_secret]).encode()
    ).hexdigest()
    return SampleSchema(
        fields=fields,
        requires_secret=requires_secret,
        additional=additional,
        revision=revision,
    )


@router.get("/schema")
def sample_schema(
    response: Response,
    tool_id: str = Query(min_length=3, max_length=600),
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SampleSchema:
    """Get safe input fields for a single tool visible to this previewer."""
    response.headers["Cache-Control"] = "no-store"
    return _sample_schema(db, user, tool_id)


def _check_key_agent(db: Session, user: models.User, agent_id: UUID) -> None:
    """Apply the same management checks to both proposed and existing keys."""
    from preloop.api.auth.router import _resolve_user_permissions
    from preloop.services.member_scope import ensure_can_manage_agent
    from preloop.utils.permissions import ensure_permission_in_oss

    allowed = _resolve_user_permissions(user, db)
    if allowed is not None and "manage_own_agents" not in allowed:
        raise HTTPException(403, "Choose an allowed scope.")
    ensure_permission_in_oss(db, user, "manage_own_agents")
    ensure_can_manage_agent(db, user, agent_id)


def _subject(
    db: Session,
    user: models.User,
    request: Request,
    payload: PreviewRequest | SamplesRequest,
) -> tuple[Subject, IssuedKey | None]:
    """Resolve the saved key from the signed-in person's own active inventory."""
    if not isinstance(payload.subject, KeySubject):
        return payload.subject, None
    require_person(request, user)
    if payload.tool_set_id or payload.assign or payload.key_binding or payload.proposed:
        raise HTTPException(422, "An issued key has its own tool set.")
    key = crud_api_key.get_by_id_and_user(
        db,
        key_id=payload.subject.id,
        username=user.username,
        account_id=str(user.account_id),
    )
    subject, binding = _key_subject(db, user, key)
    if subject.kind == "member":
        try:
            # Always recheck the selected key, even if it appeared in choices.
            upstream_connections.standalone_principal(db, user.account_id, binding.id)
        except upstream_connections.ConnectionUnavailableError:
            raise HTTPException(403, "Choose an active tool-call key.") from None
    return subject, binding


def _key_subject(
    db: Session, user: models.User, key: models.ApiKey | None
) -> tuple[Subject, IssuedKey]:
    """Apply identical ownership and runtime checks to selection and simulation."""
    if key is None or key.account_id != user.account_id or key.user_id != user.id:
        raise HTTPException(404, "API key not found")
    context = key.context_data or {}
    if (
        not key.is_valid()
        or key.requires_machine_authorization
        or "mcp:write" not in key.scopes
        or not isinstance(context, dict)
        or context.get("runtime_session_id")
        or context.get("flow_execution_id")
        or context.get("allowed_mcp_tools") is not None
    ):
        raise HTTPException(403, "Choose an active tool-call key.")
    enforce_runtime_api_key_scope(key)
    binding = IssuedKey(key.id, key.tool_set_id)
    if context.get("managed_agent_id"):
        agent = managed_agent_auth.authenticate(
            db,
            account_id=user.account_id,
            key_id=key.id,
            agent_id=context["managed_agent_id"],
            touch=False,
        )
        if agent is None:
            raise HTTPException(403, "Choose an active agent credential.")
        _check_key_agent(db, user, agent.principal_id)
        return Subject(kind="agent", id=str(agent.principal_id)), binding
    if context.get("credential_kind") or context.get("runtime_principal"):
        raise HTTPException(403, "Choose a personal tool-call key.")
    return Subject(kind="member", id=str(user.id)), binding


def _proposal(
    db: Session, user: models.User, payload: "PreviewRequest | SamplesRequest"
) -> ProposedSet | None:
    """Validate the proposal like a save, or take the saved set for an assignment."""
    account_id = user.account_id
    if payload.key_binding:
        if (
            payload.assign != (payload.tool_set_id is not None)
            or payload.proposed
            or payload.subject.kind not in {"member", "agent"}
            or (payload.subject.kind == "agent" and not payload.tool_set_id)
        ):
            raise ValueError("A key can only bind a saved set to a member or agent")
        if payload.subject.kind == "member":
            if payload.subject.id != str(user.id):
                raise HTTPException(403, "Choose your own membership.")
        else:
            _check_key_agent(db, user, UUID(str(payload.subject.id)))
    if payload.tool_set_id is None:
        return None
    from preloop.models.crud import server_access

    server_access.check_selection(
        db,
        user,
        payload.tool_set_id,
        [*payload.proposed.members, *payload.proposed.rules]
        if payload.proposed
        else [],
    )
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
            approve_changes=payload.proposed.approve_changes,
            presets={
                (r.mcp_server_id, r.tool_name): r.preset
                for r in payload.proposed.rules
                if r.preset
            },
        )
    if not payload.assign:
        return None
    row = tool_sets.get_set(db, account_id, payload.tool_set_id)
    if row is None:
        raise PreviewNotFoundError("Tool set not found")
    if payload.key_binding and not row.enabled:
        raise HTTPException(403, "Choose an enabled tool set.")
    return ProposedSet(
        row.id,
        row.name,
        row.enabled,
        row.include_builtins,
        row.read_only,
        {(m.mcp_server_id, m.tool_name) for m in row.members},
        {(r.mcp_server_id, r.tool_name): r.decision for r in row.rules},
        key_binding=payload.key_binding,
        approve_changes=row.approve_changes,
        presets=tool_sets.rule_presets(row),
    )


def validate_call(
    db: Session, user: models.User, payload: PreviewRequest | DraftCall
) -> None:
    """Validate a custom sample against the current safe schema."""
    if payload.schema_revision is not None:
        current = _sample_schema(db, user, payload.tool_id)
        if current.revision != payload.schema_revision:
            if isinstance(payload, DraftCall):
                raise HTTPException(409, {"code": "schema_changed"})
            raise HTTPException(
                409, "Tool inputs changed. Review the fields and retry."
            )
        if not current.accepts(payload.arguments):
            raise HTTPException(
                422, "Supply the missing arguments and check their types."
            )


class InspectRequest(BaseModel):
    """Only a saved identity and the source. The tool defines the argument name."""

    model_config = ConfigDict(extra="forbid")
    subject: Subject | KeySubject
    tool_id: str = Field(min_length=3, max_length=600)
    source: str = Field(min_length=1, max_length=MAX_SOURCE, repr=False)


class DetectedRequest(BaseModel):
    """One potential request from static source inspection."""

    method: str
    path: str
    resolved: bool


class InspectView(BaseModel):
    """One saved-policy decision with a redaction-safe static reading."""

    preview: PreviewView
    profile: JSProfileName
    complete: bool
    reason: str
    requests: list[DetectedRequest]
    redacted: bool


@router.post("/inspect")
def inspect_executor(
    payload: InspectRequest,
    request: Request,
    response: Response,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> InspectView:
    """Inspect one script against saved rules without running it or creating a hold."""
    response.headers["Cache-Control"] = "no-store"
    if payload.subject.kind == "invitee" or not payload.source.strip():
        raise HTTPException(422, "Choose an existing caller and supply a script.")
    subject, issued_key = _subject(
        db, user, request, SamplesRequest(subject=payload.subject)
    )
    try:
        server_id, name = parse_tool_id(payload.tool_id)
        if server_id is None:
            raise PreviewNotFoundError()
        if not agent_access.visible_servers(db, user, {server_id}):
            raise PreviewNotFoundError()
        agent_access.server_metadata(db, user.account_id, server_id)
        tool = crud_mcp_tool.get_by_server_and_name(db, server_id=server_id, name=name)
        if tool is None or tool.shadowed:
            raise PreviewNotFoundError()
        argument = code_argument(name, tool.input_schema)
        if not argument:
            raise HTTPException(409, "The tool no longer accepts a single script.")
        reading = CodePreview()
        result = preview_access(
            db,
            account_id=user.account_id,
            subject_kind=subject.kind,
            subject_id=subject.id,
            issued_key=issued_key,
            tool_id=payload.tool_id,
            arguments={argument: payload.source},
            inspection=reading,
        )
    except LookupError:
        raise HTTPException(404, "Caller or tool unavailable.") from None
    except ValueError:
        raise HTTPException(422, "Unable to preview this call.") from None
    return InspectView(preview=_view(db, user, result), **asdict(reading))


@router.post("/preview")
def preview(
    payload: PreviewRequest,
    request: Request,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> PreviewView:
    """Explain the runtime decision for a caller and tool. Writes nothing."""
    subject, issued_key = _subject(db, user, request, payload)
    validate_call(db, user, payload)
    try:
        selected, _ = parse_tool_id(payload.tool_id)
        if selected and not agent_access.visible_servers(db, user, {selected}):
            raise PreviewNotFoundError("Tool not found")
        proposal = _proposal(db, user, payload)
        result = preview_access(
            db,
            account_id=user.account_id,
            subject_kind=subject.kind,
            subject_id=subject.id,
            issued_key=issued_key,
            tool_id=payload.tool_id,
            arguments=payload.arguments,
            proposal=proposal,
            assign_proposal=payload.assign,
            draft_scope="key" if payload.key_binding else None,
            invitee=payload.invitee.to_invitee() if payload.invitee else None,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc) or "Not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _view(db, user, result)


def _view(db: Session, user: models.User, result: Preview) -> PreviewView:
    """Expose the matching rule only when visible within this account."""
    view = PreviewView.model_validate(asdict(result))
    if result.matched_rule_id and has_permission(user, "view_tools", db):
        rule = crud_tool_access_rule.get(
            db, id=result.matched_rule_id, account_id=str(user.account_id)
        )
        if rule and rule.is_enabled:
            view.rule = PreviewRule.model_validate(rule, from_attributes=True)
    if result.matched_rule_id and not view.rule:
        for stage in [view.controlling, *view.stages]:
            if stage and stage.key == "policy":
                stage.detail = "Access rule"
    return view


def draft_call(
    db: Session, user: models.User, call: DraftCall | None, can_test: bool
) -> tuple[str, dict[str, Any]] | None:
    """Retain the same tool authorization for custom calls and examples."""
    if call is None:
        return None
    if not can_test:
        raise HTTPException(403, "Account administrator required")
    validate_call(db, user, call)
    return call.tool_id, call.arguments


def draft_view(
    db: Session, user: models.User, examples: list[Example], can_test: bool
) -> DraftView:
    """Apply the shared rule visibility check to every result."""
    return DraftView(
        can_test_tools=can_test,
        samples=[
            DraftSample(
                label=row.label,
                reason=row.reason,
                before=row.before,
                preview=_view(db, user, row.preview),
            )
            for row in examples
        ],
    )


@router.post("/samples")
def samples(
    payload: SamplesRequest,
    request: Request,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
) -> SamplesView:
    """Preview up to five example calls chosen for one subject. Writes nothing.

    Examples come from the subject's calls in the last thirty days, the
    account's tool rules and its inventory. Only tool names leave the
    service; past argument values never do.
    """
    subject, issued_key = _subject(db, user, request, payload)
    try:
        proposal = _proposal(db, user, payload)
        rows = preview_samples(
            db,
            viewer=user,
            show_conditions=has_permission(user, "view_policies", db),
            include_client_history=payload.subject.kind == "client"
            and has_permission(user, "view_approvals", db),
            account_id=user.account_id,
            subject_kind=subject.kind,
            subject_id=subject.id,
            issued_key=issued_key,
            proposal=proposal,
            assign_proposal=payload.assign,
            draft_scope="key" if payload.key_binding else None,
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
                preview=_view(db, user, r.preview),
            )
            for r in rows
        ]
    )


@router.get("/choices")
def choices(
    request: Request,
    response: Response,
    user: models.User = Depends(admin),
    db: Session = Depends(get_db_session),
    tools_only: bool = False,
    subjects_only: bool = False,
    include_keys: bool = False,
) -> Choices:
    """List the account's members, agents, clients and discovered tools."""
    response.headers["Cache-Control"] = "no-store"
    kinds = {"users": "member", "agents": "agent", "clients": "client"}
    subjects = []
    for row in [] if tools_only else tool_sets.assignment_choices(db, user.account_id):
        kind = kinds.get(row["kind"])
        if kind is None:
            continue
        subject_id = f"{row['user_id']}:{row['id']}" if kind == "client" else row["id"]
        subjects.append(Choice(kind=kind, id=subject_id, name=row["name"]))
    if include_keys and not tools_only:
        require_person(request, user)
        for key in upstream_connections.preview_key_candidates(db, user):
            try:
                _key_subject(db, user, key)
            except HTTPException as exc:
                if exc.status_code not in {403, 404}:
                    raise
                continue
            subjects.append(Choice(kind="key", id=str(key.id), name=key.name))
    if subjects_only:
        return Choices(subjects=subjects, tools=[])
    tools = [
        Choice(kind="builtin", id=f"builtin/{t['name']}", name=t["name"])
        for t in sorted(BUILTIN_TOOLS, key=lambda t: t["name"])
    ]
    tools.extend(
        Choice(kind="mcp", id=f"{server_id}/{name}", name=name, detail=server)
        for server_id, server, name in access_samples.tool_choices(
            db, user.account_id, viewer=user
        )
    )
    return Choices(subjects=subjects, tools=tools)

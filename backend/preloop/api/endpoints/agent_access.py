"""Reviewed agent setup, one-time disclosure and exact first-use verification."""

import hmac
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_rules, effective_access
from preloop.models import models
from preloop.models.crud import (
    agent_access as store,
    crud_account,
    crud_managed_agent,
    tool_sets,
    upstream_connections,
)
from preloop.models.crud.access_request import digest
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable
from preloop.route_fields import RouteFields
from preloop.schemas.session_reader import SessionRow
from preloop.services import agent_access as setup, key_reveal
from preloop.services.authentication_policy import require_account_step_up
from preloop.services.member_scope import ensure_can_manage_agent
from preloop.utils.audit import log_config_change

Database = Annotated[Session, Depends(get_db_session)]
User = Annotated[models.User, Depends(get_current_active_user)]
ROOT = "/account/agents/with-access"


def operator(
    request: Request, response: Response, db: Database, current_user: User
) -> None:
    """Only interactive users with the new console may reach these operations."""
    response.headers["Cache-Control"] = "no-store"
    key_reveal.require_person(request, current_user)
    console_rules.require(db, current_user, "view_agents")


router = APIRouter(dependencies=[Depends(console_rules.enabled), Depends(operator)])


def endpoint_slug(user: models.User, operation_id: UUID) -> str:
    """The tool set slug an operation's agent will have, known before creation.

    The same account, person and operation give the same slug, so Review can
    show the address the agent will use. It is keyed with the server secret:
    nobody can compute another person's address from the ids they can see.
    It is an address, not a secret, and nothing answers there until the
    agent exists; the key is what gives access. Same length and alphabet as
    the random slug it replaces.

    Args:
        user: The person who started the operation.
        operation_id: The client's operation id.

    Returns:
        ``agent-`` and 32 lowercase hex characters.
    """
    from preloop.api.auth.jwt import SECRET_KEY

    message = digest(user.account_id, user.person_id, operation_id)
    keyed = hmac.new(SECRET_KEY.encode(), message.encode(), sha256).hexdigest()
    return f"agent-{keyed[:32]}"


def authorize(db: Session, user: models.User, *, writes: bool = False) -> None:
    """Check all independent authorities before inspecting a production draft."""
    if not tool_sets.can_manage(db, user):
        raise HTTPException(403, "Account administrator required.")
    if writes:
        console_rules.require(db, user, "view_approvals")
    for grant in ("manage_own_agents", "view_tools", "manage_tools"):
        console_rules.require(db, user, grant)


@contextmanager
def transaction(db: Session) -> Iterator[None]:
    """Fail closed without reflecting submitted arguments or database parameters."""
    try:
        yield
    except PermissionError:
        raise HTTPException(403, "Access unavailable.") from None
    except LookupError:
        raise HTTPException(
            404, "Agent, selection or connection unavailable."
        ) from None
    except ValueError:
        raise HTTPException(
            422, "Check the owner, tool hints, sign-ins and workflow."
        ) from None
    except SQLAlchemyError:
        raise HTTPException(409, "Check the operation before trying again.") from None
    finally:
        if db.in_transaction():
            db.rollback()


def check_owner(db: Session, user: models.User, owner: UUID) -> None:
    """Intersect the active authorizer with the existing ownership check."""
    if owner != user.id:
        console_rules.require(db, user, "manage_agents")
        console_rules.require(db, user, "view_users")


class AgentAccessPreview(setup.Selection):
    """Optional custom example with a reviewed schema."""

    call: effective_access.DraftCall | None = None


class AgentServiceSignIn(BaseModel):
    """Write-only credential for one exact selected service."""

    model_config = ConfigDict(extra="forbid")
    server_id: UUID
    token: SecretStr = Field(min_length=1, max_length=8192, repr=False)


class AgentAccessCreate(setup.Selection):
    """Only confirmation accepts service secrets."""

    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    services: list[AgentServiceSignIn] = Field(
        default_factory=list, max_length=100, repr=False
    )


class AgentAccessReplace(BaseModel):
    """Compare and swap the reviewed pending credential, exactly once."""

    model_config = ConfigDict(extra="forbid")
    credential_id: UUID
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class AgentFirstUse(BaseModel):
    """No arguments, results or provider details leave the gateway record."""

    case_id: UUID
    tool_name: str
    at: datetime


class AgentArrival(AgentFirstUse):
    """A call that arrived as this agent on this key, and what happened to it."""

    result: Literal["allowed", "held", "refused", "failed"]


class AgentAccessReceipt(BaseModel):
    """Durable, safe-to-refetch state. The endpoint is always a relative path."""

    operation_id: UUID
    state: Literal["waiting", "verified", "revoked", "expired", "cancelled", "changed"]
    agent_id: UUID | None = None
    # Shown beside each arrival ("as <agent name>"), also on a reopened check.
    agent_name: str | None = None
    credential_id: UUID | None = None
    api_key_id: UUID | None = None
    tool_set_id: UUID | None = None
    expires_at: datetime | None = None
    endpoint: str | None = None
    revision: str | None = None
    first_use: AgentFirstUse | None = None
    connected_at: datetime | None = None
    arrivals: list[AgentArrival] | None = None


class AgentAccessIssuance(AgentAccessReceipt):
    """Only a successful first commit has a token field."""

    token: str | None = Field(default=None, repr=False)


def visible(
    db: Session, user: models.User, agent_id: UUID, *, lock: bool = False
) -> models.ManagedAgent:
    """An operation id never grants continuing access after a transfer."""
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(user.account_id), agent_id=str(agent_id), for_update=lock
    )
    if not agent or not filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent]):
        raise LookupError
    ensure_can_manage_agent(db, user, agent_id)
    return agent


def status(
    db: Session, user: models.User, row: models.AgentAccess, *, lock: bool = False
) -> AgentAccessReceipt:
    """Read fresh bindings and the exact credential's first executed read."""
    if not row.agent_id or not row.tool_set_id:
        return AgentAccessReceipt(operation_id=row.operation_id, state="cancelled")
    agent = visible(db, user, row.agent_id, lock=lock)
    credential, key = store.current_credential(db, row, lock=lock)
    selected = (tool_sets.locked_set if lock else tool_sets.get_set)(
        db, user.account_id, row.tool_set_id
    )
    if not selected:
        raise LookupError
    saved = row.selection or {}
    inherited = (
        setup.inherited_revision(db, user.account_id, agent.owner_user_id, lock=lock)
        if agent.owner_user_id
        else None
    )
    bindings = digest(store.bindings(db, user.account_id, agent.id))
    event = store.first_use(db, row, key)
    result = AgentAccessReceipt(
        operation_id=row.operation_id,
        agent_id=agent.id,
        agent_name=agent.display_name,
        credential_id=credential.id,
        api_key_id=key.id,
        tool_set_id=selected.id,
        expires_at=key.expires_at,
        endpoint=f"/mcp/v1/sets/{selected.slug}",
        state="waiting",
        revision=digest(
            row.id,
            credential.id,
            tool_sets.revision(selected),
            agent.owner_user_id,
            key.expires_at,
            row.scope_revision,
            inherited,
            bindings,
        ),
    )
    if not key.is_active or credential.status != "active":
        result.state = "revoked"
    elif (
        saved.get("inherited") != inherited
        or saved.get("bindings") != bindings
        or agent.lifecycle_state != "active"
        or key.tool_set_id != selected.id
        or agent.tool_set_id != selected.id
        or not selected.enabled
        or str(agent.owner_user_id) != saved.get("owner")
        or saved.get("set_revision") != tool_sets.revision(selected)
    ):
        result.state = "changed"
        result.endpoint = None
    elif event:
        result.state = "expired" if key.is_expired else "verified"
        result.first_use = AgentFirstUse.model_validate(event)
    elif key.is_expired:
        result.state = "expired"
    if result.state == "waiting":
        # Only while waiting: what arrived so far, and whether the key was used.
        result.connected_at = store.connected_at(row, key)
        result.arrivals = [
            AgentArrival.model_validate(item) for item in store.arrivals(db, row, key)
        ] or None
    return result


class AgentAccessComparison(BaseModel):
    """Two authorization projections for one public tool identity."""

    tool_id: str
    reason: str | None = None
    before: effective_access.PreviewView
    preview: effective_access.PreviewView


class AgentAccessDestination(BaseModel):
    """Only public routing facts belong in a preview."""

    id: UUID
    name: str
    reviewers: str
    channel: str
    timeout: int
    unanswered: str
    required: int
    ready: bool


class AgentProviderPlan(BaseModel):
    """One sign-in requirement, including servers outside the five samples."""

    server_id: UUID
    server_name: str
    mode: Literal["service", "shared", "none"]
    auth_type: str
    credential_kind: Literal["key"] | None = None
    agent_key_header: str | None = None


class AgentAccessReview(RouteFields):
    """Confirmation is always bound to the reviewed providers, routes and owner."""

    revision: str
    can_create: bool
    read_only: bool
    selection_name: str
    providers: list[AgentProviderPlan]
    service_server_ids: list[UUID]
    workflow: AgentAccessDestination | None
    samples: list[AgentAccessComparison]
    endpoint: str


@router.post(ROOT + "/preview", response_model=AgentAccessReview)
def preview_agent_access(
    payload: AgentAccessPreview, db: Database, current_user: User
) -> dict[str, Any]:
    """Compare strict reads with the proposed agent without issuing or invoking."""
    authorize(db, current_user, writes=bool(payload.writes))
    with transaction(db):
        draft = setup.Selection.model_validate(payload.model_dump(exclude={"call"}))
        account = crud_account.get(db, id=current_user.account_id)
        if not account or not account.is_active:
            raise LookupError
        if store.name_taken(db, account.id, draft.display_name):
            raise HTTPException(409, "Choose another agent name.")
        check_owner(db, current_user, draft.owner_user_id)
        checked = setup.review(db, current_user, account, draft)
        calls: list[tuple[str, str, dict[str, Any]]] = [
            (tool, reason, {}) for tool, reason in checked.samples
        ]
        if payload.call:
            setup.check_tools(db, current_user, [payload.call.tool_id])
            effective_access.validate_call(db, current_user, payload.call)
            calls.append((payload.call.tool_id, "custom", payload.call.arguments))
        samples = []
        for tool, reason, arguments in calls:
            results = [
                effective_access._view(
                    db,
                    current_user,
                    setup.predict(
                        db, account.id, checked, tool, arguments, strict=strict
                    ),
                )
                for strict in (True, False)
            ]
            samples.append(
                dict(tool_id=tool, reason=reason, before=results[0], preview=results[1])
            )
        return dict(
            revision=checked.revision,
            can_create=checked.can_create,
            read_only=checked.proposal.read_only,
            selection_name=checked.proposal.name,
            providers=[
                dict(
                    server_id=s.id,
                    server_name=s.name,
                    mode="service"
                    if s.id in checked.overlay.service_servers
                    else "none"
                    if s.auth_type == "none"
                    else "shared",
                    auth_type=s.auth_type,
                    credential_kind="key"
                    if s.id in checked.overlay.service_servers
                    else None,
                    agent_key_header=s.agent_key_header
                    if s.id in checked.overlay.service_servers
                    and s.auth_type == "oauth"
                    else None,
                )
                for s in checked.servers.values()
            ],
            service_server_ids=sorted(checked.overlay.service_servers),
            workflow=checked.route,
            samples=samples,
            endpoint=f"/mcp/v1/sets/{endpoint_slug(current_user, draft.operation_id)}",
        )


def _request_digest(draft: setup.Selection) -> str:
    """Name one request. An unused newer choice leaves older names unchanged."""
    fields = draft.model_dump()
    if not fields["treat_as_read"]:
        del fields["treat_as_read"]
    return digest(fields)


def issue(
    db: Session, user: models.User, row: models.AgentAccess, checked: setup.Reviewed
) -> AgentAccessIssuance:
    """Confirm persisted ceilings before disclosing the one-time token."""
    token = store.issue(db, user, row, checked.selection["expires_in_days"])
    receipt = status(db, user, row)
    surface = tool_sets.resolve(
        db, user.account_id, row.tool_set_id, None, agent_id=row.agent_id
    )
    if not surface or receipt.state != "waiting":
        raise HTTPException(409, "Check the saved credential and selection.")
    for server_id, name in checked.proposal.members:
        assert name
        action = surface.decision(server_id, name, {})[0]
        if action == "deny" or (
            checked.proposal.rules.get((server_id, name)) == "require_approval"
            and action != "require_approval"
        ):
            raise HTTPException(409, "The effective limits changed.")
    db.commit()
    return AgentAccessIssuance(**receipt.model_dump(), token=token)


@router.post(
    ROOT,
    response_model_exclude_none=True,
    dependencies=[Depends(require_account_step_up("api_key.create"))],
)
def create_agent_with_access(
    payload: AgentAccessCreate, db: Database, current_user: User
) -> AgentAccessIssuance:
    """Commit one private agent, selection, service assignments and bound key."""
    with transaction(db):
        account = crud_account.lock_for_update(db, account_id=current_user.account_id)
        authorize(db, current_user, writes=bool(payload.writes))
        draft = setup.Selection.model_validate(
            payload.model_dump(exclude={"revision", "services"})
        )
        existing = store.receipt(db, current_user, draft.operation_id)
        if existing:
            if existing.revision != payload.revision or (existing.selection or {}).get(
                "request"
            ) != _request_digest(draft):
                raise HTTPException(409, "Operation already used or cancelled.")
            return AgentAccessIssuance(
                **status(db, current_user, existing).model_dump()
            )
        check_owner(db, current_user, draft.owner_user_id)
        checked = setup.review(db, current_user, account, draft, lock=True)
        if (
            checked.revision != payload.revision
            or not checked.can_create
            or store.name_taken(db, account.id, draft.display_name)
        ):
            raise HTTPException(409, "Access changed. Review the selection again.")
        if (
            len(payload.services) != len(checked.overlay.service_servers)
            or {s.server_id for s in payload.services}
            != checked.overlay.service_servers
        ):
            raise HTTPException(422, "Provide one sign-in for each selected service.")
        row = store.reserve(db, current_user, draft.operation_id)
        p = checked.proposal
        selected = tool_sets.save(
            db,
            account.id,
            current_user.id,
            None,
            name=p.name,
            slug=endpoint_slug(current_user, draft.operation_id),
            description="",
            enabled=True,
            include_builtins=False,
            members=p.members,
            read_only=p.read_only,
            approve_changes=p.approve_changes,
            rules=p.rules,
            presets=p.presets,
            commit=False,
        )
        agent = crud_managed_agent.create_custom_agent(
            db,
            account_id=account.id,
            display_name=draft.display_name,
            owner_user_id=draft.owner_user_id,
            tool_set_id=selected.id,
            commit=False,
        )
        for service in payload.services:
            upstream_connections.assign(
                db,
                checked.servers[service.server_id],
                agent_id=agent.id,
                key_id=None,
                mode="service",
                user_id=None,
                token=service.token.get_secret_value(),
            )
        db.flush()
        links = store.bindings(db, account.id, agent.id)
        if {
            link["server_id"] for link in links if link["available"]
        } != checked.overlay.service_servers:
            raise HTTPException(409, "Service assignment unavailable.")
        row.agent_id, row.tool_set_id = agent.id, selected.id
        row.revision, row.scope_revision = checked.revision, checked.scope_revision
        row.selection = dict(
            **checked.selection,
            request=_request_digest(draft),
            owner=str(agent.owner_user_id),
            set_revision=tool_sets.revision(selected),
            bindings=digest(links),
        )
        issued = issue(db, current_user, row, checked)
        created = {"id": str(agent.id), "name": agent.display_name}
    log_config_change(
        db,
        user=current_user,
        config_type="agent",
        action="created",
        new_value=created,
    )
    return issued


@router.get(ROOT + "/{operation_id}", response_model_exclude_none=True)
def agent_access_receipt(
    operation_id: UUID, db: Database, current_user: User
) -> AgentAccessReceipt:
    """Recover a lost response by operation id, without recovering a secret."""
    authorize(db, current_user)
    with transaction(db):
        row = store.receipt(db, current_user, operation_id)
        if not row:
            raise LookupError
        return status(db, current_user, row)


@router.delete(
    ROOT + "/{operation_id}",
    response_model_exclude_none=True,
    dependencies=[Depends(require_account_step_up("api_key.delete"))],
)
def cancel_agent_access(
    operation_id: UUID,
    db: Database,
    current_user: User,
    credential_id: UUID | None = None,
) -> AgentAccessReceipt:
    """Cancel even before issuance. A late cancellation cannot revoke a replacement."""
    with transaction(db):
        crud_account.lock_for_update(db, account_id=current_user.account_id)
        authorize(db, current_user)
        row = store.receipt(db, current_user, operation_id)
        if not row:
            if credential_id:
                raise LookupError
            row = store.reserve(db, current_user, operation_id)
        result = status(db, current_user, row, lock=True)
        if (
            (credential_id and row.credential_id != credential_id)
            or (not credential_id and row.previous_credential_id)
            or result.first_use is not None
        ):
            raise HTTPException(409, "Check the current credential before revoking.")
        if result.state not in {"revoked", "cancelled"}:
            store.revoke(db, row)
            result.state = "revoked"
        db.commit()
        return result


@router.post(
    ROOT + "/{operation_id}/replace",
    response_model_exclude_none=True,
    dependencies=[
        Depends(require_account_step_up("api_key.create")),
        Depends(require_account_step_up("api_key.delete")),
    ],
)
def replace_pending_key(
    operation_id: UUID, payload: AgentAccessReplace, db: Database, current_user: User
) -> AgentAccessIssuance:
    """Revoke the pending credential before issuing its replacement atomically."""
    with transaction(db):
        account = crud_account.lock_for_update(db, account_id=current_user.account_id)
        authorize(db, current_user)
        row = store.receipt(db, current_user, operation_id)
        if not row or not row.agent_id or not row.selection:
            raise LookupError
        current = status(db, current_user, row, lock=True)
        if row.previous_credential_id == payload.credential_id:
            return AgentAccessIssuance(**current.model_dump())
        if (
            current.credential_id != payload.credential_id
            or current.revision != payload.revision
            or current.state not in {"waiting", "expired"}
            or current.first_use is not None
        ):
            raise HTTPException(409, "Check the current credential before replacing.")
        agent = visible(db, current_user, row.agent_id)
        saved = row.selection
        if saved["writes"]:
            console_rules.require(db, current_user, "view_approvals")
        draft = setup.Selection(
            operation_id=operation_id,
            display_name=agent.display_name,
            owner_user_id=saved["owner"],
            reads=[f"{s}/{t}" for s, t in saved["reads"]],
            writes=[f"{s}/{t}" for s, t in saved["writes"]],
            workflow_id=saved["workflow_id"],
            expires_in_days=saved["expires_in_days"],
        )
        check_owner(db, current_user, draft.owner_user_id)
        checked = setup.review(db, current_user, account, draft, lock=True)
        if (
            checked.scope_revision != row.scope_revision
            or not checked.can_create
            or digest(store.bindings(db, account.id, agent.id)) != saved["bindings"]
        ):
            raise HTTPException(409, "Access changed. Review the selection again.")
        store.revoke(db, row)
        return issue(db, current_user, row, checked)


class SavedAgentPreview(BaseModel):
    """Additional limits only. An issued credential cannot shed its binding."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    owner_user_id: UUID | None = None
    credential_id: UUID | None = None
    key_tool_set_id: UUID | None = None
    endpoint_tool_set_id: UUID | None = None
    tool_ids: list[Annotated[str, Field(min_length=3, max_length=600)]] = Field(
        default_factory=list, max_length=5
    )
    call: effective_access.DraftCall | None = None


def access_admin(db: Session, user: models.User) -> None:
    """Require the existing assignment and preview gate."""
    if not tool_sets.can_manage(db, user):
        raise HTTPException(403, "Account administrator required.")
    console_rules.require(db, user, "view_tools")
    console_rules.require(db, user, "manage_own_agents")


class AgentProviderBinding(BaseModel):
    """Show an effective identity only for an available grant."""

    server_id: UUID
    server_name: str
    assignment_id: UUID
    mode: str
    user_id: UUID | None
    effective_user_id: UUID | None
    consented_at: datetime | None
    consent_required: bool
    credential_kind: Literal["oauth", "key"] | None = None
    available: bool
    provider_identity: str | None
    last_used_at: datetime | None
    revision: str


class AgentCredentialBinding(BaseModel):
    """No plaintext, hash or prefix belongs to the access projection."""

    credential_id: UUID
    api_key_id: UUID
    name: str
    tool_set_id: UUID | None
    expires_at: datetime | None
    can_call: bool


class AgentSetBinding(BaseModel):
    """A direct or inherited ceiling."""

    source: str
    label: str
    tool_set_id: UUID
    name: str
    inherited: bool


class AgentSavedAccess(BaseModel):
    """The granted access displayed beside the saved configuration."""

    agent_id: UUID
    owner_user_id: UUID | None
    connections: list[AgentProviderBinding]
    credentials: list[AgentCredentialBinding]
    assignments: list[AgentSetBinding]
    revision: str
    allowed_models: list[str]
    native_tool_approvals: str
    inherits_native_mode: bool


class AgentProjectedAccess(AgentSavedAccess):
    """Proposed assignments plus the outcomes of each selected call."""

    samples: list[AgentAccessComparison]


@router.get("/agents/{agent_id}/access", response_model=AgentSavedAccess)
def read_agent_access(
    agent_id: UUID, db: Database, current_user: User
) -> dict[str, Any]:
    """Return saved limits, sign-in state and all configured model aliases."""
    access_admin(db, current_user)
    with transaction(db):
        agent = visible(db, current_user, agent_id)
        return setup.saved_scope(db, current_user, agent)


@router.post("/agents/{agent_id}/access/preview", response_model=AgentProjectedAccess)
def preview_saved_agent(
    agent_id: UUID, payload: SavedAgentPreview, db: Database, current_user: User
) -> dict[str, Any]:
    """Preview a transfer, active key and endpoint together, without side effects."""
    from preloop.models.crud import managed_agent_auth
    from preloop.services import effective_access as access

    access_admin(db, current_user)
    with transaction(db):
        agent = visible(db, current_user, agent_id)
        saved = setup.saved_scope(db, current_user, agent)
        if payload.revision != saved["revision"]:
            raise HTTPException(409, "Access changed. Refresh the agent.")
        if payload.owner_user_id and payload.owner_user_id != agent.owner_user_id:
            console_rules.require(db, current_user, "manage_agents")
            check_owner(db, current_user, payload.owner_user_id)
        projected = setup.saved_scope(
            db, current_user, agent, proposed_owner=payload.owner_user_id
        )
        if not projected["owner_user_id"]:
            raise HTTPException(422, "Choose an owner.")
        issued = None
        if payload.credential_id:
            if payload.key_tool_set_id:
                raise HTTPException(422, "An issued key has its own binding.")
            key = next(
                (
                    k
                    for k in saved["credentials"]
                    if k["credential_id"] == payload.credential_id
                ),
                None,
            )
            if (
                not key
                or not key["can_call"]
                or not managed_agent_auth.authenticate(
                    db,
                    account_id=current_user.account_id,
                    key_id=key["api_key_id"],
                    agent_id=agent.id,
                    touch=False,
                )
            ):
                raise LookupError
            issued = access.IssuedKey(key["api_key_id"], key["tool_set_id"])
        for sid in (payload.key_tool_set_id, payload.endpoint_tool_set_id):
            if sid and (
                not tool_sets.get_set(db, current_user.account_id, sid)
                or store.private_owner(db, current_user.account_id, sid)
                not in {None, agent_id}
            ):
                raise LookupError
        overlay = access.AgentOverlay(
            projected["owner_user_id"],
            agent.display_name,
            endpoint_id=payload.endpoint_tool_set_id,
        )
        setup.check_tools(db, current_user, payload.tool_ids)
        calls: list[tuple[str, dict[str, Any]]] = [
            (tool, {}) for tool in dict.fromkeys(payload.tool_ids)
        ]
        if payload.call:
            setup.check_tools(db, current_user, [payload.call.tool_id])
            effective_access.validate_call(db, current_user, payload.call)
            calls.append((payload.call.tool_id, payload.call.arguments))
        samples = []
        for tool, args in calls:
            results = []
            for proposed in (False, True):
                binding = issued
                if proposed and payload.key_tool_set_id:
                    binding = access.IssuedKey(uuid4(), payload.key_tool_set_id)
                result = access.preview_access(
                    db,
                    account_id=current_user.account_id,
                    subject_kind="agent",
                    subject_id=str(agent.id),
                    tool_id=tool,
                    arguments=args,
                    issued_key=binding,
                    agent_overlay=overlay if proposed else None,
                )
                results.append(effective_access._view(db, current_user, result))
            samples.append(dict(tool_id=tool, before=results[0], preview=results[1]))
        return dict(**projected, samples=samples)


def check_update(
    request: Request,
    db: Session,
    user: models.User,
    agent: models.ManagedAgent,
    revision: str,
    owner: str | None,
) -> None:
    """Recheck a reviewed owner or session-consent change under the agent lock."""
    key_reveal.require_person(request, user)
    console_rules.enabled(db, user, None)
    access_admin(db, user)
    try:
        if owner and UUID(owner) != agent.owner_user_id:
            console_rules.require(db, user, "manage_agents")
            check_owner(db, user, UUID(owner))
        scope = setup.saved_scope(
            db, user, agent, proposed_owner=UUID(owner) if owner else None, lock=True
        )
    except (ValueError, LookupError, PermissionError):
        raise HTTPException(409, "Review the owner and access again.") from None
    if scope["revision"] != revision:
        raise HTTPException(409, "Access changed. Review the agent again.")


class AgentSessionCount(BaseModel):
    """Independent filtered total."""

    total: int


class AgentSessionSummary(SessionRow):
    """A visible session with a bounded list of tool names."""

    tool_calls: int | None
    tool_names: list[str]
    distinct_tools: int | None


class AgentSessionPage(AgentSessionCount):
    """Activity filters do not change the independent control target."""

    next_cursor: str | None
    snapshot: datetime
    newest_target: str | None
    items: list[AgentSessionSummary]


@router.get(
    "/agents/{agent_id}/activity/sessions",
    response_model=AgentSessionPage | AgentSessionCount,
)
def agent_sessions(
    agent_id: UUID,
    db: Database,
    current_user: User,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    state: Literal["live", "idle", "ended"] | None = None,
    cursor: str | None = None,
    count_only: bool = False,
) -> dict[str, Any]:
    """Page five visible sessions and independently check the newest Live target."""
    from dataclasses import replace
    from datetime import UTC
    from preloop.models.crud import agent_activity
    from preloop.schemas.session_reader import SessionQuery
    from preloop.services import session_reader
    from preloop.services.member_scope import own_work_user_id

    console_rules.require(db, current_user, "view_runtime_sessions")
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(current_user.account_id), agent_id=str(agent_id)
    )
    own = own_work_user_id(db, current_user)
    if (
        not agent
        or (own and agent.owner_user_id != own)
        or not filter_viewable(db, current_user, VISIBLE_MANAGED_AGENT, [agent])
    ):
        raise HTTPException(404, "Agent unavailable.")
    scope = session_reader.reader_scope(db, current_user)
    scope = replace(
        scope,
        control=scope.control
        and console_rules.may(db, current_user, "control_managed_agent"),
        costs=scope.costs and console_rules.may(db, current_user, "view_cost"),
    )

    def aware(value: datetime | None) -> datetime | None:
        return value.replace(tzinfo=UTC) if value and not value.tzinfo else value

    try:
        query = SessionQuery.model_validate(
            dict(
                filters=dict(
                    agent_id=agent_id,
                    start_date=aware(start_date),
                    end_date=aware(end_date),
                    state=state,
                    sort="last_activity",
                ),
                cursor=cursor,
                limit=5,
                count_only=count_only,
            )
        )
    except ValueError:
        raise HTTPException(422, "Check the session filter or cursor.") from None
    page = session_reader.read_page(
        db, current_user, query, scope=scope, include_opening=False
    )
    if count_only:
        return {"total": page.total}
    facts = agent_activity.session_tools(
        db,
        scope.account,
        [item.runtime_session_id for item in page.items if item.runtime_session_id],
    )
    return dict(
        total=page.total,
        next_cursor=page.next_cursor,
        snapshot=page.snapshot,
        newest_target=agent_activity.newest_target(db, scope, agent_id),
        items=[
            dict(
                **item.model_dump(),
                **(
                    facts.get(
                        item.runtime_session_id,
                        dict(
                            tool_calls=0,
                            tool_names=[],
                            distinct_tools=0,
                        ),
                    )
                    if item.runtime_session_id
                    else dict(tool_calls=None, tool_names=[], distinct_tools=None)
                ),
            )
            for item in page.items
        ],
    )

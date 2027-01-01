"""Review an explicit, private MCP selection without issuing credentials."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid5

from pydantic import ConfigDict, Field, StrictInt, model_validator
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    access_request,
    access_samples,
    agent_access,
    crud_mcp_tool,
    tool_sets,
)
from preloop.models.crud.access_request import digest
from preloop.route_fields import RouteFields
from preloop.services import console_rules, effective_access as access
from preloop.services.member_scope import can_manage_any_agent


class Selection(RouteFields):
    """The public choices to review. A service secret is never a draft field."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    operation_id: UUID
    display_name: str = Field(min_length=1, max_length=100)
    owner_user_id: UUID
    expires_in_days: StrictInt = Field(default=30, ge=1, le=365)
    reads: list[str] = Field(default_factory=list, max_length=50)
    writes: list[str] = Field(default_factory=list, max_length=50)
    #: Tools their server does not mark, which this person says only read.
    treat_as_read: list[str] = Field(default_factory=list, max_length=50)
    workflow_id: UUID | None = None

    @model_validator(mode="after")
    def exact(self) -> "Selection":
        """Reject ambiguous, wildcard and repeated route identities."""
        tools = self.reads + self.writes + self.treat_as_read
        if not self.display_name.isprintable() or len(set(tools)) != len(tools):
            raise ValueError("Choose a printable name and distinct tools.")
        # No tools never means every tool.
        if not tools:
            raise ValueError("Choose at least one tool.")
        if bool(self.writes) != bool(self.workflow_id):
            raise ValueError("Choose a route only for selected writes.")
        for value in tools:
            server, name = access.parse_tool_id(value)
            if (
                not server
                or value != f"{server}/{name}"
                or len(name) > 255
                or "*" in name
                or not name.isprintable()
            ):
                raise ValueError("Choose an exact upstream tool.")
        return self


@dataclass
class Reviewed:
    """Only public inventory and assignment references survive the review."""

    revision: str
    scope_revision: str
    proposal: access.ProposedSet
    overlay: access.AgentOverlay
    servers: dict[UUID, models.MCPServer]
    route: dict[str, Any] | None
    selection: dict[str, Any]
    samples: list[tuple[str, str]]
    can_create: bool


def inherited_revision(
    db: Session, account_id: UUID, owner_id: UUID, *, lock: bool
) -> str:
    """Include child-only edits to every effective member and team ceiling."""
    sources = tool_sets.assignment_sources(db, account_id, user_id=owner_id)
    revisions = []
    for sid in sorted({s.tool_set_id for s in sources}):
        row = (tool_sets.locked_set if lock else tool_sets.get_set)(db, account_id, sid)
        if not row:
            raise LookupError("Selection unavailable")
        revisions.append(tool_sets.revision(row))
    return digest(sources, revisions)


def review(
    db: Session,
    user: models.User,
    account: models.Account,
    draft: Selection,
    *,
    lock: bool = False,
) -> Reviewed:
    """Resolve the same inventory, workflow and limits at preview and commit."""
    if not account.is_active:
        raise LookupError
    if draft.owner_user_id != user.id and not can_manage_any_agent(db, user):
        raise PermissionError
    owner = access_request.member(db, account.id, draft.owner_user_id, lock=lock)
    reads = [access.parse_tool_id(value) for value in draft.reads]
    writes = [access.parse_tool_id(value) for value in draft.writes]
    trusted = [access.parse_tool_id(value) for value in draft.treat_as_read]
    members = set(reads + writes + trusted)
    servers = {}
    service = set()
    server_ids = {sid for sid, _ in members if sid}
    if agent_access.visible_servers(db, user, server_ids) != server_ids:
        raise LookupError
    for sid in sorted(server_ids):
        server, _, configured = agent_access.server_metadata(
            db, account.id, sid, lock=lock
        )
        from preloop.services.runner_mcp import can_use

        if not can_use(server, owner):
            raise LookupError("Server unavailable")
        if server.status != "active":
            raise ValueError("Choose an active server.")
        if server.connection_mode == "per_member":
            if server.auth_type not in {"api_key", "bearer", "oauth"}:
                raise ValueError("Choose a server that supports a service sign-in.")
            service.add(sid)
        elif server.connection_mode != "shared" or (
            server.auth_type != "none" and not configured
        ):
            raise ValueError("Check the shared server sign-in.")
        servers[sid] = server
    inherited = inherited_revision(db, account.id, owner.id, lock=lock)
    inventory = {
        t["id"]: t
        for t in console_rules.catalogue(db, user, [], lock=lock)
        if t["source"] == "mcp" and not t["unavailable"]
    }
    versions = []
    proof_names: dict[bool, list[str]] = {True: [], False: []}
    for value in draft.reads + draft.writes + draft.treat_as_read:
        target = inventory.get(value)
        if not target:
            raise LookupError("Tool unavailable")
        selected_server, name = access.parse_tool_id(value)
        assert selected_server
        sid = selected_server
        tool = crud_mcp_tool.get_by_server_and_name(db, server_id=sid, name=name)
        if not tool or tool.shadowed:
            raise LookupError("Tool unavailable")
        hint = (tool.annotations or {}).get("readOnlyHint")
        # A tool its server does not mark may be chosen as a held call, or as
        # a read when this person says so by name. Nothing is guessed, and an
        # explicit hint of the server is never overruled.
        treated = value in draft.treat_as_read
        if treated and hint is not None:
            raise ValueError("The server already says what this tool does.")
        if not treated and (hint is True) is not (value in draft.reads):
            raise ValueError("Check each tool's read-only hint.")
        proof_names[hint is True or treated].append(target["name"])
        versions.append(
            (
                console_rules.target_revision(target),
                hint,
                servers[sid].grant_revision,
                servers[sid].connection_mode,
                servers[sid].auth_type,
                target["name"],
            )
        )
    route = None
    if draft.workflow_id:
        flows = agent_access.review_workflows(
            db, account.id, draft.workflow_id, lock=lock
        )
        routing = console_rules.Routing(db, user, account, lock=lock, workflows=flows)
        route = routing.require(draft.workflow_id)
        if route["unanswered"] != "Refuse" or any(
            w.timeout_decision != "decline" for w in flows
        ):
            raise ValueError("Choose a route that refuses unanswered calls.")
    name = draft.display_name[:75] + (
        " · Reviewed writes" if writes else " · Read only"
    )
    proposal = access.ProposedSet(
        uuid5(account.id, f"{user.id}/{draft.operation_id}"),
        name,
        True,
        False,
        not writes,
        set(members),
        {
            **{item: "require_approval" for item in writes},
            **{item: "allow" for item in trusted},
        },
        approve_changes=bool(writes),
        presets={item: tool_sets.TREAT_AS_READ for item in trusted},
    )
    overlay = access.AgentOverlay(
        owner.id,
        draft.display_name,
        new=True,
        endpoint_id=proposal.tool_set_id,
        service_servers=frozenset(service),
        write_workflows={
            item: draft.workflow_id for item in writes if draft.workflow_id
        },
    )
    selection = dict(
        reads=[[str(s), t] for s, t in reads],
        writes=[[str(s), t] for s, t in writes],
        **({"treat_as_read": [[str(s), t] for s, t in trusted]} if trusted else {}),
        workflow_id=str(draft.workflow_id) if draft.workflow_id else None,
        # The calls that prove the setup works: a read, or the first approved
        # call when this agent has no read to make.
        read_names=proof_names[True] or proof_names[False],
        expires_in_days=draft.expires_in_days,
        inherited=inherited,
    )
    scope_revision = digest(
        account.id,
        user.id,
        owner.id,
        selection,
        versions,
        inherited,
        route and route["revision"],
    )
    checked = Reviewed(
        digest(scope_revision, draft.model_dump(), account.updated_at),
        scope_revision,
        proposal,
        overlay,
        servers,
        route,
        selection,
        [],
        True,
    )
    # Validate every selected route, even when the shared sample cap is five.
    for value in draft.reads + draft.writes + draft.treat_as_read:
        result = predict(db, account.id, checked, value, {})
        outcome = result.if_signed_in or result.outcome
        if outcome not in {"allowed", "approval_required"} or (
            value in draft.writes and outcome != "approval_required"
        ):
            checked.can_create = False
    if not lock:
        tools = [
            t
            for t in access_samples.inventory(db, account.id, viewer=user)
            if f"{t.server_id}/{t.tool_name}" in inventory
        ]
        examples = access.choose_samples(
            [],
            [*writes, *trusted, *access_samples.rule_targets(db, account.id)],
            tools,
            lambda t: (t.server_id, t.tool_name) in members,
        )
        checked.samples = [
            (f"{t.server_id}/{t.tool_name}", reason) for t, reason in examples
        ]
    return checked


def predict(
    db: Session,
    account_id: UUID,
    checked: Reviewed,
    tool_id: str,
    arguments: dict[str, Any],
    *,
    strict: bool = False,
) -> access.Preview:
    """Compare the strict starting point with the exact key and endpoint draft."""
    from dataclasses import replace

    proposal = checked.proposal
    if strict:
        proposal = replace(
            proposal,
            read_only=True,
            approve_changes=False,
            members=proposal.members - proposal.rules.keys(),
            rules={},
            presets={},
        )
    return access.preview_access(
        db,
        account_id=account_id,
        subject_kind="agent",
        subject_id=str(uuid5(proposal.tool_set_id, "agent")),
        agent_overlay=checked.overlay,
        issued_key=access.IssuedKey(
            uuid5(proposal.tool_set_id, "key"), proposal.tool_set_id
        ),
        proposal=proposal,
        assign_proposal=True,
        private_copy=True,
        tool_id=tool_id,
        arguments=arguments,
    )


def saved_scope(
    db: Session,
    user: models.User,
    agent: models.ManagedAgent,
    *,
    proposed_owner: UUID | None = None,
    lock: bool = False,
) -> dict[str, Any]:
    """Bind the owner review to the actual inherited sets and sign-in state."""
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import (
        get_subject_governance,
        SUBJECT_TYPE_MANAGED_AGENTS,
        get_account_governance_defaults,
    )

    account = crud_account.get(db, id=user.account_id)
    if not account or not account.is_active:
        raise LookupError
    owner = proposed_owner or agent.owner_user_id
    if proposed_owner:
        if proposed_owner != agent.owner_user_id and not can_manage_any_agent(db, user):
            raise PermissionError
        access_request.member(db, account.id, proposed_owner, lock=lock)
    links = agent_access.bindings(db, account.id, agent.id, display=True)
    visible = agent_access.visible_servers(
        db, user, {link["server_id"] for link in links}
    )
    original_links = digest(links)
    links = [link for link in links if link["server_id"] in visible]
    for link in links:
        if link["mode"] == "owner" and link["user_id"] != owner:
            link.update(
                available=False,
                effective_user_id=None,
                provider_identity=None,
                last_used_at=None,
            )
    keys = agent_access.key_bindings(db, agent)
    sources = tool_sets.assignment_sources(
        db, account.id, user_id=owner, agent_id=agent.id
    )
    ids = {x.tool_set_id for x in sources} | {
        k["tool_set_id"] for k in keys if k["tool_set_id"]
    }
    revisions = {}
    for sid in sorted(ids):
        selected = (tool_sets.locked_set if lock else tool_sets.get_set)(
            db, account.id, sid
        )
        if not selected:
            raise LookupError
        revisions[str(sid)] = tool_sets.revision(selected)
    names = tool_sets.set_names(db, account.id, ids)
    config = get_subject_governance(
        account.meta_data,
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=str(agent.id),
    )
    defaults = get_account_governance_defaults(account.meta_data)
    return dict(
        agent_id=agent.id,
        owner_user_id=owner,
        connections=links,
        credentials=keys,
        assignments=[
            dict(
                source=s.source,
                label=s.label,
                tool_set_id=s.tool_set_id,
                name=names[s.tool_set_id],
                inherited=s.source != "agent",
            )
            for s in sources
        ],
        revision=digest(
            account.id,
            user.id,
            agent.id,
            agent.updated_at,
            agent.owner_user_id,
            inherited_revision(db, account.id, agent.owner_user_id, lock=lock)
            if agent.owner_user_id and owner != agent.owner_user_id
            else None,
            original_links,
            owner,
            agent.lifecycle_state,
            agent.others_may_start_sessions,
            links,
            keys,
            sources,
            revisions,
            config,
            defaults,
        ),
        allowed_models=config.get("allowed_models", []),
        native_tool_approvals=config.get("native_tool_approvals")
        or defaults.get("native_tool_approvals")
        or "enforce",
        inherits_native_mode=not config.get("native_tool_approvals"),
    )


def check_tools(db: Session, user: models.User, tool_ids: list[str]) -> None:
    """Check server visibility before looking up or testing a custom example."""
    ids = {sid for value in tool_ids if (sid := access.parse_tool_id(value)[0])}
    if agent_access.visible_servers(db, user, ids) != ids:
        raise LookupError

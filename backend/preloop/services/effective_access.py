"""Preview what the MCP endpoint would decide for one caller and tool.

The preview composes the checks the endpoint applies to a live call, in the
same order, and never takes an action a call would take:

1. The caller still belongs to the account (member active, agent active,
   client sign-in usable).
2. The tool exists in the account's inventory and its server is active.
3. The intersected tool-set ceiling (``tool_sets`` surfaces) allows it.
4. The tool is enabled for this caller (account, agent and route toggles).
5. An upstream credential resolves for this caller
   (``upstream_connections.resolve``), without decrypting it.
6. Sensitive-data and access rules (``evaluate_policy``) decide the call,
   with ``record=False`` so no audit row, approval or notice is written.

A proposed set replaces one saved set's settings in step 3 only. It passes the
same ownership and inventory checks as saving the set, and nothing is written.
The result never contains argument values, credentials or connection ids.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    server_access,
    crud_approval_workflow,
    crud_managed_agent,
    agent_access,
    crud_mcp_tool,
    crud_user,
    oauth_mcp_connection,
    tool_sets,
)
from preloop.models.crud import upstream_connections as connections
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.services import member_asks, runner_mcp
from preloop.services.policy_reads import PolicyReads, read_once

if TYPE_CHECKING:
    from preloop.services.code_preview import CodePreview

Outcome = Literal["allowed", "approval_required", "blocked", "indeterminate"]
StageOutcome = Literal["pass", "approval", "block", "unknown"]
# Only the verified consent endpoint may supply the unsaved client subject.
SubjectKind = Literal["member", "agent", "client", "invitee", "consent"]
DraftScope = Literal["key", "recovery"]

UPSTREAM_LIMIT = (
    "The upstream service applies its own permissions when the call runs; "
    "a preview does not contact it."
)


class PreviewNotFoundError(LookupError):
    """A referenced subject, tool or set is not in the caller's account."""


@dataclass(frozen=True)
class IssuedKey:
    """Verified binding without any authentication material."""

    id: UUID
    tool_set_id: UUID | None


@dataclass(frozen=True)
class AgentOverlay:
    """Verified ephemeral agent identity and additional endpoint ceiling."""

    owner_id: UUID
    name: str
    new: bool = False
    endpoint_id: UUID | None = None
    service_servers: frozenset[UUID] = frozenset()
    write_workflows: dict[tool_sets.Member, UUID] = field(default_factory=dict)


@dataclass(frozen=True)
class ProposedSet:
    """Unsaved settings for one existing set, validated like a save."""

    tool_set_id: UUID
    name: str
    enabled: bool
    include_builtins: bool
    read_only: bool
    members: set[tool_sets.Member]
    rules: dict[tool_sets.Member, str]
    key_binding: bool = False
    approve_changes: bool = False
    presets: dict[tool_sets.Member, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Invitee:
    """A person who is not a member yet, previewed with their planned access.

    Nothing about them is stored. ``tool_set_id`` is their direct set; with
    ``no_tools`` they get an explicit empty set instead. ``team_ids`` add the
    teams' sets, which intersect with the direct one at runtime.
    """

    tool_set_id: UUID | None = None
    no_tools: bool = False
    team_ids: tuple[UUID, ...] = ()


@dataclass
class Stage:
    """One runtime check and its outcome."""

    key: str
    label: str
    outcome: StageOutcome
    detail: str


@dataclass
class Preview:
    """Outcome, the controlling check and the facts that produced it."""

    outcome: Outcome
    scope: Literal["saved", "proposed"]
    controlling: Stage | None
    stages: list[Stage] = field(default_factory=list)
    assignments: list[dict[str, Any]] = field(default_factory=list)
    credential: dict[str, Any] = field(default_factory=dict)
    approval_route: dict[str, Any] | None = None
    unknowns: list[str] = field(default_factory=list)
    #: Servers the caller must sign in to with their own account.
    signin: list[dict[str, Any]] = field(default_factory=list)
    #: The outcome once those sign-ins exist; never a verified result.
    if_signed_in: Outcome | None = None
    matched_rule_id: str | None = None
    #: The rules read arguments nobody supplied, so a call may go either way.
    conditional: bool = False


@dataclass(frozen=True)
class FlowSubject:
    """Server-resolved execution scope, before a runtime key or run exists."""

    owner: models.User
    flow_id: UUID | None
    name: str
    tools: list[str]
    agent_id: UUID | None = None


def resolve_flow_subject(
    db: Session,
    account: models.Account,
    flow: models.Flow,
    *,
    changes: dict[str, Any] | None = None,
    future_clone: bool = False,
) -> FlowSubject | None:
    """Resolve the execution identity without issuing a credential or cloning.

    Args:
        db: Read session.
        account: Account that will run the flow.
        flow: Saved flow or the selected source preset.
        changes: Validated draft fields, with omitted values left unchanged.
        future_clone: A preset clone has no identity for flow-specific rules yet.

    Returns:
        The runtime caller and its tools, or None for an unavailable binding.
    """
    from preloop.models.crud import crud_managed_agent
    from preloop.services.dynamic_fastmcp import flow_tool_names
    from preloop.services.flow_runtime_token import flow_runtime_owner
    from preloop.services.read_only_review import read_only_review

    if flow.builtin_agent or (not future_clone and flow.account_id != account.id):
        return None
    owner = flow_runtime_owner(db, account)
    if not owner or owner.account_id != account.id:
        return None
    sent = changes or {}
    trigger = sent.get("trigger_config", flow.trigger_config) or {}
    config = sent.get("agent_config", flow.agent_config) or {}
    agent_id = None
    if isinstance(trigger.get("employee_events"), dict):
        agent = crud_managed_agent.get_for_account(
            db,
            account_id=str(account.id),
            agent_id=str(config.get("target_agent_id") or ""),
        )
        if not agent or agent.lifecycle_state != "active":
            return None
        agent_id = agent.id
    tools = sent.get("allowed_mcp_tools", flow.allowed_mcp_tools)
    if read_only_review(sent.get("git_clone_config", flow.git_clone_config)):
        tools = []
    return FlowSubject(
        owner,
        None if future_clone else flow.id,
        str(sent.get("name") or flow.name),
        flow_tool_names(tools or []),
        agent_id,
    )


@dataclass
class _Caller:
    """The identity a live call from this subject would carry."""

    account_id: str
    user_id: str | None
    managed_agent_id: str | None = None
    runtime_principal_type: str | None = None
    runtime_principal_id: str | None = None
    runtime_principal_name: str | None = None
    oauth_client_id: str | None = None
    api_key_id: str | None = None
    flow_execution_id: str | None = None
    runtime_session_id: str | None = None
    flow_id: str | None = None
    credential_type: str = "legacy"
    builtin_agent: bool = False
    allowed_flow_tools: list[str] | None = None


def parse_tool_id(tool_id: str) -> tuple[UUID | None, str]:
    """Split ``builtin/<name>`` or ``<server_id>/<upstream_name>``.

    Raises:
        ValueError: The identifier has neither form.
    """
    prefix, sep, name = tool_id.partition("/")
    if not sep or not name:
        raise ValueError("Use builtin/<name> or <server id>/<tool name>")
    if prefix == "builtin":
        return None, name
    return UUID(prefix), name


def parse_client_id(subject_id: str) -> tuple[UUID, str]:
    """Split ``<member id>:<client id>``; the member id never contains a colon."""
    user, sep, client = subject_id.partition(":")
    if not sep or not client:
        raise ValueError("Client subjects are <member id>:<client id>")
    return UUID(user), client


def combine_stages(stages: list[Stage]) -> tuple[Outcome, Stage | None]:
    """Block beats unknown beats approval; only all-pass is allowed."""
    for wanted, outcome in (
        ("block", "blocked"),
        ("unknown", "indeterminate"),
        ("approval", "approval_required"),
    ):
        hit = next((s for s in stages if s.outcome == wanted), None)
        if hit is not None:
            return outcome, hit  # type: ignore[return-value]
    if not stages:
        return "indeterminate", None
    return "allowed", None


def resolve_member(
    db: Session, account_id: UUID, member_id: UUID
) -> tuple[models.User, Stage]:
    """Resolve the membership stage for tool and console previews."""
    user = crud_user.get(db, id=member_id, account_id=str(account_id))
    if user is None or user.account_id != account_id:
        raise PreviewNotFoundError("Member not found")
    stage = (
        Stage("membership", "Membership", "pass", "Active member")
        if user.is_active
        else Stage(
            "membership", "Membership", "block", "Membership revoked or inactive"
        )
    )
    return user, stage


def _resolve_subject(
    db: Session, account_id: UUID, kind: SubjectKind, subject_id: str
) -> tuple[_Caller, Stage, UUID | None, UUID | None, UUID | None]:
    """Return the caller, membership stage, and assignment keys.

    Raises:
        PreviewNotFoundError: The subject is not in this account.
    """
    account = str(account_id)
    if kind == "member":
        user, stage = resolve_member(db, account_id, UUID(subject_id))
        return _Caller(account, str(user.id)), stage, user.id, None, None
    if kind == "agent":
        agent = crud_managed_agent.get(db, id=UUID(subject_id), account_id=account)
        if agent is None or agent.account_id != account_id:
            raise PreviewNotFoundError("Agent not found")
        caller = _Caller(
            account,
            str(agent.owner_user_id) if agent.owner_user_id else None,
            managed_agent_id=str(agent.id),
            runtime_principal_type="managed_agent",
            runtime_principal_id=str(agent.id),
            runtime_principal_name=agent.display_name,
        )
        stage = (
            Stage("membership", "Agent", "pass", "Active agent")
            if agent.lifecycle_state == "active"
            else Stage(
                "membership",
                "Agent",
                "block",
                f"Agent is {agent.lifecycle_state}",
            )
        )
        # Runtime resolves an agent call with its owner's id too, so the
        # owner's member and team sets also limit the agent.
        return caller, stage, agent.owner_user_id, agent.id, None
    user_id, client_id = parse_client_id(subject_id)
    owner = crud_user.get(db, id=user_id)
    if owner is None or owner.account_id != account_id:
        raise PreviewNotFoundError("Client not found")
    signed_in = kind == "consent" or oauth_mcp_connection.has_usable_grant(
        db, account_id=account_id, user_id=user_id, client_id=client_id
    )
    caller = _Caller(
        account,
        str(user_id),
        oauth_client_id=client_id,
        runtime_principal_type="mcp_oauth",
        runtime_principal_id=client_id,
    )
    bound = tool_sets.client_binding(db, account_id, user_id, client_id)
    if not owner.is_active:
        stage = Stage(
            "membership", "Membership", "block", "Membership revoked or inactive"
        )
    elif kind == "consent":
        stage = Stage("membership", "Client", "pass", "If you allow this sign-in")
    elif not signed_in:
        stage = Stage(
            "membership", "Client", "block", "Client sign-in revoked or expired"
        )
    else:
        stage = Stage("membership", "Client", "pass", "Client signed in")
    return caller, stage, user_id, None, bound


def _assign(
    sources: list[tool_sets.AssignmentSource], kind: SubjectKind, proposal: ProposedSet
) -> list[tool_sets.AssignmentSource]:
    """Key limits intersect every assignment. A principal edit replaces one."""
    set_id = proposal.tool_set_id
    if proposal.key_binding:
        return [tool_sets.AssignmentSource("client", "Proposed key", set_id), *sources]
    direct: Literal["member", "agent", "client"] = (
        "member" if kind == "invitee" else "client" if kind == "consent" else kind
    )
    return [s for s in sources if s.source != direct] + [
        tool_sets.AssignmentSource(direct, "Proposed assignment", set_id)
    ]


def _surface(
    db: Session,
    account_id: UUID,
    sources: list[tool_sets.AssignmentSource],
    proposal: ProposedSet | None,
) -> tool_sets.ToolSurface | None:
    """Intersect the assigned sets the way ``tool_sets.resolve`` does."""
    ids = sorted({s.tool_set_id for s in sources})
    if not ids:
        return None
    surfaces = []
    for set_id in ids:
        if set_id == NO_TOOLS:
            surfaces.append(tool_sets.ToolSurface(True, False, frozenset(), "No tools"))
            continue
        if proposal is not None and proposal.tool_set_id == set_id:
            surfaces.append(
                tool_sets.surface_from(
                    db,
                    name=proposal.name,
                    enabled=proposal.enabled,
                    include_builtins=proposal.include_builtins,
                    read_only=proposal.read_only,
                    account_id=account_id,
                    approve_changes=proposal.approve_changes,
                    presets=proposal.presets,
                    members=proposal.members,
                    rules=proposal.rules,
                )
            )
            continue
        row = tool_sets.get_set(db, account_id, set_id)
        if row is None:
            raise LookupError("Tool set unavailable")
        surfaces.append(tool_sets.snapshot(db, row))
    first, *others = surfaces
    return replace(first, inherited=tuple(others))


@dataclass(frozen=True)
class AgentToolLimit:
    """The tools an agent's assigned sets leave it, by exposed name."""

    sets: list[str]
    tools: list[dict[str, str | None]]


def agent_tool_limit(
    db: Session,
    account_id: UUID,
    agent_id: UUID,
    visible: Callable[[UUID], bool],
    *,
    viewer: models.User | None = None,
) -> AgentToolLimit | None:
    """List what the gateway lets an agent's tool sets call.

    The sets are intersected exactly as for a live call. A set bound to one
    key can limit that key further and is not part of this list.

    Args:
        db: Database session, read only.
        account_id: The agent's account.
        agent_id: The managed agent.
        visible: Whether the reader may see a server.
        viewer: Signed-in reader of the limit.

    Returns:
        The names of the sets and the tools they allow or hold, or None when
        no set limits the agent.

    Raises:
        LookupError: The agent or one of its sets is not available.
    """
    from preloop.models.crud import access_samples
    from preloop.services.dynamic_fastmcp import BUILTIN_TOOLS
    from preloop.services.mcp_tool_collisions import exposed_tool_name

    _, _, owner_id, _, _ = _resolve_subject(db, account_id, "agent", str(agent_id))
    surface = tool_sets.resolve(
        db, account_id, None, None, user_id=owner_id, agent_id=agent_id
    )
    if surface is None:
        return None
    names = [(None, str(tool["name"]), str(tool["name"])) for tool in BUILTIN_TOOLS]
    inventory: list[tuple[UUID | None, str, str]] = [*names]
    if viewer and (
        viewer.id != owner_id
        or server_access.exclusive_agent_member(db, account_id, agent_id, None)
        != viewer.id
    ):
        viewer = None
    for row in access_samples.inventory(db, account_id, viewer=viewer):
        if visible(row.server_id):
            inventory.append(
                (
                    row.server_id,
                    row.tool_name,
                    exposed_tool_name(row.tool_prefix, row.tool_name),
                )
            )
    tools: list[dict[str, str | None]] = []
    for server_id, upstream, exposed in inventory:
        action = surface.decision(server_id, upstream)[0]
        if action != "deny":
            tools.append(
                {
                    "server_id": str(server_id) if server_id else None,
                    "name": exposed,
                    "decision": action,
                }
            )
    sets = dict.fromkeys([surface.name, *(s.name for s in surface.inherited)])
    return AgentToolLimit([name for name in sets if name], tools)


def _workflow_route(
    db: Session, account_id: UUID, workflow_id: Any
) -> dict[str, Any] | None:
    """Name the approval workflow a held call would be routed to."""
    return agent_access.workflow_label(
        db, account_id, UUID(str(workflow_id)) if workflow_id else None
    )


def _credential_stage(
    db: Session,
    server: models.MCPServer,
    caller: _Caller,
    *,
    subject_kind: SubjectKind | Literal["flow"],
    proposed_owner: UUID | None = None,
) -> tuple[Stage, dict[str, Any]]:
    """Resolve the live grant without reading secrets or borrowing an owner."""
    auth_type = server.auth_type or "none"
    if server.connection_mode != "per_member":
        mode = "shared" if auth_type != "none" else "none"
        return (
            Stage(
                "credential",
                "Upstream credential",
                "pass",
                "Shared server credential"
                if mode == "shared"
                else "Server needs no credential",
            ),
            {"mode": mode, "auth_type": auth_type},
        )
    if subject_kind == "invitee":
        return (
            Stage(
                "credential",
                "Sign-in",
                "unknown",
                f"Signs in to {server.name} with their own account after joining",
            ),
            {"mode": "pending_signin", "auth_type": auth_type},
        )
    # A flow draft has no execution key yet. Its owner supplies limits, never
    # a personal grant. A targeted flow can resolve its actual agent assignment.
    if subject_kind == "flow" and not caller.managed_agent_id:
        return (
            Stage(
                "credential",
                "Upstream credential",
                "block",
                "The run needs an explicit connection assignment",
            ),
            {"mode": "none", "auth_type": auth_type, "missing": "assignment_required"},
        )
    try:
        row, assignment = connections.resolve(db, server, caller)
    except connections.ConnectionUnavailableError as exc:
        upstream = {"mode": "none", "auth_type": auth_type}
        personal = exc.personal or not (caller.managed_agent_id or caller.api_key_id)
        if personal:
            if exc.reason in {
                "sign_in_required",
                "authorization_incomplete",
                "reconnect_required",
            }:
                upstream["missing"] = "own_sign_in"
            detail = {
                "authorization_incomplete": "Finish the personal sign-in",
                "reconnect_required": "Reconnect the personal account",
            }.get(exc.reason, str(exc))
        else:
            upstream["missing"] = exc.reason
            detail = {
                "assignment_required": "Ask an admin to assign a connection",
                "consent_required": "Waiting for the assigned member’s consent",
                "member_unavailable": "Ask an admin to replace the inactive member",
                "authorization_incomplete": "The assigned sign-in is incomplete",
                "reconnect_required": "The assigned connection needs to be renewed",
            }.get(exc.reason, str(exc))
        return Stage("credential", "Upstream credential", "block", detail), upstream

    mode = assignment.mode if assignment else "member"
    upstream = {"mode": mode, "auth_type": auth_type}
    if mode == "owner" and proposed_owner is not None and row.user_id != proposed_owner:
        return (
            Stage(
                "credential",
                "Owner sign-in",
                "block",
                "Reassign the new owner's connection",
            ),
            upstream,
        )
    if mode == "service":
        upstream["credential_kind"] = (
            "key" if row.is_service_key or auth_type != "oauth" else "oauth"
        )
    label = "Assigned member" if mode == "member" else mode.title()
    return (
        Stage(
            "credential",
            "Upstream credential",
            "pass",
            "Dedicated API key"
            if row.is_service_key
            else f"{label if assignment else 'Personal'} {auth_type} connection",
        ),
        upstream,
    )


OPEN_CODE = "Depends on the code each call sends"

#: Words of a rule condition as a sentence, with its presence checks left out.
_CONDITION_WORDS = (
    (r"\bhas\(\s*args\.\w+\s*\)\s*&&\s*", ""),
    (r"\bargs\.", ""),
    (r"\s*&&\s*", " and "),
    (r"\s*\|\|\s*", " or "),
    (r"\s*==\s*", " is "),
    (r"\s*!=\s*", " is not "),
)
_OUTCOME_WORDS = {"allow": "allowed", "require_approval": "held", "deny": "refused"}


def every_call(expression: str | None) -> bool:
    """Whether a rule has no condition."""
    return (expression or "").strip().lower() in {"", "true"}


def _reads_arguments(row: dict[str, Any]) -> bool:
    """Whether a rule's condition reads what a call sends.

    ``pii``, ``code`` and ``sql`` are computed from the arguments too, and the
    simple grammar reads ``amount > 100`` as an argument without its prefix.
    Quoted text never counts, so a rule on the literal ``"args"`` is not one.
    """
    expression = row["expression"]
    if every_call(expression) or expression.strip().lower() == "false":
        return False
    if row.get("condition_type") == "simple":
        return True
    bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", expression)
    return re.search(r"\b(args|pii|code|sql)\b", bare) is not None


def condition_phrase(expression: str) -> str:
    """Write a condition the way a person reads it, clipped to one line."""
    text = " ".join(expression.split())
    for pattern, word in _CONDITION_WORDS:
        text = re.sub(pattern, word, text)
    return text if len(text) <= 120 else text[:119].rstrip() + "…"


def open_policy_stage(
    trace: list[dict[str, Any]],
    decision: Any,
    *,
    show_conditions: bool,
    caller_known: bool = True,
    words: Mapping[str, str] = _OUTCOME_WORDS,
) -> tuple[Stage, Any] | None:
    """Explain rules that need the arguments a sample call does not have.

    The rules ran in enforcement order against an empty call. A rule that
    reads arguments proves nothing there, whether it matched or not: a real
    call may go either way. A possible hold is shown as held, any other open
    result as not known. Neither is ever shown as allowed.

    Args:
        trace: Rules in the order the evaluator read them.
        decision: The evaluator's result for the empty call.
        show_conditions: Whether the reader may see the rule text.
        caller_known: False when no caller was chosen. A condition can name
            the caller, so every condition is then open.
        words: Outcome words of the page that shows the sentence.

    Returns:
        The policy stage and the workflow a hold would use, or None when no
        rule reads the arguments.
    """

    def intent(row: dict[str, Any]) -> str:
        # A sample call without arguments makes some conditions fail, and the
        # evaluator then holds the call. The rule itself may refuse or allow.
        return str(row.get("rule_action") or row["action"])

    open_rules = [
        row
        for row in trace
        if (
            _reads_arguments(row) if caller_known else not every_call(row["expression"])
        )
    ]
    if not open_rules:
        return None
    phrases = [
        f"{words.get(intent(row), 'checked')} when "
        + (
            condition_phrase(row["expression"])
            if show_conditions
            else "its arguments match a rule"
        )
        for row in open_rules
    ]
    # Without the matching rule the evaluator never read the ones after it.
    settled = open_rules[-1] is not trace[-1] or not (
        trace[-1]["matched"] or trace[-1]["error"]
    )
    actions = {intent(row) for row in open_rules}
    if settled:
        actions.add(decision.action)
        phrases.append("otherwise " + words.get(decision.action, "allowed"))
    if actions == {"allow"} and settled:
        return None
    detail = ", ".join(dict.fromkeys(phrases[:3] + phrases[3:][-1:]))
    detail = detail[0].upper() + detail[1:]
    held = next((r for r in open_rules if intent(r) == "require_approval"), None)
    if held is not None:
        return Stage("policy", "Policy", "approval", detail), held["workflow_id"]
    if settled and decision.action == "require_approval":
        return (
            Stage("policy", "Policy", "approval", detail),
            decision.approval_workflow_id,
        )
    return Stage("policy", "Policy", "unknown", detail), None


def rest_restriction(
    published: dict[str, tuple[bool, str]] | None, tool_name: str
) -> str | None:
    """Explain a REST refusal before showing a rule result."""
    from preloop.models.schemas.rest_api import is_read

    if published is not None:
        operation = published.get(tool_name)
        if not operation:
            return "This operation is no longer published by the service."
        read_only, method = operation
        if read_only and not is_read(method):
            return f"Server Read-only blocks {method} requests."
    return None


def _private_caller(
    db: Session,
    account_id: UUID,
    kind: SubjectKind | Literal["flow"],
    caller: _Caller,
    user_id: UUID | None,
    agent_id: UUID | None,
    issued_key: IssuedKey | None,
    overlay: AgentOverlay | None,
) -> server_access.AgentMember:
    """The member a private server would see behind this caller.

    Uses the gateway's own checks, so a preview never allows what it refuses.

    Args:
        db: Read-only session.
        account_id: The account of the preview.
        kind: The kind of caller.
        caller: The resolved caller.
        user_id: The member, or the owner of the agent or flow.
        agent_id: The saved agent, if any.
        issued_key: The saved key the caller would present.
        overlay: Proposed agent settings.

    Returns:
        The member, or the reason the caller counts as nobody.
    """
    if overlay and overlay.new:
        # Its owner issues the key when creating it.
        return server_access.AgentMember(member_id=overlay.owner_id)
    if kind == "agent" and agent_id:
        found = server_access.agent_member(
            db, account_id, agent_id, issued_key.id if issued_key else None
        )
        if overlay and found.member_id != overlay.owner_id:
            return replace(found, member_id=None)
        return found
    if kind in {"flow", "invitee"}:
        return server_access.AgentMember()
    if issued_key:
        return server_access.AgentMember(
            member_id=server_access.key_member(
                db, replace(caller, api_key_id=str(issued_key.id))
            )
        )
    return server_access.AgentMember(member_id=user_id)


def _private_stage(
    db: Session,
    server: models.MCPServer,
    member: server_access.AgentMember,
    user_id: UUID | None,
) -> Stage | None:
    """Refuse a private server to everyone but its owner.

    Args:
        db: Read-only session.
        server: The server of the previewed tool.
        member: The member the caller counts as.
        user_id: The member behind the caller. Only the server's owner reads
            why their own agent is refused.

    Returns:
        The refusal, or None when the owner is calling or the server is shared.
    """
    if not runner_mcp.private(server):
        return None
    detail = ""
    if server.owner_user_id is None or member.member_id != server.owner_user_id:
        detail = "Only the owner can use this server"
        if member.reason and user_id == server.owner_user_id:
            detail = member.reason
    else:
        owner = crud_user.get(db, id=server.owner_user_id)
        if owner is None or not server_access.allowed(db, owner):
            detail = "An administrator turned off private servers for members"
    return Stage("audience", "Who can use it", "block", detail) if detail else None


def preview_access(
    db: Session,
    *,
    account_id: UUID,
    subject_kind: SubjectKind | Literal["flow"],
    subject_id: str,
    tool_id: str,
    arguments: dict[str, Any],
    proposal: ProposedSet | None = None,
    assign_proposal: bool = False,
    private_copy: bool = False,
    invitee: Invitee | None = None,
    draft_scope: DraftScope | None = None,
    issued_key: IssuedKey | None = None,
    agent_overlay: AgentOverlay | None = None,
    flow: FlowSubject | None = None,
    preview_scoped: list[dict[str, Any]] | None = None,
    preview_rules: tuple[models.ToolConfiguration, list[models.ToolAccessRule]]
    | None = None,
    arguments_known: bool = True,
    show_conditions: bool = False,
    include_scoped_match: bool = False,
    condition_words: Mapping[str, str] = _OUTCOME_WORDS,
    inspection: "CodePreview | None" = None,
    reads: PolicyReads | None = None,
) -> Preview:
    """Explain the decision a live call would get, without side effects.

    Args:
        arguments_known: False for an example call without inputs. Rules that
            read the arguments are then shown with their condition.
        show_conditions: Whether the reader may see that condition's text.
        include_scoped_match: Bind proposal evidence to a caller rule internally.
        condition_words: Outcome words of the page that shows that text.
        inspection: Collect safe evidence from this saved executor simulation.
        reads: Rows shared by one request that previews many tools for the
            same saved caller. Not used together with a proposal.
        agent_overlay: Server-validated agent, owner, service and endpoint choices.
        preview_scoped: Proposed rules for this agent only.
        preview_rules: Validated ordered rules on this exact route.
        db: Database session. Nothing is added, flushed or committed.
        account_id: The operator's account; every reference must belong to it.
        subject_kind: A saved caller, invitee, verified consent or flow draft.
        flow: Server-resolved execution owner and allowed tools for a flow.
        subject_id: Member id, agent id, or ``<member id>:<client id>``.
        tool_id: ``builtin/<name>`` or ``<server id>/<upstream tool name>``.
        arguments: Sample arguments; used for conditions, never returned.
        proposal: Unsaved settings for one of the account's sets.
        assign_proposal: Treat the proposed set as also assigned to the subject.
        draft_scope: Proposed key or staged recovery for the verified caller.
        issued_key: An existing key verified for the owner and caller.
        private_copy: Evaluate a server-created copy without modifying a shared set.
        invitee: Planned access of a person who is not a member yet; used when
            ``subject_kind`` is ``invitee``. Nothing about them is stored.

    Returns:
        The combined outcome and every check that contributed to it.

    Raises:
        PreviewNotFoundError: A reference is not in this account.
        ValueError: An identifier is malformed.
    """
    from preloop.services.dynamic_fastmcp import BUILTIN_SERVER_NAME, BUILTIN_TOOLS
    from preloop.services.dynamic_mcp_server import UserContext
    from preloop.services.mcp_tool_collisions import exposed_tool_name
    from preloop.services.policy_evaluator import evaluate_policy
    from preloop.services.sensitive_data.policy_store import (
        detector_config_from,
        load_sensitive_data_config,
    )
    from preloop.services.sensitive_data.tool_policy import evaluate_tool_target
    from preloop.services.tool_set_access import builtin_enabled_for_replay

    if reads is not None and (proposal or agent_overlay or invitee or issued_key):
        raise ValueError("Shared rows only describe saved access")
    server_id, tool_name = parse_tool_id(tool_id)
    invitee_sources: list[tool_sets.AssignmentSource] | None = None
    user_id: UUID | None
    agent_id: UUID | None
    bound: UUID | None
    if agent_overlay and subject_kind != "agent":
        raise ValueError("An agent overlay requires an agent")
    if agent_overlay and agent_overlay.new:
        user_id, agent_id, bound = agent_overlay.owner_id, None, None
        caller = _Caller(
            str(account_id),
            None,
            managed_agent_id=subject_id,
            runtime_principal_type="managed_agent",
            runtime_principal_id=subject_id,
            runtime_principal_name=agent_overlay.name,
        )
        membership = Stage("membership", "Agent", "pass", "Proposed active agent")
    elif subject_kind == "flow":
        if (
            not flow
            or flow.owner.account_id != account_id
            or not flow.owner.is_active
            or draft_scope is not None
            or issued_key is not None
            or proposal is not None
        ):
            raise PreviewNotFoundError("Flow scope unavailable")
        user_id, agent_id, bound = flow.owner.id, flow.agent_id, None
        caller = _Caller(
            str(account_id),
            str(user_id),
            runtime_principal_type="flow_execution",
            managed_agent_id=str(agent_id) if agent_id else None,
            runtime_principal_name=flow.name,
            flow_id=str(flow.flow_id) if flow.flow_id else None,
            allowed_flow_tools=flow.tools,
        )
        membership = Stage("membership", "Flow", "pass", "Active execution owner")
    elif subject_kind == "invitee":
        caller = _Caller(str(account_id), None)
        membership = Stage(
            "membership", "Membership", "pass", "Joins when the invitation is accepted"
        )
        user_id = agent_id = bound = None
        invitee_sources = _invitee_sources(db, account_id, invitee or Invitee())
    else:
        caller, membership, user_id, agent_id, bound = read_once(
            reads,
            ("subject", subject_kind, subject_id),
            lambda: _resolve_subject(db, account_id, subject_kind, subject_id),
        )
        caller = replace(caller)
    if agent_overlay:
        user_id = agent_overlay.owner_id
        # The owner contributes limits, never a human identity to policy checks.
        caller.user_id = None
    if issued_key:
        bound = issued_key.tool_set_id
        caller.api_key_id = str(issued_key.id)
        if subject_kind == "agent":
            caller.user_id = None
    if (
        proposal is not None
        and not private_copy
        and tool_sets.get_set(db, account_id, proposal.tool_set_id) is None
    ):
        raise PreviewNotFoundError("Tool set not found")
    from preloop.services.kill_switch import tools_halted

    stages = [membership]
    # Recovery evaluates the stop that would remain after releasing the
    # selected scopes, including inherited stops, in its own stage.
    if draft_scope != "recovery" and read_once(
        reads, ("halt",), lambda: tools_halted(db, account_id)
    ):
        stages.append(
            Stage(
                "halt", "Emergency stop", "block", "Emergency stop blocks tool calls."
            )
        )
    unknowns: list[str] = []

    server: models.MCPServer | None = None
    if server_id is None:
        if tool_name not in {t["name"] for t in BUILTIN_TOOLS}:
            raise PreviewNotFoundError("Tool not found")
        exposed = tool_name
        stages.append(Stage("tool", "Tool", "pass", "Built-in tool"))
    else:
        try:
            server, introspection, configured = read_once(
                reads,
                ("server", server_id),
                lambda: agent_access.server_metadata(db, account_id, server_id),
            )
        except LookupError:
            raise PreviewNotFoundError("Tool not found") from None
        exposed = exposed_tool_name(server.tool_prefix, tool_name)
        if server.status != "active":
            stages.append(
                Stage("tool", "Connection", "block", f"Server is {server.status}")
            )
        else:

            def available() -> bool:
                """A shadowed tool cannot receive a call by this name."""
                tool = crud_mcp_tool.get_by_server_and_name(
                    db, server_id=server_id, name=tool_name
                )
                return bool(tool and not tool.shadowed)

            if not read_once(reads, ("tool", server_id, tool_name), available):
                stages.append(
                    Stage(
                        "tool",
                        "Tool",
                        "block",
                        "Not in the discovered inventory or shadowed by another tool",
                    )
                )
            else:
                stages.append(
                    Stage("tool", "Tool", "pass", f"Discovered on {server.name}")
                )
            if server.transport == "rest-api":
                from preloop.models.crud import crud_rest_api

                methods = read_once(
                    reads,
                    ("rest", server_id),
                    lambda: crud_rest_api.published_methods(
                        db, server_ids=[server_id]
                    ).get(server_id, {}),
                )
                refusal = rest_restriction(methods, tool_name)
                if refusal:
                    stages.append(Stage("rest", "REST service", "block", refusal))
        if runner_mcp.private(server):
            target = server
            audience = read_once(
                reads,
                ("audience", server_id),
                lambda: _private_stage(
                    db,
                    target,
                    read_once(
                        reads,
                        ("private_caller",),
                        lambda: _private_caller(
                            db,
                            account_id,
                            subject_kind,
                            caller,
                            user_id,
                            agent_id,
                            issued_key,
                            agent_overlay,
                        ),
                    ),
                    user_id,
                ),
            )
            if audience:
                stages.append(audience)

    sources = (
        invitee_sources
        if invitee_sources is not None
        else read_once(
            reads,
            ("sources",),
            lambda: tool_sets.assignment_sources(
                db, account_id, user_id=user_id, agent_id=agent_id, bound_id=bound
            ),
        )
    )
    if proposal is not None and assign_proposal:
        if subject_kind == "flow":
            raise ValueError("A flow has its own tool list")
        sources = _assign(sources, subject_kind, proposal)
    if agent_overlay and agent_overlay.endpoint_id:
        endpoint_id = agent_overlay.endpoint_id
        if bound is not None and endpoint_id != bound:
            stages.append(
                Stage("endpoint", "Endpoint", "block", "Key bound to another endpoint")
            )
        sources.append(tool_sets.AssignmentSource("client", "Endpoint", endpoint_id))
    for assignment_source in sources:
        set_id = assignment_source.tool_set_id
        private = read_once(
            reads,
            ("private", set_id),
            partial(agent_access.private_owner, db, account_id, set_id),
        )
        if private and (
            private != agent_id or assignment_source.source in {"member", "team"}
        ):
            stages.append(
                Stage(
                    "private_selection",
                    "Tool set",
                    "block",
                    "This tool selection belongs to one agent",
                )
            )
            break
    surface = read_once(
        reads, ("surface",), lambda: _surface(db, account_id, sources, proposal)
    )
    if agent_id:
        limit = read_once(
            reads,
            ("agent_limit",),
            lambda: tool_sets.agent_limit(
                db,
                account_id,
                agent_id,
                owner_id=agent_overlay.owner_id if agent_overlay else None,
            ),
        )
        if limit:
            if subject_kind == "agent":
                caller.user_id = None
            if surface:
                limit = replace(limit, inherited=(*limit.inherited, surface))
            surface = limit
    names = read_once(
        reads,
        ("set_names",),
        lambda: tool_sets.set_names(db, account_id, {s.tool_set_id for s in sources}),
    )
    if proposal is not None:
        names[proposal.tool_set_id] = proposal.name
    names[NO_TOOLS] = "No tools"
    if invitee_sources is not None:
        unknowns.append(
            "Rules that name a specific person apply once they have joined."
        )
    direct_kind = "member" if subject_kind == "invitee" else subject_kind
    if issued_key or subject_kind == "consent" or proposal and proposal.key_binding:
        direct_kind = "client"
    has_direct = any(s.source == direct_kind for s in sources)
    assignments = [
        {
            "source": s.source,
            "label": s.label,
            "tool_set_id": str(s.tool_set_id),
            "tool_set_name": names.get(s.tool_set_id, ""),
            "inherited": s.source != direct_kind,
            "proposed": invitee_sources is not None
            or bool(
                proposal
                and proposal.tool_set_id == s.tool_set_id
                and (not proposal.key_binding or s.source == "client")
            ),
        }
        for s in sources
    ]
    set_action = "allow"
    set_rule = ""
    open_set = False
    if surface is None:
        stages.append(
            Stage("tool_set", "Tool set", "pass", "No tool set assigned; no ceiling")
        )
    else:
        set_action, set_name, set_rule = surface.decision(
            server_id, tool_name, arguments
        )
        source = "direct assignment" if has_direct else "inherited assignment"
        if issued_key or proposal and proposal.key_binding:
            source = "key and caller limits"
        # A set can let reading code run and hold the rest. Without the code
        # the answer is open, not a refusal.
        open_set = (
            not arguments_known
            and surface.decision(server_id, tool_name)[0] != set_action
        )
        stages.append(
            Stage("tool_set", "Tool set", "unknown", f"{set_name}: {OPEN_CODE}")
            if open_set
            else Stage(
                "tool_set",
                "Tool set",
                {"deny": "block", "require_approval": "approval"}.get(
                    set_action, "pass"
                ),  # type: ignore[arg-type]
                f"{set_name}: {set_rule} ({source})",
            )
        )

    scoped = surface is not None
    user_context = UserContext(
        user_id=caller.user_id,
        account_id=caller.account_id,
        username="",
        runtime_principal_type=caller.runtime_principal_type,
        runtime_principal_id=caller.runtime_principal_id,
        runtime_principal_name=caller.runtime_principal_name,
        managed_agent_id=caller.managed_agent_id,
        api_key_id=caller.api_key_id,
        oauth_client_id=caller.oauth_client_id,
        flow_id=caller.flow_id,
        allowed_flow_tools=caller.allowed_flow_tools,
    )
    if subject_kind == "flow":
        from preloop.services.dynamic_fastmcp import flow_allowed_tool_names

        allowed = flow_allowed_tool_names(caller.allowed_flow_tools, user_context)
        stages.append(
            Stage("flow_tools", "Flow tools", "pass", "In this flow’s tools")
            if exposed in allowed
            else Stage("flow_tools", "Flow tools", "block", "Outside this flow’s tools")
        )
    if subject_kind == "flow" and server is None and not scoped:
        # Unscoped flow executions opt into their explicit built-ins. The
        # gateway still intersects subject overrides with the flow list.
        from preloop.services.subject_governance import is_tool_enabled_for_subject

        account = crud_account.get(db, id=account_id)
        enabled = bool(
            account
            and is_tool_enabled_for_subject(
                account.meta_data,
                tool_name=tool_name,
                subject_context={
                    "flow_id": caller.flow_id,
                    "managed_agent_id": caller.managed_agent_id,
                },
            )
        )
    elif server is None:
        enabled = builtin_enabled_for_replay(
            db, caller.account_id, tool_name, user_context, scoped=scoped
        )
    else:
        config = read_once(
            reads,
            ("config", server_id, tool_name),
            lambda: get_tool_config_for_route(
                db,
                account_id=caller.account_id,
                tool_name=exposed,
                tool_source="mcp",
                mcp_server_id=str(server_id),
                upstream_name=tool_name,
            ),
        )
        enabled = config is None or bool(config.is_enabled)
    stages.append(
        Stage("enabled", "Tool enabled", "pass", "Enabled for this caller")
        if enabled
        else Stage("enabled", "Tool enabled", "block", "Disabled for this caller")
    )

    credential: dict[str, Any] = {
        "preloop": {
            "member": "Member sign-in or personal key",
            "agent": "Agent credential",
            "flow": "The run’s own key for this flow",
            "client": "Client sign-in (OAuth)",
            "consent": "Your sign-in through the requesting app",
            "invitee": "Their own sign-in after joining",
        }[subject_kind]
    }
    draft = draft_scope is not None or subject_kind in {"consent", "flow"}
    if draft_scope == "key" or issued_key:
        credential["preloop"] = (
            "Issued tool-call key" if issued_key else "Proposed tool-call key"
        )
    if server is not None:
        if agent_overlay and server.id in agent_overlay.service_servers:
            stage = Stage(
                "credential",
                "Service sign-in",
                "unknown",
                "A dedicated API key is required at creation"
                if server.auth_type == "oauth"
                else "Service sign-in required at creation",
            )
            upstream = {
                "mode": "service",
                "credential_kind": "key",
                "auth_type": server.auth_type,
                "pending": True,
            }
        else:
            signed_server = server
            stage, upstream = read_once(
                reads,
                ("credential", server_id),
                lambda: _credential_stage(
                    db,
                    signed_server,
                    caller,
                    subject_kind=subject_kind,
                    proposed_owner=agent_overlay.owner_id if agent_overlay else None,
                ),
            )
        if (draft or issued_key) and upstream.get("missing") == "own_sign_in":
            stage = Stage("credential", "Sign-in", "unknown", "Provider sign-in needed")
        elif (draft or issued_key or inspection is not None) and upstream[
            "mode"
        ] == "shared":
            if not configured:
                stage = Stage(
                    "credential",
                    "Sign-in",
                    "unknown",
                    "Shared sign-in could not be verified",
                )
        stages.append(stage)
        credential["upstream"] = upstream
        if introspection:
            stages.append(
                Stage(
                    "introspection",
                    "Grant introspection",
                    "unknown",
                    "The upstream grant is checked when the call runs",
                )
            )
    else:
        credential["upstream"] = {"mode": "none", "auth_type": "none"}

    subject_context = {
        "api_key_id": caller.api_key_id,
        "flow_id": caller.flow_id,
        "managed_agent_id": caller.managed_agent_id,
        "runtime_session_id": None,
        "runtime_principal_type": caller.runtime_principal_type,
        "runtime_principal_id": caller.runtime_principal_id,
        "runtime_principal_name": caller.runtime_principal_name,
    }
    sensitive_config = read_once(
        reads,
        ("sensitive_data",),
        lambda: load_sensitive_data_config(db, account_id, strict=True),
    )
    sensitive = evaluate_tool_target(
        config=sensitive_config,
        detector_config=read_once(
            reads, ("detectors",), lambda: detector_config_from(sensitive_config)
        ),
        target="tool.args",
        payload=arguments,
        tool_name=exposed,
        server_name=server.name if server else BUILTIN_SERVER_NAME,
        managed_agent_id=caller.managed_agent_id,
        record=False,
    )
    bindings: dict[str, Any] = {}
    if sensitive.scan:
        bindings["pii"] = sensitive.scan.bindings()
    capture = None
    if inspection is not None:
        from preloop.services.sensitive_data.storage import StorageScope

        capture = partial(
            inspection.capture,
            arguments=arguments,
            scope=StorageScope(
                target="tool.args",
                tool_name=exposed,
                server_name=server.name if server else BUILTIN_SERVER_NAME,
                managed_agent_id=caller.managed_agent_id,
            ),
            config=sensitive_config,
            sensitive=bool(
                sensitive.redactions
                or sensitive.action != "allow"
                or (sensitive.summary and sensitive.summary.classifier_unavailable)
            ),
        )
    trace: list[dict[str, Any]] = []
    decision = evaluate_policy(
        db,
        tool_name=exposed,
        tool_args=arguments,
        account_id=account_id,
        user_id=UUID(caller.user_id) if caller.user_id else None,
        server_name=server.name if server else BUILTIN_SERVER_NAME,
        tool_source="mcp" if server else "builtin",
        mcp_server_id=server.id if server else None,
        upstream_name=tool_name if server else None,
        extra_bindings=bindings or None,
        subject_context=subject_context,
        record=False,
        trace=trace,
        preview_scoped=preview_scoped,
        preview_inspection=capture,
        preview_rules=preview_rules,
        reads=reads,
    )
    errors = [r for r in trace if r.get("error")]
    approval_workflow = decision.approval_workflow_id
    classifier_gap = (
        sensitive.summary is not None
        and sensitive.summary.classifier_unavailable is not None
    )
    if classifier_gap:
        # The endpoint prepares a classifier; the preview does not run one.
        stages.append(
            Stage(
                "sensitive_data",
                "Sensitive data",
                "unknown",
                "A classifier rule decides this call when it runs",
            )
        )
        unknowns.append("Classifier-backed sensitive-data rules are not previewed.")
    elif sensitive.action in {"deny", "require_approval"}:
        stages.append(
            Stage(
                "sensitive_data",
                "Sensitive data",
                "block" if sensitive.action == "deny" else "approval",
                (sensitive.rule.description if sensitive.rule else None)
                or "Sensitive-data rule",
            )
        )
    rule_label = decision.rule_description or "Access rule"
    if rule_label.startswith("Rule matched:"):
        # The evaluator falls back to the full expression on unnamed rules.
        rule_label = "Access rule"
    open_policy = (
        None
        if arguments_known
        else open_policy_stage(
            trace,
            decision,
            show_conditions=show_conditions,
            words=condition_words,
        )
    )
    if open_policy:
        stages.append(open_policy[0])
    elif errors or getattr(decision, "source", None) == "rule_evaluation_error":
        stages.append(
            Stage(
                "policy",
                "Policy",
                "block" if decision.action == "deny" else "unknown",
                "Supply the missing arguments to check the access rule",
            )
        )
        unknowns.append("Supply the arguments the access rules read.")
    elif decision.action == "deny":
        stages.append(Stage("policy", "Policy", "block", rule_label))
    elif decision.action == "require_approval":
        stages.append(Stage("policy", "Policy", "approval", rule_label))
    else:
        stages.append(Stage("policy", "Policy", "pass", rule_label))

    applied = proposal is not None and any(
        s.tool_set_id == proposal.tool_set_id for s in sources
    )
    if proposal is not None and not applied:
        unknowns.append(
            "The selected tool set is not assigned to this caller, so the "
            "proposed change does not affect this result."
        )
    if server is not None:
        unknowns.append(UPSTREAM_LIMIT)
    outcome, controlling = combine_stages(stages)
    signin, if_signed_in = _signin(
        stages, server, credential.get("upstream", {}).get("missing") == "own_sign_in"
    )
    if (draft or issued_key) and not (agent_overlay and agent_overlay.new):
        if_signed_in = None
    route = None
    if (
        outcome == "approval_required"
        or if_signed_in == "approval_required"
        or outcome == "indeterminate"
    ) and any(s.outcome == "approval" for s in stages):
        workflow_id = (
            approval_workflow if decision.action == "require_approval" else None
        )
        policy_holds = open_policy is not None and open_policy[0].outcome == "approval"
        if open_policy:
            workflow_id = open_policy[1]
        if (
            decision.action == "allow"
            and not policy_holds
            and sensitive.action != "require_approval"
            and set_action == "require_approval"
        ):
            workflows = (
                agent_overlay.write_workflows
                if agent_overlay and agent_overlay.new
                else (surface.write_workflows if surface else {})
            )
            workflow_id = workflows.get((server_id, tool_name))
        missing_route = False
        if (
            decision.action == "allow"
            and not policy_holds
            and sensitive.action == "require_approval"
            and sensitive.approval_workflow
        ):
            named = crud_approval_workflow.preview_reference(
                db, account_id, name=sensitive.approval_workflow
            )
            missing_route = named is None
            workflow_id = named.id if named else None
        route = (
            None
            if missing_route
            else read_once(
                reads,
                ("route", str(workflow_id) if workflow_id else None),
                lambda: _workflow_route(db, account_id, workflow_id),
            )
        )
        # Tool sets, sensitive-data checks and conditional previews can
        # select a route after the evaluator returned.
        marker = (getattr(decision, "rule_context", None) or {}).get("member_decision")
        if marker and str(workflow_id) == str(approval_workflow):
            route = {
                **(route or {}),
                "workflow_name": member_asks.LABEL,
                "timeout_seconds": marker["timeout_seconds"],
            }
        elif (
            route
            and route.get("workflow_id")
            and user_id
            and getattr(decision, "source", None) != "registry"
            and (open_policy or decision.action == "allow" or not caller.user_id)
        ):
            account = read_once(
                reads, ("account",), lambda: crud_account.get(db, id=account_id)
            )
            meta = account.meta_data if account else {}
            if member_asks.enabled(meta, user_id):
                original = UUID(str(route["workflow_id"]))
                personal = read_once(
                    reads,
                    ("member_route", user_id, original),
                    lambda: member_asks.destination(db, account_id, user_id, original),
                )
                if personal:
                    route = {
                        "workflow_id": str(personal.id),
                        "workflow_name": personal.name,
                        "timeout_seconds": personal.timeout_seconds,
                    }
        # A proposed personal destination is only materialized on apply.
        if (
            workflow_id
            and preview_scoped
            and any(
                row.get("member_decides")
                and row.get("approval_workflow_id") == str(workflow_id)
                for row in preview_scoped
            )
        ):
            route = {
                "workflow_id": str(workflow_id),
                "workflow_name": "The member this rule applies to",
            }
    return Preview(
        outcome=outcome,
        scope="proposed"
        if agent_overlay is not None
        or preview_rules is not None
        or preview_scoped is not None
        or applied
        or draft
        or subject_kind == "invitee"
        else "saved",
        controlling=controlling,
        stages=stages,
        assignments=assignments,
        credential=credential,
        approval_route=route,
        unknowns=unknowns,
        signin=signin,
        if_signed_in=if_signed_in,
        matched_rule_id=(
            next((str(r["id"]) for r in trace if r.get("matched")), None)
            if getattr(decision, "source", None) == "rule"
            and not errors
            and not open_policy
            else getattr(decision, "scoped_rule_id", None)
            if include_scoped_match and not errors and not open_policy
            else None
        ),
        conditional=open_policy is not None or open_set,
    )


NO_TOOLS = UUID(int=0)


def _invitee_sources(
    db: Session, account_id: UUID, invitee: Invitee
) -> list[tool_sets.AssignmentSource]:
    """The sets a planned member would get: their own and their teams'.

    Raises:
        PreviewNotFoundError: A team or set is not in this account.
    """
    from preloop.models.crud import crud_team

    sources: list[tool_sets.AssignmentSource] = []
    if invitee.no_tools:
        sources.append(tool_sets.AssignmentSource("member", "No tools", NO_TOOLS))
    elif invitee.tool_set_id is not None:
        if tool_sets.get_set(db, account_id, invitee.tool_set_id) is None:
            raise PreviewNotFoundError("Tool set not found")
        sources.append(
            tool_sets.AssignmentSource(
                "member", "Planned assignment", invitee.tool_set_id
            )
        )
    for team_id in invitee.team_ids:
        team = crud_team.get(db, id=team_id, account_id=str(account_id))
        if team is None or team.account_id != account_id:
            raise PreviewNotFoundError("Team not found")
        if team.tool_set_id is not None:
            sources.append(
                tool_sets.AssignmentSource("team", team.name, team.tool_set_id)
            )
    return sources


def _signin(
    stages: list[Stage], server: models.MCPServer | None, missing_own: bool
) -> tuple[list[dict[str, Any]], Outcome | None]:
    """Name a missing own sign-in and the outcome once it exists.

    The saved outcome is never changed: a member without a connection stays
    refused, and an invitee's pending sign-in stays Cannot tell yet. The
    conditional outcome swaps only that credential check for a pass, so any
    other refusal still wins.
    """
    if server is None or server.connection_mode != "per_member":
        return [], None
    credential = next((s for s in stages if s.key == "credential"), None)
    if credential is None or credential.outcome == "pass":
        return [], None
    pending = credential.outcome == "unknown"
    if not pending and not missing_own:
        return [], None
    hypothetical = [
        Stage(s.key, s.label, "pass", "Signed in") if s is credential else s
        for s in stages
    ]
    outcome, _ = combine_stages(hypothetical)
    return [
        {"server_id": str(server.id), "server_name": server.name, "pending": pending}
    ], outcome


MAX_SAMPLES = 5
HISTORY_DAYS = 30
SampleReason = Literal["recent", "rule", "read", "write", "outside"]


@dataclass
class Sample:
    """One example call and its preview. Carries no argument values."""

    tool_id: str
    tool_name: str
    server_name: str
    reason: SampleReason
    read_only: bool
    preview: Preview


def choose_samples(
    recent: list[Any],
    rules: Sequence[tuple[UUID | None, str]],
    inventory: list[Any],
    selected: Callable[[Any], bool],
    limit: int = MAX_SAMPLES,
) -> list[tuple[Any, SampleReason]]:
    """Pick up to ``limit`` distinct tools in the shared sample order.

    1. Tools the principal called recently (already newest first, ties by
       name), 2. one tool per rule that could match, in rule order, 3. a read
       and a write per server among the selected tools, 4. one tool outside
       the selection if space remains. Each tool appears once.

    Args:
        recent: ``RecentCall`` rows, newest first.
        rules: ``(server id, upstream name)`` in rule order.
        inventory: ``InventoryTool`` rows in stable server and name order.
        selected: Whether the subject's ceiling selects a tool.
        limit: Most samples returned.

    Returns:
        ``(tool, reason)`` pairs in display order.
    """
    from preloop.services.mcp_tool_collisions import exposed_tool_name

    by_exposed = {
        (t.server_name, exposed_tool_name(t.tool_prefix, t.tool_name)): t
        for t in inventory
    }
    by_identity = {(t.server_id, t.tool_name): t for t in inventory}
    chosen: list[tuple[Any, SampleReason]] = []
    seen: set[tuple[UUID, str]] = set()

    def add(tool: Any, reason: SampleReason) -> None:
        key = (tool.server_id, tool.tool_name)
        if tool is not None and key not in seen and len(chosen) < limit:
            seen.add(key)
            chosen.append((tool, reason))

    by_name: dict[str, list[Any]] = {}
    for t in inventory:
        for name in {t.tool_name, exposed_tool_name(t.tool_prefix, t.tool_name)}:
            by_name.setdefault(name, []).append(t)

    def rule_tool(server_id: UUID | None, name: str) -> Any:
        if server_id:
            return by_identity.get((server_id, name))
        # A rule without a server id names its tool; use it only when unique.
        matches = by_name.get(name, [])
        return matches[0] if len(matches) == 1 else None

    rule_tools = [
        tool
        for tool in (rule_tool(server_id, name) for server_id, name in rules)
        if tool is not None
    ]
    # Recent calls are mostly allowed; keep room for up to two tools a rule
    # holds or refuses, which teach more than another allowed call.
    reserve = min(2, len({(t.server_id, t.tool_name) for t in rule_tools}))
    for call in recent:
        tool = by_exposed.get((call.server_name, call.exposed_name))
        if tool is not None and len(chosen) < limit - reserve:
            add(tool, "recent")
    for tool in rule_tools:
        add(tool, "rule")
    # A rule may name a tool in the recent prefix. Give unused slots back
    # to recent calls before falling back to inventory examples.
    for call in recent:
        if len(chosen) >= limit:
            break
        tool = by_exposed.get((call.server_name, call.exposed_name))
        if tool is not None:
            add(tool, "recent")
    servers: dict[UUID, list[Any]] = {}
    for tool in inventory:
        if selected(tool):
            servers.setdefault(tool.server_id, []).append(tool)
    for tools in servers.values():
        read = next((t for t in tools if t.read_only), None)
        write = next((t for t in tools if not t.read_only), None)
        if read is not None:
            add(read, "read")
        if write is not None:
            add(write, "write")
    outside = next((t for t in inventory if not selected(t)), None)
    if outside is not None:
        add(outside, "outside")
    return chosen


def preview_samples(
    db: Session,
    *,
    account_id: UUID,
    viewer: models.User | None = None,
    subject_kind: SubjectKind,
    subject_id: str,
    proposal: ProposedSet | None = None,
    assign_proposal: bool = False,
    invitee: Invitee | None = None,
    draft_scope: DraftScope | None = None,
    issued_key: IssuedKey | None = None,
    now: datetime | None = None,
    limit: int = MAX_SAMPLES,
    include_client_history: bool = False,
    show_conditions: bool = False,
) -> list[Sample]:
    """Preview up to five example calls for one subject, without side effects.

    Samples use blank arguments: history supplies only which tools were
    called, never what they were called with.

    Raises:
        PreviewNotFoundError: A reference is not in this account.
        ValueError: An identifier is malformed.
    """
    from preloop.models.crud import access_samples

    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=HISTORY_DAYS)
    recent: list[access_samples.RecentCall] = []
    user_id = None
    if subject_kind == "invitee":
        sources = _invitee_sources(db, account_id, invitee or Invitee())
    else:
        caller, _, user_id, agent_id, bound = _resolve_subject(
            db, account_id, subject_kind, subject_id
        )
        if issued_key:
            bound = issued_key.tool_set_id
        sources = tool_sets.assignment_sources(
            db, account_id, user_id=user_id, agent_id=agent_id, bound_id=bound
        )
        if subject_kind in {"client", "consent"}:
            if include_client_history and user_id and caller.oauth_client_id:
                recent = access_samples.recent_client_calls(
                    db, account_id, user_id, caller.oauth_client_id, since
                )
        else:
            recent = access_samples.recent_calls(
                db,
                account_id,
                [subject_id],
                since,
                principal_type="managed_agent" if subject_kind == "agent" else "user",
                key_id=issued_key.id if issued_key else None,
            )
    if proposal is not None and assign_proposal:
        sources = _assign(sources, subject_kind, proposal)
    surface = _surface(db, account_id, sources, proposal)
    if viewer and viewer.id != user_id:
        viewer = None
    if viewer and subject_kind == "agent" and agent_id:
        if (
            server_access.exclusive_agent_member(
                db, account_id, agent_id, issued_key.id if issued_key else None
            )
            != viewer.id
        ):
            viewer = None
    elif viewer and issued_key:
        if (
            server_access.key_member(db, replace(caller, api_key_id=str(issued_key.id)))
            != viewer.id
        ):
            viewer = None
    inventory = access_samples.inventory(db, account_id, viewer=viewer)
    picks = choose_samples(
        recent,
        access_samples.rule_targets(db, account_id),
        inventory,
        lambda t: surface is None or surface.allows(t.server_id, t.tool_name),
        limit=min(MAX_SAMPLES, limit),
    )
    return [
        Sample(
            tool_id=f"{tool.server_id}/{tool.tool_name}",
            tool_name=tool.tool_name,
            server_name=tool.server_name,
            reason=reason,
            read_only=tool.read_only,
            preview=preview_access(
                db,
                account_id=account_id,
                subject_kind=subject_kind,
                subject_id=subject_id,
                tool_id=f"{tool.server_id}/{tool.tool_name}",
                arguments={},
                arguments_known=False,
                show_conditions=show_conditions,
                draft_scope=draft_scope,
                issued_key=issued_key,
                proposal=proposal,
                assign_proposal=assign_proposal,
                invitee=invitee,
            ),
        )
        for tool, reason in picks
    ]

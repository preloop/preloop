"""Derive every plan step from live account evidence on each read.

Nothing here writes. A step is ``done`` only when evidence proves it,
``needs_you`` when a decision waits, ``waiting`` when the next proof comes
by itself, ``todo`` when nothing started, and ``unknown`` ("Cannot tell
yet") when the evidence could not be read or the caller may not read it.
Unknown is never done.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import quote
from uuid import UUID

from sqlalchemy import String, and_, cast, false, func, or_, select, true, union_all
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models import models
from .server_access import private_sql, visible_rule_sql, visible_sql
from preloop.models.crud import tool_sets, upstream_connections
from preloop.models.crud.approval_request import crud_approval_request
from preloop.models.models.approval_request import CALL_NOT_RUN_YET
from preloop.plugins import account_hooks

DONE = "done"
WAITING = "waiting"
NEEDS_YOU = "needs_you"
TODO = "todo"
UNKNOWN = "unknown"

# The four review trackers are peers; the rail offers each of them.
REVIEW_TRACKERS = ("github", "gitlab", "azure_devops", "bitbucket", "bitbucket_dc")
PULL_EVENTS = (
    "pull_request_opened",
    "pull_request_updated",
    "merge_request_opened",
    "merge_request_updated",
)
# The guided setup starts with the tracker, then the repository and reviewer.
REVIEW_SETUP = "/console/flows/new?setup=reviews"
FAILED_RUNS = ("FAILED", "TIMEOUT", "TIMED_OUT")
DECIDED = ("approved", "declined")

Can = Callable[[str], bool]


@dataclass
class Step:
    """One derived step. ``evidence`` is a short sentence of proof."""

    key: str
    state: str
    evidence: str
    href: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the API."""
        return asdict(self)


def _count(db: Session, query: Any) -> int:
    return int(db.scalar(query) or 0)


def _checked(
    db: Session, key: str, permission: str | None, can: Can, read: Callable[[], Step]
) -> Step:
    """Run one evidence read in a savepoint; failure or no access is unknown."""
    if permission is not None and not can(permission):
        return Step(
            key,
            UNKNOWN,
            "Needs another person to check.",
            facts={"reason": "no_access"},
        )
    try:
        with db.begin_nested():
            return read()
    except SQLAlchemyError:
        return Step(
            key, UNKNOWN, "Could not check this step.", facts={"reason": "error"}
        )


def _review_flows(account_id: UUID) -> Any:
    flow = models.Flow
    return select(flow.id).where(
        flow.account_id == account_id,
        flow.is_preset.is_(False),
        flow.builtin_agent.is_(False),
        flow.retired_at.is_(None),
        or_(
            flow.review_grant.is_not(None),
            flow.trigger_event_types.overlap(list(PULL_EVENTS)),
        ),
    )


# --------------------------------------------------------------------------
# Approve risky tool calls
# --------------------------------------------------------------------------


def _server(
    db: Session, account_id: UUID, target: models.MCPServer | None = None
) -> Step:
    server, tool = models.MCPServer, models.MCPTool
    scope = [server.account_id == account_id, server.status != "disabled"]
    if not target:
        scope.append(~private_sql(server))
    if target:
        scope.append(server.id == target.id)
    servers = _count(db, select(func.count(server.id)).where(*scope))
    if not servers:
        return Step(
            "server",
            TODO,
            "An MCP server you can sign in to.",
            "/console/tools?add_server=1&plan=approve",
        )
    tools = _count(
        db,
        select(func.count(tool.id))
        .join(server, server.id == tool.mcp_server_id)
        .where(
            *scope,
            server.last_scan_at.is_not(None),
            server.status == "active",
        ),
    )
    # A server that is away for a moment was still connected. Tools shows
    # that it cannot be reached; this step is not to do again.
    if tools:
        return Step(
            "server",
            DONE,
            f"{tools} {'tool' if tools == 1 else 'tools'} from a successful scan.",
            "/console/tools",
            {"tools": tools, "servers": servers},
        )
    return Step(
        "server",
        WAITING,
        "Waiting for the first scan.",
        "/console/tools",
        {"servers": servers},
    )


def _holds(account_id: UUID, target: models.MCPServer | None) -> Any:
    """Only an enabled hold with its own active tool and workflow counts."""
    rule, tool, workflow = (
        models.ToolAccessRule,
        models.ToolConfiguration,
        models.ApprovalWorkflow,
    )
    query = (
        select(rule.id)
        .join(tool, tool.id == rule.tool_configuration_id)
        .join(workflow, workflow.id == rule.approval_workflow_id)
        .where(
            rule.account_id == account_id,
            tool.account_id == account_id,
            workflow.account_id == account_id,
            tool.is_enabled.is_(True),
            rule.is_enabled.is_(True),
            rule.action == "require_approval",
        )
    )
    if target:
        query = query.where(tool.mcp_server_id == target.id)
    else:
        query = query.where(visible_rule_sql())
    return query


def _rule(
    db: Session, account_id: UUID, target: models.MCPServer | None = None
) -> Step:
    holds = _count(
        db, select(func.count()).select_from(_holds(account_id, target).subquery())
    )
    if holds:
        return Step(
            "rule",
            DONE,
            "A rule holds matching calls for approval.",
            "/console/rules",
            {"rules": holds},
        )
    return Step(
        "rule",
        TODO,
        "Choose what to hold for approval.",
        "/console/rules?dialog=write"
        + (f"&server={target.id}" if target else "")
        + "&plan=approve",
    )


def _sign_ins(account_id: UUID, user_id: UUID | None, column: Any) -> Any:
    """App sign-ins nobody revoked, including ones whose hour has passed.

    An access token lives one hour. Its expiry says the app is idle, not that
    it was never connected, so only a revoked grant, a sign-out everywhere or
    an inactive member takes the evidence back. The account predicate uses the
    partial index on unrevoked tokens.
    """
    token, member = models.OAuthMCPAccessToken, models.User
    return (
        select(column)
        .join(member, member.id == token.user_id)
        .where(
            token.account_id == account_id,
            token.user_id == user_id if user_id else true(),
            token.is_revoked.is_(False),
            token.auth_generation >= member.auth_generation,
            member.is_active.is_(True),
        )
    )


def _agent_keys(account_id: UUID, user_id: UUID | None) -> Any:
    """Keys that worked at least once and still belong to a live agent."""
    credential, key, agent = (
        models.ManagedAgentCredential,
        models.ApiKey,
        models.ManagedAgent,
    )
    return (
        select(key.id)
        .join(credential, credential.api_key_id == key.id)
        .join(agent, agent.id == credential.managed_agent_id)
        .where(
            credential.account_id == account_id,
            key.account_id == account_id,
            agent.account_id == account_id,
            credential.status == "active",
            credential.revoked_at.is_(None),
            key.is_active.is_(True),
            key.last_used_at.is_not(None),
            agent.lifecycle_state == "active",
            or_(
                agent.owner_user_id == user_id,
                credential.created_by_user_id == user_id,
            )
            if user_id
            else true(),
        )
    )


def _connected(db: Session, account_id: UUID, user_id: UUID | None) -> int:
    """How many apps and agent keys have connected and were not revoked."""
    apps = _sign_ins(
        account_id, user_id, cast(models.OAuthMCPAccessToken.client_id, String)
    ).distinct()
    keys = _agent_keys(account_id, user_id).with_only_columns(
        cast(models.ApiKey.id, String)
    )
    return _count(
        db, select(func.count()).select_from(union_all(apps, keys).subquery())
    )


def _connection(db: Session, account_id: UUID, user_id: UUID | None = None) -> Step:
    active = _connected(db, account_id, user_id)
    if active:
        return Step(
            "connect",
            DONE,
            "An agent is connected.",
            "/console/agents/connections",
            {"connections": active},
        )
    return Step(
        "connect",
        TODO,
        "Tools only. No model traffic.",
        "/console/agents/connections?dialog=connect&plan=approve",
    )


def _decision(
    db: Session,
    account_id: UUID,
    target: models.MCPServer | None = None,
    user_id: UUID | None = None,
) -> Step:
    request = models.ApprovalRequest
    scope = [
        request.account_id == account_id,
        request.tool_configuration_id.is_not(None),
    ]
    if target:
        rule, token = models.ToolAccessRule, models.OAuthMCPAccessToken
        matching = select(rule.id).where(
            rule.id.in_(_holds(account_id, target)),
            rule.tool_configuration_id == request.tool_configuration_id,
            rule.approval_workflow_id == request.approval_workflow_id,
            cast(rule.id, String) == request.rule_context["rule_id"].astext,
        )
        # An agent's own tool set can hold a call that no rule matches. The
        # server stays the target; the tool set stands in for the rule.
        tool = models.ToolConfiguration
        by_set = and_(
            request.rule_context["source"].astext == "tool_set",
            request.tool_configuration_id.in_(
                select(tool.id).where(
                    tool.account_id == account_id, tool.mcp_server_id == target.id
                )
            ),
        )
        scope.extend(
            [
                or_(matching.exists(), by_set),
                or_(
                    request.requester_session_digest.in_(
                        _sign_ins(account_id, user_id, token.token_hash)
                    ),
                    request.api_key_id.in_(_agent_keys(account_id, user_id)),
                ),
            ]
        )
    base = select(func.count(request.id)).where(*scope)
    # A decision proves the gate only if it reached the call: an approved call
    # ran, or a denied one was refused. Nobody waits for a late decision.
    completed = [
        *scope,
        or_(crud_approval_request.released(), crud_approval_request.refused()),
        request.decided_by_ai.is_(False),
    ]
    decided = _count(db, base.where(*completed))
    if decided:
        latest = db.execute(
            select(
                request.id,
                request.status,
                crud_approval_request.waited().label("waited"),
            )
            .where(*completed)
            .order_by(request.resolved_at.desc().nulls_last())
            .limit(1)
        ).one()
        denied = latest.status == "declined"
        if latest.waited:
            evidence = (
                "The call was denied and did not run."
                if denied
                else "An approved call ran."
            )
        else:
            evidence = f"A held call was {'denied' if denied else 'approved'}."
        return Step(
            "decision",
            DONE,
            evidence,
            f"/console/approval/{latest.id}",
            {"decided": decided},
        )
    pending = _count(db, base.where(request.status == "pending"))
    if pending:
        return Step(
            "decision",
            NEEDS_YOU,
            "A held call is waiting for a decision.",
            "/console/inbox/approvals",
            {"pending": pending},
        )
    last = db.execute(
        select(
            request.id,
            request.status,
            (
                func.coalesce(request.rule_context["caller_stopped_at"].astext, "")
                != ""
            ).label("stopped"),
            crud_approval_request.awaiting_poll().label("awaiting_poll"),
        )
        .where(*scope, request.status.in_(DECIDED), request.decided_by_ai.is_(False))
        .order_by(request.resolved_at.desc().nulls_last())
        .limit(1)
    ).first()
    if last:
        return Step(
            "decision",
            WAITING,
            "The last call was denied when nobody was waiting for it any more."
            if last.status == "declined" and last.stopped
            else "The last call was denied. Nothing shows that its agent got the answer."
            if last.status == "declined"
            else "The last approved call did not run. Its agent had stopped waiting."
            if last.stopped
            else CALL_NOT_RUN_YET
            if last.awaiting_poll
            else "Approved. The call is running.",
            f"/console/approval/{last.id}",
        )
    return Step("decision", WAITING, "Waiting for a matching call.")


# --------------------------------------------------------------------------
# Review every pull request
# --------------------------------------------------------------------------


def _tracker(db: Session, account_id: UUID, target: models.Flow | None = None) -> Step:
    tracker = models.Tracker
    rows: Any = db.execute(
        select(tracker.tracker_type, tracker.is_valid).where(
            tracker.account_id == account_id,
            tracker.is_deleted.is_(False),
            tracker.is_active.is_(True),
            tracker.tracker_type.in_(REVIEW_TRACKERS),
            cast(tracker.id, String) == target.trigger_event_source
            if target
            else true(),
        )
    ).all()
    verified = sorted({kind for kind, valid in rows if valid})
    if verified:
        return Step(
            "tracker",
            DONE,
            "Connected with hooks verified.",
            "/console/trackers",
            {"providers": verified},
        )
    if rows:
        return Step(
            "tracker", WAITING, "Waiting for the hooks to verify.", "/console/trackers"
        )
    return Step(
        "tracker",
        TODO,
        "GitHub, GitLab, Azure DevOps or Bitbucket.",
        REVIEW_SETUP,
    )


def _review_flow(
    db: Session, account_id: UUID, target: models.Flow | None = None
) -> Step:
    flow = models.Flow
    flows: Any = db.execute(
        select(flow.id, flow.is_enabled).where(
            flow.id.in_(_review_flows(account_id)),
            flow.id == target.id if target else true(),
        )
    ).all()
    enabled = [row.id for row in flows if row.is_enabled]
    if enabled:
        return Step(
            "review_flow",
            DONE,
            "A review flow is on.",
            f"/console/flows/{enabled[0]}",
            {"flows": len(enabled)},
        )
    if flows:
        return Step(
            "review_flow",
            TODO,
            "The review flow is paused.",
            f"/console/flows/{flows[0].id}",
        )
    return Step(
        "review_flow",
        TODO,
        "Pick repositories, a reviewer and a trigger.",
        REVIEW_SETUP,
    )


def _publication(
    db: Session, account_id: UUID, target: models.Flow | None = None
) -> Step:
    receipt, run = models.ReviewPublicationReceipt, models.FlowExecution
    flows = _review_flows(account_id).where(models.Flow.is_enabled.is_(True))
    if target:
        flows = flows.where(models.Flow.id == target.id)
    binding, payload = run.ci_review_binding, run.trigger_event_details["payload"]
    repository = func.lower(
        func.coalesce(
            binding["repository_slug"].astext,
            payload["repository"]["full_name"].astext,
            payload["project"]["path_with_namespace"].astext,
        )
    )
    number = func.coalesce(
        binding["pr_number"].astext,
        payload["pull_request"]["number"].astext,
        payload["number"].astext,
        payload["object_attributes"]["iid"].astext,
    )
    posted = db.execute(
        select(receipt.execution_id, receipt.repository, receipt.provider)
        .join(run, run.id == receipt.execution_id)
        .where(
            receipt.account_id == account_id,
            run.flow_id.in_(flows),
            or_(repository.is_(None), repository == receipt.repository),
            or_(number.is_(None), number == receipt.pull_request),
        )
        .order_by(receipt.created_at.desc())
        .limit(1)
    ).first()
    if posted:
        return Step(
            "posted",
            DONE,
            f"Review posted on {posted.repository}.",
            f"/console/flows/executions/{posted.execution_id}",
            {"provider": posted.provider},
        )
    succeeded = _count(
        db,
        select(func.count(run.id)).where(
            run.flow_id.in_(flows), run.status == "SUCCEEDED"
        ),
    )
    if succeeded:
        return Step(
            "posted",
            WAITING,
            "A run finished but no review was posted.",
            "/console/flows/executions",
            {"runs": succeeded},
        )
    return Step("posted", WAITING, "Happens by itself on the next pull request.")


# --------------------------------------------------------------------------
# See and govern the agents we already run
# --------------------------------------------------------------------------


def _discovery(db: Session, account_id: UUID) -> Step:
    device, expected = models.DiscoveryDevice, models.ExpectedDevice
    reporting = _count(
        db,
        select(func.count(device.id)).where(
            device.account_id == account_id, device.reported_at.is_not(None)
        ),
    )
    total = _count(
        db, select(func.count(expected.id)).where(expected.account_id == account_id)
    )
    covered = _count(
        db,
        select(func.count(expected.id)).where(
            expected.account_id == account_id, expected.last_reported_at.is_not(None)
        ),
    )
    facts = {"reporting": reporting, "expected": total, "covered": covered}
    if not reporting:
        return Step(
            "discover", TODO, "No device reports yet.", "/console/devices", facts
        )
    if total and covered < total:
        return Step(
            "discover",
            DONE,
            f"{covered} of {total} expected machines report.",
            "/console/devices",
            {**facts, "gaps": total - covered},
        )
    sentence = (
        f"{reporting} machines report. Expected machines unknown."
        if not total
        else f"All {total} expected machines report."
    )
    return Step("discover", DONE, sentence, "/console/devices", facts)


def _loaded(
    db: Session, account_id: UUID, target: models.DiscoveredExtension | None = None
) -> Step:
    loaded, seen = models.ExtensionLoadEvidence, models.DiscoveredExtension
    if target:
        loaded_count = _count(
            db,
            select(func.count(loaded.id)).where(
                loaded.account_id == account_id,
                loaded.agent_kind == target.agent_kind,
                loaded.extension_kind == target.extension_kind,
                loaded.extension_id == target.extension_id,
                loaded.version == target.version,
            ),
        )
        return Step(
            "loaded",
            DONE,
            "Installed. " + ("Load reported." if loaded_count else "No load reported."),
            "/console/agents/extensions",
            {"installed": 1, "loaded": loaded_count},
        )
    load_count = _count(
        db, select(func.count(loaded.id)).where(loaded.account_id == account_id)
    )
    installed = _count(
        db, select(func.count(seen.id)).where(seen.account_id == account_id)
    )
    facts = {"loaded": load_count, "installed": installed}
    if load_count or installed:
        return Step(
            "loaded",
            DONE,
            f"{installed} installed, {load_count} loaded.",
            "/console/agents/extensions",
            facts,
        )
    return Step("loaded", WAITING, "Waiting for the first report.", None, facts)


def _first_decision(
    db: Session, account_id: UUID, target: models.DiscoveredExtension | None = None
) -> Step:
    event, delivery = models.ExtensionDecisionEvent, models.ExtensionPolicyDelivery
    decisions = select(func.count(event.id)).where(event.account_id == account_id)
    if target:
        decisions = decisions.where(
            event.agent_kind == target.agent_kind,
            event.extension_kind == target.extension_kind,
            event.extension_id == target.extension_id,
            event.action.in_(("state_changed", "pin_added")),
            or_(
                event.content_scope == "any",
                event.content_hash == target.content_hash
                if target.content_hash
                else false(),
            ),
        )
    decided = _count(db, decisions)
    deliveries = {
        state: count
        for state, count in db.execute(
            select(delivery.state, func.count(delivery.id))
            .where(
                delivery.account_id == account_id,
                delivery.agent_kind == target.agent_kind if target else true(),
                delivery.workstation_fingerprint == target.workstation_fingerprint
                if target
                else true(),
            )
            .group_by(delivery.state)
        )
    }
    facts = {"decisions": decided, "delivery": deliveries}
    href = "/console/agents/extensions"
    if target:
        href += "/" + "/".join(
            quote(part, safe="")
            for part in (target.agent_kind, target.extension_kind, target.extension_id)
        )
    if decided:
        # A saved decision completes the rail; delivery is reported apart.
        return Step(
            "first_decision",
            DONE,
            "First decision saved."
            + (" Delivery pending." if deliveries.get("not_delivered") else ""),
            href,
            facts,
        )
    return Step(
        "first_decision",
        TODO,
        "Approve, deny or pin what was reported.",
        href if target else "/console/inbox?kind=discoveries",
        facts,
    )


# --------------------------------------------------------------------------
# Automate work with flows
# --------------------------------------------------------------------------


def _pick_flow(
    db: Session, account_id: UUID, target: models.Flow | None = None
) -> Step:
    flow, run = models.Flow, models.FlowExecution
    # With none chosen, a flow that already ran speaks for the account.
    worked = (
        select(run.id).where(run.flow_id == flow.id, run.status == "SUCCEEDED").exists()
    )
    row: Any = db.execute(
        select(flow.id, flow.trigger_event_source)
        .where(
            flow.account_id == account_id,
            flow.is_preset.is_(False),
            flow.is_enabled.is_(True),
            flow.retired_at.is_(None),
            flow.builtin_agent.is_(False),
            flow.id == target.id if target else true(),
        )
        .order_by(worked.desc(), flow.created_at, flow.id)
        .limit(1)
    ).first()
    if row:
        return Step(
            "flow",
            DONE,
            "A flow is saved with its trigger.",
            f"/console/flows/{row.id}",
            {"flow_id": str(row.id), "source": row.trigger_event_source},
        )
    if target:
        return Step(
            "flow", TODO, "The selected flow is paused.", f"/console/flows/{target.id}"
        )
    return Step(
        "flow", TODO, "A trigger, an agent and a place to run.", "/console/flows/new"
    )


def _bindings(db: Session, account_id: UUID, picked: Step) -> Step:
    if picked.state != DONE:
        return Step("bindings", WAITING, "Choose an enabled flow first.")
    source = picked.facts.get("source")
    try:
        tracker_id = UUID(str(source))
    except ValueError:
        return Step("bindings", DONE, "Nothing else is required.")
    tracker = models.Tracker
    alive = _count(
        db,
        select(func.count(tracker.id)).where(
            tracker.id == tracker_id,
            tracker.is_active.is_(True),
            tracker.is_valid.is_(True),
            tracker.account_id == account_id,
            tracker.is_deleted.is_(False),
        ),
    )
    if alive:
        return Step("bindings", DONE, "Its tracker is connected.", "/console/trackers")
    return Step(
        "bindings", TODO, "Connect the tracker this flow needs.", "/console/trackers"
    )


def _first_run(db: Session, account_id: UUID, picked: Step) -> Step:
    run, flow = models.FlowExecution, models.Flow
    if picked.state != DONE:
        return Step("first_run", WAITING, "Waiting for an enabled flow.")
    own = select(flow.id).where(
        flow.account_id == account_id, flow.id == UUID(picked.facts["flow_id"])
    )
    latest: Any = db.execute(
        select(run.id, run.status)
        .where(run.flow_id.in_(own), run.status.in_(("SUCCEEDED", *FAILED_RUNS)))
        .order_by(run.start_time.desc())
        .limit(1)
    ).first()
    succeeded = db.scalar(
        select(run.id)
        .where(run.flow_id.in_(own), run.status == "SUCCEEDED")
        .order_by(run.start_time.desc())
        .limit(1)
    )
    if succeeded:
        return Step(
            "first_run",
            DONE,
            "First run succeeded.",
            f"/console/flows/executions/{succeeded}",
        )
    if latest:
        return Step(
            "first_run",
            NEEDS_YOU,
            "The last run failed.",
            f"/console/flows/executions/{latest.id}",
        )
    return Step("first_run", WAITING, "Waiting for the next event.")


# --------------------------------------------------------------------------
# Roll out to a team
# --------------------------------------------------------------------------


def _team(db: Session, account_id: UUID) -> Step:
    """Done at two active members with no invitation still pending."""
    user, invite = models.User, models.UserInvitation
    members = _count(
        db,
        select(func.count(user.id)).where(
            user.account_id == account_id, user.is_active.is_(True)
        ),
    )
    pending = _count(
        db,
        select(func.count(invite.id)).where(
            invite.account_id == account_id,
            invite.status == "pending",
            invite.expires_at > datetime.now(UTC),
        ),
    )
    sso = bool(
        db.scalar(
            select(models.AccountSsoConnection.id)
            .where(
                models.AccountSsoConnection.account_id == account_id,
                models.AccountSsoConnection.enabled.is_(True),
            )
            .limit(1)
        )
    )
    facts = {"members": members, "pending_invites": pending, "sso": sso}
    signed = " Single sign-on is on." if sso else ""
    people = f"{members} {'member' if members == 1 else 'members'}."
    if pending:
        invites = "invitation" if pending == 1 else "invitations"
        return Step(
            "team",
            WAITING,
            f"{people} {pending} {invites} pending.{signed}",
            "/console/people/invitations",
            facts,
        )
    if members >= 2:
        return Step("team", DONE, f"{people}{signed}", "/console/people", facts)
    return Step(
        "team",
        TODO,
        f"Single sign-on or invites, and a role for each person.{signed}",
        "/console/people",
        facts,
    )


def _agents(db: Session, account_id: UUID) -> Step:
    """Machines that report, plus how many active members have an agent."""
    step = _agent_devices(db, account_id)
    member, agent = models.User, models.ManagedAgent
    members = _count(
        db,
        select(func.count(member.id)).where(
            member.account_id == account_id, member.is_active.is_(True)
        ),
    )
    covered = _count(
        db,
        select(func.count(func.distinct(agent.owner_user_id)))
        .join(member, member.id == agent.owner_user_id)
        .where(
            agent.account_id == account_id,
            agent.lifecycle_state == "active",
            member.account_id == account_id,
            member.is_active.is_(True),
        ),
    )
    step.facts.update(members=members, people_covered=covered)
    step.evidence = f"{step.evidence} {covered} of {members} people have an agent."
    return step


def _agent_devices(db: Session, account_id: UUID) -> Step:
    found = _discovery(db, account_id)
    agents = _count(
        db,
        select(func.count(models.ManagedAgent.id)).where(
            models.ManagedAgent.account_id == account_id
        ),
    )
    facts = {**found.facts, "agents": agents}
    if found.state == DONE and not facts.get("gaps"):
        return Step("agents", DONE, found.evidence, "/console/devices", facts)
    if found.state == DONE:
        return Step(
            "agents",
            WAITING,
            f"{facts['gaps']} expected machines have not reported.",
            "/console/devices",
            facts,
        )
    if agents:
        return Step(
            "agents",
            WAITING,
            f"{agents} agents. No device reports yet.",
            "/console/agents",
            facts,
        )
    return Step(
        "agents",
        TODO,
        "A Claude organization or the CLI on each machine.",
        "/console/agents",
        facts,
    )


def _report_flows(account_id: UUID) -> Any:
    flow = models.Flow
    return select(flow.id).where(
        flow.account_id == account_id,
        flow.agent_config["report_kind"].as_string() == "delivery_report",
    )


def _presets(db: Session, account_id: UUID) -> Step:
    """Flows saved from presets, other than the review and the report flow."""
    flow = models.Flow
    rows: Any = db.execute(
        select(flow.is_enabled, func.count(flow.id))
        .where(
            flow.account_id == account_id,
            flow.is_preset.is_(False),
            flow.builtin_agent.is_(False),
            flow.retired_at.is_(None),
            flow.source_preset_id.is_not(None),
            flow.id.not_in(_review_flows(account_id)),
            flow.id.not_in(_report_flows(account_id)),
        )
        .group_by(flow.is_enabled)
    ).all()
    counts = {bool(enabled): int(n) for enabled, n in rows}
    saved = sum(counts.values())
    facts = {"saved": saved, "paused": counts.get(False, 0)}
    if saved and not counts.get(False):
        return Step(
            "presets", DONE, f"{saved} flows from presets.", "/console/flows", facts
        )
    if saved:
        return Step(
            "presets",
            WAITING,
            f"{counts[False]} of {saved} preset flows are paused.",
            "/console/flows",
            facts,
        )
    return Step("presets", TODO, "Choose what you need.", "/console/flows", facts)


def _controls(db: Session, account_id: UUID, can: Can) -> Step:
    """Check each control only to the extent that the editor may inspect it."""
    rule, budget = models.ToolAccessRule, models.BudgetPolicy
    policy = models.ExtensionEnforcementPolicy
    have = {
        "rule": bool(
            db.scalar(
                select(rule.id)
                .where(rule.account_id == account_id, rule.is_enabled.is_(True))
                .limit(1)
            )
        )
    }
    if can("view_cost") or can("manage_budgets"):
        have["budget"] = bool(
            db.scalar(
                select(budget.id)
                .where(
                    budget.account_id == account_id,
                    budget.subject_type == "account",
                    or_(
                        budget.hard_limit_usd.is_not(None),
                        budget.soft_limit_usd.is_not(None),
                    ),
                )
                .limit(1)
            )
        )
    if can("view_agents"):
        # A recorded decision and a saved runtime enforcement check are
        # independent evidence. Neither implies delivery to every device.
        have["check"] = any(
            db.scalar(
                select(model.id)
                .where(
                    model.account_id == account_id,
                    model.approval_state.in_(("approved", "unapproved")),
                )
                .limit(1)
            )
            is not None
            for model in (models.AgentApproval, models.ExtensionApproval)
        )
        if not have["check"] and can("manage_agents"):
            have["check"] = bool(
                db.scalar(
                    select(policy.id)
                    .where(
                        policy.account_id == account_id,
                        policy.options["deny_unapproved_at_runtime"]
                        .as_boolean()
                        .is_(True),
                    )
                    .limit(1)
                )
            )
    placed = sum(have.values())
    facts = {"controls": have}
    if len(have) != 3:
        return Step(
            "controls",
            UNKNOWN,
            "Some controls need another person to check.",
            facts=facts,
        )
    if placed == 3:
        return Step("controls", DONE, "3 of 3 in place.", "/console/rules", facts)
    return Step(
        "controls",
        TODO if not placed else WAITING,
        f"{placed} of 3 in place.",
        "/console/rules",
        facts,
    )


def _reports(db: Session, account_id: UUID) -> Step:
    """Scheduled by either kind of schedule; the latest report decides.

    Report flows are filtered in SQL, so an account with hundreds of
    scheduled flows loads none of the others.
    """
    from preloop.models.crud import delivery_schedule

    run = models.FlowExecution
    schedule = models.DeliverySchedule
    own: Any = delivery_schedule.flow_schedule(db, account_id)
    shared = db.scalar(
        select(schedule.settings).where(schedule.account_id == account_id).limit(1)
    )
    zone = None
    if own is not None and isinstance(own.schedule_config, dict):
        zone = own.schedule_config.get("timezone")
    elif isinstance(shared, dict):
        zone = shared.get("timezone")
    facts: dict[str, Any] = {"timezone": zone, "cost_per_pull_request": None}
    if own is None and shared is None:
        tracker = models.Tracker
        connected = db.scalar(
            select(tracker.id)
            .where(
                tracker.account_id == account_id,
                tracker.is_deleted.is_(False),
                tracker.is_active.is_(True),
                tracker.is_valid.is_(True),
            )
            .limit(1)
        )
        if connected is None:
            return Step(
                "reports",
                TODO,
                "Needs a connected tracker first.",
                "/console/trackers",
                facts,
            )
        return Step(
            "reports",
            TODO,
            "Not scheduled.",
            "/console/reports/delivery",
            facts,
        )
    latest = (
        delivery_schedule.report_query(db, account_id, {})
        .with_entities(run.id, run.status, run.result)
        .order_by(run.start_time.desc().nulls_last(), run.id.desc())
        .limit(1)
        .first()
    )
    if latest is None:
        return Step(
            "reports",
            WAITING,
            "Schedule saved. No report yet.",
            "/console/reports/delivery",
            facts,
        )
    href = f"/console/reports/delivery/{latest.id}"
    # A failed run may still store a result that says what went wrong.
    if (
        not isinstance(latest.result, dict)
        or latest.status in delivery_schedule.FAILED
        or latest.result.get("status") == "error"
    ):
        return Step("reports", NEEDS_YOU, "The last report failed.", href, facts)
    failing = delivery_schedule.failing_schedule(db, account_id)
    if failing is not None:
        # A report made by hand does not repair the schedule.
        return Step(
            "reports",
            NEEDS_YOU,
            "The scheduled reports are failing.",
            f"/console/reports/delivery/{failing}",
            facts,
        )
    return Step("reports", DONE, "Weekly report posted.", href, facts)


RAILS: dict[str, list[tuple[str, str | None]]] = {
    "approve": [
        ("server", "view_tools"),
        ("rule", "view_policies"),
        ("connect", "view_agents"),
        ("decision", "view_approvals"),
    ],
    "review": [
        ("tracker", "view_trackers"),
        ("review_flow", "view_flows"),
        ("posted", "view_flows"),
    ],
    "govern": [
        ("discover", "view_agents"),
        ("loaded", "view_agents"),
        ("first_decision", "view_agents"),
    ],
    "automate": [
        ("flow", "view_flows"),
        ("bindings", "view_flows"),
        ("first_run", "view_flows"),
    ],
}
TEAM_STEPS: list[tuple[str, str | None]] = [
    ("team", "view_users"),
    ("agents", "view_agents"),
    ("review", "view_flows"),
    ("presets", "view_flows"),
    ("controls", "view_policies"),
    ("reports", "view_flows"),
]
READS: dict[str, Callable[..., Step]] = {
    "server": _server,
    "rule": _rule,
    "connect": _connection,
    "decision": _decision,
    "tracker": _tracker,
    "review_flow": _review_flow,
    "posted": _publication,
    "discover": _discovery,
    "loaded": _loaded,
    "first_decision": _first_decision,
    "flow": _pick_flow,
    "first_run": _first_run,
    "team": _team,
    "agents": _agents,
    "presets": _presets,
    "controls": _controls,
    "reports": _reports,
}


def rail(
    db: Session,
    account_id: UUID,
    outcome: str,
    can: Can,
    target: Any = None,
    user_id: UUID | None = None,
) -> list[Step]:
    """Derive the ordered steps of one single-outcome rail.

    Args:
        db: Active session.
        account_id: The account.
        outcome: ``approve``, ``review``, ``govern`` or ``automate``.
        can: Whether the caller holds a permission.
        target: The currently authorized resource, if selected.
        user_id: Membership whose connection must match.

    Returns:
        The rail's steps in order.
    """
    steps: list[Step] = []
    for key, permission in RAILS[outcome]:
        read: Callable[[], Step]
        if key == "bindings":
            read = partial(_bindings, db, account_id, steps[0])
        elif key == "first_run":
            read = partial(_first_run, db, account_id, steps[0])
        elif key == "connect":
            read = partial(_connection, db, account_id, user_id)
        elif key == "decision":
            read = partial(_decision, db, account_id, target, user_id)
        elif key == "discover":
            read = partial(_discovery, db, account_id)
        else:
            read = partial(READS[key], db, account_id, target)
        steps.append(_checked(db, key, permission, can, read))
    return steps


def unchosen_rail(
    db: Session, account_id: UUID, outcome: str, can: Can, label: str
) -> list[Step]:
    """Count what the account already has while no resource is chosen.

    An account with several servers, rules and decisions has done these steps,
    whichever server the plan will follow. A done step names no resource and
    links to none: nobody chose one, and the caller may not see it.

    Args:
        db: Active session.
        account_id: The account.
        outcome: ``approve``, ``review``, ``govern`` or ``automate``.
        can: Whether the caller holds a permission.
        label: What there is to choose, for example ``Server``.

    Returns:
        The rail's steps. One that is not done anywhere waits for the choice.
    """
    return [
        Step(
            step.key,
            DONE,
            "A review was posted." if step.key == "posted" else step.evidence,
        )
        if step.state == DONE
        else step
        if step.state == UNKNOWN
        else Step(
            step.key,
            WAITING,
            f"Choose a {label.lower()} to check progress.",
            facts={"reason": "choose"},
        )
        for step in rail(db, account_id, outcome, can)
    ]


# A plan without the team choice counts only the step each chosen outcome
# maps to; the other rows stay visible as optional.
OUTCOME_STEPS: dict[str, str] = {
    "govern": "agents",
    "review": "review",
    "automate": "presets",
    "approve": "controls",
}
RAIL_PRIORITY = (NEEDS_YOU, TODO, WAITING, UNKNOWN)


def rail_state(steps: list[Step]) -> tuple[str, str | None]:
    """Collapse one outcome's rail into a single state for its plan row.

    Args:
        steps: The rail's derived steps, in order.

    Returns:
        ``(state, next_key)``: done when every step is done, otherwise the
        state of the first step in priority order and that step's key.
    """
    if steps and all(step.state == DONE for step in steps):
        return DONE, None
    for state in RAIL_PRIORITY:
        for step in steps:
            if step.state == state:
                return state, step.key
    return UNKNOWN, None


def team_plan(
    db: Session,
    account_id: UUID,
    can: Can,
    review: models.Flow | None = None,
    review_missing: bool = False,
    keys: set[str] | None = None,
) -> list[Step]:
    """Derive the ordered steps of the team rollout plan.

    Args:
        db: Active session.
        account_id: The account.
        can: Whether the caller holds a permission.
        review: Selected review flow, when readable.
        review_missing: Whether a previous target can no longer be read.
        keys: Derive only these steps (for example the caller's own);
            ``None`` derives all six.

    Returns:
        The requested steps in plan order.
    """
    steps = []
    for key, permission in TEAM_STEPS:
        if keys is not None and key not in keys:
            continue
        if key == "review" and review_missing:
            steps.append(
                Step(
                    key,
                    UNKNOWN,
                    "The selected review is unavailable.",
                    facts={"reason": "unavailable"},
                )
            )
            continue
        if key == "review":
            posted = _checked(
                db,
                "review",
                permission,
                can,
                lambda: _publication(db, account_id, review),
            )
            posted.key = "review"
            if posted.state == WAITING and posted.facts.get("runs") is None:
                flow = _checked(
                    db,
                    "review",
                    permission,
                    can,
                    lambda: _review_flow(db, account_id, review),
                )
                if flow.state == UNKNOWN:
                    posted = flow
                elif flow.state != DONE:
                    # A paused review flow keeps its own sentence and link;
                    # the generic need is only for an account with none.
                    paused = flow.href not in (None, REVIEW_SETUP)
                    posted = Step(
                        "review",
                        TODO,
                        flow.evidence
                        if paused
                        else "A tracker and a reviewer. Connect chat only if needed.",
                        flow.href if paused else REVIEW_SETUP,
                    )
                else:
                    posted.evidence = "On · Waiting for a pull request."
            steps.append(posted)
            continue
        read = READS[key]
        check = (
            partial(read, db, account_id, can)
            if key == "controls"
            else partial(read, db, account_id)
        )
        steps.append(_checked(db, key, permission, can, check))
    return steps


def caller_can(db: Session, user: models.User) -> Can:
    """Resolve one member's read permissions, as the plan endpoint does.

    For readers outside the API layer (the Inbox). The membership must hold
    the permission and the account authorizer must allow it; the people
    permissions also need the people features.

    Args:
        db: Active session.
        user: The member.

    Returns:
        A cached permission check.
    """
    from functools import cache

    from preloop.plugins.base import get_plugin_manager
    from preloop.utils.permissions import user_holds_permission

    context = account_hooks.AuthorizationContext(
        db=db, user=user, account_id=user.account_id
    )
    features = get_plugin_manager().get_enabled_features()["features"]
    people = any(
        features.get(k) is True for k in ("user_management", "team_management")
    )

    @cache
    def allowed(permission: str) -> bool:
        if permission in {"invite_users", "view_users"} and not people:
            return False
        return (
            user_holds_permission(db, user, permission)
            and account_hooks.authorize(context, permission).allowed
        )

    return allowed


def plan_step(
    db: Session,
    user: models.User,
    key: str,
    outcomes: dict[str, dict[str, str]],
    can: Can | None = None,
) -> Step:
    """Derive one team step for this member, with their own permissions.

    The Inbox uses this for the steps a member owns, at most six, each in
    its own savepoint. In a plan without the team choice the step of a
    chosen outcome takes that outcome's rail, against its saved target.

    Args:
        db: Active session.
        user: The member reading.
        key: The step.
        outcomes: Chosen outcomes and their saved targets.
        can: Resolved permissions; resolved here when omitted.

    Returns:
        The derived step.
    """
    from preloop.models.crud import console_targets

    check = can or caller_can(db, user)
    mapped = {OUTCOME_STEPS[c]: c for c in outcomes if c in OUTCOME_STEPS}
    if "team" not in outcomes and key in mapped:
        choice = mapped[key]
        refs = outcomes.get(choice) or {}
        target = (
            console_targets.lookup(db, user, choice, refs)
            if refs and check(console_targets.TARGETS[choice][2])
            else None
        )
        steps = rail(db, user.account_id, choice, check, target, user.id)
        state, _ = rail_state(steps)
        verified = sum(1 for s in steps if s.state == DONE)
        return Step(key, state, f"{verified} of {len(steps)} steps complete.")
    review_refs = outcomes.get("review") or {}
    review = (
        console_targets.lookup(db, user, "review", review_refs)
        if review_refs and check("view_flows")
        else None
    )
    return team_plan(
        db,
        user.account_id,
        check,
        review,
        bool(review_refs) and review is None,
        {key},
    )[0]


def visible_servers(db: Session, user: models.User, ids: set[UUID]) -> set[UUID]:
    """Apply the same member visibility rule as upstream sign-in."""
    if not ids:
        return set()
    server = models.MCPServer
    rows = db.scalars(
        select(server)
        .options(lazyload("*"), load_only(server.id, server.account_id, server.name))
        .where(
            server.account_id == user.account_id,
            server.id.in_(ids),
            server.status != "disabled",
        )
    ).all()
    return {
        row.id
        for row in account_hooks.filter_viewable(
            db, user, account_hooks.VISIBLE_MCP_SERVER, rows
        )
    }


def personal_plan(
    db: Session, user: models.User, surface: tool_sets.ToolSurface | None, offset: int
) -> dict[str, Any]:
    """Derive an invited member's own steps without other members' data.

    The first step is the member's own tools-only connection. Then one
    sign-in per provider that needs a personal connection and that their
    tool set covers. Only the caller's own connections are read.

    Args:
        db: Active session.
        user: The member.
        surface: Combined direct and team tool assignments.
        offset: First provider in the requested page.

    Returns:
        The connection, a page of sign-ins and progress over all providers.
    """
    connected = _connected(db, user.account_id, user.id)
    steps = [
        Step(
            "connect",
            DONE if connected else TODO,
            "Connected." if connected else "Tools only.",
            "/console/agents/connections",
        )
    ]
    server, connection = models.MCPServer, models.UpstreamConnection
    query = select(server.id, server.name, server.auth_type).where(
        server.account_id == user.account_id,
        server.connection_mode == "per_member",
        visible_sql(server, user),
        server.status != "disabled",
    )
    if surface:
        # A server outside any one assignment cannot require a sign-in.
        tool = models.MCPTool
        candidates = db.execute(
            select(tool.mcp_server_id, tool.name).where(
                tool.mcp_server_id.in_(query.with_only_columns(server.id))
            )
        )
        allowed = {sid for sid, name in candidates if surface.allows(sid, name)}
        query = query.where(server.id.in_(allowed))
    if account_hooks.get_authorizer() is not None:
        ids = set(db.scalars(query.with_only_columns(server.id)))
        query = query.where(server.id.in_(visible_servers(db, user, ids)))
    mine = select(connection.server_id).where(
        connection.user_id == user.id,
        connection.state == "connected",
    )
    total = _count(db, select(func.count()).select_from(query.subquery()))
    signed = _count(
        db,
        select(func.count()).select_from(query.where(server.id.in_(mine)).subquery()),
    )
    providers = db.execute(
        query.add_columns(server.id.in_(mine).label("connected"))
        .order_by(server.name, server.id)
        .offset(offset)
        .limit(50)
    ).all()
    states = upstream_connections.member_states(db, user, [row.id for row in providers])
    for row in providers:
        personal = states.get(row.id)
        steps.append(
            Step(
                f"sign_in:{row.id}",
                DONE if row.connected else TODO,
                "Calls use your own sign-in.",
                f"/console/tools?connect={row.id}",
                {
                    "provider": row.name,
                    "server_id": str(row.id),
                    "auth_type": row.auth_type,
                    "member_connection_state": personal.state if personal else None,
                    "member_sign_in_error": personal.sign_in_error
                    if personal
                    else None,
                },
            )
        )
    return {
        "steps": [step.to_dict() for step in steps],
        "progress": {
            "total": total + 1,
            "verified": signed + int(bool(connected)),
            "skipped": 0,
        },
        "provider_offset": offset,
    }


def personal_call(db: Session, user: models.User) -> dict[str, str] | None:
    """Link only a governed call by this member's own app or agent key."""
    token, request = models.OAuthMCPAccessToken, models.ApprovalRequest
    row = db.execute(
        select(
            request.id,
            request.status,
            crud_approval_request.did_not_run().label("did_not_run"),
            crud_approval_request.awaiting_poll().label("awaiting_poll"),
        )
        .where(
            request.account_id == user.account_id,
            or_(
                request.requester_session_digest.in_(
                    _sign_ins(user.account_id, user.id, token.token_hash)
                ),
                request.api_key_id.in_(_agent_keys(user.account_id, user.id)),
            ),
            request.tool_configuration_id.is_not(None),
            request.status.in_(("pending", *DECIDED)),
        )
        .order_by(request.requested_at, request.id)
        .limit(1)
    ).first()
    if not row:
        return None
    status = {"pending": "Held", "approved": "Approved", "declined": "Refused"}[
        row.status
    ]
    if row.did_not_run:
        status = "Approved, did not run"
    elif row.awaiting_poll and row.status == "approved":
        status = "Approved, not run yet"
    return {"href": f"/console/approval/{row.id}", "status": status}


def progress(steps: list[Step]) -> dict[str, int]:
    """Count verified, skipped and total steps.

    Args:
        steps: Derived steps (skips already applied).

    Returns:
        ``{"verified", "skipped", "total"}``.
    """
    return {
        "verified": sum(1 for step in steps if step.state == DONE),
        "skipped": sum(1 for step in steps if step.state == "skipped"),
        "total": len(steps),
    }

"""Derive every plan step from live account evidence on each read.

Nothing here writes. A step is ``done`` only when evidence proves it,
``needs_you`` when a decision waits, ``waiting`` when the next proof comes
by itself, ``todo`` when nothing started, and ``unknown`` ("Cannot tell
yet") when the evidence could not be read or the caller may not read it.
Unknown is never done.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from functools import partial
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models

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
        or_(
            flow.review_grant.is_not(None),
            flow.trigger_event_types.overlap(list(PULL_EVENTS)),
        ),
    )


# --------------------------------------------------------------------------
# Approve risky tool calls
# --------------------------------------------------------------------------


def _server(db: Session, account_id: UUID) -> Step:
    server, tool = models.MCPServer, models.MCPTool
    servers = _count(
        db, select(func.count(server.id)).where(server.account_id == account_id)
    )
    if not servers:
        return Step(
            "server", TODO, "An MCP server you can sign in to.", "/console/tools"
        )
    tools = _count(
        db,
        select(func.count(tool.id))
        .join(server, server.id == tool.mcp_server_id)
        .where(server.account_id == account_id, server.last_scan_at.is_not(None)),
    )
    if tools:
        return Step(
            "server",
            DONE,
            f"{tools} tools from a successful scan.",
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


def _rule(db: Session, account_id: UUID) -> Step:
    rule = models.ToolAccessRule
    holds = _count(
        db,
        select(func.count(rule.id)).where(
            rule.account_id == account_id,
            rule.is_enabled.is_(True),
            rule.action == "require_approval",
        ),
    )
    if holds:
        return Step(
            "rule",
            DONE,
            "A rule holds matching calls for approval.",
            "/console/rules",
            {"rules": holds},
        )
    return Step("rule", TODO, "Choose what to hold for approval.", "/console/rules")


def _connection(db: Session, account_id: UUID) -> Step:
    token = models.OAuthMCPAccessToken
    now = int(datetime.now(UTC).timestamp())
    active = _count(
        db,
        select(func.count(token.id)).where(
            token.account_id == account_id,
            token.is_revoked.is_(False),
            or_(token.expires_at.is_(None), token.expires_at > now),
        ),
    )
    if active:
        return Step(
            "connect",
            DONE,
            "An agent is connected with tools only.",
            "/console/agents",
            {"connections": active},
        )
    return Step("connect", TODO, "Tools only. No model traffic.", "/console/agents")


def _decision(db: Session, account_id: UUID) -> Step:
    request = models.ApprovalRequest
    base = select(func.count(request.id)).where(
        request.account_id == account_id,
        request.tool_configuration_id.is_not(None),
    )
    decided = _count(
        db,
        base.where(request.status.in_(DECIDED), request.decided_by_ai.is_(False)),
    )
    if decided:
        latest = db.scalar(
            select(request.id)
            .where(
                request.account_id == account_id,
                request.tool_configuration_id.is_not(None),
                request.status.in_(DECIDED),
                request.decided_by_ai.is_(False),
            )
            .order_by(request.resolved_at.desc().nulls_last())
            .limit(1)
        )
        return Step(
            "decision",
            DONE,
            "First decision recorded.",
            f"/console/approval/{latest}",
            {"decided": decided},
        )
    pending = _count(db, base.where(request.status == "pending"))
    if pending:
        return Step(
            "decision",
            NEEDS_YOU,
            "A held call is waiting in Needs you.",
            "/console/inbox/approvals",
            {"pending": pending},
        )
    return Step("decision", WAITING, "Waiting for a matching call.")


# --------------------------------------------------------------------------
# Review every pull request
# --------------------------------------------------------------------------


def _tracker(db: Session, account_id: UUID) -> Step:
    tracker = models.Tracker
    rows: Any = db.execute(
        select(tracker.tracker_type, tracker.is_valid).where(
            tracker.account_id == account_id,
            tracker.is_deleted.is_(False),
            tracker.is_active.is_(True),
            tracker.tracker_type.in_(REVIEW_TRACKERS),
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
        "/console/trackers",
    )


def _review_flow(db: Session, account_id: UUID) -> Step:
    flow = models.Flow
    flows: Any = db.execute(
        select(flow.id, flow.is_enabled).where(flow.id.in_(_review_flows(account_id)))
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
        "/console/flows",
    )


def _publication(db: Session, account_id: UUID) -> Step:
    receipt, run = models.ReviewPublicationReceipt, models.FlowExecution
    posted = db.execute(
        select(receipt.execution_id, receipt.repository, receipt.provider)
        .where(receipt.account_id == account_id)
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
            run.flow_id.in_(_review_flows(account_id)), run.status == "SUCCEEDED"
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


def _loaded(db: Session, account_id: UUID) -> Step:
    loaded, seen = models.ExtensionLoadEvidence, models.DiscoveredExtension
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


def _first_decision(db: Session, account_id: UUID) -> Step:
    event, delivery = models.ExtensionDecisionEvent, models.ExtensionPolicyDelivery
    decided = _count(
        db, select(func.count(event.id)).where(event.account_id == account_id)
    )
    deliveries = {
        state: count
        for state, count in db.execute(
            select(delivery.state, func.count(delivery.id))
            .where(delivery.account_id == account_id)
            .group_by(delivery.state)
        )
    }
    facts = {"decisions": decided, "delivery": deliveries}
    if decided:
        # A saved decision completes the rail; delivery is reported apart.
        return Step(
            "first_decision",
            DONE,
            "First decision saved.",
            "/console/agents/extensions",
            facts,
        )
    return Step(
        "first_decision",
        TODO,
        "Approve, deny or pin what was reported.",
        "/console/inbox?kind=discoveries",
        facts,
    )


# --------------------------------------------------------------------------
# Automate work with flows
# --------------------------------------------------------------------------


def _pick_flow(db: Session, account_id: UUID) -> Step:
    flow = models.Flow
    row: Any = db.execute(
        select(flow.id, flow.trigger_event_source)
        .where(
            flow.account_id == account_id,
            flow.is_preset.is_(False),
            flow.is_enabled.is_(True),
        )
        .order_by(flow.created_at)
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
    return Step(
        "flow", TODO, "A trigger, an agent and a place to run.", "/console/flows"
    )


def _bindings(db: Session, account_id: UUID, picked: Step) -> Step:
    if picked.state != DONE:
        return Step("bindings", TODO, "Connect what the flow asks for.")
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
            tracker.account_id == account_id,
            tracker.is_deleted.is_(False),
        ),
    )
    if alive:
        return Step("bindings", DONE, "Its tracker is connected.", "/console/trackers")
    return Step(
        "bindings", TODO, "Connect the tracker this flow needs.", "/console/trackers"
    )


def _first_run(db: Session, account_id: UUID) -> Step:
    run, flow = models.FlowExecution, models.Flow
    own = select(flow.id).where(
        flow.account_id == account_id, flow.is_preset.is_(False)
    )
    latest = db.execute(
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
    facts = {"members": members, "pending_invites": pending}
    if members >= 2:
        return Step("team", DONE, f"{members} members.", "/console/people", facts)
    if pending:
        return Step(
            "team",
            WAITING,
            f"{pending} invitations pending.",
            "/console/people/invitations",
            facts,
        )
    return Step(
        "team",
        TODO,
        "Single sign-on or invites, and a role for each person.",
        "/console/people",
        facts,
    )


def _agents(db: Session, account_id: UUID) -> Step:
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


def _presets(db: Session, account_id: UUID) -> Step:
    flow = models.Flow
    rows: Any = db.execute(
        select(flow.is_enabled, func.count(flow.id))
        .where(
            flow.account_id == account_id,
            flow.is_preset.is_(False),
            flow.source_preset_id.is_not(None),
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


def _controls(db: Session, account_id: UUID) -> Step:
    rule, budget = models.ToolAccessRule, models.BudgetPolicy
    agent_check, extension_check = models.AgentApproval, models.ExtensionApproval
    rules = _count(
        db,
        select(func.count(rule.id)).where(
            rule.account_id == account_id, rule.is_enabled.is_(True)
        ),
    )
    budgets = _count(
        db, select(func.count(budget.id)).where(budget.account_id == account_id)
    )
    checks = _count(
        db,
        select(func.count(agent_check.id)).where(
            agent_check.account_id == account_id,
            agent_check.approval_state.in_(("approved", "unapproved")),
        ),
    ) + _count(
        db,
        select(func.count(extension_check.id)).where(
            extension_check.account_id == account_id,
            extension_check.approval_state.in_(("approved", "unapproved")),
        ),
    )
    have = {"rule": rules > 0, "budget": budgets > 0, "check": checks > 0}
    placed = sum(have.values())
    facts = {"controls": have}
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
    flow, run = models.Flow, models.FlowExecution
    candidates: Any = db.execute(
        select(flow.id, flow.is_enabled, flow.schedule_config, flow.agent_config)
        .where(flow.account_id == account_id, flow.is_preset.is_(False))
        .where(flow.trigger_event_source == "schedule")
    ).all()
    reports = [
        row
        for row in candidates
        if isinstance(row.agent_config, dict)
        and row.agent_config.get("report_kind") == "delivery_report"
    ]
    scheduled = [row for row in reports if row.is_enabled and row.schedule_config]
    if not scheduled:
        return Step("reports", TODO, "Not scheduled.", "/console/reports")
    latest = db.scalar(
        select(run.id)
        .where(
            run.flow_id.in_([row.id for row in scheduled]),
            func.jsonb_typeof(run.result) == "object",
        )
        .order_by(run.start_time.desc())
        .limit(1)
    )
    zone = (scheduled[0].schedule_config or {}).get("timezone")
    if latest:
        return Step(
            "reports",
            DONE,
            "Weekly report posted.",
            f"/console/reports/delivery/{latest}",
            {"timezone": zone},
        )
    return Step(
        "reports",
        WAITING,
        "Schedule saved. No report yet.",
        "/console/reports",
        {"timezone": zone},
    )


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
READS: dict[str, Callable[[Session, UUID], Step]] = {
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


def rail(db: Session, account_id: UUID, outcome: str, can: Can) -> list[Step]:
    """Derive the ordered steps of one single-outcome rail.

    Args:
        db: Active session.
        account_id: The account.
        outcome: ``approve``, ``review``, ``govern`` or ``automate``.
        can: Whether the caller holds a permission.

    Returns:
        The rail's steps in order.
    """
    steps: list[Step] = []
    for key, permission in RAILS[outcome]:
        if key == "bindings":
            picked = steps[-1]
            steps.append(
                _checked(
                    db,
                    key,
                    permission,
                    can,
                    partial(_bindings, db, account_id, picked),
                )
            )
            continue
        read = READS[key]
        steps.append(_checked(db, key, permission, can, partial(read, db, account_id)))
    return steps


def team_plan(db: Session, account_id: UUID, can: Can) -> list[Step]:
    """Derive the six ordered steps of the team rollout plan.

    Args:
        db: Active session.
        account_id: The account.
        can: Whether the caller holds a permission.

    Returns:
        Six steps in plan order.
    """
    steps = []
    for key, permission in TEAM_STEPS:
        if key == "review":
            posted = _checked(
                db, "review", permission, can, lambda: _publication(db, account_id)
            )
            posted.key = "review"
            if posted.state == WAITING and posted.facts.get("runs") is None:
                flow = _checked(
                    db, "review", permission, can, lambda: _review_flow(db, account_id)
                )
                if flow.state != DONE:
                    posted = Step(
                        "review",
                        TODO,
                        "A tracker and a reviewer. Connect chat only if needed.",
                        "/console/flows",
                    )
                else:
                    posted.evidence = "On · Waiting for a pull request."
            steps.append(posted)
            continue
        read = READS[key]
        steps.append(_checked(db, key, permission, can, partial(read, db, account_id)))
    return steps


def personal_plan(db: Session, user: models.User) -> list[Step]:
    """Derive an invited member's own steps without other members' data.

    The first step is the member's own tools-only connection. Then one
    sign-in per provider that needs a personal connection and that their
    tool set covers. Only the caller's own connections are read.

    Args:
        db: Active session.
        user: The member.

    Returns:
        The member's steps in order.
    """
    token = models.OAuthMCPAccessToken
    now = int(datetime.now(UTC).timestamp())
    connected = _count(
        db,
        select(func.count(token.id)).where(
            token.account_id == user.account_id,
            token.user_id == user.id,
            token.is_revoked.is_(False),
            or_(token.expires_at.is_(None), token.expires_at > now),
        ),
    )
    steps = [
        Step(
            "connect",
            DONE if connected else TODO,
            "Connected with tools only." if connected else "Tools only.",
            "/console/agents",
        )
    ]
    server, member = models.MCPServer, models.ToolSetMember
    query = select(server.id, server.name).where(
        server.account_id == user.account_id,
        server.connection_mode == "per_member",
        server.status != "disabled",
    )
    if user.tool_set_id is not None:
        query = query.where(
            server.id.in_(
                select(member.mcp_server_id).where(
                    member.tool_set_id == user.tool_set_id
                )
            )
        )
    providers = db.execute(query.order_by(server.name).limit(50)).all()
    connection = models.UpstreamConnection
    mine = set(
        db.scalars(
            select(connection.server_id).where(
                connection.user_id == user.id, connection.state == "connected"
            )
        ).all()
    )
    for row in providers:
        steps.append(
            Step(
                f"sign_in:{row.id}",
                DONE if row.id in mine else TODO,
                "Calls use your own sign-in.",
                "/console/tools",
                {"provider": row.name, "server_id": str(row.id)},
            )
        )
    return steps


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

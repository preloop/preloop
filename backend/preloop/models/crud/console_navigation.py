"""One fixed-size projection of the effective membership's console evidence."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Select, func, literal, or_, select, true
from sqlalchemy.orm import Session, aliased, lazyload

from preloop.models import models
from .server_access import visible_sql
from preloop.models.crud.flow_conversation import ordinary_conversation
from preloop.models.crud.flow_visibility import ordinary_flow, ordinary_session_id
from preloop.models.crud.session_supervision import _owned_sessions
from preloop.plugins import account_hooks

PERMANENT = {"home", "inbox", "audit", "settings", "invite", "emergency"}
Basis = Literal["account", "personal"]


def existence(
    db: Session,
    user: models.User,
    children: dict[str, list[str]],
    owner: UUID | None,
    basis: Basis = "account",
) -> tuple[dict[str, bool], list[str]]:
    """Probe only readable sources. A group never confers access to its siblings.

    Args:
        db: Request session.
        user: Effective membership, including during delegation.
        children: Authorized children in tree order.
        owner: Restrict runs and sessions to this member when set.
        basis: ``personal`` builds the entry bits of a person who cannot set
            the account up from their own work. Sections always read the
            account's evidence.

    Returns:
        Entry bits and the briefing sections with authorized evidence.
    """
    account = user.account_id
    allowed = {child for group in children.values() for child in group}
    now = datetime.now(UTC)
    probes: dict[str, Any] = {}
    resources: dict[str, tuple[Any, str]] = {}

    def probe(
        name: str,
        model: Any,
        *conditions: Any,
        resource: str | None = None,
        second: bool = False,
    ) -> None:
        query = select(model).where(model.account_id == account, *conditions)
        if resource and account_hooks.get_authorizer() is not None:
            # The extension hook operates on a resource, not SQL. Supply one
            # bounded witness per source and never expose an unverified bit.
            witness = aliased(model, query.limit(1).subquery(), name=name)
            resources[name] = (witness, resource)
        else:
            ids = query.with_only_columns(model.id)
            probes[name] = (ids.offset(1) if second else ids).exists()

    if "agents" in allowed:
        probe(
            "agent", models.ManagedAgent, resource=account_hooks.VISIBLE_MANAGED_AGENT
        )
        probe("candidate", models.DiscoveredAgentCandidate)
        token = models.OAuthMCPAccessToken
        probe(
            "client",
            token,
            token.is_revoked.is_(False),
            or_(token.expires_at.is_(None), token.expires_at > int(now.timestamp())),
        )
        # Every bound credential references a managed agent with ON DELETE
        # CASCADE. That agent is already covered by the authorized agent probe.
        probe("ci", models.CiPrincipal)
    if "members" in allowed:
        probe(
            "members",
            models.User,
            models.User.is_active.is_(True),
            models.User.membership_kind == "direct",
            second=True,
        )
    if "invitations" in allowed:
        invite = models.UserInvitation
        probe("invite", invite, invite.status == "pending", invite.expires_at > now)
    if "devices" in allowed:
        probe("expected", models.ExpectedDevice)
        probe("device", models.DiscoveryDevice)
    if "tools" in allowed:
        probe(
            "server",
            models.MCPServer,
            visible_sql(models.MCPServer, user),
            resource=account_hooks.VISIBLE_MCP_SERVER,
        )
        probe("set", models.ToolSet)
    usage = models.ApiUsage
    if "models" in allowed:
        probe("model", models.AIModel, resource=account_hooks.VISIBLE_AI_MODEL)
    if "models" in allowed or "spend" in allowed:
        probe(
            "metered",
            usage,
            usage.action_type == "model_gateway",
            or_(
                usage.total_tokens.is_not(None),
                usage.prompt_tokens.is_not(None),
                usage.completion_tokens.is_not(None),
                usage.cache_read_tokens.is_not(None),
                usage.cache_creation_tokens.is_not(None),
                usage.reasoning_tokens.is_not(None),
                usage.estimated_cost.is_not(None),
            ),
        )
    if "rules" in allowed:
        probe("tool_rule", models.ToolAccessRule)
        probe("access_rule", models.AccessRule)
        # Signup creates the default workflow: it is not something the
        # account made, so it does not count as having rules.
        probe(
            "workflow",
            models.ApprovalWorkflow,
            models.ApprovalWorkflow.is_default.is_(False),
        )
        # PolicyVersionService records applied versions as active snapshots.
        probe(
            "applied", models.PolicySnapshot, models.PolicySnapshot.is_active.is_(True)
        )
    flow = models.Flow
    if "flows" in allowed:
        probe(
            "flow",
            flow,
            ordinary_flow(),
            flow.is_preset.is_(False),
            resource=account_hooks.VISIBLE_FLOW,
        )
    if "runners" in allowed:
        probe("runner", models.FlowRunner, resource=account_hooks.VISIBLE_RUNNER)
    if "trackers" in allowed:
        probe("tracker", models.Tracker, models.Tracker.is_deleted.is_(False))
    execution = models.FlowExecution
    owned = [flow.created_by_user_id == owner] if owner is not None else []
    runs: Select[tuple[UUID]] = select(execution.id).where(execution.flow_id == flow.id)
    if "runs" in allowed:
        probe(
            "run",
            flow,
            ordinary_flow(),
            *owned,
            runs.exists(),
            resource=account_hooks.VISIBLE_FLOW,
        )
    if "sessions" in allowed:
        visible = ordinary_session_id(models.RuntimeSession.id, account)
        if owner is None:
            probe("runtime", models.RuntimeSession, visible)
        else:
            probes["runtime"] = (
                _owned_sessions(str(account), owner).where(visible).exists()
            )
        probe(
            "conversation",
            models.FlowConversation,
            ordinary_conversation(),
            models.FlowConversation.owner_user_id == user.id,
        )
    if "events" in allowed:
        probe("event", models.Event)
    if "spend" in allowed:
        probe("paid", usage, usage.estimated_cost > 0)
        probe("budget", models.BudgetPolicy)
    if "delivery" in allowed:
        # Match list_delivery_reports, including failed runs without a result.
        probe(
            "delivery",
            flow,
            ordinary_flow(),
            *owned,
            flow.agent_config["report_kind"].as_string() == "delivery_report",
            runs.where(
                or_(
                    func.jsonb_typeof(execution.result) == "object",
                    execution.status.in_(("FAILED", "TIMEOUT", "TIMED_OUT")),
                )
            ).exists(),
            resource=account_hooks.VISIBLE_FLOW,
        )
    if "weekly" in allowed:
        probe("weekly", models.GovernanceReviewRun)
    if "compliance" in allowed:
        states = ("approved", "unapproved")
        agent = models.AgentApproval
        candidate = models.DiscoveredAgentCandidate
        probe(
            "agent_check",
            agent,
            agent.approval_state.in_(states),
            select(candidate.id)
            .where(
                candidate.account_id == account,
                candidate.agent_kind == agent.agent_kind,
                candidate.status != "ignored",
            )
            .exists(),
        )
        approval = models.ExtensionApproval
        extension = models.DiscoveredExtension
        probe(
            "extension_check",
            approval,
            approval.approval_state.in_(states),
            select(extension.id)
            .where(
                extension.account_id == account,
                extension.agent_kind == approval.agent_kind,
                extension.extension_kind == approval.extension_kind,
                extension.extension_id == approval.extension_id,
                extension.present.is_(True),
            )
            .exists(),
        )
    personal = basis == "personal"
    mine = flow.created_by_user_id == user.id
    if personal and "devices" in allowed:
        probe(
            "my_device",
            models.DiscoveryDevice,
            models.DiscoveryDevice.reported_by_user_id == user.id,
        )
    if personal and "flows" in allowed:
        probe(
            "my_flow",
            flow,
            ordinary_flow(),
            flow.is_preset.is_(False),
            mine,
            resource=account_hooks.VISIBLE_FLOW,
        )
    if personal and "runs" in allowed:
        probe(
            "my_run",
            flow,
            ordinary_flow(),
            mine,
            runs.exists(),
            resource=account_hooks.VISIBLE_FLOW,
        )
    if personal and "delivery" in allowed:
        probe(
            "my_delivery",
            flow,
            ordinary_flow(),
            mine,
            flow.agent_config["report_kind"].as_string() == "delivery_report",
            runs.where(
                or_(
                    func.jsonb_typeof(execution.result) == "object",
                    execution.status.in_(("FAILED", "TIMEOUT", "TIMED_OUT")),
                )
            ).exists(),
            resource=account_hooks.VISIBLE_FLOW,
        )

    statement = select(*(expr.label(name) for name, expr in probes.items()))
    if resources:
        # A one-row anchor keeps the same result shape when every source is
        # empty. Never follow the witnesses' eager collection relationships.
        anchor = select(literal(1)).subquery()
        statement = statement.select_from(anchor).options(lazyload("*"))
        for witness, _ in resources.values():
            statement = statement.add_columns(witness).outerjoin_from(
                anchor, witness, true()
            )
    evidence = dict(db.execute(statement).one()._mapping) if probes or resources else {}
    for name, (_, kind) in resources.items():
        witness = evidence[name]
        evidence[name] = bool(
            witness and account_hooks.filter_viewable(db, user, kind, [witness])
        )

    def any_of(*names: str) -> bool:
        return any(evidence.get(name) for name in names)

    compliance = any_of("agent_check", "extension_check")
    present = {
        "agents": any_of("agent", "candidate", "client", "ci"),
        "people": any_of("members", "invite"),
        "devices": any_of("device", "expected"),
        "tools": any_of("server", "set"),
        "models": any_of("model", "metered"),
        "rules": any_of("tool_rule", "access_rule", "workflow", "applied"),
        "flows": any_of("flow", "tracker", "runner"),
        "runs": any_of("run"),
        "sessions": any_of("runtime", "conversation"),
        "spend": any_of("paid", "budget"),
        "reports": any_of("delivery", "weekly") or compliance,
    }
    if personal:
        # A person who cannot set the account up gains entries from their own
        # work. People, Models, Rules and Spend join by a visit or a pin.
        present.update(
            devices=any_of("my_device"),
            flows=any_of("my_flow"),
            runs=any_of("my_run"),
            reports=any_of("my_delivery"),
            people=False,
            models=False,
            rules=False,
            spend=False,
        )
    bits = {entry: entry in PERMANENT or present[entry] for entry in children}
    sections = {
        "usage": "spend" in allowed and any_of("metered", "paid", "budget"),
        "activity": any_of("event", "run", "runtime", "conversation"),
        "delivery": any_of("delivery"),
        "compliance": compliance,
        "gateway": any_of("client", "metered"),
        "inventory": any_of(
            "agent",
            "candidate",
            "flow",
            "runner",
            "tracker",
            "model",
            "server",
            "set",
            "members",
            "device",
            "expected",
        ),
    }
    return bits, [name for name, available in sections.items() if available]

"""Resolve a rule draft and its routing without executing the sample."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import ConfigDict, Field, PrivateAttr
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.models import models
from preloop.models.crud import (
    approval_readiness,
    console_rules as store,
    crud_chat,
    crud_managed_agent,
)
from preloop.models.crud.access_request import digest
from preloop.models.crud.approval_workflow import member_route, member_route_id
from preloop.models.crud.extension_approval import decode_cursor, encode_cursor
from preloop.route_fields import RouteFields
from preloop.services.agent_guard import secret_field
from preloop.services.agent_visibility import agent_fact_allowed
from preloop.services.approval_window import (
    can_approve_on_timeout,
    resolve_approval_window,
)
from preloop.services.effective_access import (
    open_policy_stage,
    parse_client_id,
    preview_access,
)
from preloop.services.member_scope import can_view_others_work
from preloop.services.policy.loader import _detect_condition_type
from preloop.services.policy_simulation import DraftToolRule
from preloop.services.subject_governance import (
    get_account_governance_defaults,
    get_subject_governance,
    SUBJECT_TYPE_MANAGED_AGENTS,
    SUBJECT_TYPE_MCP_CLIENTS,
    SUBJECT_TYPE_MEMBERS,
)
from preloop.tools.native_defs import NATIVE_TOOLS


class RuleChange(DraftToolRule, RouteFields):
    """Reviewable tool selection. An id is always bound to a concrete source."""

    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(default_factory=list, max_length=1000)
    pattern: str = Field("", max_length=180)
    source: str = Field("", max_length=255)
    exclude: list[str] = Field(default_factory=list, max_length=1000)
    rule_id: UUID | None = None
    position: int | None = Field(None, ge=0)
    workflow_id: UUID | None = None
    agent_id: UUID | None = None
    agent_only: bool = False
    client_id: str | None = Field(
        None,
        min_length=1,
        max_length=292,
        description="Connected client as <member UUID>:<OAuth registration ID>",
    )
    approval_behavior: Literal["every_call", "attended_only"] | None = None
    member_only: bool = False
    member_decides: bool = False
    member_id: UUID | None = None
    case_id: UUID | None = None
    proposal_id: UUID | None = None
    original_revision: str | None = None
    rule_revision: str | None = None
    before: UUID | None = None
    widen: bool = False
    remove: bool = False
    copies: bool = Field(
        False,
        description="Change the identical rules of the other tools as well",
    )
    keep_enabled: bool = Field(
        False, description="Leave every changed rule on or off as it is"
    )
    _signature: tuple[Any, ...] | None = PrivateAttr(None)
    samples: list[dict[str, Any]] = Field(default_factory=list, max_length=8)
    sample_id: str | None = None

    @property
    def scoped(self) -> bool:
        """Whether the change belongs to a single caller."""
        return self.agent_only or self.member_only or self.client_id is not None

    @property
    def subject(self) -> tuple[str, str]:
        """Resolve the validated caller to a subject governance bucket."""
        if self.member_only and self.member_id:
            return SUBJECT_TYPE_MEMBERS, str(self.member_id)
        if self.client_id:
            return SUBJECT_TYPE_MCP_CLIENTS, self.client_id
        if self.agent_only and self.agent_id:
            return SUBJECT_TYPE_MANAGED_AGENTS, str(self.agent_id)
        raise ValueError("Choose a caller for this override.")


class Confirm(RuleChange):
    """The reviewed set and its order, inventory and destination revision."""

    revision: str = Field(min_length=64, max_length=64)


def page(
    items: list[dict[str, Any]],
    *,
    cursor: str | None,
    sort: str,
    limit: int,
    revision: str,
) -> dict[str, Any]:
    """Seek in a revisioned projection, rejecting cursors from another review."""
    key = sort.removeprefix("-")
    if key not in {
        "name",
        "used",
        "timeout",
        "state",
        "source_name",
        "match",
        "channel",
        "reviewers",
    }:
        raise ValueError("Invalid order.")
    ranks = {"Matched": 0, "Excluded": 1, "Unresolved": 2}
    items.sort(
        key=lambda item: (
            (ranks[item["match"]], item["name"], item["id"])
            if key == "match"
            else (
                str(item.get(key, "")).casefold()
                if key not in ("used", "timeout")
                else item.get(key, 0),
                str(item["id"]),
            )
        ),
        reverse=sort.startswith("-"),
    )
    after = decode_cursor(cursor, 3, max_value_length=1024)
    start = 0
    if after:
        if after[:2] != [revision, sort]:
            raise ValueError("This list changed. Refresh the first page.")
        start = next(
            (i + 1 for i, item in enumerate(items) if str(item["id"]) == after[2]), 0
        )
        if not start:
            raise ValueError("The page boundary changed.")
    end = start + limit
    return dict(
        items=items[start:end],
        nextCursor=encode_cursor([revision, sort, str(items[end - 1]["id"])])
        if end < len(items)
        else None,
    )


class Routing:
    """Resolve eligible people once per request. Never return delivery secrets."""

    def __init__(
        self,
        db: Session,
        user: models.User,
        account: models.Account,
        *,
        lock: bool = False,
        workflows: list[models.ApprovalWorkflow] | None = None,
    ) -> None:
        self.db = db
        self.user = user
        self.account = account
        if workflows is None:
            workflows = store.workflows(db, account.id, lock=lock)
        self.flows = {w.id: w for w in workflows}
        self.named = can_view_others_work(db, user) and agent_fact_allowed(
            db, user, "view_users"
        )
        self.deciders = sorted(
            approval_readiness.deciders(
                db, approval_readiness.members(db, account_id=account.id)
            ),
            key=lambda u: u.id,
        )
        self.dependencies = store.dependencies(db, account.id)
        self.show_rules = (
            can_view_others_work(db, user)
            and agent_fact_allowed(db, user, "view_policies")
            and agent_fact_allowed(db, user, "view_tools")
        )

    def describe(
        self,
        flow: models.ApprovalWorkflow,
        *,
        tool: str = "",
        include_usage: bool = True,
    ) -> dict[str, Any]:
        """Resolve active direct/team reviewers and the effective unanswered outcome.

        The caller is not left out: a person may decide their own call from a
        signed-in session, because only the credential that made the call is
        refused at decision time.
        """
        human = flow
        mode = flow.approval_type
        ai = flow.approval_mode == "ai_driven" or mode == "ai_driven"
        if ai and flow.escalation_workflow_id:
            human = self.flows.get(flow.escalation_workflow_id, flow)
        required = human.approvals_required or 1
        members = approval_readiness.recipients(self.db, human)
        eligible = [u for u in self.deciders if u.id in members]
        names = [member_name(u) for u in eligible if self.named or u.id == self.user.id]
        channels = human.channel_configs or {}
        mode = human.approval_type
        slack = channels.get("slack_bot")
        channel = "Inbox"
        missing = False
        if slack:
            channel = "Inbox and Slack"
            try:
                connection = crud_chat.connections.get(
                    self.db,
                    UUID(str(slack.get("connection_id"))),
                    account_id=str(self.account.id),
                )
            except ValueError:
                connection = None
            missing = not (
                connection
                and connection.enabled
                and connection.provider == "slack"
                and (
                    slack.get("channel_id")
                    or (
                        slack.get("dms")
                        and {u.id for u in eligible}
                        & crud_chat.linked_users(self.db, connection)
                    )
                )
            )
        elif mode in (
            "slack",
            "teams",
            "mattermost",
            "webhook",
            "external",
        ) or channels.get("slack"):
            channel = "Slack" if channels.get("slack") else mode.title()
            missing = not (
                (human.approval_config or {}).get("webhook_url")
                or (channels.get("slack") or {}).get("url")
                or (channels.get("slack") or {}).get("webhook_url")
            )
        from preloop.services.external_approval import uses_external_link

        human_required = not uses_external_link(human)
        if human_required and not channel.startswith("Inbox"):
            channel = "Inbox and " + channel
        if ai:
            fallback_channel = channel
            channel = "Model review"
            human_required = (flow.ai_fallback_behavior or "escalate") == "escalate"
            if human_required:
                channel += " · " + fallback_channel + " fallback"
            missing = (
                missing
                or not flow.ai_model
                or bool(flow.escalation_workflow_id and human is flow)
            )
        ready = not missing and (not human_required or len(eligible) >= required)
        # A workflow that names nobody still reaches every decider.
        unnamed = (
            human_required
            and not missing
            and not human.approver_user_ids
            and not human.approver_team_ids
            and len(self.deciders) >= required
        )
        seconds = resolve_approval_window(
            requested_seconds=flow.timeout_seconds, account=self.account
        ).seconds
        labels = sorted(self.dependencies.get(flow.id, [])) if include_usage else []
        hidden = len(eligible) - len(names)
        if hidden:
            names.append(
                f"{hidden} other eligible reviewer" + ("s" if hidden != 1 else "")
            )
        from preloop.services.event_webhooks.approval_shim import resolve_webhook_target

        return dict(
            id=str(flow.id),
            name=flow.name,
            webhook=bool(resolve_webhook_target(flow)),
            reviewers=", ".join(names) if human_required else channel,
            channel=channel,
            default=flow.is_default,
            ready=ready,
            unnamed=unnamed,
            timeout=seconds,
            state="Ready" if ready else "Needs setup",
            required=required,
            unanswered="Approve"
            if can_approve_on_timeout(flow, tool, seconds)
            else "Refuse",
            used=len(labels),
            rules=labels[:20] if self.show_rules else [],
            fallback=flow.ai_fallback_behavior if ai else None,
            revision=digest(
                flow.id,
                flow.updated_at,
                human.updated_at,
                sorted(str(u.id) for u in eligible),
                ready,
                seconds,
                sorted(labels),
                flow.timeout_decision,
                flow.channel_configs,
                flow.is_default,
            ),
        )

    def member_destination(self, member_id: UUID) -> dict[str, Any]:
        """Resolve the member as a single eligible reviewer without a saved workflow."""
        flow = member_route(self.account.id, member_id)
        route = self.describe(flow)
        if not route["ready"]:
            raise ValueError(
                "Choose an active member who can view and decide approvals."
            )
        return route

    def require(self, workflow_id: UUID | None) -> dict[str, Any]:
        """A missing destination is never a reason to allow a held call."""
        flow = self.flows.get(workflow_id) if workflow_id else None
        if flow is None:
            raise ValueError("Choose an approval route.")
        route = self.describe(flow)
        if not route["ready"]:
            raise ValueError("Choose an available destination with eligible reviewers.")
        return route


def fields(schema: Any) -> dict[str, str]:
    """Project only type and name. Drop defaults, descriptions and secrets."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return {}
    return {
        name: spec["type"]
        for name, spec in props.items()
        if isinstance(spec, dict)
        and not (
            secret_field(name.replace("-", "_"))
            or name.startswith("_")
            or spec.get("writeOnly")
            or spec.get("format") in ("password", "secret")
        )
        and spec.get("type") in ("number", "integer", "string", "boolean")
    }


def catalogue(
    db: Session,
    user: models.User,
    builtins: list[dict[str, Any]],
    *,
    lock: bool = False,
    native: bool = False,
) -> list[dict[str, Any]]:
    """Bind the public route to its stored configuration and ordered rules."""
    configs, rules = store.configuration_rows(db, user.account_id, lock=lock)
    by_config: dict[UUID, list[models.ToolAccessRule]] = defaultdict(list)
    for rule in rules:
        by_config[rule.tool_configuration_id].append(rule)
    by_name = {(c.tool_source, c.tool_name): c for c in configs if not c.mcp_server_id}
    by_id = {c.id: c for c in configs}
    items = []

    def add(
        source: str,
        name: str,
        label: str,
        schema: Any,
        *,
        default_enabled: bool = True,
        row: dict[str, Any] | None = None,
        adapters: list[str] | None = None,
    ) -> None:
        config = by_id.get(row["config_id"]) if row else by_name.get((source, name))
        server = row["source_id"] if row else None
        upstream = row["upstream_name"] if row else None
        key = f"{server or source}/{upstream or name}"
        unavailable = bool(
            row and (row["shared"] or row["shadowed"] or row["status"] != "active")
        )
        items.append(
            dict(
                id=key,
                name=name,
                source=source,
                source_name=label,
                server_id=server,
                upstream=upstream,
                config=config,
                rules=by_config[config.id] if config else [],
                fields=fields(schema),
                # Discovery refreshes updated_at even when the schema is unchanged.
                proposal_schema_revision=digest(schema, row and row["id"]),
                schema_revision=digest(
                    schema, row and row["id"], row and row["updated_at"]
                ),
                default_enabled=default_enabled,
                unavailable=unavailable,
                adapters=adapters or [],
            )
        )

    if not native:
        from preloop.schemas.management_tools import MANAGEMENT_NAMES
        from preloop.models.crud import tool_sets

        admin = tool_sets.can_manage(db, user)
        for route in store.routes(db, user):
            if not route["shared"]:
                add(
                    "mcp",
                    route["name"],
                    route["source_name"],
                    route["input_schema"],
                    row=route,
                )
        for t in builtins:
            if t["name"] in MANAGEMENT_NAMES and not admin:
                continue
            add(
                "builtin",
                t["name"],
                "Preloop",
                t.get("schema"),
                default_enabled=t.get("default_enabled", True),
            )
    known = set()
    for entry in NATIVE_TOOLS:
        known.add(entry["name"])
        add(
            "agent",
            entry["name"],
            "Native tools",
            {"properties": entry["parameters"]},
            adapters=list(entry["adapters"]),
        )
    for (source, name), c in by_name.items():
        if source == "agent" and name not in known:
            add("agent", name, "Native tools", c.tool_schema)
    return items


def project(target: dict[str, Any]) -> dict[str, Any]:
    """Return only the metadata needed to pick a tool."""
    return dict(
        revision=target_revision(target),
        **{
            k: target[k]
            for k in (
                "id",
                "name",
                "source",
                "source_name",
                "fields",
                "unavailable",
                "adapters",
            )
        },
    )


def match(target: dict[str, Any], change: RuleChange) -> str:
    """Match names literally except for explicit stars, never future tools."""
    if target["unavailable"]:
        return "Unresolved"
    if target["id"] in change.exclude:
        return "Excluded"
    if target["id"] in change.ids:
        return "Matched"
    if change.pattern and change.source in (
        "",
        target["source"],
        str(target["server_id"]),
    ):
        parts = change.pattern.casefold().split("*")
        name = target["name"].casefold()
        if name.startswith(parts[0]) and name.endswith(parts[-1]):
            offset = len(parts[0])
            for part in parts[1:-1]:
                start = name.find(part, offset)
                if start < 0:
                    return "Excluded"
                offset = start + len(part)
            if (len(parts) == 1 and name == parts[0]) or (
                len(parts) > 1 and offset + len(parts[-1]) <= len(name)
            ):
                return "Matched"
    return "Excluded"


def serialize(rule: models.ToolAccessRule) -> dict[str, Any]:
    """Stable public fields, including enabled state and relative priority."""
    return {
        k: getattr(rule, k)
        for k in (
            "id",
            "description",
            "priority",
            "is_enabled",
            "action",
            "condition_expression",
            "condition_type",
            "approval_workflow_id",
            "approval_behavior",
        )
    }


def signature(target: dict[str, Any], rule: models.ToolAccessRule) -> tuple[Any, ...]:
    """What makes two rules the same to a reader, as in the rule index."""
    config = target["config"]
    return (
        rule.description,
        rule.condition_expression or "true",
        rule.action,
        rule.approval_behavior,
        (rule.approval_workflow_id or (config and config.approval_workflow_id))
        if rule.action == "require_approval"
        else None,
    )


def bind_copies(targets: list[dict[str, Any]], change: RuleChange) -> None:
    """Select every available tool with the same rule as ``change.rule_id``."""
    change.ids = []
    change._signature = None
    found = [
        (target, rule)
        for target in targets
        for rule in target["rules"]
        if rule.id == change.rule_id
    ]
    if not found:
        return
    same = signature(*found[0])
    if not same[0]:
        # Without a name of its own a rule is never one of several.
        change.ids = [found[0][0]["id"]]
        return
    change._signature = same
    change.ids = [
        target["id"]
        for target in targets
        if not target["unavailable"]
        and any(signature(target, rule) == same for rule in target["rules"])
    ]


def ordered(
    target: dict[str, Any], change: RuleChange, user: models.User
) -> tuple[
    list[models.ToolAccessRule], models.ToolAccessRule, models.ToolAccessRule | None
]:
    """Build the same ordered list used for both simulation and apply."""
    # Caller restrictions have their own order, independent of general rules.
    rules = [] if change.scoped else list(target["rules"])
    existing = next((r for r in rules if r.id == change.rule_id), None)
    if existing is None and change._signature and not change.scoped:
        existing = next(
            (r for r in rules if signature(target, r) == change._signature), None
        )
    if change.rule_id and not change.scoped and not existing:
        raise ValueError("The original rule is no longer available on this tool.")
    position = rules.index(existing) if existing else len(rules)
    if change.before and not change.widen and not change.scoped and not change.rule_id:
        position = next(
            (i for i, r in enumerate(rules) if r.id == change.before and r.is_enabled),
            -1,
        )
        if position < 0:
            raise ValueError("The original approval rule changed. Reopen the case.")
    if existing:
        rules.remove(existing)
    if change.remove and not change.rule_id:
        raise ValueError("Choose the rule to delete.")
    expression = change.condition_expression or "true"
    draft = models.ToolAccessRule(
        id=existing.id if existing else change.rule_id or uuid4(),
        account_id=user.account_id,
        description=change.description,
        condition_expression=expression,
        condition_type=existing.condition_type
        if existing and existing.condition_expression == expression
        else _detect_condition_type(expression),
        action=change.action,
        approval_behavior=change.approval_behavior
        if change.action == "require_approval"
        else None,
        approval_workflow_id=member_route_id(user.account_id, change.member_id)
        if change.member_decides and change.member_id
        else change.workflow_id
        if change.action == "require_approval"
        else None,
        is_enabled=existing.is_enabled
        if existing and change.keep_enabled
        else change.is_enabled,
    )
    if not change.remove:
        rules.insert(
            change.position if change.position is not None else position, draft
        )
    return rules, draft, existing


def answers_first(
    sequence: Sequence[Any], rule_id: Any
) -> tuple[Any | None, list[Any]]:
    """Find what keeps a rule from ever deciding, and what it silences itself.

    The first match wins, so nothing after a rule for every call is read, and
    a condition that an earlier rule already has never decides either.

    Args:
        sequence: The rules of one tool or caller in order, as rows or dicts.
        rule_id: The rule under review.

    Returns:
        The earlier rule that answers every call this one could match, or
        None, and the active later rules this one keeps from deciding.
    """

    def read(rule: Any, key: str) -> Any:
        return rule.get(key) if isinstance(rule, dict) else getattr(rule, key)

    def expression(rule: Any) -> str:
        return (read(rule, "condition_expression") or "true").strip()

    live = [r for r in sequence if read(r, "is_enabled") is not False]
    place = next(
        (i for i, r in enumerate(live) if str(read(r, "id")) == str(rule_id)), None
    )
    if place is None:
        return None, []
    own = expression(live[place])
    earlier = next(
        (r for r in live[:place] if expression(r) in ("true", own)),
        None,
    )
    if earlier is not None:
        return earlier, []
    reached = {expression(r) for r in live[:place]}
    return None, [
        r
        for r in live[place + 1 :]
        if own in ("true", expression(r))
        and "true" not in reached
        and expression(r) not in reached
    ]


def precedence(
    account: models.Account,
    targets: list[dict[str, Any]],
    sample: dict[str, Any],
    change: RuleChange,
    user: models.User,
) -> dict[str, Any]:
    """Say when the reviewed rule would never decide a call, before it is saved.

    Args:
        account: Account of the rules.
        targets: Every tool the change was matched against.
        sample: The tool the review shows.
        change: The reviewed change.
        user: The person who reviews it.

    Returns:
        ``never_applies`` with the rule that answers first and on how many of
        the matched tools, and ``silences`` with rules this one would hide.
    """
    if change.remove:
        return {}

    def order(target: dict[str, Any]) -> tuple[Any | None, list[Any]]:
        sequence, draft, _ = ordered(target, change, user)
        rows: Sequence[Any] = (
            scoped_rules(account, target, change, draft) if change.scoped else sequence
        )
        return answers_first(rows, draft.id)

    def label(rule: Any) -> dict[str, Any]:
        row = rule if isinstance(rule, dict) else serialize(rule)
        return {
            "id": str(row["id"]),
            "description": row.get("description") or row["action"],
            "action": row["action"],
        }

    chosen = [t for t in targets if match(t, change) == "Matched"]
    hidden = [t for t in chosen if order(t)[0] is not None]
    # Lead with the shown tool, so the text and the comparison agree.
    shown = sample if sample in hidden or not hidden else hidden[0]
    first, silenced = order(shown)
    return {
        "never_applies": {
            "rule": label(first),
            "tool": shown["name"],
            "tool_id": shown["id"],
            "tools": len(hidden),
            "of": len(chosen),
        }
        if first is not None
        else None,
        "silences": [label(rule) for rule in silenced],
    }


def target_revision(target: dict[str, Any], *, scoped_proposal: bool = False) -> str:
    """Bind the form to the rule order and schema shown when it opened."""
    config = target["config"]
    return digest(
        target["id"],
        target["proposal_schema_revision" if scoped_proposal else "schema_revision"],
        config and (config.id, config.updated_at),
        [serialize(r) for r in target["rules"]],
    )


def snapshot(
    targets: list[dict[str, Any]],
    change: RuleChange,
    route: dict[str, Any] | None,
    account: models.Account,
    user: models.User,
) -> str:
    """Bind confirmation to all matches, not just the rendered page."""
    return digest(
        account.id,
        user.id,
        account.updated_at,
        get_subject_governance(
            account.meta_data,
            subject_type=change.subject[0],
            subject_id=change.subject[1],
        )
        if change.scoped
        else None,
        change.model_dump(exclude={"samples", "sample_id", "revision"}),
        route,
        [target_revision(t) for t in targets if match(t, change) == "Matched"],
    )


def compare(
    db: Session,
    user: models.User,
    account: models.Account,
    target: dict[str, Any],
    change: RuleChange,
    routing: Routing,
    *,
    saved_only: bool = False,
    include_scoped_match: bool = False,
    show_conditions: bool = False,
) -> list[dict[str, Any]]:
    """Test the exact principal and order without creating a call or approval.

    An empty sample means nobody supplied arguments. Rules that read them are
    then shown with their condition, never as an allowed call.
    """
    proposed, draft, _ = ordered(target, change, user)
    config = target["config"] or models.ToolConfiguration(
        id=uuid4(),
        account_id=account.id,
        tool_name=target["name"],
        tool_source=target["source"],
        mcp_server_id=target["server_id"],
        is_enabled=target["default_enabled"],
    )
    actor: UUID | None = change.member_id or user.id
    if change.agent_id:
        # Personal destinations, including tool-set gates, belong to the agent owner.
        agent = crud_managed_agent.get_for_account(
            db, account_id=str(account.id), agent_id=str(change.agent_id)
        )
        if agent is None:
            raise LookupError("Agent unavailable.")
        actor = agent.owner_user_id
    if change.client_id:
        actor, _ = parse_client_id(change.client_id)
    subject = change.client_id or str(change.agent_id or actor)
    scoped = (
        scoped_rules(account, target, change, draft)
        if change.scoped and not saved_only
        else None
    )

    if actor:
        personal = member_route(account.id, actor)
        routing.flows[personal.id] = personal

    def result(args: dict[str, Any], after: bool) -> dict[str, Any]:
        live = [r for r in proposed if r.is_enabled]
        if target["source"] == "agent":
            from preloop.services.policy_evaluator import evaluate_policy

            trace: list[dict[str, Any]] = []
            decision = evaluate_policy(
                db,
                tool_name=target["name"],
                tool_args=args,
                account_id=account.id,
                user_id=actor,
                tool_source="agent",
                record=False,
                trace=trace,
                subject_context={
                    "managed_agent_id": str(change.agent_id)
                    if change.agent_id
                    else None
                },
                preview_scoped=scoped if after else None,
                preview_rules=(config, live) if after and scoped is None else None,
            )
            mode = get_account_governance_defaults(account.meta_data or {}).get(
                "native_tool_approvals"
            )
            flow = (
                routing.flows.get(UUID(str(decision.approval_workflow_id)))
                if decision.approval_workflow_id
                else None
            )
            marker = (decision.rule_context or {}).get("member_decision")
            if marker and actor:
                from preloop.services.member_asks import LABEL

                flow = member_route(account.id, actor)
                flow.name = LABEL
                flow.timeout_seconds = marker["timeout_seconds"]
            open_policy = (
                None
                if args
                else open_policy_stage(trace, decision, show_conditions=show_conditions)
            )
            ruled = open_policy[0].detail if open_policy else decision.action
            return dict(
                outcome="indeterminate",
                reason=f"No device evidence. Rule result · {ruled}. Default · {mode or 'enforce'}.",
                workflow=routing.describe(flow, tool=target["name"]) if flow else None,
            )
        preview = preview_access(
            db,
            account_id=account.id,
            subject_kind="client"
            if change.client_id
            else "agent"
            if change.agent_id
            else "member",
            subject_id=subject,
            tool_id=target["id"],
            arguments=args,
            arguments_known=bool(args),
            show_conditions=show_conditions,
            include_scoped_match=include_scoped_match,
            preview_scoped=scoped if after else None,
            preview_rules=(config, live) if after and scoped is None else None,
        )
        reason = (
            preview.controlling.detail if preview.controlling else "No blocking check"
        )
        outcome = preview.outcome
        if (
            preview.controlling
            and preview.controlling.key == "policy"
            and any("Supply the arguments" in msg for msg in preview.unknowns)
        ):
            outcome = "indeterminate"
            reason = "Supply the missing arguments."
        route = None
        if preview.approval_route:
            key = preview.approval_route.get("workflow_id")
            flow = routing.flows.get(UUID(key)) if key else None
            if (
                actor
                and key == str(member_route_id(account.id, actor))
                and "timeout_seconds" in preview.approval_route
            ):
                flow = member_route(account.id, actor)
                flow.name = preview.approval_route["workflow_name"]
                flow.timeout_seconds = preview.approval_route["timeout_seconds"]
            if flow:
                route = routing.describe(flow, tool=target["name"])
            if outcome == "approval_required" and route and route["unnamed"]:
                unnamed = "No reviewer is named. Anyone who can approve may decide."
                conditional = not args and " when " in reason
                reason = f"{reason}. {unnamed}" if conditional else unnamed
            elif outcome == "approval_required" and (not route or not route["ready"]):
                outcome = "indeterminate"
                reason = "No eligible reviewer or destination for this caller."
        return dict(
            outcome=outcome,
            scope=preview.scope,
            reason=reason,
            workflow=route,
            credential=preview.credential,
            signin=preview.signin,
            if_signed_in=preview.if_signed_in,
            rule_id="draft"
            if (after or not include_scoped_match)
            and preview.matched_rule_id == str(draft.id)
            else preview.matched_rule_id,
        )

    if saved_only:
        return [result(args, False) for args in change.samples]
    return [
        dict(saved=result(args, False), proposed=result(args, True))
        for args in change.samples
    ]


def scoped_rules(
    account: models.Account,
    target: dict[str, Any],
    change: RuleChange,
    draft: models.ToolAccessRule,
) -> list[dict[str, Any]]:
    """Apply one change within the original caller, source and tool order."""
    if change.client_id and target["source"] == "agent":
        raise ValueError("Connected MCP clients cannot call native tools.")
    if not change.scoped:
        raise ValueError("Choose a caller.")
    kind, key = change.subject
    config = get_subject_governance(
        account.meta_data,
        subject_type=kind,
        subject_id=key,
    )
    rules = list((config.get("tool_rules") or {}).get(target["name"], []))
    index = len(rules)
    previous: dict[str, Any] = {}
    if change.rule_id:
        matches = [
            i
            for i, row in enumerate(rules)
            if row.get("id") == str(change.rule_id)
            and row.get("source") in (None, "", target["source"])
        ]
        if len(matches) != 1:
            raise ValueError("The original rule is no longer available on this tool.")
        index = matches[0]
        previous = rules.pop(index)
        if change.rule_revision and change.rule_revision != digest(previous):
            raise ValueError("The caller rule changed. Reopen the editor.")
        if change.remove:
            return rules
        if previous.get("condition_expression") == draft.condition_expression:
            draft.condition_type = (
                previous.get("condition_type") or draft.condition_type
            )
    if (
        draft.action == "require_approval"
        and draft.is_enabled
        and any(r.action == "deny" and r.is_enabled for r in target["rules"])
    ):
        raise ValueError(
            "An account refusal takes priority. Review that rule before adding a hold."
        )
    rule = {**previous, **serialize(draft)}
    rule.update(
        id=str(draft.id),
        member_decides=change.member_decides,
        inherit_on_miss=previous.get("inherit_on_miss", not previous),
        source=previous.get("source") if previous else target["source"],
        priority=previous.get(
            "priority", max((r.get("priority", 0) for r in rules), default=-1) + 1
        ),
        approval_workflow_id=str(draft.approval_workflow_id)
        if draft.approval_workflow_id
        else None,
    )
    if any(
        all(
            r.get(k) == rule[k]
            for k in ("condition_expression", "action", "approval_workflow_id")
        )
        for r in rules
    ):
        raise ValueError("This override already exists.")
    rules.insert(index, rule)
    return rules

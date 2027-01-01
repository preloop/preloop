"""Inventory tab totals and keyset pages built from the same authorized rows."""

from typing import Any

from sqlalchemy import (
    BigInteger,
    String,
    and_,
    case,
    column,
    func,
    literal,
    or_,
    select,
    union_all,
    values,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by, array
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from preloop.models.crud.model_alias import usage_alias
from preloop.models.crud.member_display import member_label
from preloop.models import models
from .server_access import visible_sql
from preloop.models.crud import (
    account_inventory,
    discovery_progress,
    discovery_rule,
    tool_inventory,
)
from preloop.models.crud.api_usage import missing_price_condition
from preloop.models.crud.briefing_traffic import (
    ERRORS,
    model_scope,
    priced,
    tokens,
    tool_status,
)
from preloop.models.crud.console_briefing import Read, Result, StalePageError
from preloop.models.crud.managed_agent import crud_managed_agent
from preloop.models.crud.spend_visibility import (
    _direct,
    ordinary_sessions,
    report_sessions,
)
from preloop.plugins import account_hooks

SORTS = {
    "agents": ("last-active", "requests", "spend"),
    "flows": ("last-run", "runs", "spend", "failures"),
    "models": ("spend", "requests"),
    "tools": ("calls", "failures"),
    "people": ("last-login", "spend"),
    "devices": ("last-seen", "agents"),
}
U = models.ApiUsage
A = models.ManagedAgent
F = models.Flow


def enabled_tools(read: Read) -> Any:
    """List what an outcome can name: enabled MCP, built-in and native tools."""
    server, tool, cfg = models.MCPServer, models.MCPTool, models.ToolConfiguration
    name = case(
        (
            func.coalesce(server.tool_prefix, "") != "",
            server.tool_prefix + "_" + tool.name,
        ),
        else_=tool.name,
    )
    external = (
        select(
            tool.id.cast(String).label("id"),
            name.label("name"),
            server.name.label("server"),
        )
        .join(server, server.id == tool.mcp_server_id)
        .where(
            read.resource(server, account_hooks.VISIBLE_MCP_SERVER),
            server.status == "active",
            visible_sql(server, read.user),
            tool.shadowed.is_(False),
            ~select(cfg.id)
            .where(
                cfg.account_id == read.account,
                cfg.mcp_server_id == server.id,
                cfg.tool_name == name,
                cfg.managed_agent_id.is_(None),
                cfg.is_enabled.is_(False),
            )
            .exists(),
        )
    )
    configured = select(
        cfg.id.cast(String).label("id"),
        cfg.tool_name.label("name"),
        cfg.tool_source.label("server"),
    ).where(
        cfg.account_id == read.account,
        cfg.mcp_server_id.is_(None),
        cfg.managed_agent_id.is_(None),
        cfg.is_enabled.is_(True),
    )
    if not read.tools:
        return union_all(external, configured)
    # Match the default catalogue only where the account has no explicit override.
    defaults = values(
        column("source", String), column("name", String), name="defaults"
    ).data(list(read.tools))
    enabled = select(
        (defaults.c.source + ":" + defaults.c.name).label("id"),
        defaults.c.name,
        defaults.c.source.label("server"),
    ).where(
        ~select(cfg.id)
        .where(
            cfg.account_id == read.account,
            cfg.mcp_server_id.is_(None),
            cfg.tool_source == defaults.c.source,
            cfg.tool_name == defaults.c.name,
            cfg.managed_agent_id.is_(None),
        )
        .exists()
    )
    return union_all(external, configured, enabled)


def _tools(read: Read) -> Any:
    """List every tool the Tools page lists, also one that is switched off."""
    tool = tool_inventory.listed_tools(read.db, read.user)
    return select(
        tool.c.id.cast(String).label("id"),
        tool.c.name,
        tool.c.source_name.label("server"),
    )


def _base(read: Read, tab: str) -> Any:
    """Identity queries also serve independent counts without fetching rows."""
    if tab == "agents":
        return select(
            A.id.cast(String).label("id"),
            A.display_name.label("name"),
            A.lifecycle_state.label("state"),
            A.last_seen_at.label("last_active"),
        ).where(read.agents())
    if tab == "flows":
        return select(F.id.cast(String).label("id"), F.name).where(
            account_inventory.flow_scope(read.db, read.user)
        )
    if tab == "models":
        model = models.AIModel
        return select(
            model.id.cast(String).label("id"),
            model.name,
            model.provider_name.label("provider"),
        ).where(model.id.in_(read.listed_models()))
    if tab == "tools":
        return _tools(read)
    if tab == "people":
        user = models.User
        return select(
            user.id.cast(String).label("id"),
            member_label(user).label("name"),
            user.last_login,
        ).where(
            user.account_id == read.account,
            user.is_active.is_(True),
            user.membership_kind == "direct",
        )
    device = models.DiscoveryDevice
    # Every machine the Devices page lists, also one that never sent a report.
    fp = discovery_progress.known_machines(
        read.db, read.user, roster=discovery_rule.can_view_roster(read.db, read.user)
    ).c.fp
    return (
        select(
            func.coalesce(device.id.cast(String), "machine-" + func.md5(fp)).label(
                "id"
            ),
            func.coalesce(
                func.nullif(device.label, ""),
                device.hostname,
                "Machine " + func.left(fp, 8),
            ).label("name"),
            device.reported_at.label("last_seen"),
            fp.label("_device"),
            device.reported_by_user_id.label("_reporter"),
        )
        .select_from(fp.table)
        .outerjoin(
            device,
            and_(
                device.account_id == read.account, device.workstation_fingerprint == fp
            ),
        )
    )


def allowed_sorts(rights: set[str], tab: str) -> list[str]:
    """Apply identical column permissions to live and saved inventory views."""
    return [
        s
        for s in (*SORTS[tab], "name")
        if (s not in ("spend", "requests") or "cost" in rights)
        and (tab != "people" or s != "spend" or "agents" in rights)
        and (tab != "tools" or s == "name" or "audit" in rights)
        and (s != "agents" or "agents" in rights)
    ]


def counts(read: Read) -> Result:
    """Return all permitted totals, independent of the current list page."""
    result = Result("objects")
    totals: dict[str, int | None] = {}
    for tab in SORTS:
        if tab not in read.rights:
            continue
        try:
            with read.db.begin_nested():
                totals[tab] = int(
                    read.db.scalar(
                        select(func.count()).select_from(_base(read, tab).subquery())
                    )
                    or 0
                )
        except SQLAlchemyError:
            totals[tab] = None
            result.coverage[tab] = "unavailable"
    first = next((tab for tab, count in totals.items() if count), None)
    result.details = {
        "counts": totals,
        "first": first,
        "sorts": {t: allowed_sorts(read.rights, t) for t in totals},
    }
    if totals.get("devices"):
        # The total counts every known machine; this says how many are heard of.
        try:
            with read.db.begin_nested():
                result.details["reported"] = {
                    "machines": discovery_progress.reporting_machines(
                        read.db, read.account
                    ),
                    "days": discovery_progress.WINDOW_DAYS,
                }
        except SQLAlchemyError:
            result.coverage["reported"] = "unavailable"
    if first:
        result.visible = True
        result.headline = totals[first]
        read.history(
            result,
            {"inventory." + k: v for k, v in totals.items() if v is not None},
            "inventory." + first,
            coverage="shared-work-v2",
        )
    return result


def _usage(read: Read, tab: str, selected: Any = None) -> Any:
    """Attribute to a stable id, with one row per owner, never a display name."""
    scope = model_scope(read, read.window)
    query = select().select_from(U).where(scope)
    if tab == "flows":
        # The list names every flow this person can see. Their own work scope
        # decides whose figures stand beside the names, as on the Flows page.
        # Join on the page's text identity so PostgreSQL cannot use the
        # all-age flow UUID index to supply merge ordering.
        flows = select(F.id.cast(String)).where(read.flows())
        if selected is not None:
            flows = flows.where(F.id.cast(String).in_(select(selected.c.id)))
        # Keep every input to the direct verdict. Repeated receipts on the
        # same links can be priced together before checking visibility.
        links = (
            U.flow_id,
            U.runtime_session_id,
            U.api_key_id,
            U.flow_execution_id,
            U.runtime_principal_type,
            U.runtime_principal_id,
        )
        grouped = (
            query.where(U.flow_id.cast(String).in_(flows))
            .add_columns(*links, *_metrics())
            .group_by(*links)
            .offset(0)  # Keep direct checks above the aggregate.
            .subquery()
        )
        link = aliased(U, grouped)
        groups = (
            select(grouped, grouped.c.flow_id.cast(String).label("key"))
            .where(
                or_(link.runtime_session_id.is_not(None), _direct(read.account, link))
            )
            .cte()
        )
        return _session_totals(read, groups, include_model=False)
    if tab == "agents" and selected is None:
        # Linked receipts have already passed the same direct checks as
        # part of their session's all-age history. Only unlinked rows need
        # a separate decision on their own references.
        approved = report_sessions(read.account, scope)
        query = query.where(
            case(
                (
                    U.runtime_session_id.is_(None),
                    _direct(read.account, U),
                ),
                else_=U.runtime_session_id.in_(approved),
            )
        )
    # Only registered UUIDs can join a Models directory row.
    identity: Any = U.ai_model_id.cast(String)
    if tab == "models":
        query = query.where(U.ai_model_id.is_not(None))
    if tab in ("people", "agents"):
        # A missing principal falls back to the lowest account-local agent
        # id for the session, chosen before applying viewer permissions.
        first = (
            select(A.id, A.runtime_session_id)
            .where(A.account_id == read.account, A.runtime_session_id.is_not(None))
            .distinct(A.runtime_session_id)
            .order_by(A.runtime_session_id, A.id)
            .subquery()
        )
        # A typed principal and a session id are separate namespaces.
        # Equijoins avoid walking all agents for every usage row.
        keys = union_all(
            select(
                A.id,
                literal(False).label("fallback"),
                literal("managed_agent").label("kind"),
                A.id.cast(String).label("key"),
            ).where(A.account_id == read.account),
            select(
                A.id, literal(False), A.session_source_type, A.session_source_id
            ).where(
                A.account_id == read.account, A.session_source_type != "managed_agent"
            ),
            select(
                first.c.id,
                literal(True),
                literal(""),
                first.c.runtime_session_id.cast(String),
            ),
        ).subquery()
        # Filter the small identity mapping before joining receipt rows.
        authorized = select(keys, A.owner_user_id).join(
            A, and_(A.id == keys.c.id, read.agents())
        )
        if selected is not None:
            authorized = authorized.where(A.id.cast(String).in_(select(selected.c.id)))
        keys = authorized.offset(0).subquery()
        if tab == "agents" and selected is not None:
            return _agent_totals(read, query, keys)
        query = query.join(keys, _matches_agent(keys, U))
        identity = (keys.c.id if tab == "agents" else keys.c.owner_user_id).cast(String)
    query = query.add_columns(identity.label("key"), *_metrics())
    if tab == "agents" and "models" in read.rights:
        query = query.add_columns(
            func.array_agg(
                aggregate_order_by(
                    usage_alias(read.db, read.account), U.timestamp.desc(), U.id.desc()
                )
            )[1].label("model")
        )
    return query.group_by(identity).subquery()


def _matches_agent(keys: Any, source: Any) -> Any:
    """Match an explicit principal or the account-local session fallback."""
    fallback = source.runtime_principal_id.is_(None)
    return and_(
        keys.c.fallback == fallback,
        keys.c.kind == case((fallback, ""), else_=source.runtime_principal_type),
        keys.c.key
        == func.coalesce(
            source.runtime_principal_id, source.runtime_session_id.cast(String)
        ),
    )


def _metrics() -> tuple[Any, ...]:
    """The same pricing completeness rules apply to every usage grouping."""
    return (
        func.count().label("requests"),
        func.sum(tokens()).label("tokens"),
        # The Agents page's rule: the priced sum, with every token-bearing
        # request it leaves out counted beside it, also one whose stored cost
        # is untrusted or not in dollars. A failed call without tokens costs
        # nothing and is not a missing price.
        func.sum(U.estimated_cost).filter(priced()).label("spend"),
        func.count().filter(missing_price_condition()).label("unpriced"),
        func.count().filter(U.cost_source == "subscription").label("covered"),
    )


def _agent_totals(read: Read, query: Any, keys: Any) -> Any:
    """Price only receipts matching a typed identity on the visible page."""
    key = keys.c.id.cast(String)
    query = (
        query.join(keys, _matches_agent(keys, U))
        .add_columns(key.label("key"), U.runtime_session_id, *_metrics())
        .where(
            case(
                (U.runtime_session_id.is_(None), _direct(read.account, U)),
                else_=True,
            )
        )
    )
    if "models" in read.rights:
        # Fixed-width UTC timestamps and canonical UUIDs compare in receipt
        # order under C collation. The unique id breaks ties before the alias,
        # preserving a missing alias on the latest receipt.
        latest = array(
            [
                func.to_char(U.timestamp, "YYYYMMDDHH24MISSUS"),
                U.id.cast(String),
                usage_alias(read.db, read.account).cast(String),
            ]
        ).collate("C")
        query = query.add_columns(func.max(latest).label("latest"))
    groups = query.group_by(key, U.runtime_session_id).cte()
    return _session_totals(read, groups, include_model="models" in read.rights)


def _session_totals(read: Read, groups: Any, *, include_model: bool) -> Any:
    """Check all-age links once per session, including ancestor vetoes."""
    g = groups.c
    sessions = select(g.runtime_session_id).where(g.runtime_session_id.is_not(None))
    visible = ordinary_sessions(read.account, sessions, report=True, scope_history=True)
    result = select(
        g.key,
        func.sum(g.requests).cast(BigInteger).label("requests"),
        func.sum(g.tokens).cast(BigInteger).label("tokens"),
        func.sum(g.spend).label("spend"),
        func.sum(g.unpriced).cast(BigInteger).label("unpriced"),
        func.sum(g.covered).cast(BigInteger).label("covered"),
    ).where(or_(g.runtime_session_id.is_(None), g.runtime_session_id.in_(visible)))
    if include_model:
        result = result.add_columns(func.max(g.latest)[3].label("model"))
    return result.group_by(g.key).subquery()


def _rows(
    read: Read, tab: str, selected: Any = None, *, defer_usage: bool = False
) -> Any:
    obj = selected if selected is not None else _base(read, tab).subquery()
    query = select(obj)
    if (
        not defer_usage
        and tab in ("agents", "models", "flows", "people")
        and "cost" in read.rights
        and (tab != "people" or "agents" in read.rights)
    ):
        usage = _usage(read, tab, selected)
        query = query.outerjoin(usage, obj.c.id == usage.c.key).add_columns(
            *(col for col in usage.c if col.key != "key")
        )
    if tab == "flows" and selected is None:
        run: Any = models.FlowExecution
        recent = (
            select(
                run.flow_id,
                run.id,
                run.start_time,
                run.status,
                run.trigger_event_details["_subject"]["text"].astext.label("subject"),
                func.count().over(partition_by=run.flow_id).label("runs"),
                func.count()
                .filter(run.status.in_(("FAILED", "TIMEOUT", "TIMED_OUT")))
                .over(partition_by=run.flow_id)
                .label("failures"),
            )
            .where(
                run.flow_id.in_(select(F.id).where(read.flows())),
                run.start_time >= read.window.since,
                run.start_time < read.window.until,
            )
            .distinct(run.flow_id)
            .order_by(run.flow_id, run.start_time.desc(), run.id.desc())
            .subquery()
        )
        counted = obj.c.id.in_(select(F.id.cast(String)).where(read.flows()))
        query = query.outerjoin(
            recent, recent.c.flow_id.cast(String) == obj.c.id
        ).add_columns(
            recent.c.start_time.label("last_run"),
            recent.c.id.label("execution_id"),
            recent.c.status,
            recent.c.subject,
            # Zero is only said of a flow whose runs this person can see.
            *(
                case((counted, func.coalesce(recent.c[key], 0))).label(key)
                for key in ("runs", "failures")
            ),
        )
    if tab == "people":
        role, link = models.Role, models.UserRole
        query = query.add_columns(
            select(func.min(role.name))
            .join(link, role.id == link.role_id)
            .where(
                link.user_id.cast(String) == obj.c.id,
                or_(role.account_id == read.account, role.account_id.is_(None)),
            )
            .scalar_subquery()
            .label("role")
        )
        if "agents" in read.rights:
            query = query.add_columns(
                select(func.count(A.id))
                .where(read.agents(), A.owner_user_id.cast(String) == obj.c.id)
                .scalar_subquery()
                .label("agents")
            )
    if tab == "tools" and "audit" in read.rights:
        log = models.AuditLog
        stats = (
            select(
                log.resource_id,
                func.count().label("calls"),
                func.count()
                .filter(tool_status(read, read.window).in_(ERRORS))
                .label("failures"),
            )
            .where(
                log.account_id == read.account,
                log.action == "tool_call",
                log.timestamp >= read.window.since,
                log.timestamp < read.window.until,
            )
            .group_by(log.resource_id)
            .subquery()
        )
        query = query.outerjoin(stats, obj.c.name == stats.c.resource_id).add_columns(
            func.coalesce(stats.c.calls, 0).label("calls"),
            func.coalesce(stats.c.failures, 0).label("failures"),
        )
    if tab == "devices":
        c, r = models.DiscoveredAgentCandidate, models.FlowRunner
        if "agents" in read.rights:
            query = query.add_columns(
                select(func.count(c.id))
                .where(
                    c.account_id == read.account,
                    c.workstation_fingerprint == obj.c._device,
                    c.status != "ignored",
                )
                .scalar_subquery()
                .label("agents")
            )
        if "people" in read.rights:
            query = query.add_columns(
                select(func.count(models.User.id))
                .where(
                    models.User.account_id == read.account,
                    models.User.id == obj.c._reporter,
                )
                .scalar_subquery()
                .label("people")
            )
        if "flows" in read.rights:
            query = query.add_columns(
                select(r.status)
                .where(
                    read.resource(r, account_hooks.VISIBLE_RUNNER),
                    r.workstation_fingerprint == obj.c._device,
                    r.retired_at.is_(None),
                )
                .order_by(r.last_heartbeat.desc().nulls_last(), r.id)
                .limit(1)
                .scalar_subquery()
                .label("runner")
            )
    return query.subquery()


def _activity(read: Read, items: list[dict[str, Any]]) -> None:
    """Give active agents the activity state the Agents page shows for them."""
    active = [item["id"] for item in items if item["state"] == "active"]
    if not active:
        return
    states = crud_managed_agent.activity_statuses(
        read.db, account_id=str(read.account), agent_ids=active
    )
    for item in items:
        item["state"] = states.get(item["id"], item["state"])


def page(read: Read, tab: str, sort: str | None, direction: str | None) -> Result:
    """Page by metric and immutable id, with missing measurements last."""
    if tab not in read.rights:
        raise PermissionError
    allowed = allowed_sorts(read.rights, tab)
    sort = sort or allowed[0]
    if sort not in allowed:
        raise ValueError("Unavailable sort.")
    direction = direction or ("asc" if sort == "name" else "desc")
    # For an identity sort the visible page is known before aggregating
    # receipts. Keep the lookahead and page in one database snapshot.
    page_first = "cost" in read.rights and (
        (tab == "agents" and sort in ("last-active", "name"))
        or (tab == "flows" and sort != "spend")
    )
    data = _rows(read, tab, defer_usage=page_first)
    col = data.c[sort.replace("-", "_")]
    asc = direction == "asc"
    query = select(data).order_by(
        (col.asc() if asc else col.desc()).nulls_last(), data.c.id
    )
    if read.anchor is not None:
        anchor = read.db.execute(select(col).where(data.c.id == read.anchor)).first()
        if anchor is None:
            raise StalePageError
        value = anchor[0]
        read.check(read.anchor, value)
        after = and_(col.is_not_distinct_from(value), data.c.id > read.anchor)
        if value is not None:
            after = or_(after, col.is_(None), col > value if asc else col < value)
        query = query.where(after)
    query = query.limit(read.limit + 1)
    if page_first:
        selected = query.cte()
        data = _rows(read, tab, selected)
        col = data.c[sort.replace("-", "_")]
        query = select(data).order_by(
            (col.asc() if asc else col.desc()).nulls_last(), data.c.id
        )
    rows = read.db.execute(query).mappings().all()
    result = Result(
        "objects",
        visible=True,
        details={
            "tab": tab,
            "sort": sort,
            "direction": direction,
            "range": read.period,
        },
    )
    for row in rows[: read.limit]:
        result.items.append(
            {key: value for key, value in row.items() if not key.startswith("_")}
        )
    if tab == "agents":
        _activity(read, result.items)
    if len(rows) > read.limit:
        last = rows[read.limit - 1]
        result.next_cursor = read.after(last["id"], last[col.key])
    return result

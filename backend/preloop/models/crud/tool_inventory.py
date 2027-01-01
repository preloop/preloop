"""Scoped projections for the console's server directory and tool picker."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import (
    String,
    and_,
    case,
    cast,
    func,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
    union,
    union_all,
)
from sqlalchemy.orm import Session, defer

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.models.crud import upstream_connections
from preloop.models.crud.extension_approval import decode_cursor, encode_cursor
from preloop.models.crud.mcp_server import unreachable_since
from preloop.models.crud.upstream_mcp_oauth import INCOMPLETE_SIGN_IN
from preloop.plugins.account_hooks import (
    VISIBLE_MCP_SERVER,
    extra_visible_ids,
    filter_viewable,
    get_authorizer,
)

# Only these complete, locally authored diagnostics identify an unfinished
# discovery sign-in. Never include a stored error or provider response in a page.
_SIGN_IN_ISSUES = {
    INCOMPLETE_SIGN_IN: "incomplete",
    f"{INCOMPLETE_SIGN_IN} Client metadata document (CIMD).": "cimd",
    f"{INCOMPLETE_SIGN_IN} Dynamic registration (DCR).": "dcr",
    f"{INCOMPLETE_SIGN_IN} Saved client ID.": "saved",
    f"{INCOMPLETE_SIGN_IN} Registration method unavailable.": "unavailable",
    f"{INCOMPLETE_SIGN_IN} Could not read the provider’s sign-in settings.": "discovery",
    f"{INCOMPLETE_SIGN_IN} Client registration failed.": "registration",
    (
        f"{INCOMPLETE_SIGN_IN} Dynamic registration (DCR) rejected the callback URL."
    ): "callback",
    f"{INCOMPLETE_SIGN_IN} Could not create the authorization request.": "authorization",
}


def page(
    db: Session,
    rows: Any,
    *,
    sort: str,
    cursor: str | None,
    limit: int,
    columns: dict[str, Any],
) -> dict[str, Any]:
    """Seek past a stable sort key and id. Return one bounded page."""
    field = sort.removeprefix("-")
    if field not in columns:
        raise ValueError("Invalid sort")
    key = columns[field]
    descending = sort.startswith("-")
    identity = rows.c.id
    query = select(rows, key.label("_key"))
    after = decode_cursor(cursor, 3, max_value_length=1024)
    if after:
        order, value, row_id = after
        if sort != order or "\0" in value or "\0" in row_id:
            raise ValueError("Invalid cursor")
        try:
            boundary = (key.type.python_type(value), identity.type.python_type(row_id))
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("Invalid cursor") from exc
        if isinstance(boundary[0], int) and not -(2**63) <= boundary[0] < 2**63:
            raise ValueError("Invalid cursor")
        pair = tuple_(key, identity)
        query = query.where(pair < boundary if descending else pair > boundary)
    query = query.order_by(
        key.desc() if descending else key,
        identity.desc() if descending else identity,
    )
    result = db.execute(query.limit(limit + 1)).mappings().all()
    next_cursor = None
    if len(result) > limit:
        last = result[limit - 1]
        next_cursor = encode_cursor([sort, str(last["_key"]), str(last["id"])])
    return {
        "items": [
            {k: v for k, v in row.items() if k != "_key"} for row in result[:limit]
        ],
        "nextCursor": next_cursor,
    }


def _visible(db: Session, user: models.User) -> Any:
    """Apply account sharing and resource visibility before counts or paging."""
    server = models.MCPServer
    owned = server.account_id == user.account_id
    shared = extra_visible_ids(db, user.account_id, VISIBLE_MCP_SERVER)
    visible = or_(owned, server.id.in_(shared)) if shared else owned
    from .server_access import visible_sql

    visible = and_(visible, visible_sql(server, user))
    if get_authorizer() is None:
        return visible
    candidates = db.scalars(
        select(server).options(defer(server.auth_config)).where(visible)
    ).all()
    allowed = filter_viewable(db, user, VISIBLE_MCP_SERVER, candidates)
    return server.id.in_([s.id for s in allowed])


def _routes(
    db: Session,
    user: models.User,
    server_id: UUID | None,
    rules: bool,
    caller_tools: Sequence[str] = (),
    caller_holds: Sequence[str] = (),
    audience: str = "",
) -> tuple[Any, Any]:
    """Count each upstream identity once, independently of its ordered rules."""
    s, t = models.MCPServer, models.MCPTool
    c, r = models.ToolConfiguration, models.ToolAccessRule
    # Older first attempts predate the saved diagnostic. As on the setup
    # page, a pending account handshake is not evidence of a successful scan.
    discovery = models.UpstreamMCPOAuthConnection
    pending = and_(
        s.status.in_(("active", "error")),
        func.coalesce(s.last_error, "") == "",
        discovery.state == "connecting",
    )
    issue = case(
        (pending, "unavailable"),
        (
            and_(
                s.status == "error",
                discovery.state.in_(
                    ("connecting", "reconnect_required", "disconnected")
                ),
            ),
            case(_SIGN_IN_ISSUES, value=s.last_error),
        ),
    )
    servers = (
        select(
            s.id,
            issue.label("sign_in_issue"),
            s.name,
            case((pending, "error"), else_=s.status).label("status"),
            s.last_scan_at,
            s.transport,
            s.runner_shared,
            s.only_me,
            s.runner_local_name,
            s.runner_id,
            s.connection_mode,
            s.tool_prefix,
            s.auth_type,
            (s.account_id != user.account_id).label("shared"),
            (s.owner_user_id == user.id).label("_owned"),
            s.last_error.label("_last_error"),
            s.url.label("_url"),
        )
        .outerjoin(
            discovery,
            and_(
                discovery.server_id == s.id,
                discovery.account_id == s.account_id,
                s.account_id == user.account_id,
                s.auth_type == "oauth",
            ),
        )
        .where(_visible(db, user))
    )
    if audience:
        from .server_access import private_sql

        hidden = s.id.in_(user.hidden_mcp_servers or [])
        servers = servers.where(hidden if audience == "hidden" else ~hidden)
        if audience in ("team", "mine"):
            servers = servers.where(
                private_sql(s) if audience == "mine" else ~private_sql(s)
            )
    if server_id:
        servers = servers.where(s.id == server_id)
    sources = servers.cte("sources")
    server = sources.c
    name = case(
        (func.coalesce(server.tool_prefix, "") == "", t.name),
        else_=server.tool_prefix + "_" + t.name,
    )
    active = and_(
        r.account_id == user.account_id,
        r.is_enabled.is_(True),
        r.tool_configuration_id == c.id,
    )
    explicit: Any = select(r.id).where(active).exists() if rules else literal(False)
    approval: Any = (
        select(r.id).where(active, r.action == "require_approval").exists()
        if rules
        else literal(False)
    )
    if rules and caller_tools:
        explicit = or_(explicit, name.in_(caller_tools))
    if rules and caller_holds:
        approval = or_(approval, and_(~server.shared, name.in_(caller_holds)))
    disabled = or_(server.status == "disabled", c.is_enabled.is_(False))
    unknown = or_(
        server.status != "active",
        server.last_scan_at.is_(None),
        t.shadowed,
        server.shared,
        literal(not rules),
    )
    coverage = case(
        (disabled, "disabled"),
        (unknown, "unknown"),
        (explicit, "with_rules"),
        else_="no_rules",
    )
    tools = (
        select(
            t.id,
            name.label("name"),
            t.name.label("upstream_name"),
            server.id.label("source_id"),
            server.name.label("source_name"),
            server.tool_prefix,
            server.status,
            server.connection_mode,
            server.shared,
            c.id.label("config_id"),
            c.approval_workflow_id,
            t.shadowed,
            t.annotations.contains({"readOnlyHint": True}).label("read_hint"),
            _kind(t.annotations).label("kind"),
            coverage.label("coverage"),
            func.coalesce(c.is_enabled, True).label("is_enabled"),
            or_(approval, c.approval_workflow_id.is_not(None)).label("approval"),
        )
        .select_from(sources)
        .join(t, t.mcp_server_id == server.id)
        .outerjoin(
            c,
            and_(
                c.account_id == user.account_id,
                c.mcp_server_id == server.id,
                c.managed_agent_id.is_(None),
                c.tool_source == "mcp",
                or_(
                    c.upstream_name == t.name,
                    and_(c.upstream_name.is_(None), c.tool_name == name),
                ),
            ),
        )
        .distinct(server.id, t.name)
        .order_by(server.id, t.name, t.id, c.id)
    ).cte("inventory")
    return sources, tools


def listed_tools(db: Session, user: models.User) -> Any:
    """Every tool of the servers this user can see, as the Tools page counts them."""
    return _routes(db, user, None, False)[1]


def _kind(hints: Any) -> Any:
    """Group a tool by what its own server says about it, never by its name.

    A server that marks nothing has said nothing. The protocol's default for a
    missing hint is a guess, so those tools stay apart from marked changes.
    """
    return case(
        (hints.contains({"readOnlyHint": True}), "read"),
        (
            or_(
                hints.contains({"readOnlyHint": False}),
                hints.contains({"destructiveHint": True}),
                hints.contains({"destructiveHint": False}),
            ),
            "change",
        ),
        else_="unmarked",
    )


def descriptions(db: Session, ids: Sequence[UUID]) -> dict[UUID, str]:
    """Read the servers' own one-line descriptions, clipped for a list."""
    tool = models.MCPTool
    return {
        key: " ".join((text or "").split())
        for key, text in db.execute(
            select(tool.id, func.left(tool.description, 400)).where(tool.id.in_(ids))
        )
    }


def visible_servers(db: Session, user: models.User) -> list[dict[str, Any]]:
    """Name the servers this user can see, in name order and without settings."""
    server = models.MCPServer
    return [
        dict(row)
        for row in db.execute(
            select(
                server.id,
                server.name,
                (
                    server.only_me
                    | ((server.transport == "runner") & ~server.runner_shared)
                ).label("only_me"),
                (
                    (server.owner_user_id == user.id) & (server.transport != "runner")
                ).label("owned"),
                server.status,
                server.connection_mode,
                server.auth_type,
                (server.account_id != user.account_id).label("shared"),
            )
            .where(_visible(db, user))
            .order_by(func.lower(server.name), server.id)
        ).mappings()
    ]


def _coverage(t: Any, value: str) -> Any:
    """Return the rule-state predicate for one coverage value."""
    return t.approval if value == "require_approval" else t.coverage == value


def _status(t: Any, value: str) -> Any:
    """Return the availability predicate for one status value."""
    return {
        "enabled": t.coverage.in_(["with_rules", "no_rules"]),
        "disabled": t.coverage == "disabled",
        "unavailable": t.coverage == "unknown",
    }[value]


def inventory(
    db: Session,
    user: models.User,
    *,
    audience: str = "",
    tools: bool = False,
    server_id: UUID | None = None,
    query: str = "",
    state: str = "",
    mode: str = "",
    coverage: str = "",
    hint: str = "",
    workflow: UUID | None = None,
    status: str = "",
    sort: str = "name",
    cursor: str | None = None,
    limit: int = 50,
    count: bool = False,
    rules: bool = True,
    servers: Sequence[UUID] = (),
    coverages: Sequence[str] = (),
    statuses: Sequence[str] = (),
    workflows: Sequence[UUID] = (),
    caller_rules: dict[str, list[dict[str, Any]]] | None = None,
    kind: str = "",
    ids: Sequence[UUID] | None = None,
    everything: bool = False,
) -> dict[str, Any]:
    """Filter the page and its independent count from identical route predicates.

    The plural filters keep old multi-select bookmarks: values of one filter
    match any of them, and different filters must all match. ``ids`` keeps
    only those tools; an empty list keeps none. ``everything`` returns every
    matching tool route once, for outcomes that are decided in bulk.
    """
    from preloop.services.code_call_profiles import EXECUTOR_NAMES

    visible = caller_rules or {}
    active = [
        name for name, rows in visible.items() if any(r["is_enabled"] for r in rows)
    ]
    holds = [
        name
        for name, rows in visible.items()
        if any(r["is_enabled"] and r["action"] == "require_approval" for r in rows)
    ]
    sources, inventory = _routes(db, user, server_id, rules, active, holds, audience)
    s, t = sources.c, inventory.c
    filters = []
    if state:
        filters.append(t.status == state)
    if mode:
        filters.append(t.connection_mode == mode)
    if query:
        filters.append(
            or_(
                t.name.icontains(query, autoescape=True),
                t.source_name.icontains(query, autoescape=True),
            )
        )
    if servers:
        filters.append(t.source_id.in_(list(servers)))
    for value, many, predicate in (
        (coverage, coverages, _coverage),
        (status, statuses, _status),
    ):
        chosen = list(many) if many else [value] if value else []
        if chosen:
            filters.append(or_(*(predicate(t, v) for v in dict.fromkeys(chosen))))
    if hint:
        filters.append(
            t.read_hint.is_(True) if hint == "read" else t.read_hint.is_not(True)
        )
    if kind:
        filters.append(t.kind == kind)
    if ids is not None:
        filters.append(t.id.in_(list(ids)))
    flows = list(dict.fromkeys(workflows)) or ([workflow] if workflow else [])
    if flows and rules:
        rule = models.ToolAccessRule
        selected = {str(flow) for flow in flows}
        scoped = [
            name
            for name, rows in visible.items()
            if any(r["approval_workflow_id"] in selected for r in rows)
        ]
        filters.append(
            or_(
                t.approval_workflow_id.in_(flows),
                and_(~t.shared, t.name.in_(scoped)),
                select(rule.id)
                .where(
                    rule.account_id == user.account_id,
                    rule.approval_workflow_id.in_(flows),
                    rule.tool_configuration_id == t.config_id,
                )
                .exists(),
            )
        )
    if everything:
        found = db.execute(select(inventory).where(*filters)).mappings()
        return {"items": [dict(row) for row in found], "rules_available": rules}
    matches = select(inventory).where(*filters).cte("matching_tools")
    unmatched = matches.c.coverage == "no_rules"
    columns: dict[str, Any]
    if tools:
        rows: Any = matches
        total = select(func.count()).select_from(inventory)
        rank = case({"read": "0", "change": "1"}, value=rows.c.kind, else_="2")
        columns = {
            "coverage": rows.c.coverage,
            "server": rows.c.source_name,
            "executors": case(
                (rows.c.upstream_name.in_(EXECUTOR_NAMES), "0"), else_="1"
            )
            + func.lower(rows.c.name).cast(String),
            "kind": rank + func.lower(rows.c.name).cast(String),
        }
    else:
        grouped = (
            select(
                matches.c.source_id,
                func.count().label("tools"),
                func.count().filter(unmatched).label("no_rule"),
                func.count().filter(matches.c.coverage == "unknown").label("unknown"),
                func.count().filter(matches.c.coverage == "disabled").label("disabled"),
            )
            .group_by(matches.c.source_id)
            .subquery()
        )
        reliable = and_(
            s.status == "active", s.last_scan_at.is_not(None), ~s.shared, literal(rules)
        )
        rest = models.RestApiService
        summary = select(
            sources,
            select(rest.spec_source)
            .where(rest.mcp_server_id == s.id, ~s.shared)
            .scalar_subquery()
            .label("rest_source"),
            func.coalesce(grouped.c.tools, 0).label("tools"),
            case((reliable, func.coalesce(grouped.c.no_rule, 0))).label("no_rule"),
            func.coalesce(grouped.c.unknown, 0).label("unknown"),
            func.coalesce(grouped.c.disabled, 0).label("disabled"),
        ).outerjoin(grouped, grouped.c.source_id == s.id)
        if state:
            summary = summary.where(s.status == state)
        if mode:
            summary = summary.where(s.connection_mode == mode)
        if servers:
            summary = summary.where(s.id.in_(list(servers)))
        if coverage or hint or workflow or status or coverages or statuses or flows:
            summary = summary.where(grouped.c.tools > 0)
        elif query:
            summary = summary.where(
                or_(grouped.c.tools > 0, s.name.icontains(query, autoescape=True))
            )
        rows = summary.subquery()
        total = select(func.count()).select_from(sources)
        columns = {
            "status": rows.c.status,
            "tools": rows.c.tools,
            "no_rule": func.coalesce(rows.c.no_rule, -1),
            "mode": rows.c.connection_mode,
            "scan": func.coalesce(rows.c.last_scan_at, ""),
        }
    if count:
        counts = select(
            func.count().label("matched"),
            total.scalar_subquery().label("total"),
            select(func.count()).select_from(matches).scalar_subquery().label("tools"),
            select(func.count())
            .select_from(inventory)
            .where(t.coverage == "no_rules")
            .scalar_subquery()
            .label("no_rule"),
            select(func.count())
            .select_from(inventory)
            .where(t.coverage == "unknown")
            .scalar_subquery()
            .label("unknown"),
        ).select_from(rows)
        return {**db.execute(counts).mappings().one(), "rules_available": rules}
    columns["name"] = func.lower(rows.c.name).cast(String)
    result = page(db, rows, sort=sort, cursor=cursor, limit=limit, columns=columns)
    if not tools:
        from preloop.utils.permissions import user_holds_permission

        # Project only the visible page. Counts and tool routes need no grants.
        states = upstream_connections.member_states(
            db,
            user,
            [
                row["id"]
                for row in result["items"]
                if not row["shared"]
                and row["connection_mode"] == "per_member"
                and row["status"] != "disabled"
            ],
        )
        # Check the grant once, only on pages with a recoverable owned server.
        interactive = (
            user.id is not None and getattr(user, "_auth_api_key", None) is None
        )
        from preloop.models.crud import crud_mcp_server
        from preloop.services.mcp_catalog import match_catalog_server
        from preloop.services.runner_mcp import online

        machines = crud_mcp_server.runner_machines(
            db,
            account_id=user.account_id,
            server_ids=[
                row["id"] for row in result["items"] if row["transport"] == "runner"
            ],
        )
        manage_own: bool | None = None
        for row in result["items"]:
            # Match only the host. Never expose an endpoint or infer a logo
            # from a user-controlled server name or advertised tool list.
            url = row.pop("_url")
            try:
                entry = match_catalog_server(url, ()) if not row["shared"] else None
            except ValueError:  # An invalid legacy URL has no usable host.
                entry = None
            row["catalog_id"] = entry.id if entry else None
            # The recorded reason may name addresses. Only the fact and its
            # time are for everybody who may see the server.
            away, since = unreachable_since(row.pop("_last_error"))
            row["unreachable"] = away and row["status"] == "active"
            row["unreachable_since"] = since if row["unreachable"] else None
            if row["transport"] == "runner":
                machine = machines.get(row["id"])
                row["runner_name"] = machine.name if machine else "Unavailable runner"
                row["runner_online"] = bool(machine and online(machine))
                row["runner_owner"] = row["_owned"]
            eligible = (
                row.pop("_owned") is True
                and interactive
                and not row["shared"]
                and row["connection_mode"] == "shared"
                and row["sign_in_issue"] is not None
            )
            if eligible and manage_own is None:
                manage_own = user_holds_permission(db, user, "manage_own_mcp_servers")
            row["can_retry_own_sign_in"] = eligible and manage_own is True
            personal = states.get(row["id"])
            row["personal_state"] = personal.state if personal else None
            row["personal_sign_in_error"] = personal.sign_in_error if personal else None
    if tools:
        about = descriptions(db, [item["id"] for item in result["items"]])
        # Only script candidates on this page need schema inspection.
        profiles = executor_profiles(
            db,
            user,
            [f"{i['source_id']}/{i['upstream_name']}" for i in result["items"]],
        )
        for item in result["items"]:
            key = f"{item['source_id']}/{item['upstream_name']}"
            if key in profiles:
                item["inspection_profile"] = profiles[key]
            item["code_executor"] = item["upstream_name"] in EXECUTOR_NAMES
            item["description"] = about.get(item["id"], "")
    return {**result, "rules_available": rules}


def executor_profiles(
    db: Session, user: models.User, keys: Sequence[str]
) -> dict[str, str]:
    """Resolve public coverage for executors on one page of visible routes."""
    from preloop.services.code_call_profiles import (
        EXECUTOR_NAMES,
        inspection_profile_name,
    )

    wanted = []
    for key in keys:
        server_id, _, name = key.partition("/")
        if name in EXECUTOR_NAMES and server_id not in {"builtin", "agent"}:
            wanted.append((UUID(server_id), name))
    if not wanted:
        return {}
    _, routes = _routes(db, user, None, False)
    server, tool, config = models.MCPServer, models.MCPTool, models.ToolConfiguration
    rows = db.execute(
        select(
            server.id, server.url, tool.name, tool.input_schema, config.custom_config
        )
        .select_from(routes)
        .join(server, server.id == routes.c.source_id)
        .join(tool, tool.id == routes.c.id)
        .outerjoin(config, config.id == routes.c.config_id)
        .where(
            tuple_(routes.c.source_id, routes.c.upstream_name).in_(wanted),
            server.account_id == user.account_id,
        )
    )
    profiles = {}
    for row in rows:
        profile = inspection_profile_name(
            row.url, row.name, row.input_schema, row.custom_config
        )
        if profile:
            profiles[f"{row.id}/{row.name}"] = profile
    return profiles


def tool_detail(db: Session, user: models.User, tool_id: UUID) -> dict[str, Any] | None:
    """Read schema and ordered checks only for the expanded visible route."""
    _, routes = _routes(db, user, None, True)
    tool, config = models.MCPTool, models.ToolConfiguration
    row = (
        db.execute(
            select(
                routes, tool.description, tool.input_schema, config.justification_mode
            )
            .join(tool, tool.id == routes.c.id)
            .outerjoin(config, config.id == routes.c.config_id)
            .where(tool.id == tool_id)
        )
        .mappings()
        .first()
    )
    if not row:
        return None
    r = models.ToolAccessRule
    checks = (
        select(
            r.id,
            r.action,
            r.condition_expression,
            r.condition_type,
            r.priority,
            r.description,
            r.is_enabled,
            r.approval_workflow_id,
        )
        .where(
            r.account_id == user.account_id, r.tool_configuration_id == row["config_id"]
        )
        .order_by(r.priority, r.id)
    )
    key = f"{row['source_id']}/{row['upstream_name']}"
    return {
        **row,
        "inspection_profile": executor_profiles(db, user, [key]).get(key),
        "access_rules": [dict(item) for item in db.execute(checks).mappings()],
    }


def recent_call_ids(account_id: UUID, server_id: UUID, limit: int) -> Any:
    """Bound each indexed identity lookup before combining audit events."""
    log, link = models.AuditLog, models.UpstreamConnection
    details = log.details
    identity = details.op("->")(literal_column("'upstream_identity'"))

    def newest(*match: Any) -> Any:
        return (
            select(log.id, log.timestamp)
            .where(
                log.account_id == account_id,
                log.action.in_(("tool_call", "policy_deny", "policy_require_approval")),
                *match,
            )
            .order_by(log.timestamp.desc(), log.id.desc())
            .limit(limit)
        )

    named = func.coalesce(
        details.op("->>")(literal_column("'mcp_server_id'")),
        details.op("->")(literal_column("'grant'")).op("->>")(
            literal_column("'server_id'")
        ),
        details.op("->>")(literal_column("'server_id'")),
        identity.op("->>")(literal_column("'server_id'")),
    )
    # Matches ix_audit_case_identity: one expression for both identity forms.
    route = func.coalesce(
        identity.op("->>")(literal_column("'connection_id'")),
        case(
            (
                identity.op("->>")(literal_column("'owner_kind'"))
                == literal_column("'server'"),
                identity.op("->>")(literal_column("'owner_id'")),
            )
        ),
    )
    keys = union_all(
        select(literal(str(server_id)).label("key")),
        select(cast(link.id, String)).where(link.server_id == server_id),
    ).cte("keys")
    routed = newest(route == keys.c.key).correlate(keys).lateral("routed")
    return union(
        select(newest(named == str(server_id)).subquery()),
        select(routed.c.id, routed.c.timestamp).select_from(
            keys.join(routed, literal(True))
        ),
    ).subquery("found")


def recent_calls(
    db: Session, user: models.User, server_id: UUID
) -> list[dict[str, Any]]:
    """Read the newest calls recorded for one visible server.

    Never infers source identity from the exposed tool name alone. A shared
    connection records the server as the owner of the identity it used, a
    personal one records its connection. Each recorded form is its own bounded
    index read, so a server without calls costs the same on any log.

    Args:
        db: Request session.
        user: Reader; the server must be visible to them.
        server_id: Server to look up.

    Returns:
        At most five calls, newest first, without arguments or credentials.
    """
    log, server = models.AuditLog, models.MCPServer
    if not db.scalar(
        select(server.id).where(_visible(db, user), server.id == server_id)
    ):
        return []
    found = recent_call_ids(user.account_id, server_id, 5)
    query = (
        select(
            log.id,
            log.action,
            log.status,
            log.timestamp,
            log.resource_id,
            member_label(models.User).label("actor"),
        )
        .join(found, found.c.id == log.id)
        .outerjoin(
            models.User,
            and_(
                models.User.id == log.user_id, models.User.account_id == user.account_id
            ),
        )
        .order_by(found.c.timestamp.desc(), log.id.desc())
        .limit(5)
    )
    return [dict(row) for row in db.execute(query).mappings()]


def server_impact(
    db: Session,
    user: models.User,
    name: str,
    prefix: str | None,
    server_id: UUID | None,
    *,
    lock: bool = False,
) -> dict[str, Any]:
    """Check namespace conflicts and disclose only permitted affected selections."""
    from preloop.models.crud import crud_account, tool_sets

    if lock:
        crud_account.lock_for_update(db, account_id=user.account_id)
    s = models.MCPServer
    owned = s.account_id == user.account_id
    current = None
    if server_id:
        current = db.execute(
            select(
                s.id,
                s.name,
                s.tool_prefix,
                s.auth_type,
                s.connection_mode,
                s.grant_revision,
                s.status,
            ).where(owned, _visible(db, user), s.id == server_id)
        ).first()
        if not current:
            raise LookupError("Server unavailable")
    from .server_access import visible_sql

    other = select(s.id).where(owned, visible_sql(s, user), s.id != server_id)
    if db.scalar(other.where(s.name == name)):
        raise ValueError("This server name is in use. Choose another name.")
    if prefix and db.scalar(other.where(s.tool_prefix == prefix)):
        raise ValueError("This prefix is in use. Choose another prefix.")
    admin = tool_sets.can_manage(db, user)
    result: dict[str, Any] = {"can_manage": admin, "sets": [], "connections": None}
    if not current:
        return result
    if admin:
        m, ts = models.ToolSetMember, models.ToolSet
        affected = (
            db.execute(
                select(
                    ts.id, ts.name, func.bool_or(m.tool_name.is_(None)).label("future")
                )
                .join(m, m.tool_set_id == ts.id)
                .where(ts.account_id == user.account_id, m.mcp_server_id == server_id)
                .group_by(ts.id)
                .order_by(ts.name, ts.id)
            )
            .mappings()
            .all()
        )
        counts = tool_sets.assignment_counts(
            db, user.account_id, {r["id"] for r in affected}
        )
        result["sets"] = [
            {**row, "assigned": counts.get(row["id"], 0)} for row in affected
        ]
        result["connections"] = db.scalar(
            select(func.count())
            .select_from(models.UpstreamConnection)
            .where(models.UpstreamConnection.server_id == server_id)
        )
    result["revision"] = tool_sets.review_digest([tuple(current), result])
    return result

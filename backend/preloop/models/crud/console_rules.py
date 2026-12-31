"""Account-local projections and atomic writes for the rule editor."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import (
    String,
    Text,
    column,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased

from preloop.models import models
from preloop.models.crud import (
    access_request,
    agent_note_policy,
    console_inbox,
    tool_inventory,
)
from preloop.models.crud.approval_request import crud_approval_request
from preloop.models.crud.approval_workflow import (
    MEMBER_LABEL,
    MEMBER_RULE,
    generated_consent_route,
)
from preloop.models.crud.owner_consent import visible_approval
from preloop.models.crud.tool_configuration import get_or_create_tool_configuration_sync


def _visible_rules(
    db: Session, user: models.User, *, routing: bool, include_pins: bool = False
) -> Any:
    """Share the exact visibility and assignment predicate across both directories."""
    c, r, s = models.ToolConfiguration, models.ToolAccessRule, models.MCPServer
    w = models.ApprovalWorkflow
    name = func.coalesce(func.nullif(r.description, ""), c.tool_name)
    server = func.coalesce(s.name, c.tool_source)
    fields = [
        func.coalesce(r.id, c.id).label("id"),
        name.label("name"),
        func.coalesce(r.action, "require_approval").label("action"),
        func.coalesce(r.priority, 0).label("priority"),
        func.coalesce(r.is_enabled, c.is_enabled).label("is_enabled"),
        r.id.is_(None).label("tool_default"),
        c.tool_name,
        c.tool_source,
        c.mcp_server_id,
        c.id.label("config_id"),
        server.label("source"),
        c.managed_agent_id,
        # One saved pattern becomes one rule per tool, with nothing that links
        # them. Rules that read the same and act the same are shown together.
        # A rule without its own name is named after its tool, so it is alone.
        case(
            (
                func.coalesce(r.description, "") == "",
                cast(func.coalesce(r.id, c.id), String),
            ),
            else_=func.md5(
                cast(
                    func.jsonb_build_array(
                        r.description,
                        func.coalesce(r.condition_expression, "true"),
                        r.action,
                        r.approval_behavior,
                        case(
                            (
                                r.action == "require_approval",
                                func.coalesce(
                                    r.approval_workflow_id, c.approval_workflow_id
                                ),
                            )
                        ),
                        c.managed_agent_id,
                    ),
                    String,
                )
            ),
        ).label("copy_key"),
    ]
    if include_pins:
        live, earlier = aliased(r), aliased(r)
        fields += [
            c.is_enabled.label("tool_enabled"),
            c.approval_workflow_id.is_not(None).label("pinned"),
            select(live.id)
            .where(live.tool_configuration_id == c.id, live.is_enabled)
            .exists()
            .label("tool_has_rules"),
            select(earlier.id)
            .where(
                earlier.tool_configuration_id == c.id,
                earlier.is_enabled,
                tuple_(earlier.priority, earlier.id) < tuple_(r.priority, r.id),
                func.coalesce(
                    func.nullif(func.trim(earlier.condition_expression), ""), "true"
                ).in_(
                    (
                        "true",
                        func.coalesce(
                            func.nullif(func.trim(r.condition_expression), ""), "true"
                        ),
                    )
                ),
            )
            .exists()
            .label("answered_first"),
        ]
    query = (
        select(*fields)
        .select_from(c)
        .join(r, c.id == r.tool_configuration_id, isouter=include_pins)
        .outerjoin(s, s.id == c.mcp_server_id)
        .where(
            or_(
                r.account_id == user.account_id,
                and_(r.id.is_(None), c.approval_workflow_id.is_not(None)),
            ),
            c.account_id == user.account_id,
            or_(
                c.mcp_server_id.is_(None),
                and_(
                    s.account_id == user.account_id, tool_inventory._visible(db, user)
                ),
            ),
        )
    )
    if not routing:
        return query

    # As in the policy evaluator, resolve the pin before joining its name.
    # An inaccessible pin must never turn into a different workflow.
    fallback = (
        select(w.id)
        .where(w.account_id == user.account_id, w.is_default.is_(True))
        .limit(1)
        .correlate(None)
        .scalar_subquery()
    )
    hold = or_(r.id.is_(None), r.action == "require_approval")
    flow = func.coalesce(r.approval_workflow_id, c.approval_workflow_id, fallback)
    return query.outerjoin(
        w, and_(hold, w.id == flow, w.account_id == user.account_id)
    ).add_columns(
        w.name.label("workflow"),
        w.id.label("workflow_id"),
        case(
            (~hold, None),
            (flow.is_(None), "missing"),
            (w.id.is_(None), "unavailable"),
            (r.approval_workflow_id.is_not(None), "rule"),
            (c.approval_workflow_id.is_not(None), "tool"),
            else_="account",
        ).label("workflow_source"),
    )


def workflow_usage(db: Session, user: models.User) -> dict[str, tuple[int, list[str]]]:
    """Count linkable holds, with at most twenty permitted examples per route."""
    rows = _visible_rules(db, user, routing=True).subquery()
    key = rows.c.workflow_id
    ranked = (
        select(
            key,
            rows.c.name,
            func.count().over(partition_by=key).label("total"),
            func.row_number()
            .over(partition_by=key, order_by=(rows.c.name, rows.c.id))
            .label("position"),
        )
        .where(key.is_not(None))
        .subquery()
    )
    usage: dict[str, tuple[int, list[str]]] = {}
    for row in db.execute(
        select(ranked).where(ranked.c.position <= 20).order_by(ranked.c.position)
    ):
        usage.setdefault(str(row.workflow_id), (row.total, []))[1].append(row.name)
    return usage


def _effect(row: dict[str, Any]) -> tuple[str, str | None]:
    """Say what a call meets because of this row, as the evaluators decide it.

    A tool that is off is refused before any rule. A route on a tool without
    an enabled rule holds every call, but native permission checks ignore it.
    The first match wins, so a rule after one for every call decides nothing.
    """
    if not row["tool_enabled"]:
        return "refused", "tool_off"
    held_by_route = row["pinned"] and not row["tool_has_rules"]
    if row["tool_default"] or not row["is_enabled"]:
        if not held_by_route:
            return "none", None
        if row["tool_source"] == "agent":
            return "none", "native_route"
        return "held", "tool_route"
    if row["answered_first"]:
        return "none", "earlier_rule"
    return {"require_approval": "held", "deny": "refused"}.get(
        row["action"], "allowed"
    ), None


def _include_callers(
    db: Session,
    user: models.User,
    query: Any,
    callers: dict[tuple[str, str], list[dict[str, Any]]],
    routing: bool,
) -> tuple[Any, dict[str, Any]]:
    """Project authorized overrides into the same seek order as general rules.

    A caller rule may exist without a configuration. Resolve MCP names against
    visible, unshadowed routes and keep each caller out of copy groups.
    """
    names = [name for kind, name in callers if kind == "mcp"]
    routes_by_name = {}
    if names:
        _, routes_ = tool_inventory._routes(db, user, None, False)
        t = routes_.c
        routes_by_name = {
            row.name: row
            for row in db.execute(
                select(
                    t.name,
                    t.upstream_name,
                    t.source_id,
                    t.source_name,
                    t.config_id,
                    t.is_enabled,
                ).where(t.name.in_(names), ~t.shared, ~t.shadowed)
            )
        }
    flows = (
        {str(w.id): w.name for w in workflows(db, user.account_id)} if routing else {}
    )
    local = [(kind, name) for kind, name in callers if kind != "mcp"]
    configs = {}
    if local:
        c = models.ToolConfiguration
        configs = {
            (row.tool_source, row.tool_name): row
            for row in db.execute(
                select(c.tool_source, c.tool_name, c.id, c.is_enabled).where(
                    c.account_id == user.account_id,
                    c.mcp_server_id.is_(None),
                    c.managed_agent_id.is_(None),
                    tuple_(c.tool_source, c.tool_name).in_(local),
                )
            )
        }
    records = []
    subjects: dict[str, Any] = {}
    for (kind, name), entries in callers.items():
        tool = routes_by_name.get(name) if kind == "mcp" else None
        if kind == "mcp" and not tool:
            continue
        config = configs.get((kind, name))
        config_id = tool.config_id if tool else config.id if config else None
        enabled = tool.is_enabled if tool else config.is_enabled if config else True
        for rule in entries:
            key = str(rule["id"])
            subjects[key] = rule["caller"]
            route = str(rule.get("approval_workflow_id"))
            records.append(
                dict(
                    id=key,
                    name=rule.get("description") or name,
                    action=rule["action"],
                    priority=rule.get("priority") or 0,
                    is_enabled=rule["is_enabled"],
                    tool_default=False,
                    tool_name=name,
                    upstream_name=tool.upstream_name if tool else None,
                    tool_source=kind,
                    mcp_server_id=str(tool.source_id) if tool else None,
                    config_id=str(config_id) if config_id else None,
                    source=tool.source_name if tool else kind,
                    copy_key="caller/" + key,
                    tool_enabled=enabled,
                    pinned=False,
                    tool_has_rules=True,
                    answered_first=False,
                    workflow=MEMBER_LABEL
                    if routing and rule.get("member_decides")
                    else flows.get(route),
                    workflow_id=route if route in flows else None,
                    workflow_source="rule" if route in flows else None,
                    condition=rule.get("condition_expression"),
                    caller_label=rule["caller"]["label"],
                )
            )
    if records:
        # One typed parameter regardless of the number of callers or tools.
        records_table = (
            func.jsonb_to_recordset(literal(records, type_=JSONB))
            .table_valued(
                *(
                    # Descriptions have no limit, but the labels they share a
                    # column with do. A limit here would refuse the whole list.
                    column(
                        field.key,
                        Text() if isinstance(field.type, String) else field.type,
                    )
                    for field in query.selected_columns
                )
            )
            .render_derived(with_types=True)
        )
        query = query.union_all(select(records_table))
    return query, subjects


def rule_index(
    db: Session,
    user: models.User,
    *,
    count: bool,
    q: str = "",
    source: str = "",
    scope: str = "",
    state: str = "",
    action: str = "",
    workflow: str = "",
    sort: str = "name",
    cursor: str | None = None,
    limit: int = 50,
    callers: dict[tuple[str, str], list[dict[str, Any]]] | None = None,
    cases: bool = False,
    routing: bool = False,
    grouped: bool = False,
    copies_of: UUID | None = None,
    defaults: bool | None = None,
) -> dict[str, Any]:
    """Seek in the authorized rules, counting against the same filters.

    ``defaults`` keeps only the routes set on a tool without any rule, or
    leaves them out. The count then says how many were left out.

    ``grouped`` answers one row for the identical rules of several tools, with
    ``copies`` and ``copies_on``. ``copies_of`` lists those rules one by one.
    """
    r = models.ToolAccessRule
    base = _visible_rules(db, user, routing=routing, include_pins=True).add_columns(
        models.ToolConfiguration.upstream_name,
        r.condition_expression.label("condition"),
        literal(None, String).label("caller_label"),
    )
    subjects: dict[str, Any] = {}
    if callers:
        base, subjects = _include_callers(db, user, base, callers, routing)
    all_rows = base.subquery()
    fields = all_rows.c
    query = select(all_rows)
    filters = []
    if q:
        filters.append(
            or_(
                *(
                    field.icontains(q, autoescape=True)
                    for field in (
                        fields.tool_name,
                        fields.name,
                        fields.source,
                        fields.condition,
                        fields.caller_label,
                    )
                )
            )
        )
    if scope:
        filters.append(
            or_(
                fields.config_id.cast(String) == scope,
                fields.tool_name == scope,
                fields.id.cast(String) == scope,
                fields.managed_agent_id.cast(String) == scope,
            )
        )
    if source:
        filters.append(
            or_(
                fields.tool_source == source,
                fields.mcp_server_id.cast(String) == source,
            )
        )
    if state:
        filters.append(fields.is_enabled.is_(state == "on"))
    if action:
        filters.append(fields.action == action)
    if workflow and routing:
        filters.append(
            or_(
                fields.workflow.icontains(workflow, autoescape=True),
                fields.workflow_id.cast(String) == workflow,
            )
        )
    if copies_of:
        filters.append(
            fields.copy_key
            == select(fields.copy_key)
            .where(fields.id == copies_of)
            .correlate(None)
            .scalar_subquery()
        )
    left_out = [*filters, fields.tool_default]
    if defaults is not None:
        filters.append(fields.tool_default.is_(defaults))
    filtered = query.where(*filters)
    if count:
        population = query
        if defaults is not None:
            population = population.where(fields.tool_default.is_(defaults))
        total = db.scalar(select(func.count()).select_from(population.subquery()))
        matches = filtered.subquery()
        result: dict[str, Any] = {
            "total": total,
            "matched": db.scalar(select(func.count()).select_from(matches))
            if filters
            else total,
        }
        if grouped:
            result["rows"] = db.scalar(
                select(func.count(matches.c.copy_key.distinct()))
            )
        if defaults is False:
            result["defaults"] = db.scalar(
                select(func.count()).select_from(query.where(*left_out).subquery())
            )
        return result
    rows = filtered.subquery()
    if grouped:
        every = query.subquery()
        sizes = (
            select(
                every.c.copy_key,
                func.count().label("copies"),
                func.count().filter(every.c.is_enabled).label("copies_on"),
            )
            .group_by(every.c.copy_key)
            .subquery()
        )
        ranked = select(
            rows,
            func.row_number()
            .over(partition_by=rows.c.copy_key, order_by=(rows.c.tool_name, rows.c.id))
            .label("_copy"),
        ).subquery()
        rows = (
            select(
                *(column for column in ranked.c if column.name != "_copy"),
                sizes.c.copies,
                sizes.c.copies_on,
            )
            .join(sizes, sizes.c.copy_key == ranked.c.copy_key)
            .where(ranked.c["_copy"] == 1)
            .subquery()
        )
    # The rules every account starts with come after the ones people wrote, in
    # both directions.
    seeded = and_(
        rows.c.tool_name == "send_note",
        rows.c.tool_source == "builtin",
        rows.c.name.in_(agent_note_policy.SEEDED_DESCRIPTIONS),
    )
    first, last = ("1", "0") if sort.startswith("-") else ("0", "1")
    place = case((seeded, last), else_=first)
    result = tool_inventory.page(
        db,
        rows,
        sort=sort,
        cursor=cursor,
        limit=limit,
        columns={
            "name": func.concat(
                place, func.lower(func.left(rows.c.name, 240)), type_=String
            ),
            # The rules of one server stay together, by name.
            "source": func.concat(
                place,
                func.lower(rows.c.source),
                literal("\x1f"),
                func.lower(func.left(rows.c.name, 240)),
                type_=String,
            ),
            "order": rows.c.priority,
            "action": rows.c.action,
            "tool": func.lower(rows.c.tool_name, type_=String),
        },
    )
    owner = {str(row["id"]): row["copy_key"] for row in result["items"]}
    if grouped:
        groups = {row["copy_key"]: row for row in result["items"] if row["copies"] > 1}
        if groups:
            routes = query.subquery().c
            # Include copies outside the search filter, just like the group size.
            for rule, key, server, name in db.execute(
                select(
                    routes.id,
                    routes.copy_key,
                    routes.mcp_server_id,
                    func.coalesce(routes.upstream_name, routes.tool_name),
                ).where(routes.copy_key.in_(list(groups)))
            ):
                owner[str(rule)] = key
                if server:
                    groups[key].setdefault("_routes", []).append((server, name))
    if cases and result["items"]:
        latest: dict[str, Any] = {}
        for rule, case_ in case_links(db, user, list(owner)).items():
            key = owner[rule] if grouped else rule
            if key not in latest or case_["time"] > latest[key]["time"]:
                latest[key] = case_
        for row in result["items"]:
            row["case"] = latest.get(row["copy_key"] if grouped else str(row["id"]))
    for row in result["items"]:
        row.pop("condition")
        if row.pop("caller_label") is not None:
            row["caller"] = subjects[str(row["id"])]
        # Several tools can meet different ends; their own rows say which.
        if row.get("copies", 1) == 1:
            row["effect"], row["effect_reason"] = _effect(row)
        for key in (
            "copy_key",
            "tool_enabled",
            "pinned",
            "tool_has_rules",
            "answered_first",
        ):
            del row[key]
    return result


def case_links(
    db: Session, user: models.User, ids: list[str], *, first: bool = False
) -> dict[str, Any]:
    """Link actual approval snapshots only, without looking at arguments."""
    a = models.ApprovalRequest
    key = a.rule_context["rule_id"].as_string()
    query = (
        select(key, a.id, a.requested_at)
        .where(
            a.account_id == user.account_id,
            key.in_(ids),
            a.item_kind.is_(None),
            visible_approval(None),
            console_inbox._routed(db, user),
        )
        .distinct(key)
        .order_by(key, a.requested_at if first else a.requested_at.desc(), a.id)
    )
    return {k: dict(id=i, time=t) for k, i, t in db.execute(query)}


def routes(db: Session, user: models.User) -> list[dict[str, Any]]:
    """One visible route per upstream identity. Never read credentials."""
    _, inventory = tool_inventory._routes(db, user, None, False)
    t = models.MCPTool
    query = (
        select(inventory, t.input_schema, t.updated_at)
        .join(t, t.id == inventory.c.id)
        .order_by(inventory.c.id)
    )
    return [dict(row) for row in db.execute(query).mappings()]


def configuration_rows(
    db: Session, account_id: UUID, *, lock: bool = False
) -> tuple[list[models.ToolConfiguration], list[models.ToolAccessRule]]:
    """Read the ordered scope once. Lock configurations before their rules."""
    c, r = models.ToolConfiguration, models.ToolAccessRule
    configs = (
        select(c)
        .where(c.account_id == account_id, c.managed_agent_id.is_(None))
        .order_by(c.id)
    )
    rules = select(r).where(r.account_id == account_id).order_by(r.priority, r.id)
    if lock:
        configs = configs.with_for_update().execution_options(populate_existing=True)
        rules = rules.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(configs)), list(db.scalars(rules))


def workflows(
    db: Session, account_id: UUID, *, lock: bool = False
) -> list[models.ApprovalWorkflow]:
    """Resolve only workflows belonging to this account."""
    w = models.ApprovalWorkflow
    query = (
        select(w)
        .where(w.account_id == account_id, w.workflow_type != MEMBER_RULE)
        .order_by(w.id)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def generated_routes(db: Session, account_id: UUID) -> set[UUID]:
    """Routes made for one owner question each, which nobody chose."""
    w = models.ApprovalWorkflow
    return set(
        db.scalars(
            select(w.id).where(
                w.account_id == account_id, generated_consent_route(account_id)
            )
        )
    )


def dependencies(db: Session, account_id: UUID) -> dict[UUID, list[str]]:
    """Include explicit routes and tool defaults inherited by approval rules."""
    c, r = models.ToolConfiguration, models.ToolAccessRule
    result: dict[UUID, list[str]] = {}
    for workflow, label in db.execute(
        select(c.approval_workflow_id, c.tool_name).where(
            c.account_id == account_id, c.approval_workflow_id.is_not(None)
        )
    ):
        if workflow is not None:
            result.setdefault(workflow, []).append(label)
    for workflow, label in db.execute(
        select(r.approval_workflow_id, func.coalesce(r.description, c.tool_name))
        .join(c, c.id == r.tool_configuration_id)
        .where(
            r.account_id == account_id,
            c.account_id == account_id,
            r.approval_workflow_id.is_not(None),
        )
    ):
        if workflow is not None:
            result.setdefault(workflow, []).append(label)
    return result


def replace_bindings(db: Session, account_id: UUID, old: UUID, new: UUID) -> None:
    """Stage both forms of explicit tool routing before deleting a workflow."""
    for model in (models.ToolAccessRule, models.ToolConfiguration):
        db.execute(
            update(model)
            .where(model.account_id == account_id, model.approval_workflow_id == old)
            .values(approval_workflow_id=new)
        )


def stage_rule(
    db: Session,
    account_id: UUID,
    target: dict[str, Any],
    ordered: Sequence[models.ToolAccessRule],
    draft: models.ToolAccessRule,
    existing: models.ToolAccessRule | None,
    *,
    remove: bool,
) -> UUID:
    """Stage exactly the reviewed order without committing intermediate tools."""
    config = target["config"]
    if not config:
        config, created = get_or_create_tool_configuration_sync(
            db,
            values={
                "account_id": account_id,
                "tool_name": target["name"],
                "tool_source": target["source"],
                "mcp_server_id": target.get("server_id"),
                "upstream_name": target.get("upstream"),
                "is_enabled": target["default_enabled"],
            },
        )
        if not created:
            raise ValueError("A configuration changed. Review matches again.")
    if remove:
        if not existing:
            raise ValueError("Rule unavailable.")
        db.delete(existing)
    for priority, rule in enumerate(ordered):
        if rule is draft:
            if existing is None:
                draft.tool_configuration_id = config.id
                db.add(draft)
            else:
                for key in (
                    "description",
                    "action",
                    "condition_expression",
                    "condition_type",
                    "approval_workflow_id",
                    "approval_behavior",
                    "is_enabled",
                ):
                    setattr(existing, key, getattr(draft, key))
                rule = existing
        rule.priority = priority
    db.flush()
    return draft.id


def routed_case(
    db: Session, user: models.User, case_id: UUID, *, reviewer: bool = False
) -> models.ApprovalRequest | None:
    """Exclude private consent, questions and requests routed elsewhere."""
    a = models.ApprovalRequest
    return db.scalar(
        select(a).where(
            a.id == case_id,
            a.account_id == user.account_id,
            a.item_kind.is_(None),
            ~crud_approval_request.asks_question(),
            visible_approval(None),
            true() if reviewer else console_inbox._routed(db, user),
        )
    )


def proposal(
    db: Session, user: models.User, case_id: UUID, *, submit: str | None = None
) -> models.AccessRequest | None:
    """Coalesce retries under the account lock. A proposal can never grant access."""
    r = models.AccessRequest
    if submit:
        access_request.lock_account(db, user.account_id)
    row = db.scalar(
        select(r).where(
            r.requester_id == user.id,
            r.account_id == user.account_id,
            r.case_id == case_id,
            r.state == "proposed",
        )
    )
    if row is None and submit:
        row = r(
            account_id=user.account_id,
            requester_id=user.id,
            case_id=case_id,
            tool_name=submit,
            state="proposed",
            reason="Review a hold for future calls to this tool.",
        )
        db.add(row)
        db.flush()
        access_request._notify(db, row, user.id)
    return row


def locked_account(db: Session, user: models.User) -> models.Account:
    """Refresh the scope under the shared account write lock."""
    account = models.Account
    return db.scalars(
        select(account)
        .where(account.id == user.account_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def agents(db: Session, account_id: UUID) -> list[tuple[UUID, str]]:
    """Resolve account-local names for governance defaults and exceptions."""
    agent = models.ManagedAgent
    return [
        (key, label)
        for key, label in db.execute(
            select(agent.id, agent.display_name)
            .where(agent.account_id == account_id)
            .order_by(agent.display_name, agent.id)
        )
    ]


def close_proposal(
    db: Session, row: models.AccessRequest, user: models.User, *, withdraw: bool
) -> None:
    """Record a review without granting access or changing the original case."""
    if row.state != "proposed" or (row.requester_id == user.id) != withdraw:
        raise ValueError("This proposal is no longer available.")
    row.state = "proposal_withdrawn" if withdraw else "proposal_reviewed"
    row.revision += 1
    row.decided_by = user.id
    access_request._notify(db, row, user.id)

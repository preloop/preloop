"""Read-only, membership-scoped directories for Agents and Connections."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    DateTime,
    String,
    Uuid,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session, defer, load_only

from preloop.models.crud.member_display import member_label, members_called
from preloop.models import crud, models
from preloop.models.crud import oauth_mcp_connection, tool_sets
from preloop.models.crud.access_request import digest
from preloop.models.crud.extension_approval import decode_cursor, encode_cursor
from preloop.plugins import account_hooks
from preloop.plugins.ci_authorization import can_administer_ci
from preloop.schemas.ci_administration import CiAdminKeyRead
from preloop.schemas.ci_principal import CiAction, CiGrant
from preloop.utils.permissions import user_holds_permission


def _page(
    db: Session,
    source: Any,
    filters: list[Any],
    order: Any,
    sort: str,
    count: bool,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    """Apply the same visibility predicate to pages and standalone totals."""
    if count:
        matched, total = db.execute(
            select(func.count().filter(*filters), func.count()).select_from(source)
        ).one()
        return dict(matched=matched, total=total)
    descending = sort.startswith("-")
    key = func.coalesce(func.lower(cast(order, String)), "")
    pos = tuple_(key, source.c.id)
    previous = decode_cursor(cursor, 3, max_value_length=2048)
    if previous:
        direction, value, row_id = previous
        if direction != sort:
            raise ValueError("Invalid cursor")
        filters.append(pos < (value, row_id) if descending else pos > (value, row_id))
    statement = (
        select(source, key.label("position"))
        .where(*filters)
        .order_by(
            key.desc() if descending else key,
            source.c.id.desc() if descending else source.c.id,
        )
    )
    rows = [dict(row) for row in db.execute(statement.limit(limit + 1)).mappings()]
    more = None
    if len(rows) > limit:
        rows.pop()
        more = encode_cursor([sort, rows[-1]["position"], rows[-1]["id"]])
    for row in rows:
        del row["position"]
    return {"items": rows, "nextCursor": more}


def _ci_ids(db: Session, actor: models.User) -> list[UUID]:
    """Check each grant against the installed policy after the human capability check."""
    account = crud.crud_account.get(db, id=actor.account_id)
    if not account or not account.is_active or not actor.is_active:
        return []
    p = models.CiPrincipal
    result = []
    for identity, data in db.execute(
        select(p.id, p.grant).where(p.account_id == actor.account_id)
    ):
        try:
            grant = CiGrant.model_validate(data)
        except ValueError:
            continue
        if can_administer_ci(
            actor, "view", grant, is_owner=account.primary_user_id == actor.id
        ):
            result.append(identity)
    return result


def _ci_source(db: Session, actor: models.User) -> Any:
    """One row per permitted identity, including those without usable keys."""
    p, k = models.CiPrincipal, models.ApiKey
    now = datetime.now(UTC).replace(tzinfo=None)
    keys = (
        select(
            k.ci_principal_id.label("principal"),
            func.max(k.last_used_at).label("last_use"),
            func.min(k.expires_at)
            .filter(k.is_active, k.expires_at > now)
            .label("expiry"),
            func.count()
            .filter(k.is_active, or_(k.expires_at.is_(None), k.expires_at > now))
            .label("usable"),
            func.count().filter(k.is_active, k.expires_at <= now).label("expired"),
        )
        .where(
            k.account_id == actor.account_id,
            k.credential_type == "restricted_ci",
            k.credential_version == 1,
        )
        .group_by(k.ci_principal_id)
        .subquery()
    )
    return (
        select(
            cast(p.id, String).label("id"),
            p.name,
            p.id.label("principal_id"),
            p.is_active,
            p.flow_id,
            p.credential_version,
            p.grant,
            p.repository_identifier,
            p.repository_binding["slug"].as_string().label("repository_slug"),
            p.repository_binding["tracker_type"].as_string().label("tracker_type"),
            case(
                (p.repository_binding["ci_project_selection"].as_boolean(), "shared"),
                else_="dedicated",
            ).label("binding_mode"),
            keys.c.last_use,
            keys.c.expiry,
            keys.c.expired,
            keys.c.usable,
            case(
                (p.flow_id.is_(None), "retired"),
                (~p.is_active, "paused"),
                (keys.c.usable > 0, "active"),
                (keys.c.expired > 0, "expired"),
                else_="no_key",
            ).label("state"),
        )
        .outerjoin(keys, p.id == keys.c.principal)
        .where(p.account_id == actor.account_id, p.id.in_(_ci_ids(db, actor)))
        .subquery()
    )


def ci_directory(
    db: Session,
    actor: models.User,
    *,
    count: bool,
    cursor: str | None,
    limit: int,
    query: str,
    state: str,
    action: str,
    expiry: str,
    sort: str,
    identify: str,
) -> dict[str, Any]:
    """Return safe binding, key, subscription and recent execution metadata."""
    caps = crud.crud_ci_administration.capabilities(db, actor=actor)
    if not caps.can_view or not caps.available:
        raise PermissionError
    source = _ci_source(db, actor)
    c = source.c
    filters = []
    if query:
        filters.append(
            or_(
                c.name.icontains(query, autoescape=True),
                c.repository_slug.icontains(query, autoescape=True),
            )
        )
    if state:
        filters.append(c.state == state)
    if identify:
        filters.append(c.id == identify)
    if action:
        filters.append(
            c.grant["actions"].as_string().contains(f'"{action}"', autoescape=True)
        )
    if expiry == "soon":
        filters.append(
            c.expiry <= datetime.now(UTC).replace(tzinfo=None) + timedelta(days=30)
        )
    elif expiry == "expired":
        filters.append(c.expired > 0)
    elif expiry == "none":
        filters.append(c.expiry.is_(None))
    page = _page(
        db,
        source,
        filters,
        {"repository": c.repository_slug, "state": c.state, "expiry": c.expiry}.get(
            sort.lstrip("-"), c.name
        ),
        sort,
        count,
        cursor,
        limit,
    )
    if not page.get("items"):
        return page
    rows = {r["principal_id"]: r for r in page["items"]}
    for item in rows.values():
        item["grant"] = CiGrant.model_validate(item["grant"]).model_dump(mode="json")
        item.update(
            retired=item["flow_id"] is None, keys=[], subscriptions=[], last_run=None
        )
        item["binding_mode"] = item["binding_mode"] or "dedicated"
    k = models.ApiKey
    for key in db.execute(
        select(
            k.ci_principal_id,
            k.id,
            k.ci_actions,
            k.is_active,
            k.expires_at,
            k.created_at,
            k.last_used_at,
        )
        .where(
            k.account_id == actor.account_id,
            k.credential_type == "restricted_ci",
            k.credential_version == 1,
            k.ci_principal_id.in_(rows),
        )
        .order_by(k.created_at.desc(), k.id)
    ):
        rows[key.ci_principal_id]["keys"].append(
            CiAdminKeyRead(
                id=key.id,
                actions=[
                    a
                    for a in key.ci_actions or []
                    if isinstance(a, str) and a in {action.value for action in CiAction}
                ],
                is_active=key.is_active,
                expires_at=key.expires_at,
                created_at=key.created_at,
                last_used_at=key.last_used_at,
            )
        )
    w = models.WebhookEndpoint
    for hook in db.execute(
        select(
            w.ci_principal_id,
            w.id,
            w.event_types,
            w.active,
            w.delivery_kind,
            w.dispatch_event_type,
        ).where(w.account_id == actor.account_id, w.ci_principal_id.in_(rows))
    ):
        rows[hook.ci_principal_id]["subscriptions"].append(
            dict(
                id=hook.id,
                events=hook.event_types,
                active=hook.active,
                kind=hook.delivery_kind,
                event=hook.dispatch_event_type,
            )
        )
    flow = models.Flow
    if not user_holds_permission(db, actor, "view_flows"):
        return page
    fields: tuple[Any, ...] = (flow.id, flow.name, flow.runner_pool, flow.account_id)
    flows = db.scalars(
        select(flow)
        .options(load_only(*fields))
        .where(
            flow.account_id == actor.account_id,
            flow.id.in_([r["flow_id"] for r in rows.values()]),
        )
    ).all()
    visible = {
        f.id: f
        for f in account_hooks.filter_viewable(
            db, actor, account_hooks.VISIBLE_FLOW, list(flows)
        )
    }
    for item in rows.values():
        linked = visible.get(item["flow_id"])
        if linked:
            item.update(
                flow_name=linked.name, runner_pool=linked.runner_pool or "server"
            )
    run = models.FlowExecution
    from preloop.services.member_scope import can_view_others_work

    if visible and can_view_others_work(db, actor):
        ordered = (
            select(
                run.ci_principal_id,
                run.id,
                run.flow_id,
                func.row_number()
                .over(
                    partition_by=run.ci_principal_id,
                    order_by=[run.created_at.desc(), run.id.desc()],
                )
                .label("rank"),
            )
            .where(run.ci_principal_id.in_(rows), run.flow_id.in_(visible))
            .subquery()
        )
        for execution in db.execute(select(ordered).where(ordered.c.rank == 1)):
            if execution.flow_id == rows[execution.ci_principal_id]["flow_id"]:
                rows[execution.ci_principal_id]["last_run"] = execution.id
    return page


def _agent_scope(db: Session, actor: models.User) -> Any:
    """Apply account sharing and per-resource authority before slicing."""
    a = models.ManagedAgent
    resource = account_hooks.VISIBLE_MANAGED_AGENT
    extra = account_hooks.extra_visible_ids(db, str(actor.account_id), resource)
    allowed = or_(a.account_id == actor.account_id, a.id.in_(list(extra)))
    if account_hooks.get_authorizer() is None:
        return allowed
    agents = db.scalars(select(a).where(allowed)).all()
    return a.id.in_(
        [a.id for a in account_hooks.filter_viewable(db, actor, resource, list(agents))]
    )


def _keys(
    db: Session, actor: models.User, admin: bool, *, agent_scope: Any = None
) -> Any:
    """Project explicit key bindings only. Names never establish ownership."""
    k, a, cred = models.ApiKey, models.ManagedAgent, models.ManagedAgentCredential
    binding = func.coalesce(
        cast(cred.managed_agent_id, String),
        k.context_data["managed_agent_id"].as_string(),
    )
    return (
        select(
            k.id,
            func.coalesce(cred.name, k.name).label("name"),
            k.user_id,
            k.tool_set_id,
            k.last_used_at,
            a.display_name.label("agent"),
            a.id.label("agent_id"),
            a.tool_set_id.label("agent_set"),
            case(
                (~k.is_active, "revoked"),
                (k.expires_at <= datetime.now(UTC).replace(tzinfo=None), "expired"),
                else_="active",
            ).label("state"),
        )
        .outerjoin(cred, and_(cred.account_id == k.account_id, cred.api_key_id == k.id))
        .outerjoin(
            a,
            and_(
                cast(a.id, String) == binding,
                a.account_id == k.account_id,
                agent_scope if agent_scope is not None else _agent_scope(db, actor),
            ),
        )
        .where(
            k.account_id == actor.account_id,
            or_(
                and_(k.credential_type == "legacy", k.credential_version.is_(None)),
                and_(
                    k.credential_type == "restricted_runtime",
                    k.credential_version == 1,
                    binding.is_not(None),
                )
                if admin
                else literal(False),
            ),
            k.ci_principal_id.is_(None),
            k.ci_actions.is_(None),
            k.context_data["flow_execution_id"].as_string().is_(None),
            or_(binding.is_(None), a.id.is_not(None)),
            true()
            if admin
            else and_(k.user_id == actor.id, a.owner_user_id == actor.id),
        )
        .subquery()
    )


def connections(
    db: Session,
    actor: models.User,
    *,
    admin: bool,
    count: bool,
    cursor: str | None,
    limit: int,
    query: str,
    kind: str,
    state: str,
    seen: str,
    sort: str,
    identify: str,
    agent: str,
    own: bool,
) -> dict[str, Any]:
    """Join authorized app memberships, assigned keys and restricted CI principals."""
    account = actor.account_id
    apps = (
        oauth_mcp_connection.connection_query(
            account_id=account,
            user_id=None if admin and not own else actor.id,
            include_status=True,
        )
        .order_by(None)
        .subquery()
        .c
    )
    empty_id = cast(literal(None), Uuid)
    empty_date = cast(literal(None), DateTime)
    sources = [
        select(
            func.concat("app:", apps.user_id, ":", apps.client_id).label("id"),
            literal("app").label("kind"),
            func.coalesce(apps.client_name, "Unnamed app").label("name"),
            apps.user_name.label("subject"),
            apps.user_id,
            apps.client_id,
            apps.tool_set_id,
            empty_id.label("agent_id"),
            empty_id.label("agent_set"),
            apps.first_use,
            apps.last_use,
            apps.tool_calls,
            case(
                (apps.usable, "active"),
                (~apps.member_active, "inactive"),
                else_="revoked",
            ).label("state"),
        )
    ]
    if admin or user_holds_permission(db, actor, "manage_own_agents"):
        k = _keys(db, actor, admin and not own).c
        sources.append(
            select(
                func.concat("key:", k.id),
                literal("key"),
                k.name,
                func.coalesce(k.agent, "Unassigned"),
                k.user_id,
                literal(None),
                k.tool_set_id,
                k.agent_id,
                k.agent_set,
                empty_date,
                k.last_used_at,
                literal(None),
                k.state,
            )
        )
    caps = crud.crud_ci_administration.capabilities(db, actor=actor)
    if caps.available and caps.can_view and not own:
        ci = _ci_source(db, actor).c
        sources.append(
            select(
                func.concat("ci:", ci.id),
                literal("ci"),
                ci.name,
                ci.repository_slug,
                empty_id,
                literal(None),
                empty_id,
                empty_id,
                empty_id,
                empty_date,
                ci.last_use,
                literal(None),
                ci.state,
            )
        )
    source = union_all(*sources).subquery()
    c = source.c
    filters = []
    if query:
        filters.append(
            or_(
                c.name.icontains(query, autoescape=True),
                c.subject.icontains(query, autoescape=True),
            )
        )
    if kind:
        filters.append(c.kind == kind)
    if identify:
        filters.append(c.id == identify)
    if agent:
        filters.append(
            and_(
                c.kind == "key",
                c.agent_id.is_(None)
                if agent == "unassigned"
                else cast(c.agent_id, String) == agent,
            )
        )
    _seen(filters, c.last_use, seen)
    if count:
        # State options share the search, kind, agent and time predicates. Keep
        # the unfiltered total independent of both those filters and pagination.
        totals = db.execute(
            select(c.state, func.count().filter(*filters), func.count())
            .select_from(source)
            .group_by(c.state)
        ).all()
        states = {name: n for name, n, _ in totals if n}
        return dict(
            matched=sum(states.values())
            if state in ("", "all")
            else states.get(state, 0),
            total=sum(n for _, _, n in totals),
            states=states,
            ci=caps.available and caps.can_view,
            can_manage=tool_sets.can_manage(db, actor),
        )
    order: ColumnElement[Any] = {
        "state": c.state,
        "kind": c.kind,
        "subject": c.subject,
        "seen": c.last_use,
    }.get(sort.lstrip("-"), c.name)
    if state == "all":
        # Include the group in the cursor key so either sort direction keeps
        # working connections first and revocations last across page boundaries.
        first, last = ("2", "0") if sort.startswith("-") else ("0", "2")
        rank = case(
            (c.state == "active", first), (c.state == "revoked", last), else_="1"
        )
        order = func.concat(rank, "/", cast(order, String))
    elif state:
        filters.append(c.state == state)
    page = _page(db, source, filters, order, sort, False, cursor, limit)
    rows = page["items"]
    members = tool_sets.member_assignment_sources(
        db, account, {r["user_id"] for r in rows if r["user_id"]}
    )
    sets = {sid for r in rows for sid in (r["agent_set"], r["tool_set_id"]) if sid}
    sets.update(s.tool_set_id for group in members.values() for s in group)
    names = tool_sets.set_names(db, account, sets)
    for row in rows:
        row["own"] = row["user_id"] == actor.id
        row["direct"] = names.get(row["tool_set_id"])
        row["inherited"] = [
            dict(source=s.source, label=s.label, name=names.get(s.tool_set_id))
            for s in members.get(row["user_id"], [])
        ]
        if row["agent_set"]:
            row["inherited"].append(
                dict(
                    source="agent",
                    label=row["subject"],
                    name=names.get(row["agent_set"]),
                )
            )
    return page


def _seen(filters: list[Any], column: Any, seen: str) -> None:
    """Translate relative filters to UTC without moving data to the client."""
    minutes = {
        "last_10_minutes": 10,
        "last_1_hour": 60,
        "last_24_hours": 1440,
        "last_7_days": 10080,
    }
    if seen == "never":
        filters.append(column.is_(None))
    elif seen in minutes:
        filters.append(
            column
            >= datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=minutes[seen])
        )


def _agent_rows(actor: models.User, agent_scope: Any) -> Any:
    """Fold only authenticated links. Every unlinked candidate keeps its own id."""
    from .claude_org_seat import visible_agent_identity

    a, c, d, u = (
        models.ManagedAgent,
        models.DiscoveredAgentCandidate,
        models.DiscoveryDevice,
        models.User,
    )
    account = actor.account_id
    reports = (
        select(
            c.id,
            c.managed_agent_id,
            c.agent_kind,
            c.status,
            c.display_name,
            c.first_seen_at,
            c.last_seen_at,
            func.coalesce(d.label, d.hostname, c.hostname).label("device"),
            d.reported_by_user_id,
            d.reported_at,
            c.workstation_fingerprint,
            c.agent_version,
            c.mcp_server_count,
            c.reported_enrolled,
            c.cli_version,
            member_label(u).label("reporter"),
            func.row_number()
            .over(
                partition_by=c.managed_agent_id, order_by=[c.last_seen_at.desc(), c.id]
            )
            .label("rank"),
            func.count().over(partition_by=c.managed_agent_id).label("reports"),
        )
        .outerjoin(
            d,
            and_(
                d.account_id == account,
                d.workstation_fingerprint == c.workstation_fingerprint,
            ),
        )
        .outerjoin(u, and_(u.id == d.reported_by_user_id, u.account_id == account))
        .where(c.account_id == account)
        .cte()
    )
    r = reports.c
    facts = [
        r.id.label("candidate_id"),
        r.reported_by_user_id,
        r.reporter,
        r.workstation_fingerprint,
        r.agent_version,
        r.mcp_server_count,
        r.reported_enrolled,
        r.cli_version,
        r.first_seen_at,
        r.last_seen_at,
        r.reported_at,
    ]
    local = a.account_id == account
    managed = (
        select(
            cast(a.id, String).label("id"),
            a.display_name.label("name"),
            a.agent_kind,
            case((local, a.enrolled_via), else_="shared").label("source"),
            case((local, a.lifecycle_state), else_="shared").label("state"),
            member_label(u).label("owner"),
            u.id.label("owner_id"),
            func.coalesce(r.device, case((local, a.enrollment_hostname))).label(
                "device"
            ),
            # A configuration report observes discovery, not agent activity.
            case((local, a.last_seen_at)).label("seen"),
            case((local, cast(a.tags, String))).label("tags"),
            a.id.label("agent_id"),
            r.reports,
            *facts,
        )
        .outerjoin(reports, and_(r.managed_agent_id == a.id, r.rank == 1, local))
        .outerjoin(u, and_(u.id == a.owner_user_id, u.account_id == account, local))
        .where(agent_scope, visible_agent_identity(account, agent_scope))
    )
    discovered = select(
        func.concat("candidate:", r.id),
        func.coalesce(r.display_name, r.agent_kind),
        r.agent_kind,
        literal("discovery"),
        # The same rule the compliance check counts by: an agent that once
        # enrolled is not waiting to be onboarded.
        case((r.status.in_(("ignored", "onboarded")), r.status), else_="discovered"),
        literal(None),
        cast(literal(None), Uuid),
        r.device,
        r.last_seen_at,
        literal(None),
        cast(literal(None), Uuid),
        literal(1),
        *facts,
    ).where(r.managed_agent_id.is_(None))
    return managed.union_all(discovered).subquery()


#: Orders over stored all-time totals. The last two reveal spend.
USAGE_SORTS = ("requests", "tokens", "spend", "unsubscribed")
_SPEND_SORTS = USAGE_SORTS[2:]


def _usage_sorts(db: Session, cost_access: Any) -> list[str]:
    """Name the usage orders this reader can have now.

    None while the stored totals are still being counted: ranking agents would
    then mean adding up the account's whole request history on every page.
    """
    if not crud.crud_managed_agent.stored_usage_ready(db):
        return []
    allowed = cost_access is not None and cost_access.cost
    return [name for name in USAGE_SORTS if allowed or name not in _SPEND_SORTS]


def _usage_key(
    db: Session,
    actor: models.User,
    row_id: ColumnElement[Any],
    measure: str,
    sort: str,
    cost_access: Any,
) -> ColumnElement[Any]:
    """Order rows by the same figure the list prints for each agent.

    Agents without a figure stay last in both directions. That covers shared
    agents, discovery reports, unpriced use and spend the reader may not see.
    """
    figures = {
        usage.agent_id: getattr(usage, measure)
        for usage in crud.crud_managed_agent.stored_usage_figures(
            db, account_id=str(actor.account_id)
        )
        if measure not in _SPEND_SORTS or cost_access.in_scope(usage.owner_id)
    }
    last = "" if sort.startswith("-") else "z"
    # Pages compare text keys, so equal widths keep numeric order.
    known = {
        agent_id: f"{figure:024.6f}"
        for agent_id, figure in figures.items()
        if figure is not None
    }
    if not known:
        return literal(last)
    return case(known, value=row_id, else_=last)


def agents(
    db: Session,
    actor: models.User,
    *,
    count: bool,
    cursor: str | None,
    limit: int,
    sort: str,
    query: str,
    kind: str,
    source: str,
    state: str,
    owner: str,
    seen: str,
    coverage: str,
    group: bool,
    identify: str,
    manage_all: bool,
    admin: bool,
    cost_access: Any = None,
) -> dict[str, Any]:
    """Page stable row ids before enriching managed summaries and credentials.

    ``cost_access`` tells whose spend the reader may see. Without it the list
    cannot be ordered by an amount, because the order alone would reveal it.
    """
    # Optional authorizers inspect every candidate. Reuse this exact predicate
    # for the key previews, only within the same request and database session.
    agent_scope = _agent_scope(db, actor)
    rows = _agent_rows(actor, agent_scope)
    c = rows.c
    filters = []
    # A shown name can hold spaces: owner:"Jane Doe".
    for term in re.findall(r'owner:"[^"]*"|\S+', query):
        if term.startswith("owner:"):
            called = term[6:].strip('"')
            filters.append(c.owner_id.in_(members_called(actor.account_id, called)))
        elif term.startswith(("tags:", "tag:")):
            tag, _, value = term.split(":", 1)[1].partition("=")
            from sqlalchemy.dialects.postgresql import JSONB

            filters.append(cast(c.tags, JSONB).contains({tag: value or "true"}))
        else:
            filters.append(
                or_(
                    *(
                        col.icontains(term, autoescape=True)
                        for col in (
                            c.name,
                            c.tags,
                            c.device,
                            c.agent_kind,
                            c.source,
                            c.owner,
                        )
                    )
                )
            )
    for field, value in (
        (c.source, source),
        (c.state, state),
        (c.id, identify),
    ):
        if value:
            filters.append(field == value)
    if owner:
        filters.append(c.owner_id.in_(members_called(actor.account_id, owner)))
    if kind:
        filters.append(c.agent_kind.in_(kind.split(",")))
    _seen(filters, c.seen, seen)
    if coverage:
        reported = and_(
            c.reported_at.is_not(None),
            c.reported_at >= datetime.now(UTC) - timedelta(days=7),
            c.device.is_not(None),
        )
        filters.append(reported if coverage == "reported" else ~reported)
    if count:
        # Keep the filter choices unfiltered, and the per-kind counts filtered.
        # All three come from a single scan of the same visible rows.
        totals = db.execute(
            select(
                c.agent_kind,
                c.source,
                func.count().filter(*filters).label("matches"),
                func.count().label("size"),
                func.count(c.agent_id).label("managed"),
            )
            .select_from(rows)
            .group_by(c.agent_kind, c.source)
            .order_by(c.agent_kind, c.source)
        ).all()
        page: dict[str, Any] = {
            "matched": sum(row.matches for row in totals),
            "total": sum(row.size for row in totals),
            # The rest of the total is discovered and not onboarded.
            "managed": sum(row.managed for row in totals),
            "kinds": list(dict.fromkeys(row.agent_kind for row in totals)),
            "sources": sorted({row.source for row in totals}),
            "usage_sort": _usage_sorts(db, cost_access),
        }
        if group:
            groups: dict[str, int] = {}
            for agent_kind, _, matches, _, _ in totals:
                if matches:
                    groups[agent_kind] = groups.get(agent_kind, 0) + matches
            page["groups"] = groups
        return page
    key = {
        "name": c.name,
        "state": c.state,
        "owner": c.owner,
        "kind": c.agent_kind,
        "source": c.source,
        "device": c.device,
    }.get(sort.lstrip("-"), c.seen)
    measure = sort.lstrip("-")
    if measure in USAGE_SORTS:
        if measure not in _usage_sorts(db, cost_access):
            raise ValueError("Usage order is not available")
        key = _usage_key(db, actor, c.id, measure, sort, cost_access)
    if group:
        key = func.concat(c.agent_kind, "/", cast(key, String))
    page = _page(db, rows, filters, key, sort, False, cursor, limit)
    page_rows = page["items"]
    caller_can_manage = user_holds_permission(db, actor, "manage_own_agents")
    for item in page_rows:
        item.pop("tags")
        owner_id = item["owner_id"] if item["agent_id"] else item["reported_by_user_id"]
        item["manageable"] = (
            item["state"] != "shared"
            and caller_can_manage
            and (manage_all or owner_id == actor.id)
        )
        item["connections"] = []
    by_id = {
        r["agent_id"]: r for r in page_rows if r["agent_id"] and r["state"] != "shared"
    }
    if by_id and (admin or caller_can_manage):
        k = _keys(db, actor, admin, agent_scope=agent_scope).c
        # Keep the payload bounded even after years of credential rotation.
        # Rank after applying the viewer's key and agent visibility predicates.
        states = ("active", "expired", "revoked")
        ranked = (
            select(
                k.agent_id,
                k.id,
                k.name,
                k.last_used_at,
                k.state,
                func.row_number()
                .over(
                    partition_by=k.agent_id,
                    order_by=(
                        case(
                            (k.state == "active", 0), (k.state == "expired", 1), else_=2
                        ),
                        k.last_used_at.desc().nullslast(),
                        k.id,
                    ),
                )
                .label("position"),
                *(
                    func.count()
                    .filter(k.state == name)
                    .over(partition_by=k.agent_id)
                    .label(name)
                    for name in states
                ),
            )
            .where(k.agent_id.in_(by_id))
            .subquery()
        )
        for match in db.execute(
            select(ranked).where(ranked.c.position <= 2).order_by(ranked.c.position)
        ):
            if match.position == 1:
                by_id[match.agent_id]["connection_counts"] = {
                    name: match._mapping[name]
                    for name in states
                    if match._mapping[name]
                }
            by_id[match.agent_id]["connections"].append(
                dict(
                    id=match.id,
                    name=match.name,
                    last_use=match.last_used_at,
                    state=match.state,
                )
            )
    return page


def discovery_summary(
    db: Session,
    actor: models.User,
    *,
    include_fleet: bool,
    admin: bool,
    require_evidence: bool = False,
) -> dict[str, Any]:
    """Read waiting work independently of list filters and omit unavailable sources."""
    from preloop.models.crud import discovery_rule
    from preloop.services.agent_policy import build_inventory

    account = actor.account_id
    if not user_holds_permission(db, actor, "manage_agents"):
        return {}
    types = build_inventory(
        crud.crud_agent_approval.sightings(
            db, account_id=account, include_runner_versions=admin
        ),
        crud.crud_agent_approval.list_for_account(db, account_id=account),
    )
    # As in Inbox, merely seeing an agent type does not request a decision.
    ruled = discovery_rule.get(db, account) is not None
    pending = [
        t["agent_kind"]
        for t in types
        if t["verdict"] == "needs_decision"
        and (ruled or (t["decision"] and t["decision"].approval_state == "approved"))
    ]
    result: dict[str, Any] = dict(
        types=pending,
        definitions=crud.crud_discovered_extension.count_waiting(
            db, account_id=account, require_evidence=require_evidence
        ),
    )
    if include_fleet:
        device = models.ExpectedDevice
        absent = device.last_reported_at.is_(None)
        total, missing, missing_device = db.execute(
            select(
                func.count(),
                func.count().filter(absent),
                func.min(device.device_ref_hash).filter(absent),
            ).where(device.account_id == account)
        ).one()
        if total:
            result.update(
                machines=total, missing=missing, missing_device=missing_device
            )
        delivery = models.ExtensionPolicyDelivery
        failed, failed_device = db.execute(
            select(func.count(), func.min(delivery.workstation_fingerprint)).where(
                delivery.account_id == account,
                delivery.agent_kind == "claude_code",
                delivery.state == "not_delivered",
            )
        ).one()
        result.update(failed=failed, failed_device=failed_device)
    return result


def setup(
    db: Session, actor: models.User, *, selection: UUID | None, connection: str
) -> dict[str, Any]:
    """Resolve the actual endpoint ceiling without minting a key or replaying a call."""
    account = actor.account_id
    admin = tool_sets.can_manage(db, actor)
    bound = None
    agent_id = None
    observed = None
    first_use = None
    calls = None
    if connection:
        if connection.startswith("key:") and user_holds_permission(
            db, actor, "manage_own_agents"
        ):
            k = _keys(db, actor, False).c
            chosen = db.execute(
                select(k).where(k.id == UUID(connection[4:]), k.state == "active")
            ).one_or_none()
            if chosen is None:
                raise LookupError
            bound = chosen.tool_set_id
            agent_id = chosen.agent_id
            observed = chosen.last_used_at
        elif connection.startswith("app:" + str(actor.id) + ":"):
            client_id = connection.split(":", 2)[2]
            app = oauth_mcp_connection.connection_query(
                account_id=account, user_id=actor.id, include_status=True
            ).subquery()
            grant = db.execute(
                select(app).where(app.c.client_id == client_id, app.c.usable)
            ).one_or_none()
            if grant is None:
                raise LookupError
            bound = grant.tool_set_id
            calls = grant.tool_calls
            observed = grant.last_use
            first_use = grant.first_use
        else:
            raise LookupError
    sources = tool_sets.assignment_sources(
        db, account, user_id=actor.id, agent_id=agent_id, bound_id=bound
    )
    t = models.ToolSet
    from .server_access import hidden_sets

    stmt = select(t.id, t.name, t.slug).where(
        t.account_id == account, t.enabled, t.id.not_in(hidden_sets(db, actor))
    )
    if bound:
        stmt = stmt.where(t.id == bound)
    elif not admin:
        stmt = stmt.where(t.id.in_([s.tool_set_id for s in sources]))
    choices = [dict(row) for row in db.execute(stmt.order_by(t.name, t.id)).mappings()]
    picked = selection or bound
    selected = next((x for x in choices if x["id"] == picked), None)
    if picked and not selected:
        raise LookupError
    surface = tool_sets.resolve(
        db,
        account,
        bound,
        selected["slug"] if selected else None,
        user_id=actor.id,
        agent_id=agent_id,
    )
    if surface and not all(s.enabled for s in [surface, *surface.inherited]):
        raise LookupError
    server, tool = models.MCPServer, models.MCPTool
    # Match the inventory's upstream identity, including legacy prefixed rows.
    config = models.ToolConfiguration
    exposed = case(
        (func.coalesce(server.tool_prefix, "") == "", tool.name),
        else_=server.tool_prefix + "_" + tool.name,
    )
    disabled = (
        select(config.id)
        .where(
            config.account_id == account,
            config.mcp_server_id == server.id,
            config.tool_source == "mcp",
            config.managed_agent_id.is_(None),
            config.is_enabled.is_(False),
            or_(
                config.upstream_name == tool.name,
                and_(config.upstream_name.is_(None), config.tool_name == exposed),
            ),
        )
        .correlate(server, tool)
        .exists()
    )
    eligible = set()
    for server_id, name in db.execute(
        select(tool.mcp_server_id, tool.name)
        .join(server, server.id == tool.mcp_server_id)
        .where(
            server.account_id == account,
            server.status != "disabled",
            ~tool.shadowed,
            ~disabled,
        )
    ):
        if surface is None or surface.allows(server_id, name):
            eligible.add(server_id)
    visible = account_hooks.filter_viewable(
        db,
        actor,
        account_hooks.VISIBLE_MCP_SERVER,
        list(
            db.scalars(
                select(server)
                .options(defer(server.auth_config))
                .where(server.id.in_(eligible), server.account_id == account)
                .order_by(server.name, server.id)
            )
        ),
    )
    from preloop.models.crud.upstream_connections import _sign_in, _sign_in_fields

    upstream = models.UpstreamConnection
    assignment = models.UpstreamAssignment
    personal = [svc.id for svc in visible if svc.connection_mode == "per_member"]
    statuses: dict[UUID, dict[str, Any]] = {}
    if personal and not agent_id:
        for record in db.execute(
            select(
                upstream.server_id,
                *_sign_in_fields(),
                upstream.version,
                upstream.provider_identity,
            ).where(upstream.server_id.in_(personal), upstream.user_id == actor.id)
        ):
            statuses[record.server_id] = dict(
                **_sign_in(record)._asdict(),
                revision=record.version,
                provider_identity=record.provider_identity
                if record.state == "connected"
                else None,
            )
    elif personal:
        providers = {svc.id: svc for svc in visible}
        member = models.User
        for binding_row in db.execute(
            select(
                assignment.server_id,
                assignment.id.label("assignment_id"),
                assignment.mode,
                upstream.id.label("grant_id"),
                upstream.authorization_id,
                upstream.is_service_key,
                assignment.consented_at,
                *_sign_in_fields(),
                upstream.version,
                upstream.user_id,
                upstream.agent_id,
                member.is_active,
            )
            .join(
                upstream,
                and_(
                    assignment.connection_id == upstream.id,
                    assignment.server_id == upstream.server_id,
                ),
            )
            .outerjoin(
                member,
                and_(member.id == upstream.user_id, member.account_id == account),
            )
            .where(assignment.agent_id == agent_id, assignment.server_id.in_(personal))
        ):
            svc = providers[binding_row.server_id]
            service = binding_row.mode == "service"
            valid = (
                service
                and binding_row.agent_id == agent_id
                and not binding_row.user_id
                and (not binding_row.is_service_key or svc.auth_type == "oauth")
            ) or (
                not binding_row.is_service_key
                and binding_row.is_active
                and (
                    binding_row.mode == "member"
                    or (binding_row.mode == "owner" and binding_row.user_id == actor.id)
                )
            )
            statuses[binding_row.server_id] = dict(
                assignment=binding_row.mode,
                consented=bool(binding_row.consented_at),
                revision=binding_row.version,
                # Versions can repeat on replacement. Compare the binding without
                # disclosing the grant, authorization or selected member.
                binding_revision=digest(
                    svc.grant_revision,
                    binding_row.assignment_id,
                    binding_row.grant_id,
                    binding_row.authorization_id,
                    binding_row.consented_at,
                    binding_row.is_service_key,
                ),
                state=binding_row.state if valid else "disconnected",
            )
            if valid and service:
                statuses[svc.id]["credential_kind"] = (
                    "key"
                    if binding_row.is_service_key or svc.auth_type != "oauth"
                    else "oauth"
                )
            if valid and admin and service and not binding_row.is_service_key:
                statuses[binding_row.server_id]["sign_in_error"] = _sign_in(
                    binding_row
                ).sign_in_error
    servers = []
    for svc in visible:
        info: dict[str, Any] = dict(
            id=svc.id, name=svc.name, mode=svc.connection_mode, auth=svc.auth_type
        )
        if svc.connection_mode == "per_member":
            info.update(
                statuses.get(
                    svc.id,
                    dict(assignment="unassigned")
                    if agent_id
                    else dict(state="disconnected"),
                )
            )
        servers.append(info)
    return dict(
        member=actor.id,
        can_preview=admin,
        sets=choices,
        bound=bound,
        agent_id=agent_id,
        slug=selected["slug"] if selected else None,
        servers=servers,
        checked_at=datetime.now(UTC),
        first_use=first_use,
        last_use=observed,
        tool_calls=calls,
    )

"""Scoped graph projection behind Home > Map and its table twin.

One read answers both representations: the same node ids, lane totals, gaps
and revision. Nodes keep their slot by ``(created_at, id)`` so a node that
appears while someone is reading is appended and nothing already drawn moves.
Every collection is filtered by the caller's permitted kinds, member scope and
the resource authorizer before it is counted or paged.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Iterable, Literal, Sequence
from uuid import UUID

from sqlalchemy import false, func, or_, select
from sqlalchemy.orm import Session, lazyload

from preloop.models import models
from preloop.models.crud.owner_consent import visible_approval
from preloop.plugins import account_hooks

Kind = Literal[
    "person", "device", "expected", "agent", "discovered", "rule", "server", "model",
    "flow",
]  # fmt: skip
Lane = Literal["people_devices", "agents", "rules", "tools_models", "work"]
Evidence = Literal["configured", "effective", "observed"]
SignIn = Literal["own", "shared", "unknown"]

LANES: dict[Lane, tuple[Kind, ...]] = {
    "people_devices": ("person", "device", "expected"),
    "agents": ("agent", "discovered"),
    "rules": ("rule",),
    "tools_models": ("server", "model"),
    "work": ("flow",),
}
KIND_LANE: dict[Kind, Lane] = {k: lane for lane, ks in LANES.items() for k in ks}
PAGE = 50
#: Authorizer-filtered totals are counted exactly up to this many candidates.
EXACT_SCAN = 5000

_VISIBILITY = {
    "agent": account_hooks.VISIBLE_MANAGED_AGENT,
    "server": account_hooks.VISIBLE_MCP_SERVER,
    "model": account_hooks.VISIBLE_AI_MODEL,
    "flow": account_hooks.VISIBLE_FLOW,
}


@dataclass
class MapScope:
    """Who is reading and which slice of the account they may see.

    Attributes:
        user: Effective account membership.
        kinds: Kinds the caller may read, already intersected with navigation.
        owner_id: Member scope; only this person's own objects when set.
        person_id: Optional explicit person filter chosen on the page.
        since: Start of the observed window.
        include_idle: Keep configured nodes without activity in the window.
        consent_viewer: Human membership allowed to see its own private consents.
        can_read_requests: Whether held request facts may be shown.
    """

    user: models.User
    kinds: set[Kind]
    owner_id: UUID | None = None
    person_id: UUID | None = None
    since: datetime = field(default_factory=lambda: datetime.now(UTC) - timedelta(30))
    include_idle: bool = True
    can_read_requests: bool = False
    consent_viewer: UUID | None = None

    @property
    def account_id(self) -> Any:
        """The selected membership's account."""
        return self.user.account_id

    @property
    def subject(self) -> UUID | None:
        """The person every person-scoped read narrows to."""
        return self.owner_id or self.person_id


@dataclass(frozen=True)
class MapNode:
    """One object on the map and in the table, under one stable id."""

    id: str
    kind: Kind
    lane: Lane
    name: str
    state: str
    detail: str
    sign_in: SignIn | None = None
    href: str | None = None
    name_is_default: bool | None = None


@dataclass(frozen=True)
class MapEdge:
    """A labelled relationship. Observed calls never prove current permission."""

    source: str
    target: str
    relationship: str
    evidence: Evidence
    sign_in: SignIn


@dataclass
class KindPage:
    """A cursor page of one kind with its exact or lower-bound total."""

    kind: Kind
    total: int
    exact: bool
    nodes: list[MapNode]
    next_cursor: str | None


@dataclass(frozen=True)
class Gaps:
    """What the map cannot vouch for, stated as counts."""

    unknown: int
    discovered: int
    uncovered: int
    expected: int | None
    reporting_at: datetime | None


def node_id(kind: Kind, ident: Any) -> str:
    """Stable id shared by the graph, the table, the URL and the drawer."""
    return f"{kind}:{ident}"


def parse_node_id(value: str) -> tuple[Kind, UUID]:
    """Split a node id, rejecting unknown kinds and malformed identifiers.

    Raises:
        ValueError: The id is not one this projection issues.
    """
    kind, _, raw = value.partition(":")
    if kind not in KIND_LANE:
        raise ValueError("Unknown node kind.")
    return kind, UUID(raw)  # type: ignore[return-value]


def _encode(created: datetime, ident: Any) -> str:
    raw = json.dumps([created.isoformat(), str(ident)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(cursor: str) -> tuple[datetime, UUID]:
    padded = cursor + "=" * (-len(cursor) % 4)
    created, ident = json.loads(base64.urlsafe_b64decode(padded))
    return datetime.fromisoformat(created), UUID(ident)


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _query(db: Session, scope: MapScope, kind: Kind) -> Any:
    """Base statement for one kind: account, member scope and live rows only."""
    account = scope.account_id
    subject = scope.subject
    stmt: Any
    if kind == "person":
        m, p = models.User, models.Person
        stmt = (
            select(m)
            .join(p, p.id == m.person_id)
            .where(
                m.account_id == account,
                m.membership_kind == "direct",
                m.is_active.is_(True),
                p.identity_status != "quarantined",
            )
        )
        return stmt.where(m.id == subject) if subject else stmt
    if kind == "device":
        d = models.DiscoveryDevice
        stmt = select(d).where(d.account_id == account)
        return stmt.where(d.reported_by_user_id == subject) if subject else stmt
    if kind == "expected":
        e = models.ExpectedDevice
        # Only machines that never reported: reporting ones are devices.
        stmt = select(e).where(e.account_id == account, e.last_reported_at.is_(None))
        return stmt.where(false()) if subject else stmt
    if kind == "agent":
        a = models.ManagedAgent
        stmt = select(a).where(
            a.account_id == account, a.lifecycle_state != "decommissioned"
        )
        if subject:
            stmt = stmt.where(a.owner_user_id == subject)
        if not scope.include_idle:
            stmt = stmt.where(a.last_seen_at >= _naive(scope.since))
        return stmt
    if kind == "discovered":
        c = models.DiscoveredAgentCandidate
        stmt = select(c).where(
            c.account_id == account,
            c.status == "new",
            c.managed_agent_id.is_(None),
        )
        return stmt.where(false()) if subject else stmt
    if kind == "rule":
        r = models.ToolAccessRule
        return select(r).where(r.account_id == account)
    if kind == "server":
        s = models.MCPServer
        return select(s).where(s.account_id == account)
    if kind == "model":
        m2 = models.AIModel
        return select(m2).where(m2.account_id == account)
    f = models.Flow
    stmt = select(f).where(f.account_id == account, f.is_preset.is_(False))
    return stmt.where(f.created_by_user_id == subject) if subject else stmt


def _model(kind: Kind) -> Any:
    return {
        "person": models.User,
        "device": models.DiscoveryDevice,
        "expected": models.ExpectedDevice,
        "agent": models.ManagedAgent,
        "discovered": models.DiscoveredAgentCandidate,
        "rule": models.ToolAccessRule,
        "server": models.MCPServer,
        "model": models.AIModel,
        "flow": models.Flow,
    }[kind]


def _visible(db: Session, scope: MapScope, kind: Kind, rows: Sequence[Any]) -> list:
    resource = _VISIBILITY.get(kind)
    if resource is None:
        return list(rows)
    return account_hooks.filter_viewable(db, scope.user, resource, rows)


def count_kind(db: Session, scope: MapScope, kind: Kind) -> tuple[int, bool]:
    """Count one kind after authorization.

    Returns:
        The total and whether it is exact. Without a resource authorizer the
        SQL count is exact. With one, candidates are authorized in batches up
        to ``EXACT_SCAN``; past that the figure is a lower bound.
    """
    stmt = _query(db, scope, kind)
    if kind not in _VISIBILITY or account_hooks.get_authorizer() is None:
        total = db.scalar(select(func.count()).select_from(stmt.subquery()))
        return int(total or 0), True
    model = _model(kind)
    seen = 0
    visible = 0
    while seen < EXACT_SCAN:
        rows = db.scalars(
            stmt.options(lazyload("*")).order_by(model.id).offset(seen).limit(500)
        ).all()
        visible += len(_visible(db, scope, kind, rows))
        seen += len(rows)
        if len(rows) < 500:
            return visible, True
    return visible, False


def page_kind(
    db: Session,
    scope: MapScope,
    kind: Kind,
    cursor: str | None = None,
    limit: int = PAGE,
) -> tuple[list[Any], str | None]:
    """Read one slot-ordered page of authorized rows.

    Args:
        db: Request session.
        scope: Reader and filters.
        kind: Collection to page.
        cursor: Opaque position returned by the previous page.
        limit: Page size, at most ``PAGE``.

    Returns:
        Rows in ``(created_at, id)`` order and the next cursor, if any.
    """
    model = _model(kind)
    stmt = _query(db, scope, kind).options(lazyload("*"))
    if cursor:
        created, ident = _decode(cursor)
        stmt = stmt.where(
            or_(
                model.created_at > created,
                (model.created_at == created) & (model.id > ident),
            )
        )
    stmt = stmt.order_by(model.created_at, model.id)
    rows: list[Any] = []
    last: Any = None
    offset = 0
    limit = min(limit, PAGE)
    while len(rows) < limit:
        batch = db.scalars(stmt.offset(offset).limit(limit + 1)).all()
        if not batch:
            break
        for row in batch:
            last = row
            offset += 1
            if _visible(db, scope, kind, [row]):
                rows.append(row)
                if len(rows) == limit:
                    break
        if len(batch) <= limit and len(rows) < limit:
            last = None
            break
    more = last is not None and len(rows) == limit
    if more:
        nxt = db.scalars(
            stmt.where(
                or_(
                    model.created_at > last.created_at,
                    (model.created_at == last.created_at) & (model.id > last.id),
                )
            ).limit(1)
        ).first()
        more = nxt is not None
    return rows, _encode(last.created_at, last.id) if more else None


def _server_facts(
    db: Session, account_id: Any, ids: list[Any]
) -> dict[Any, tuple[int, int]]:
    """Tool and rule counts per server, in two grouped reads."""
    if not ids:
        return {}
    t, c, r = models.MCPTool, models.ToolConfiguration, models.ToolAccessRule
    tools = dict(
        db.execute(
            select(t.mcp_server_id, func.count())
            .where(t.mcp_server_id.in_(ids))
            .group_by(t.mcp_server_id)
        )
        .tuples()
        .all()
    )
    rules = dict(
        db.execute(
            select(c.mcp_server_id, func.count(r.id))
            .join(r, r.tool_configuration_id == c.id)
            .where(c.mcp_server_id.in_(ids), r.account_id == account_id)
            .group_by(c.mcp_server_id)
        )
        .tuples()
        .all()
    )
    return {i: (int(tools.get(i, 0)), int(rules.get(i, 0))) for i in ids}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _held_by_rule(db: Session, scope: MapScope, ids: list[str]) -> dict[str, int]:
    if not ids:
        return {}
    a = models.ApprovalRequest
    rule = a.rule_context["rule_id"].astext
    return {
        str(k): int(v)
        for k, v in db.execute(
            select(rule, func.count())
            .where(
                a.account_id == scope.account_id,
                visible_approval(scope.consent_viewer),
                a.status == "pending",
                rule.in_(ids),
            )
            .group_by(rule)
        ).all()
    }


def project(db: Session, scope: MapScope, kind: Kind, rows: list[Any]) -> list[MapNode]:
    """Turn rows of one kind into nodes with plain state and detail words."""
    lane = KIND_LANE[kind]
    out: list[MapNode] = []
    if kind == "person":
        people = {
            p.id: p
            for p in db.scalars(
                select(models.Person).where(
                    models.Person.id.in_([r.person_id for r in rows])
                )
            )
        }
        for r in rows:
            p = people.get(r.person_id)
            name = (p and (p.full_name or p.username)) or "Member"
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    name,
                    "Active",
                    "Own sign-in",
                    "own",
                    f"/console/people/members?member={r.id}",
                )
            )
    elif kind == "device":
        for r in rows:
            name = r.label or r.hostname or "Unnamed device"
            when = r.reported_at
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    name,
                    "Reporting" if when else "Report missing",
                    r.os_user or r.hardware_model or "Device",
                    None,
                    f"/console/devices?device={r.id}",
                )
            )
    elif kind == "expected":
        for r in rows:
            attrs = r.attributes or {}
            name = str(attrs.get("name") or attrs.get("hostname") or "Expected device")
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    name,
                    "Uncovered",
                    "Report missing",
                    None,
                    "/console/devices?filter=uncovered",
                )
            )
    elif kind == "agent":
        for r in rows:
            state = {
                "active": "Connected",
                "paused": "Paused",
                "quarantined": "Quarantined",
            }.get(r.lifecycle_state, r.lifecycle_state.replace("_", " ").title())
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    r.display_name,
                    state,
                    r.enrollment_hostname or r.agent_kind,
                    None,
                    f"/console/agents/{r.id}",
                    name_is_default=r.name_is_default,
                )
            )
    elif kind == "discovered":
        for r in rows:
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    r.display_name or r.agent_kind,
                    "Discovered",
                    r.hostname or "Not governed",
                    None,
                    "/console/agents?tab=discovered",
                    name_is_default=not r.display_name,
                )
            )
    elif kind == "rule":
        held = _held_by_rule(db, scope, [str(r.id) for r in rows])
        for r in rows:
            n = held.get(str(r.id), 0)
            state = "Disabled" if not r.is_enabled else ("Held" if n else "Active")
            detail = (
                _plural(n, "held request")
                if n
                else {"deny": "Refuses", "require_approval": "Asks first"}.get(
                    r.action, r.action.replace("_", " ").capitalize()
                )
            )
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    r.description or f"Rule {r.priority}",
                    state,
                    detail,
                    None,
                    f"/console/rules?rule={r.id}",
                )
            )
    elif kind == "server":
        facts = _server_facts(db, scope.account_id, [r.id for r in rows])
        for r in rows:
            tools, rules = facts.get(r.id, (0, 0))
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    r.name,
                    "Error" if r.status == "error" else _plural(tools, "tool"),
                    _plural(rules, "rule"),
                    "own" if r.connection_mode == "per_member" else "shared",
                    f"/console/tools/servers/{r.id}",
                )
            )
    elif kind == "model":
        for r in rows:
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    r.name,
                    "Default" if r.is_default else "Available",
                    r.provider_name,
                    None,
                    f"/console/models?model={r.id}",
                )
            )
    else:
        for r in rows:
            out.append(
                MapNode(
                    node_id(kind, r.id),
                    kind,
                    lane,
                    r.name,
                    "Active" if r.is_enabled else "Paused",
                    r.trigger_event_source or "Manual",
                    None,
                    f"/console/flows/{r.id}",
                )
            )
    return out


def edges_for(
    db: Session, scope: MapScope, ids: Iterable[str], evidence: set[Evidence]
) -> list[MapEdge]:
    """Authorized relationships touching any of ``ids``.

    Both ends are always inside the caller's account. Names never join
    objects: only foreign keys and recorded ids do.
    """
    by_kind: dict[str, list[UUID]] = {}
    for value in ids:
        try:
            kind, ident = parse_node_id(value)
        except ValueError:
            continue
        by_kind.setdefault(kind, []).append(ident)
    account = scope.account_id
    edges: list[MapEdge] = []
    kinds = scope.kinds
    agents = by_kind.get("agent", [])
    people = by_kind.get("person", [])
    servers = by_kind.get("server", [])
    rules = by_kind.get("rule", [])
    model_ids = by_kind.get("model", [])
    flows = by_kind.get("flow", [])
    a = models.ManagedAgent
    # Row values from several joins; ids are compared, never trusted as types.
    agent_id: Any
    server_id: Any
    if "configured" in evidence:
        if "person" in kinds and "agent" in kinds and (agents or people):
            for agent_id, owner in db.execute(
                select(a.id, a.owner_user_id).where(
                    a.account_id == account,
                    a.owner_user_id.is_not(None),
                    a.lifecycle_state != "decommissioned",
                    or_(a.id.in_(agents), a.owner_user_id.in_(people)),
                )
            ):
                edges.append(
                    MapEdge(
                        node_id("person", owner),
                        node_id("agent", agent_id),
                        "Owns",
                        "configured",
                        "own",
                    )
                )
        if "agent" in kinds and "server" in kinds and (agents or servers):
            asg, con, srv = (
                models.UpstreamAssignment,
                models.UpstreamConnection,
                models.MCPServer,
            )
            for agent_id, server_id, mode in db.execute(
                select(asg.agent_id, asg.server_id, srv.connection_mode)
                .join(con, con.id == asg.connection_id)
                .join(srv, srv.id == asg.server_id)
                .where(
                    srv.account_id == account,
                    asg.agent_id.is_not(None),
                    or_(asg.agent_id.in_(agents), asg.server_id.in_(servers)),
                )
            ):
                edges.append(
                    MapEdge(
                        node_id("agent", agent_id),
                        node_id("server", server_id),
                        "Connects to",
                        "configured",
                        "own" if mode == "per_member" else "shared",
                    )
                )
        if "person" in kinds and "server" in kinds and (people or servers):
            con, srv = models.UpstreamConnection, models.MCPServer
            for user_id, server_id in db.execute(
                select(con.user_id, con.server_id)
                .join(srv, srv.id == con.server_id)
                .where(
                    srv.account_id == account,
                    con.user_id.is_not(None),
                    con.state == "connected",
                    or_(con.user_id.in_(people), con.server_id.in_(servers)),
                )
            ):
                edges.append(
                    MapEdge(
                        node_id("person", user_id),
                        node_id("server", server_id),
                        "Signed in to",
                        "configured",
                        "own",
                    )
                )
        if "agent" in kinds and "model" in kinds and (agents or model_ids):
            b = models.ManagedAgentAIModelBinding
            for agent_id, model_id in db.execute(
                select(b.managed_agent_id, b.ai_model_id).where(
                    b.account_id == account,
                    or_(b.managed_agent_id.in_(agents), b.ai_model_id.in_(model_ids)),
                )
            ):
                edges.append(
                    MapEdge(
                        node_id("agent", agent_id),
                        node_id("model", model_id),
                        "Uses",
                        "configured",
                        "unknown",
                    )
                )
        if "rule" in kinds and "server" in kinds and (rules or servers):
            r, c = models.ToolAccessRule, models.ToolConfiguration
            for rule_id, server_id in db.execute(
                select(r.id, c.mcp_server_id)
                .join(c, c.id == r.tool_configuration_id)
                .where(
                    r.account_id == account,
                    c.mcp_server_id.is_not(None),
                    or_(r.id.in_(rules), c.mcp_server_id.in_(servers)),
                )
            ):
                edges.append(
                    MapEdge(
                        node_id("rule", rule_id),
                        node_id("server", server_id),
                        "Governs",
                        "configured",
                        "unknown",
                    )
                )
        if "flow" in kinds and "model" in kinds and (flows or model_ids):
            f = models.Flow
            for flow_id, model_id in db.execute(
                select(f.id, f.ai_model_id).where(
                    f.account_id == account,
                    f.is_preset.is_(False),
                    f.ai_model_id.is_not(None),
                    or_(f.id.in_(flows), f.ai_model_id.in_(model_ids)),
                )
            ):
                edges.append(
                    MapEdge(
                        node_id("flow", flow_id),
                        node_id("model", model_id),
                        "Uses",
                        "configured",
                        "unknown",
                    )
                )
    if evidence & {"effective", "observed"} and "agent" in kinds and agents:
        ar, c = models.ApprovalRequest, models.ToolConfiguration
        rule = ar.rule_context["rule_id"].astext
        rows = db.execute(
            select(ar.managed_agent_id, c.mcp_server_id, rule)
            .outerjoin(c, c.id == ar.tool_configuration_id)
            .where(
                ar.account_id == account,
                visible_approval(scope.consent_viewer),
                ar.managed_agent_id.in_(agents),
                ar.requested_at >= _naive(scope.since),
            )
            .distinct()
            .limit(2000)
        ).all()
        for agent_id, server_id, rule_id in rows:
            if "observed" in evidence and server_id and "server" in kinds:
                edges.append(
                    MapEdge(
                        node_id("agent", agent_id),
                        node_id("server", server_id),
                        "Called",
                        "observed",
                        "unknown",
                    )
                )
            if "effective" in evidence and rule_id and "rule" in kinds:
                edges.append(
                    MapEdge(
                        node_id("agent", agent_id),
                        node_id("rule", rule_id),
                        "Evaluated by",
                        "effective",
                        "unknown",
                    )
                )
    seen: set[tuple[str, str, str, str]] = set()
    # A caller can supply arbitrary ids on a later page. Check both ends of
    # each edge, including neighbours absent from the requested page.
    visible = {
        node_id(kind, row.id)
        for kind, rows in _rows_by_ids(
            db, scope, {end for edge in edges for end in (edge.source, edge.target)}
        )
        for row in rows
    }
    unique: list[MapEdge] = []
    for edge in edges:
        key = (edge.source, edge.target, edge.relationship, edge.evidence)
        if key not in seen and edge.source in visible and edge.target in visible:
            seen.add(key)
            unique.append(edge)
    return unique


def gaps(db: Session, scope: MapScope) -> Gaps:
    """Unknown, discovered and uncovered counts, and the latest report time.

    ``expected`` is None when no expected devices are recorded: the denominator
    is unknown and full coverage must never be claimed.
    """
    account = scope.account_id
    discovered = (
        count_kind(db, scope, "discovered")[0] if "discovered" in scope.kinds else 0
    )
    uncovered = 0
    expected: int | None = None
    reporting_at = None
    unknown = 0
    if "device" in scope.kinds:
        e = models.ExpectedDevice
        total = int(db.scalar(select(func.count()).where(e.account_id == account)) or 0)
        expected = total or None
        uncovered = count_kind(db, scope, "expected")[0]
        d = models.DiscoveryDevice
        reporting_at = db.scalar(
            select(func.max(d.reported_at)).where(d.account_id == account)
        )
        unknown = int(
            db.scalar(
                select(func.count()).where(
                    d.account_id == account, d.reported_at.is_(None)
                )
            )
            or 0
        )
    return Gaps(unknown, discovered, uncovered, expected, reporting_at)


def revision(db: Session, scope: MapScope) -> str:
    """One revision for both representations of the same scope.

    Built from per-kind totals and newest change times, so any insert, edit or
    removal in a readable collection changes it.
    """
    parts: list[str] = [str(scope.account_id), str(scope.subject), *sorted(scope.kinds)]
    for kind in sorted(scope.kinds):
        sub = _query(db, scope, kind).subquery()
        total, newest = db.execute(
            select(func.count(), func.max(sub.c.updated_at))
        ).one()
        parts.append(f"{kind}:{total}:{newest}")
    return sha256("|".join(parts).encode()).hexdigest()[:32]


def read_node(db: Session, scope: MapScope, value: str) -> tuple[Kind, Any] | None:
    """Read one node row if it is still visible to the caller.

    Returns:
        The kind and row, or None when it was removed or access changed.
    """
    try:
        kind, ident = parse_node_id(value)
    except ValueError:
        return None
    if kind not in scope.kinds:
        return None
    model = _model(kind)
    row = db.scalars(
        _query(db, scope, kind).options(lazyload("*")).where(model.id == ident)
    ).first()
    if row is None or not _visible(db, scope, kind, [row]):
        return None
    return kind, row


def held_requests(
    db: Session, scope: MapScope, kind: Kind, ident: Any, limit: int = 5
) -> list[models.ApprovalRequest]:
    """Pending requests decided at this rule, or raised by this agent."""
    if not scope.can_read_requests or kind not in ("rule", "agent"):
        return []
    a = models.ApprovalRequest
    match = (
        a.rule_context["rule_id"].astext == str(ident)
        if kind == "rule"
        else a.managed_agent_id == ident
    )
    stmt = (
        select(a)
        .where(
            a.account_id == scope.account_id,
            visible_approval(scope.consent_viewer),
            a.status == "pending",
            match,
        )
        .order_by(a.requested_at.desc(), a.id)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


def recent_cases(
    db: Session, scope: MapScope, kind: Kind, ident: Any, limit: int = 5
) -> list[models.ApprovalRequest]:
    """Recent requests about this node, for case links. Titles only."""
    if not scope.can_read_requests:
        return []
    a, c = models.ApprovalRequest, models.ToolConfiguration
    stmt = select(a).where(
        a.account_id == scope.account_id, visible_approval(scope.consent_viewer)
    )
    if kind == "agent":
        stmt = stmt.where(a.managed_agent_id == ident)
    elif kind == "rule":
        stmt = stmt.where(a.rule_context["rule_id"].astext == str(ident))
    elif kind == "server":
        stmt = stmt.join(c, c.id == a.tool_configuration_id).where(
            c.mcp_server_id == ident
        )
    else:
        return []
    stmt = stmt.order_by(a.requested_at.desc(), a.id).limit(limit)
    return list(db.scalars(stmt).all())


def _rows_by_ids(
    db: Session, scope: MapScope, ids: Iterable[str]
) -> Iterable[tuple[Kind, list[Any]]]:
    """Authorize graph endpoints in batches before publishing ids or labels."""
    grouped: dict[Kind, list[UUID]] = {}
    for value in ids:
        try:
            kind, ident = parse_node_id(value)
        except ValueError:
            continue
        if kind in scope.kinds:
            grouped.setdefault(kind, []).append(ident)
    for kind, idents in grouped.items():
        model = _model(kind)
        rows = db.scalars(
            _query(db, scope, kind)
            .options(lazyload("*"))
            .where(model.id.in_(idents))
            .order_by(model.created_at, model.id)
        ).all()
        yield kind, _visible(db, scope, kind, rows)


def nodes_by_ids(db: Session, scope: MapScope, ids: Iterable[str]) -> list[MapNode]:
    """Project neighbour ids the caller may see, in stable slot order."""
    return [
        node
        for kind, rows in _rows_by_ids(db, scope, ids)
        for node in project(db, scope, kind, rows)
    ]

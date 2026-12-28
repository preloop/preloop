"""Home > Map: one scoped graph read, kind pages and the node drawer read."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.console_navigation import operator_id, permitted_children
from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.models import models
from preloop.models.crud import console_map, console_preference
from preloop.models.crud.console_inbox import InboxAccess, request_askers
from preloop.models.db.session import get_db_session
from preloop.services.agent_guard import redact
from preloop.services.approval_attribution import (
    attach_attribution,
    console_caller,
    console_summary,
)
from preloop.services.member_scope import own_work_user_id
from preloop.services.sensitive_data.reference import strip_sealed_original

router = APIRouter()

#: Kept false until the five Map criteria of the Home spec are measured. While
#: false the Map tab is available but cannot become the default Home tab.
MAP_HOME_ELIGIBLE = False

Window = Literal["24h", "7d", "30d", "1y"]
_WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "1y": timedelta(days=365),
}


class MapNodeOut(BaseModel):
    """One node. ``href`` is the object's page; the client never builds ids."""

    id: str
    kind: console_map.Kind
    lane: console_map.Lane
    name: str
    state: str
    detail: str
    sign_in: console_map.SignIn | None = None
    href: str | None = None
    name_is_default: bool | None = None


class MapEdgeOut(BaseModel):
    """A relationship with its evidence and whose sign-in carries it."""

    source: str
    target: str
    relationship: str
    evidence: console_map.Evidence
    sign_in: console_map.SignIn


class KindPageOut(BaseModel):
    """A page of one kind. ``exact`` false means ``total`` is a lower bound."""

    kind: console_map.Kind
    total: int
    exact: bool
    nodes: list[MapNodeOut]
    next_cursor: str | None


class LaneOut(BaseModel):
    """A fixed lane and the kinds the caller may read in it."""

    lane: console_map.Lane
    can_add: bool
    kinds: list[KindPageOut]


class GapsOut(BaseModel):
    """What the map cannot vouch for."""

    unknown: int
    discovered: int
    uncovered: int
    expected: int | None
    reporting_at: datetime | None


class ConsoleMapOut(BaseModel):
    """Both representations of Home > Map at one revision."""

    scope: str
    revision: str
    window: Window
    lanes: list[LaneOut]
    edges: list[MapEdgeOut]
    gaps: GapsOut
    home_default_available: bool


class HeldRequestOut(BaseModel):
    """The four facts a decider needs, read on open and never cached."""

    id: str
    asked_by: str
    tool: str
    server: str | None
    arguments: dict
    rule: str | None
    compared: object | None
    deadline: datetime | None
    href: str


class CaseOut(BaseModel):
    """A safe title and link; no arguments."""

    id: str
    title: str
    status: str
    href: str


class NodeOut(BaseModel):
    """The drawer read: node, neighbours page, held requests and cases."""

    revision: str
    node: MapNodeOut
    neighbour_count: int
    neighbours: list[MapNodeOut]
    relations: list[MapEdgeOut]
    next_cursor: str | None
    held: list[HeldRequestOut]
    cases: list[CaseOut]


def _scope(
    db: Session,
    user: models.User,
    *,
    window: Window,
    person: UUID | None,
    include_idle: bool,
) -> console_map.MapScope:
    """Intersect navigation with map kinds; the server decides, not the client."""
    children = permitted_children(db, user)

    def has(entry: str, child: str) -> bool:
        return child in children.get(entry, [])

    kinds: set[console_map.Kind] = set()
    if has("people", "members"):
        kinds.add("person")
    if has("devices", "devices"):
        kinds |= {"device", "expected"}
    if has("agents", "agents"):
        kinds |= {"agent", "discovered"}
    if has("rules", "rules"):
        kinds.add("rule")
    if has("tools", "tools"):
        kinds.add("server")
    if has("models", "models"):
        kinds.add("model")
    if has("flows", "flows"):
        kinds.add("flow")
    owner_id = own_work_user_id(db, user)
    if owner_id and person and person != owner_id:
        raise HTTPException(403, "This person is unavailable.")
    return console_map.MapScope(
        user=user,
        kinds=kinds,
        owner_id=owner_id,
        consent_viewer=None if is_managed_execution_credential(user) else user.id,
        person_id=person,
        since=datetime.now(UTC) - _WINDOWS[window],
        include_idle=include_idle,
        can_read_requests=has("inbox", "approvals"),
    )


def _can_add(children: dict[str, list[str]], lane: console_map.Lane) -> bool:
    """A lane plus shows only where the Add menu has an entry for it."""
    entry = {
        "people_devices": "invite",
        "agents": "agents",
        "rules": "rules",
        "tools_models": "tools",
        "work": "flows",
    }[lane]
    return entry in children


def _check_scope(db: Session, user: models.User, op: UUID | None, scope: str) -> str:
    current = console_preference.scope_key(user, op)
    if scope and scope != current:
        raise HTTPException(403, "The active account changed.")
    return current


def _node(n: console_map.MapNode) -> MapNodeOut:
    return MapNodeOut(**n.__dict__)


def _edge(e: console_map.MapEdge) -> MapEdgeOut:
    return MapEdgeOut(**e.__dict__)


@router.get("/map")
def read_map(
    scope: str = Query("", max_length=64),
    window: Window = "30d",
    evidence: list[console_map.Evidence] = Query(
        default=["configured", "effective", "observed"]
    ),
    kind: list[console_map.Kind] = Query(default=[]),
    person: UUID | None = None,
    include_idle: bool = True,
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleMapOut:
    """Read the first page of every permitted kind, lane totals and gaps."""
    key = _check_scope(db, user, operator, scope)
    ms = _scope(db, user, window=window, person=person, include_idle=include_idle)
    children = permitted_children(db, user)
    wanted = set(kind) or set(console_map.KIND_LANE)
    lanes: list[LaneOut] = []
    ids: list[str] = []
    for lane, kinds in console_map.LANES.items():
        pages: list[KindPageOut] = []
        for k in kinds:
            if k not in ms.kinds or k not in wanted:
                continue
            total, exact = console_map.count_kind(db, ms, k)
            rows, cursor = console_map.page_kind(db, ms, k)
            nodes = console_map.project(db, ms, k, rows)
            ids.extend(n.id for n in nodes)
            pages.append(
                KindPageOut(
                    kind=k,
                    total=total,
                    exact=exact,
                    nodes=[_node(n) for n in nodes],
                    next_cursor=cursor,
                )
            )
        if pages:
            lanes.append(
                LaneOut(lane=lane, can_add=_can_add(children, lane), kinds=pages)
            )
    edges = console_map.edges_for(db, ms, ids, set(evidence))
    gaps = console_map.gaps(db, ms)
    return ConsoleMapOut(
        scope=key,
        revision=console_map.revision(db, ms),
        window=window,
        lanes=lanes,
        edges=[_edge(e) for e in edges],
        gaps=GapsOut(**gaps.__dict__),
        home_default_available=MAP_HOME_ELIGIBLE,
    )


@router.get("/map/kinds/{kind}")
def read_map_kind(
    kind: console_map.Kind,
    cursor: str | None = Query(None, max_length=200),
    scope: str = Query("", max_length=64),
    window: Window = "30d",
    evidence: list[console_map.Evidence] = Query(
        default=["configured", "effective", "observed"]
    ),
    person: UUID | None = None,
    include_idle: bool = True,
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> KindPageOut:
    """Next 50 of one kind, for drill-down and the table's scroll."""
    _check_scope(db, user, operator, scope)
    ms = _scope(db, user, window=window, person=person, include_idle=include_idle)
    if kind not in ms.kinds:
        raise HTTPException(404, "Not found")
    try:
        rows, nxt = console_map.page_kind(db, ms, kind, cursor)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "Invalid cursor.") from exc
    total, exact = console_map.count_kind(db, ms, kind)
    return KindPageOut(
        kind=kind,
        total=total,
        exact=exact,
        nodes=[_node(n) for n in console_map.project(db, ms, kind, rows)],
        next_cursor=nxt,
    )


@router.get("/map/edges")
def read_map_edges(
    ids: list[str] = Query(default=[], max_length=200),
    scope: str = Query("", max_length=64),
    window: Window = "30d",
    evidence: list[console_map.Evidence] = Query(
        default=["configured", "effective", "observed"]
    ),
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> list[MapEdgeOut]:
    """Relationships for nodes loaded by a later page."""
    _check_scope(db, user, operator, scope)
    ms = _scope(db, user, window=window, person=None, include_idle=True)
    return [_edge(e) for e in console_map.edges_for(db, ms, ids, set(evidence))]


def _held(row: models.ApprovalRequest, asker: str) -> HeldRequestOut:
    """Serialize a held request with its already authorized caller."""
    arguments, _ = strip_sealed_original(row.tool_args or {})
    ctx = row.rule_context or {}
    return HeldRequestOut(
        id=str(row.id),
        asked_by=asker,
        tool=row.tool_name,
        server=row.server_name,
        arguments=redact(arguments),
        rule=ctx.get("rule_description")
        or ctx.get("description")
        or ctx.get("rule_name"),
        compared=ctx.get("matched_conditions") or ctx.get("conditions"),
        deadline=row.expires_at,
        href=f"/console/approval/{row.id}",
    )


@router.get("/map/nodes/{node}")
def read_map_node(
    node: str,
    cursor: int = Query(0, ge=0, le=100000),
    neighbour_kind: console_map.Kind | None = None,
    scope: str = Query("", max_length=64),
    window: Window = "30d",
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> NodeOut:
    """Node details at the current revision. 404 when removed or access lost."""
    _check_scope(db, user, operator, scope)
    ms = _scope(db, user, window=window, person=None, include_idle=True)
    found = console_map.read_node(db, ms, node)
    if found is None:
        raise HTTPException(404, "Access changed or this node was removed.")
    kind, row = found
    projected = console_map.project(db, ms, kind, [row])[0]
    edges = console_map.edges_for(
        db, ms, [node], {"configured", "effective", "observed"}
    )
    other = {e.target if e.source == node else e.source for e in edges}
    neighbours = console_map.nodes_by_ids(db, ms, other)
    if neighbour_kind:
        neighbours = [n for n in neighbours if n.kind == neighbour_kind]
    page = neighbours[cursor : cursor + console_map.PAGE]
    shown = {n.id for n in page}
    relations = [e for e in edges if e.source in shown or e.target in shown]
    held = console_map.held_requests(db, ms, kind, row.id)
    recent = console_map.recent_cases(db, ms, kind, row.id)
    # The same names as in the Inbox.
    askers = request_askers(
        db,
        user,
        InboxAccess(view_agents="agent" in ms.kinds, view_flows="flow" in ms.kinds),
        [*held, *recent],
    )
    requests = {c.id: c for c in [*held, *recent]}
    attach_attribution(
        db,
        [
            c
            for c in requests.values()
            if ", signed in as " in (c.managed_agent_name or "")
        ],
    )
    callers = {
        c.id: console_caller(c, ms.owner_id) or askers.get(c.id) or "An agent"
        for c in requests.values()
    }

    cases = [
        CaseOut(
            id=str(c.id),
            title=console_summary(c, callers[c.id])
            or f"{callers[c.id]} asks to run {c.tool_name}",
            status=c.status,
            href=f"/console/approval/{c.id}",
        )
        for c in recent
    ]
    nxt = cursor + console_map.PAGE
    return NodeOut(
        revision=console_map.revision(db, ms),
        node=_node(projected),
        neighbour_count=len(neighbours),
        neighbours=[_node(n) for n in page],
        relations=[_edge(e) for e in relations],
        next_cursor=str(nxt) if nxt < len(neighbours) else None,
        held=[_held(h, callers[h.id]) for h in held],
        cases=cases,
    )

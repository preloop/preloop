"""Account-local access reviews. Never store or relay the call's arguments."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from .server_access import hidden_sets
from preloop.models.crud import tool_sets
from preloop.models.crud.identity_directory import identity_directory


def digest(*values: Any) -> str:
    """Bind the confirmation to a canonical, server-computed snapshot."""
    return hashlib.sha256(
        json.dumps(values, default=str, sort_keys=True).encode()
    ).hexdigest()


def lock_account(db: Session, account_id: UUID) -> None:
    """Serialize reviewed changes including creation of the first empty set."""
    db.scalar(
        select(models.Account.id)
        .where(models.Account.id == account_id)
        .with_for_update()
    )


def member(
    db: Session, account_id: UUID, user_id: UUID, *, lock: bool = False
) -> models.User:
    """Require the exact active membership, even after an account switch."""
    query = select(models.User).where(
        models.User.account_id == account_id,
        models.User.id == user_id,
        models.User.is_active.is_(True),
    )
    row = db.scalar(
        query.with_for_update().execution_options(populate_existing=True)
        if lock
        else query
    )
    if row is None:
        raise LookupError("Membership unavailable")
    return row


@dataclass(frozen=True)
class Refusal:
    """Server-authenticated dispatch identity, never request parameters."""

    case: models.ApprovalRequest
    server: models.MCPServer | None
    tool: str
    binding: UUID | None


def refusal(
    db: Session, user: models.User, case_id: UUID, *, lock: bool = False
) -> Refusal:
    """Resolve the same authenticated principal as the approval case."""
    from preloop.services.approval_attribution import attributed

    approval = models.ApprovalRequest
    query = select(approval).where(
        approval.id == case_id,
        approval.account_id == user.account_id,
        approval.status == "declined",
    )
    case = db.scalar(
        query.with_for_update().execution_options(populate_existing=True)
        if lock
        else query
    )
    if (
        not case
        or case.tool_name == "owner_consent"
        or db.scalar(
            select(models.OwnerConsent.id).where(
                models.OwnerConsent.approval_request_id == case_id
            )
        )
    ):
        raise LookupError("Refusal unavailable")
    attributed(db, case)
    if getattr(case, "requester_user_id", None) != user.id:
        raise LookupError("Refusal unavailable")
    config = models.ToolConfiguration
    server = models.MCPServer
    route = db.execute(
        select(server, config.upstream_name)
        .join(config, config.mcp_server_id == server.id)
        .where(
            config.id == case.tool_configuration_id,
            config.account_id == user.account_id,
            server.account_id == user.account_id,
            config.tool_source == "mcp",
            config.tool_name == case.tool_name,
        )
    ).first()
    from preloop.services.runner_mcp import can_use

    if route and not can_use(route[0], user):
        raise LookupError("Refusal unavailable")
    binding = None
    if case.api_key_id:
        key = models.ApiKey
        key_query = select(key.tool_set_id).where(
            key.account_id == user.account_id, key.id == case.api_key_id
        )
        binding = db.scalar(key_query.with_for_update() if lock else key_query)
    return Refusal(
        case,
        route[0] if route else None,
        (route[1] if route else None) or case.tool_name,
        binding,
    )


def lookup(
    db: Session,
    account_id: UUID,
    request_id: UUID,
    *,
    owner: UUID | None = None,
    lock: bool = False,
) -> models.AccessRequest:
    """Limit status and withdrawal to the owner, and lock before deciding."""
    model = models.AccessRequest
    query = select(model).where(model.account_id == account_id, model.id == request_id)
    if owner:
        query = query.where(model.requester_id == owner)
    row = db.scalar(
        query.with_for_update().execution_options(populate_existing=True)
        if lock
        else query
    )
    if row is None:
        raise LookupError("Request unavailable")
    return row


def latest(
    db: Session, user: models.User, case_id: UUID
) -> models.AccessRequest | None:
    """Find a member's last request for this case."""
    row = models.AccessRequest
    return db.scalar(
        select(row)
        .where(
            row.account_id == user.account_id,
            row.requester_id == user.id,
            row.case_id == case_id,
            row.state.not_in(("proposed", "proposal_reviewed", "proposal_withdrawn")),
        )
        .order_by(row.created_at.desc(), row.updated_at.desc(), row.id.desc())
        .limit(1)
    )


def _notify(db: Session, row: models.AccessRequest, actor: UUID) -> None:
    """Append one argument-free Inbox event in the same transaction."""
    from .notification_delivery import publish

    if row.state == "sign_in_required":
        publish(
            db,
            row.account_id,
            f"access:{row.id}",
            "sign_in",
            recipient=row.requester_id,
            phase=f"sign_in:{row.revision}",
        )
    if row.state in {"pending", "proposed"}:
        publish(
            db, row.account_id, f"access:{row.id}", "access", phase=str(row.revision)
        )
    db.add(
        models.AccessNotice(
            request_id=row.id, revision=row.revision, actor_id=actor, state=row.state
        )
    )
    db.flush()


def submit(
    db: Session, user: models.User, target: Refusal, reason: str
) -> models.AccessRequest:
    """A concurrent retry receives the single surviving pending request."""
    row = models.AccessRequest
    created: models.AccessRequest | None = db.scalar(
        insert(row)
        .values(
            account_id=user.account_id,
            requester_id=user.id,
            case_id=target.case.id,
            server_id=target.server.id if target.server else None,
            tool_name=target.tool,
            reason=reason,
        )
        .on_conflict_do_nothing()
        .returning(row)
    )
    if created:
        _notify(db, created, user.id)
        return created
    existing = latest(db, user, target.case.id)
    if existing is None or existing.state != "pending":
        raise ValueError("Request changed. Check its status.")
    return existing


def finish(
    db: Session,
    row: models.AccessRequest,
    actor: UUID,
    state: str,
    reason: str | None = None,
) -> None:
    """Record the transition once, preserving the original case."""
    if row.state != "pending":
        raise ValueError("The request is no longer waiting.")
    row.state = state
    row.revision += 1
    row.decided_by = actor
    row.decision_reason = reason
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    _notify(db, row, actor)


def set_data(row: models.ToolSet) -> dict[str, Any]:
    """Stable settings including every selection, rule and read-only flag."""
    return dict(
        id=row.id,
        name=row.name,
        enabled=row.enabled,
        include_builtins=row.include_builtins,
        read_only=row.read_only,
        approve_changes=row.approve_changes,
        updated=row.updated_at,
        members=sorted([(m.mcp_server_id, m.tool_name) for m in row.members], key=str),
        rules=sorted(
            [(r.mcp_server_id, r.tool_name, r.decision, r.preset) for r in row.rules],
            key=str,
        ),
    )


def tool_reach(
    db: Session, account: UUID, rows: dict[UUID, models.ToolSet]
) -> Callable[[list[UUID]], int]:
    """Count discovered tools that survive every set, before rules and credentials."""
    from .server_access import private_sql

    tool, server = models.MCPTool, models.MCPServer
    inventory = set(
        db.execute(
            select(tool.mcp_server_id, tool.name)
            .join(server, server.id == tool.mcp_server_id)
            .where(server.account_id == account, ~private_sql(server))
        )
    )
    allowed = {}
    for key, row in rows.items():
        surface = tool_sets.snapshot(db, row)
        allowed[key] = {item for item in inventory if surface.allows(*item)}

    def intersection(ids: list[UUID]) -> int:
        """No binding leaves every server tool to subsequent checks."""
        return len(inventory.intersection(*(allowed[key] for key in ids)))

    return intersection


def review(
    db: Session,
    actor: models.User,
    kind: tool_sets.PrincipalKind,
    subject_id: UUID,
    action: str,
    set_id: UUID | None,
    *,
    target: Refusal | None = None,
    lock: bool = False,
) -> dict[str, Any]:
    """Compare every affected membership and hash the actual limits under lock."""
    account_id = actor.account_id
    model, label = tool_sets.PRINCIPALS[kind]
    query = select(model, label).where(
        model.account_id == account_id, model.id == subject_id
    )
    found = db.execute(
        query.with_for_update().execution_options(populate_existing=True)
        if lock
        else query
    ).first()
    if not found:
        raise LookupError("Subject unavailable")
    subject, name = found
    if isinstance(subject, models.User) and not subject.is_active:
        raise ValueError("The membership is inactive.")
    if (action == "assign") != (set_id is not None):
        raise ValueError("Choose one tool set.")
    affected: list[tuple[UUID, str]] = []
    if kind == "teams":
        m = models.TeamMembership
        people = (
            select(models.User.id, models.User.username)
            .join(m, m.user_id == models.User.id)
            .where(models.User.account_id == account_id, m.team_id == subject_id)
            .order_by(models.User.id)
        )
        affected = [
            (uid, person)
            for uid, person in db.execute(people.with_for_update() if lock else people)
        ]
    elif kind == "users":
        affected = [(subject_id, name)]
    elif isinstance(subject, models.ManagedAgent) and subject.owner_user_id:
        affected = [(subject.owner_user_id, name)]
    elif kind == "agents":
        affected = [(subject_id, name)]
    if kind in ("users", "teams"):
        profiles, _ = identity_directory.projections_for_memberships(
            db, membership_ids=[p[0] for p in affected]
        )
        affected = [
            (
                uid,
                (profiles[uid].display_name or "Member")
                if uid in profiles
                else "Member",
            )
            for uid, _ in affected
        ]
        if kind == "users":
            name = affected[0][1]
    sources = tool_sets.member_assignment_sources(
        db, account_id, {p[0] for p in affected}
    )
    ids = {s.tool_set_id for group in sources.values() for s in group}
    old = subject.tool_set_id
    ids.update(i for i in [old, set_id] if i)
    extra = []
    if target:
        extra = tool_sets.assignment_sources(
            db,
            account_id,
            agent_id=target.case.managed_agent_id,
            bound_id=target.binding,
        )
        ids.update(s.tool_set_id for s in extra)
    if ids & hidden_sets(db, actor):
        raise LookupError("Tool set unavailable")
    sets = (
        select(models.ToolSet)
        .where(models.ToolSet.account_id == account_id, models.ToolSet.id.in_(ids))
        .order_by(models.ToolSet.id)
    )
    rows = {
        r.id: r
        for r in db.scalars(
            sets.with_for_update().execution_options(populate_existing=True)
            if lock
            else sets
        )
    }
    if ids != set(rows):
        raise LookupError("A tool set is no longer available")
    if set_id and not rows[set_id].enabled:
        raise ValueError("Choose an enabled tool set.")
    proposed = (
        rows[set_id].name
        if set_id
        else {
            "revoke": "No tools",
            "clear": "No assigned set",
            "extend": "Private selection",
        }[action]
    )
    current = rows[old].name if old else "No assigned set"
    limits = []
    reach = tool_reach(db, account_id, rows)
    for uid, person in affected:
        other = [
            s
            for s in sources[uid]
            if not (
                (kind == "users" and s.source == "member")
                or (kind == "teams" and s.source == "team" and s.label == name)
            )
        ]
        other_ids = [s.tool_set_id for s in other + extra]
        before = reach(other_ids + ([old] if old else []))
        after = (
            0
            if action == "revoke"
            else reach(other_ids + ([set_id] if set_id else []))
            if action != "extend"
            else None
        )
        limits.append(
            dict(
                id=uid,
                name=person,
                before=before,
                after=after,
                remaining=[
                    f"{s.label} · {rows[s.tool_set_id].name}" for s in other + extra
                ],
            )
        )
    selected = [s for s in sources.get(subject_id, []) if s.source != "member"] + extra
    blocked_by = None
    if target and target.server:
        for source in selected:
            row = rows[source.tool_set_id]
            if not tool_sets.snapshot(db, row).allows(target.server.id, target.tool):
                blocked_by = row.name
                break
    revision = digest(
        account_id,
        actor.id,
        kind,
        subject_id,
        subject.updated_at,
        old,
        set_id,
        action,
        limits,
        [set_data(r) for r in rows.values()],
        [str(s) for s in extra],
    )
    return dict(
        revision=revision,
        name=name,
        current=current,
        proposed=proposed,
        current_id=old,
        affected=limits,
        blocked_by=blocked_by,
    )


def apply_binding(
    db: Session,
    actor: models.User,
    kind: tool_sets.PrincipalKind,
    subject_id: UUID,
    action: str,
    set_id: UUID | None,
    *,
    target: Refusal | None = None,
) -> UUID | None:
    """Apply a reviewed binding without committing or mutating a shared set."""
    model, _ = tool_sets.PRINCIPALS[kind]
    subject = db.scalar(
        select(model)
        .where(model.account_id == actor.account_id, model.id == subject_id)
        .with_for_update()
    )
    if not isinstance(subject, tool_sets.Principal):
        raise LookupError("Subject unavailable")
    if action == "revoke":
        set_id = tool_sets.protected_empty(db, actor).id
    elif action == "extend":
        if not target or not target.server or not subject.tool_set_id:
            raise ValueError("This refusal needs a separate review.")
        old = tool_sets.locked_set(db, actor.account_id, subject.tool_set_id)
        if not old.enabled:
            raise ValueError("The selection is disabled.")
        created = tool_sets.save(
            db,
            actor.account_id,
            actor.id,
            None,
            name=f"{old.name[:80]} · Private",
            slug=f"private-{uuid4().hex}",
            description="Private access exception",
            enabled=True,
            include_builtins=old.include_builtins,
            read_only=old.read_only,
            approve_changes=old.approve_changes,
            presets=tool_sets.rule_presets(old),
            members={(m.mcp_server_id, m.tool_name) for m in old.members}
            | {(target.server.id, target.tool)},
            rules={(r.mcp_server_id, r.tool_name): r.decision for r in old.rules},
            commit=False,
        )
        set_id = created.id
    subject.tool_set_id = set_id
    db.flush()
    return set_id


def signins(
    db: Session, user: models.User, visible: list[models.MCPServer]
) -> list[dict[str, Any]]:
    """Only disclose connection state, never identity or credential material."""
    connection = models.UpstreamConnection
    states = dict(
        db.execute(
            select(connection.server_id, connection.state).where(
                connection.user_id == user.id,
                connection.server_id.in_([s.id for s in visible]),
            )
        ).all()
    )
    return [
        dict(
            id=s.id,
            name=s.name,
            state=states.get(s.id, "disconnected")
            if s.connection_mode == "per_member"
            else "shared",
        )
        for s in visible
        if s.account_id == user.account_id and s.status != "disabled"
    ]


def agent_revision(db: Session, user: models.User, revision: str, reason: str) -> str:
    """A closed or withdrawn request cannot be replayed as a new request."""
    row = models.AccessRequest
    previous = db.scalar(
        select(row.id)
        .where(
            row.account_id == user.account_id,
            row.requester_id == user.id,
            row.agent_access.is_(True),
            row.state != "pending",
        )
        .order_by(row.updated_at.desc(), row.id.desc())
        .limit(1)
    )
    return digest(user.account_id, user.id, revision, reason, previous)


def pending_agent(db: Session, user: models.User) -> models.AccessRequest | None:
    """Find only this active membership's pending panel request."""
    row = models.AccessRequest
    return db.scalar(
        select(row).where(
            row.account_id == user.account_id,
            row.requester_id == user.id,
            row.agent_access.is_(True),
            row.state == "pending",
        )
    )


def submit_agent(
    db: Session, user: models.User, refusal: str, reason: str
) -> models.AccessRequest:
    """Record an eligibility refusal and its Inbox notice under the account lock."""
    from preloop.models.crud import crud_audit_log

    existing = pending_agent(db, user)
    if existing:
        if existing.reason != reason:
            raise ValueError("A request is already waiting. Check its status.")
        return existing
    event = crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action="agent.access",
        resource_type="agent",
        resource_id="preloop_agent",
        status="denied",
        details={"reason": refusal},
        commit=False,
    )
    row = models.AccessRequest(
        account_id=user.account_id,
        requester_id=user.id,
        agent_access=True,
        case_id=event.id,
        tool_name="Preloop agent",
        reason=reason,
    )
    db.add(row)
    db.flush()
    _notify(db, row, user.id)
    return row

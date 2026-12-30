"""Resolve scoped session identities and project the opt-in console contract."""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import jwt
from fastapi import HTTPException
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_flow,
    crud_managed_agent,
    crud_runtime_session,
    session_collection,
)
from preloop.models.crud.session_collection import ReaderScope
from preloop.models.crud.work_case import SessionUsageTotals
from preloop.plugins.account_hooks import (
    VISIBLE_FLOW,
    VISIBLE_MANAGED_AGENT,
    VISIBLE_RUNNER,
    AuthorizationContext,
    authorize,
    filter_viewable,
    get_authorizer,
)
from preloop.schemas.session_reader import (
    SessionControl,
    SessionPage,
    SessionParent,
    SessionQuery,
    SessionRow,
    SubagentCounts,
    TabLabel,
)
from preloop.services import session_search_audit
from preloop.services.analytics_history import history_cutoff
from preloop.services.agent_control_dispatch import (
    SUPPORTED_CONTROL_AGENT_KINDS,
    SessionControlMode,
    control_enrollment_verified,
    native_control_session,
    offline_reason_code,
    resolve_session_control_mode,
)
from preloop.services.agent_control_presence import control_heartbeat_is_fresh
from preloop.services.member_scope import own_work_user_id
from preloop.services.runner_service import derive_execution_runner
from preloop.services.runtime_session_visibility import can_search_session_content
from preloop.utils.permissions import ensure_permission_in_oss, user_holds_permission
from sqlalchemy.orm import Session


def require_active_member(db: Session, user: models.User) -> None:
    """Reject disabled or stale identities before resolving any session data."""
    if (
        not isinstance(user, models.User)
        or not user.is_active
        or not crud_managed_agent.active_reader(db, user=user)
    ):
        raise HTTPException(403, "Active membership required")


def reader_scope(db: Session, user: models.User) -> ReaderScope:
    """Derive current visibility and permissions independently on every page."""
    require_active_member(db, user)
    ensure_permission_in_oss(db, user, "view_runtime_sessions")
    account = user.account_id
    agents = flows = None
    if get_authorizer() is not None:
        candidates = session_collection.agent_candidates(db, account)
        agents = [
            a.id for a in filter_viewable(db, user, VISIBLE_MANAGED_AGENT, candidates)
        ]
        visible = crud_flow.get_multi(
            db, account_id=str(account), limit=None, lightweight=True
        )
        flows = [f.id for f in filter_viewable(db, user, VISIBLE_FLOW, visible)]
    configured = [
        row.managed_agent_id
        for row in session_collection.control_enrollments(db, account)
        if row.agent_kind in SUPPORTED_CONTROL_AGENT_KINDS
        and row.enrollment_type in ("cli_managed_config", "runtime_plugin_control")
        and row.status != "restored"
        and control_enrollment_verified(row)
    ]
    from preloop.services import builtin_conversation as agent

    builtin = None
    available = False
    if agent.instance_enabled() and agent.personal(user):
        state = agent.eligibility(db, user)
        builtin = state["history_flow_id"]
        available = state["available"]
        if builtin and flows is not None and builtin not in flows:
            flows.append(builtin)
    return ReaderScope(
        builtin_flow_id=builtin,
        builtin_available=available,
        account=account,
        user=user.id,
        own_only=own_work_user_id(db, user) is not None,
        agent_ids=agents,
        flow_ids=flows,
        configured=configured,
        control=user_holds_permission(db, user, "control_managed_agent"),
        execute=user_holds_permission(db, user, "execute_flows"),
        search_content=can_search_session_content(db, user),
        costs=(
            user_holds_permission(db, user, "view_cost")
            and authorize(
                AuthorizationContext(account_id=account, db=db, user=user),
                "view_cost",
            ).allowed
        ),
    )


def _utc(value: datetime) -> datetime:
    """The database stores naive UTC timestamps as well as timestamptz."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _control(row: Any, facts: dict[str, Any], scope: ReaderScope) -> SessionControl:
    """Return observed mode and delivery without speculating about takeover."""
    agent = facts.get("agent")
    thread = facts.get("thread")
    reason = None
    mode = None
    if agent:
        mode = agent.control_session_mode
        reason = offline_reason_code(
            agent_kind=agent.agent_kind,
            active=agent.lifecycle_state == "active",
            configured=agent.id in scope.configured,
            online=agent.runtime_session_id is not None
            and control_heartbeat_is_fresh(agent.control_last_heartbeat_at),
            last_heartbeat_at=agent.control_last_heartbeat_at,
        )
    blocked = None
    if not row.admitted:
        if row.state == "ended":
            blocked = "ended"
        elif thread:
            blocked = "conversation" if row.owner else "not_owner"
        elif not scope.control:
            blocked = "permission"
        elif row.holder and row.holder != scope.user:
            blocked = "held"
        elif not agent:
            blocked = "unmanaged"
        elif agent.id not in scope.configured or agent.lifecycle_state != "active":
            blocked = reason or "not_installed"
        else:
            blocked = row.routing_reason
    control = SessionControl(
        version="",
        mode=mode,
        turn_state=row.turn_state,
        controller="you"
        if row.holder == scope.user
        else "other"
        if row.holder
        else "local"
        if mode == "local"
        else "unknown",
        can_release=scope.control and row.holder == scope.user,
        offline_reason=reason,
        blocked_reason=blocked,
        queued_prompts=facts.get("queued", 0),
        owner=bool(row.owner),
        remaining_turns=max(0, thread.max_turns - thread.turns) if thread else None,
        idle_deadline=thread.idle_deadline if thread else None,
        delivery="blocked" if not row.admitted else "queue" if reason else "send",
    )
    control.version = hashlib.sha256(control.model_dump_json().encode()).hexdigest()[
        :20
    ]
    return control


def _label(value: str | None) -> str | None:
    """Keep email addresses and terminal control characters out of labels."""
    clean = re.sub(
        r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", value or ""
    ).strip()
    return clean if clean and "@" not in clean and clean != "unknown-host" else None


def _add_labels(
    db: Session,
    user: models.User,
    scope: ReaderScope,
    rows: list[Any],
    facts: dict[str, dict[str, Any]],
) -> None:
    """Resolve names after pagination so permissions cannot change counts."""
    if not rows:
        return
    context = AuthorizationContext(account_id=scope.account, db=db, user=user)

    def may(permission: str) -> bool:
        """Apply both the role grant and the account policy."""
        return (
            user_holds_permission(db, user, permission)
            and authorize(context, permission).allowed
        )

    targets = {row.id: row for row in rows}
    for fact in facts.values():
        if parent := fact.get("parent"):
            targets.setdefault(parent.id, parent)
    agents = may("view_agents")
    results = session_collection.session_labels(
        db,
        scope,
        list(targets.values()),
        members=may("view_users"),
        agents=agents,
        desktops=agents
        and scope.control
        and authorize(context, "control_managed_agent").allowed,
        flows=may("view_flows"),
    )
    candidates = {
        r.visible_runner.id: r.visible_runner for r in results if r.visible_runner
    }
    runners = {
        r.id: _label(r.name)
        for r in filter_viewable(db, user, VISIBLE_RUNNER, list(candidates.values()))
    }
    machines: dict[str, str | None] = {}
    for r in results:
        row = targets[r.key]
        place = None
        if row.conversation_id or row.source == "flow_execution":
            if r.flow_id and (scope.flow_ids is None or r.flow_id in scope.flow_ids):
                assignment = derive_execution_runner(
                    runner_id=r.runner_id,
                    agent_session_reference=r.agent_session_reference,
                )
                if assignment["kind"] == "hosted":
                    place = assignment["name"]
                elif assignment["kind"] == "private":
                    place = runners.get(assignment["id"])
        elif agents:
            place = _label(r.worker) or _label(r.desktop) or _label(row.enrolled)
        machines[r.key] = place
    by_id = {r.key: r for r in results}
    for row in rows:
        r = by_id[row.id]
        fact = facts[row.target]
        parent = fact.get("parent")
        owner = "You" if row.owner else _label(r.owner)
        controller = "You" if row.holder == scope.user else _label(r.holder)
        fact["labels"] = dict(
            owner_name=owner,
            controller_name=controller,
            machine=machines[row.id],
            same_owner_as_parent=bool(
                parent and owner and row.owner_id == parent.owner_id
            ),
            same_controller_as_parent=bool(
                parent
                and (controller if row.holder else owner)
                and (row.holder or row.owner_id) == (parent.holder or parent.owner_id)
            ),
            same_machine_as_parent=bool(
                parent and machines[row.id] == machines[parent.id]
            ),
        )


def _project(
    row: Any, facts: dict[str, Any], scope: ReaderScope, now: datetime
) -> SessionRow:
    """Project public facts, excluding private terminal and credential metadata."""
    thread = facts.get("thread")
    label = re.sub(
        r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", row.tab or ""
    ).strip()[:256]
    title = row.title or facts.get("prompt")
    parent = facts.get("parent")
    if row.parent and (not title or title == row.name):
        # Its agent's name says nothing: the parent and its siblings share it.
        title = f"{row.role} subagent" if row.role else "Subagent"
    title = title or row.name or "Untitled session"
    started = _utc(row.started)
    until = _utc(row.ended or row.activity) if row.state != "live" else now
    return SessionRow(
        **facts.get("labels", {}),
        id=row.id,
        runtime_session_id=row.runtime_id,
        conversation_id=row.conversation_id,
        execution_id=thread.execution_id if thread else None,
        flow_id=thread.flow_id if thread else None,
        title=title,
        display_title=f"{label} · {title}" if label else title,
        terminal_location=TabLabel(tab_label=label) if label else None,
        source=row.source,
        agent_id=row.agent_id,
        agent_kind=row.kind,
        agent_name=row.name,
        model=facts.get("model"),
        state=row.state,
        started_at=started,
        last_activity_at=_utc(row.activity),
        last_exchange_at=_utc(row.activity) if thread else row.exchange,
        duration_seconds=max(0, int((until - started).total_seconds())),
        turn_count=thread.turns if thread else facts.get("turns", 0),
        request_count=facts.get("requests", 0),
        estimated_cost=facts.get("cost") if scope.costs else None,
        cost_withheld=not scope.costs,
        currency=(facts.get("currency") or "USD") if scope.costs else None,
        unpriced_requests=(
            facts.get("requests", 0) - facts.get("priced", 0) if scope.costs else None
        ),
        failed_requests=facts.get("failed", 0) if scope.costs else None,
        subscription=facts.get("subscription") if scope.costs else None,
        can_continue=row.admitted,
        control=_control(row, facts, scope),
        is_subagent=row.parent is not None,
        parent=SessionParent(
            id=parent.id, title=parent.title or parent.name or "Untitled session"
        )
        if parent
        else None,
        subagents=SubagentCounts(**below) if (below := facts.get("below")) else None,
        match_id=getattr(row, "match_id", None),
        excerpt=getattr(row, "excerpt", None),
    )


def read_page(
    db: Session,
    user: models.User,
    request: SessionQuery,
    *,
    subject: str | None = None,
    scope: ReaderScope | None = None,
    include_opening: bool = True,
) -> SessionPage:
    """Pin the ordering epoch, never the reader's rights, in a signed cursor."""
    page, _ = _read_page(
        db, user, request, scope or reader_scope(db, user), subject, include_opening
    )
    return page


def _read_page(
    db: Session,
    user: models.User,
    request: SessionQuery,
    scope: ReaderScope,
    subject: str | None,
    include_opening: bool = True,
) -> tuple[SessionPage, dict[str, dict[str, Any]]]:
    """Keep pricing coverage from the same receipt snapshot for the case."""
    if request.filters.sort == "cost" and not scope.costs:
        raise HTTPException(403, "Cost is unavailable")
    now = snapshot = datetime.now(UTC)
    excluded = {"cursor", "limit", "count_only"}
    if request.find_scope is None:
        excluded.add("find_scope")  # Keep existing session cursors valid.
    if not request.nest:
        excluded.add("nest")
    if request.parent_id is None:
        excluded.add("parent_id")
    criteria = request.model_dump_json(exclude=excluded)
    digest = hashlib.sha256(criteria.encode()).hexdigest()
    audience = f"session-page/{scope.account}/{scope.user}/{digest}"
    position = None
    if request.cursor:
        try:
            token = jwt.decode(
                request.cursor,
                settings.security.secret_key,
                algorithms=["HS256"],
                audience=audience,
                options={"require": ["aud", "exp", "at", "key"]},
            )
            snapshot = datetime.fromisoformat(token["at"])
            position = tuple(token["key"])
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise HTTPException(422, "Invalid or expired session cursor") from exc
    names_only = request.find_scope is not None or not scope.search_content
    denied = bool(request.query.strip()) and request.find_scope is None and names_only
    rows, total, nested = session_collection.collection(
        db, scope, request, snapshot, now, position, subject
    )
    cursor = None
    if len(rows) > request.limit:
        rows.pop()
        last = rows[-1]
        cursor = jwt.encode(
            {
                "aud": audience,
                "exp": snapshot + timedelta(hours=24),
                "at": snapshot.isoformat(),
                "key": [last.rank, float(last.sort_key), last.id],
            },
            settings.security.secret_key,
            algorithm="HS256",
        )
    facts = session_collection.page_facts(
        db,
        scope,
        rows,
        captured_since=history_cutoff(db, account=user.account),
        snapshot=snapshot,
        include_opening=include_opening
        and request.include_snippet_text
        and not names_only,
    )
    _add_labels(db, user, scope, rows, facts)
    page = SessionPage(
        cost_withheld=not scope.costs,
        items=[_project(row, facts[row.target], scope, now) for row in rows],
        total=total,
        nested=nested,
        next_cursor=cursor,
        snapshot=snapshot,
        coverage="names_only"
        if request.find_scope is not None or denied
        else "indexed"
        if request.query.strip()
        else None,
    )
    if request.query.strip():
        session_search_audit.record_search(
            db,
            account_id=scope.account,
            actor=session_search_audit.user_actor(user),
            query=request.query,
            mode="keyword",
            status=(
                session_search_audit.STATUS_DENIED
                if denied
                else session_search_audit.STATUS_SUCCESS
            ),
            reason="permission:search_session_content" if denied else None,
            result_count=0 if denied else len(page.items),
            total_matched=None if denied else total,
            limit=request.limit,
        )
    return page, facts


def resolve(
    db: Session, user: models.User, session_id: str, *, scope: ReaderScope | None = None
) -> SessionRow:
    """Resolve a typed alias or exact runtime, without falling back to latest."""
    row, _ = resolve_with_usage(db, user, session_id, scope=scope)
    return row


def _native_delivery(
    row: SessionRow,
    scope: ReaderScope,
    target: models.RuntimeSession,
    decision: SessionControlMode,
) -> Literal["send", "queue"] | None:
    """Mirror native prompt routing without granting terminal takeover."""
    agent = decision.agent
    if (
        not scope.control
        or row.conversation_id
        or row.state == "ended"
        or row.control.controller == "other"
        or target.parent_session_id
        or not agent
        or agent.id != row.agent_id
        or agent.id not in scope.configured
        or agent.lifecycle_state != "active"
        or not native_control_session(agent, target)
    ):
        return None
    if decision.reason_code == "sidecar_update_required":
        return None
    if decision.mode == "command":
        return "queue" if decision.queued else "send"
    if decision.reason_code in {"terminal_session", "turn_in_progress"}:
        return "queue"
    return None


def resolve_with_usage(
    db: Session, user: models.User, session_id: str, *, scope: ReaderScope | None = None
) -> tuple[SessionRow, SessionUsageTotals | None]:
    """Resolve the row and its authorized hosted totals without another read."""
    prefix = "thread-" if session_id.startswith("thread-") else ""
    try:
        subject = prefix + str(UUID(session_id.removeprefix(prefix)))
    except ValueError as exc:
        raise HTTPException(404, "Session not found") from exc
    scope = scope or reader_scope(db, user)
    page, facts = _read_page(
        db,
        user,
        SessionQuery.model_validate({"limit": 1}),
        subject=subject,
        scope=scope,
    )
    if page.total != 1 or not page.items:
        raise HTTPException(404, "Session not found")
    row = page.items[0]
    usage = None
    if row.conversation_id and scope.costs:
        fact = facts[f"thread-{row.conversation_id}"]
        usage = SessionUsageTotals(
            requests=row.request_count,
            priced=fact.get("priced", 0),
            failed=fact.get("failed", 0),
            spend=row.estimated_cost,
            currency=fact.get("currency"),
            subscription=fact.get("subscription"),
        )
    # The collection checks plugin availability in bulk. Only the single
    # authorized case can ask the routing service about a terminal channel.
    if (
        scope.control
        and row.runtime_session_id
        and row.agent_id
        and row.control.controller != "other"
        and row.state != "ended"
        and not row.conversation_id
    ):
        target = crud_runtime_session.get_account_session(
            db,
            account_id=str(scope.account),
            runtime_session_id=str(row.runtime_session_id),
        )
        if (
            target is not None
            and not target.parent_session_id
            and (
                row.source in {"claude_code", "codex", "custom"}
                or (target.terminal_location or {}).get("multiplexer") == "herdr"
            )
        ):
            decision = resolve_session_control_mode(
                db, account_id=str(scope.account), session=target
            )
            delivery: Literal["send", "queue"] | None
            if (
                decision.herdr_target is not None
                and decision.agent is not None
                and decision.agent.id == row.agent_id
            ):
                row.control.herdr = True
                delivery = "send"
            elif target.session_source_type in {"claude_code", "codex"} or (
                decision.agent and native_control_session(decision.agent, target)
            ):
                delivery = _native_delivery(row, scope, target, decision)
            else:
                return row, usage
            if delivery:
                row.control.blocked_reason = None
                row.control.offline_reason = None
            elif row.agent_id in scope.configured:
                row.control.blocked_reason = decision.reason_code or "unreachable"
            row.control.delivery = delivery or "blocked"
            row.can_continue = bool(delivery)
            row.control.version = hashlib.sha256(
                row.control.model_dump_json().encode()
            ).hexdigest()[:20]
    return row, usage

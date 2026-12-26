"""Preview and apply scoped bulk actions over runs, flows and runners.

A preview resolves the scope (explicit ids, or every row a list filter and
group match) once, removes exclusions and freezes each target with its
revision: the flow's ``config_revision``, the runner's ``revision`` or the
run's status. Rows that arrive later are never added. Apply walks the eligible
items in bounded batches and rechecks, per item, the caller's permission,
ownership, revision and state before acting. Every decision is one audit
entry and one stored receipt, so the same idempotency key replays them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_audit_log,
    crud_flow_execution,
    crud_flow_runner,
    crud_work_selection,
)
from preloop.models.crud.flow import CRUDFlow
from preloop.models.crud.flow_execution import CRUDFlowExecution, STOPPABLE_RUN_STATES
from preloop.schemas.work_selection import SelectionQueryScope
from preloop.services import console_groups
from preloop.services.member_scope import own_work_user_id
from preloop.utils.audit import log_config_change
from preloop.api.auth.permissions import has_permission
from preloop.plugins.account_hooks import AuthorizationContext, authorize

logger = logging.getLogger(__name__)
crud_flow = CRUDFlow()

SELECTION_TTL = timedelta(minutes=15)
#: Largest number of targets one selection may freeze.
MAX_SELECTION_TARGETS = 10000
#: Items applied (and committed) per batch.
APPLY_BATCH_SIZE = 50

VALID_ACTIONS = {
    "run": {"stop"},
    "flow": {"pause", "resume", "retire", "restore"},
    "runner": {"pause", "resume", "retire"},
}
PERMISSION = {"run": "execute_flows", "flow": "edit_flows", "runner": "execute_flows"}
TERMINAL = CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES | {"COMPLETED", "ERROR"}


class SelectionError(Exception):
    """A request the selection cannot serve; ``status_code`` and ``detail``."""

    def __init__(self, status_code: int, detail: Any) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(str(detail))


def holds_permission(db: Session, user: Any, permission: str) -> bool:
    """Whether the user holds ``permission`` now (rechecked per item).

    Args:
        db: Database session.
        user: The caller.
        permission: Permission name.

    Returns:
        True when held.
    """
    # The route decorator checked view_flows. The action can require a
    # different role, and can be refused by the account authorizer.
    context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    return (
        has_permission(user, permission, db) and authorize(context, permission).allowed
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def selection_state(selection: Any) -> str:
    """Stored state, or ``expired`` for an unapplied selection past expiry."""
    if selection.state == "previewed" and _aware(selection.expires_at) <= _now():
        return "expired"
    return str(selection.state)


# -- Scope resolution ------------------------------------------------------


class _RunSelectionFilters(BaseModel, extra="forbid"):
    """Fail closed if a submitted Stop filter cannot be applied."""

    search: str | None = None
    flow_id: str | None = None
    runner_id: str | None = None
    tracker_id: str | None = None
    status: list[str] | str | None = None
    exact_status: str | None = None
    cause: str | None = None
    active_only: bool = False
    include_skipped: bool = True
    started_after: datetime | None = None
    started_before: datetime | None = None


def _matching_flows(
    db: Session, user: Any, scope: SelectionQueryScope, *, ids: list[Any] | None = None
) -> list[Any]:
    """Intersect the stored filters and group with an optional frozen batch."""
    group = scope.group
    if group and group.by not in console_groups.FLOW_GROUP_DIMENSIONS:
        raise ValueError(f"Unknown grouping {group.by!r}")
    entries, _ = console_groups.flow_entries(
        db, user, console_groups.FlowFilter.model_validate(scope.filters), ids=ids
    )
    return [
        entry.flow.id
        for entry in entries
        if group is None or entry.keys[group.by][0] == group.key
    ]


def _query_ids(db: Session, user: Any, kind: str, scope: Any, limit: int) -> List[Any]:
    """Every target id a list filter (and optional group) matches."""
    filters = dict(scope.filters or {})
    group = scope.group
    if kind == "run":
        try:
            run = _RunSelectionFilters.model_validate(filters)
        except ValidationError as exc:
            raise ValueError("Invalid run filters") from exc
        run_filter = console_groups.build_run_filter(
            db,
            user,
            as_of=scope.as_of,
            status=[run.status] if isinstance(run.status, str) else run.status,
            **run.model_dump(exclude={"status"}),
        )
        if group is not None:
            console_groups.check_run_dimension(group.by)
        return crud_flow_execution.run_group_member_ids(
            db,
            run_filter=run_filter,
            by=group.by if group else None,
            key=group.key if group else None,
            limit=limit,
        )
    if kind == "flow":
        return _matching_flows(db, user, scope)
    runners, _, owners = console_groups.runner_entries(
        db,
        user,
        console_groups.RunnerFilter(
            search=filters.get("search"),
            state=filters.get("state"),
            pool=filters.get("pool"),
            owner_id=filters.get("owner_id"),
            include_retired=_as_bool(filters.get("include_retired"), False),
            availability=filters.get("availability"),
        ),
    )
    if group is not None:
        if group.by not in console_groups.RUNNER_GROUP_DIMENSIONS:
            raise ValueError(f"Unknown grouping {group.by!r}")
        runners = [
            row
            for row in runners
            if console_groups.runner_group_key(row, group.by, owners)[0] == group.key
        ]
    return [row.id for row in runners]


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).lower() in ("1", "true", "yes")


def _as_optional_bool(value: Any) -> Optional[bool]:
    return None if value is None else _as_bool(value, False)


def _as_datetime(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


# -- Preview ---------------------------------------------------------------


def _visible_run_targets(db: Session, user: Any, ids: List[Any]) -> dict[Any, Any]:
    """Resolve the current visibility of a batch, including stored receipts."""
    rows = crud_flow_execution.selection_targets(
        db,
        account_id=user.account_id,
        ids=ids,
        owner_user_id=own_work_user_id(db, user),
    )
    if console_groups.get_authorizer() is not None:
        viewable = console_groups.filter_viewable(
            db,
            user,
            console_groups.VISIBLE_FLOW,
            crud_flow.grouping_rows(db, account_id=user.account_id),
        )
        visible_ids = {flow.id for flow in viewable}
        rows = [row for row in rows if row[2] in visible_ids]
    return {row[0]: row for row in rows}


def _run_items(
    db: Session, user: Any, ids: List[Any], permitted: bool
) -> List[Dict[str, Any]]:
    by_id = _visible_run_targets(db, user, ids)
    items = []
    for target in ids:
        row = by_id.get(target)
        if row is None:
            continue
        run_id, status, _flow_id, flow_name, subject = row
        reason: str | None
        if not permitted:
            outcome, reason = "blocked", "no_permission"
        elif str(status).upper() in TERMINAL:
            outcome, reason = "already", "not_running"
        elif status not in STOPPABLE_RUN_STATES:
            outcome, reason = "blocked", "not_running"
        else:
            outcome, reason = "eligible", None
        items.append(
            {
                "target_id": run_id,
                "revision": str(status),
                "name": (flow_name or "")[:300],
                "subject": (subject or "")[:500] or None,
                "preview_outcome": outcome,
                "preview_reason": reason,
            }
        )
    return items


def _flow_outcome(db: Session, flow: Any, action: str) -> Tuple[str, Optional[str]]:
    # A preset is a template, never a live target. Leave a way to restore a
    # preset retired before this distinction was made.
    if flow.is_preset and action != "restore":
        return "blocked", "preset"
    if action in ("pause", "resume") and flow.agent_type == "mcp_code":
        return "blocked", "code_flow_review_required"
    retired = flow.retired_at is not None
    if action == "pause":
        if retired:
            return "already", "retired"
        return ("eligible", None) if flow.is_enabled else ("already", "paused")
    if action == "resume":
        if retired:
            return "blocked", "retired"
        return ("already", "enabled") if flow.is_enabled else ("eligible", None)
    if action == "retire":
        if retired:
            return "already", "retired"
        if crud_flow.dependents(db, flow=flow):
            return "blocked", "has_dependents"
        return "eligible", None
    # restore
    return ("eligible", None) if retired else ("already", "not_retired")


def _visible_flow_targets(db: Session, user: Any, ids: list[Any]) -> dict[Any, Any]:
    """Recheck visibility for a preview or a single page of stored receipts."""
    rows = crud_flow.grouping_rows(
        db, account_id=user.account_id, include_shared=True, ids=ids
    )
    return {
        row.id: row
        for row in console_groups.filter_viewable(
            db, user, console_groups.VISIBLE_FLOW, rows
        )
    }


def _flow_items(
    db: Session, user: Any, ids: List[Any], action: str, permitted: bool
) -> List[Dict[str, Any]]:
    rows = _visible_flow_targets(db, user, ids)
    items = []
    for target in ids:
        flow = rows.get(target)
        if flow is None:
            continue
        reason: str | None
        if not permitted:
            outcome, reason = "blocked", "no_permission"
        elif flow.account_id != user.account_id:
            outcome, reason = "blocked", "shared_flow"
        else:
            outcome, reason = _flow_outcome(db, flow, action)
        items.append(
            {
                "target_id": flow.id,
                "revision": str(flow.config_revision),
                "name": (flow.name or "")[:300],
                "subject": None,
                "preview_outcome": outcome,
                "preview_reason": reason,
            }
        )
    return items


def _runner_outcome(
    db: Session, user: Any, runner: Any, action: str, selected: set[str]
) -> Tuple[str, Optional[str]]:
    retired = runner.retired_at is not None
    if str(runner.registered_by_user_id) != str(user.id):
        return "blocked", "not_owner"
    if action == "pause":
        if retired:
            return "already", "retired"
        return ("already", "paused") if runner.paused else ("eligible", None)
    if action == "resume":
        if retired:
            return "blocked", "retired"
        return ("eligible", None) if runner.paused else ("already", "not_paused")
    if retired:
        return "already", "retired"
    if last_eligible(db, runner, selected):
        return "blocked", "last_eligible_runner"
    return "eligible", None


def last_eligible(db: Session, runner: Any, selected: set[str]) -> bool:
    """Whether retiring leaves an enabled flow's pool with no runner.

    Args:
        db: Database session.
        runner: Runner about to be retired.
        selected: Ids of every runner being retired together.

    Returns:
        True when some enabled flow would have no eligible runner left.
    """
    routed = console_groups.flows_routed_to(
        db, runner, excluded_runner_ids=selected | {str(runner.id)}
    )
    return any(entry["other_eligible_runners"] == 0 for entry in routed)


def _runner_items(
    db: Session, user: Any, ids: List[Any], action: str, permitted: bool
) -> List[Dict[str, Any]]:
    rows = {
        row.id: row
        for row in console_groups.filter_viewable(
            db,
            user,
            console_groups.VISIBLE_RUNNER,
            crud_flow_runner.list_for_account(
                db, account_id=user.account_id, limit=None
            ),
        )
        if row.account_id == user.account_id
    }
    selected = {str(value) for value in ids}
    items = []
    for target in ids:
        runner = rows.get(target)
        if runner is None:
            continue
        reason: str | None
        if not permitted:
            outcome, reason = "blocked", "no_permission"
        else:
            outcome, reason = _runner_outcome(db, user, runner, action, selected)
        items.append(
            {
                "target_id": runner.id,
                "revision": str(runner.revision),
                "name": (runner.name or "")[:300],
                "subject": None,
                "preview_outcome": outcome,
                "preview_reason": reason,
            }
        )
    return items


def preview(db: Session, user: Any, request: Any) -> Any:
    """Freeze a selection.

    Args:
        db: Database session.
        user: The caller.
        request: ``SelectionPreviewRequest``.

    Returns:
        The stored selection.

    Raises:
        SelectionError: Invalid action for the kind, or too many targets.
    """
    if request.action not in VALID_ACTIONS[request.kind]:
        raise SelectionError(
            422, f"{request.action} is not an action on {request.kind}s"
        )
    scope = request.scope
    excluded = set(request.exclude_ids)
    # Fetch one more than the maximum even if every exclusion matched.
    limit = MAX_SELECTION_TARGETS + len(excluded) + 1
    try:
        if scope.type == "ids":
            ids = list(dict.fromkeys(scope.ids))
        else:
            ids = list(dict.fromkeys(_query_ids(db, user, request.kind, scope, limit)))
    except ValueError as exc:
        raise SelectionError(422, str(exc)) from exc
    ids = [value for value in ids if value not in excluded]
    if len(ids) > MAX_SELECTION_TARGETS:
        raise SelectionError(
            422, f"A selection holds at most {MAX_SELECTION_TARGETS} targets"
        )
    permitted = holds_permission(db, user, PERMISSION[request.kind])
    if request.kind == "run":
        items = _run_items(db, user, ids, permitted)
    elif request.kind == "flow":
        items = _flow_items(db, user, ids, request.action, permitted)
    else:
        items = _runner_items(db, user, ids, request.action, permitted)
    recorded = json.loads(request.model_dump_json())
    query_hash = hashlib.sha256(
        json.dumps(
            {**recorded, "account": str(user.account_id), "user": str(user.id)},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return crud_work_selection.create_with_items(
        db,
        account_id=user.account_id,
        actor_user_id=user.id,
        kind=request.kind,
        action=request.action,
        query_hash=query_hash,
        filters=recorded,
        expires_at=_now() + SELECTION_TTL,
        items=items,
    )


# -- Apply -----------------------------------------------------------------


def _audit(
    db: Session, user: Any, selection: Any, item: Any, outcome: str, reason: Any
) -> None:
    """One audit entry per item decision."""
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action=f"work_selection_{selection.kind}_{selection.action}",
        resource_type={
            "run": "flow_execution",
            "flow": "flow",
            "runner": "flow_runner",
        }[selection.kind],
        resource_id=str(item.target_id),
        status="success" if outcome == "applied" else outcome,
        details={
            "selection_id": str(selection.id),
            "outcome": outcome,
            "reason": reason,
            "revision": item.revision,
        },
        commit=False,
    )


def _apply_flow(
    db: Session, user: Any, selection: Any, item: Any, matches: set[Any] | None
) -> Tuple[str, Optional[str]]:
    flow = crud_flow.get(
        db, id=item.target_id, account_id=user.account_id, for_update=True
    )
    if flow is None:
        return "failed", "not_found"
    if not console_groups.filter_viewable(
        db, user, console_groups.VISIBLE_FLOW, [flow]
    ):
        return "rejected", "no_permission"
    if str(flow.config_revision) != str(item.revision):
        return "changed", "revision_changed"
    if matches is not None and item.target_id not in matches:
        return "changed", "scope_changed"
    outcome, reason = _flow_outcome(db, flow, selection.action)
    if outcome == "already":
        return "already", reason
    if outcome == "blocked":
        return "rejected", reason
    action = selection.action
    if action in ("pause", "resume"):
        crud_flow.set_lifecycle(
            db, flow=flow, is_enabled=action == "resume", commit=False
        )
    else:
        crud_flow.set_lifecycle(
            db, flow=flow, retired=action == "retire", user_id=user.id, commit=False
        )
    log_config_change(
        db,
        user=user,
        config_type="flow",
        action={
            "pause": "disabled",
            "resume": "enabled",
            "retire": "retired",
            "restore": "restored",
        }[action],
        new_value={"id": str(flow.id), "name": flow.name},
    )
    return "applied", None


def _apply_runner(
    db: Session, user: Any, selection: Any, item: Any, selected: set[str]
) -> Tuple[str, Optional[str]]:
    runner = crud_flow_runner.get(
        db, id=item.target_id, account_id=str(user.account_id)
    )
    if runner is None:
        return "failed", "not_found"
    if not console_groups.filter_viewable(
        db, user, console_groups.VISIBLE_RUNNER, [runner]
    ):
        return "rejected", "no_permission"
    if str(runner.registered_by_user_id) != str(user.id):
        return "rejected", "not_owner"
    if str(runner.revision) != str(item.revision):
        return "changed", "revision_changed"
    outcome, reason = _runner_outcome(db, user, runner, selection.action, selected)
    if outcome == "already":
        return "already", reason
    if outcome == "blocked":
        return "rejected", reason
    if selection.action == "retire":
        crud_flow_runner.retire(db, runner=runner, user_id=user.id, commit=False)
    else:
        crud_flow_runner.set_paused(
            db, runner=runner, paused=selection.action == "pause", commit=False
        )
    return "applied", None


async def _stop_runs(db: Session, user: Any, selection: Any, items: List[Any]) -> None:
    """Stop each still-running run through the single-execution stop path."""
    from preloop.sync.services.event_bus import get_nats_client

    try:
        nats_client = await get_nats_client()
    except Exception:  # noqa: BLE001 - stop still writes the status without NATS
        nats_client = None
    for item in items:
        target_id = item.target_id
        try:
            outcome, reason = await _stop_one(db, user, item, nats_client)
        except Exception as exc:
            logger.error(
                "Bulk stop failed for one execution",
                extra={
                    "execution_id": str(target_id),
                    "error_type": type(exc).__name__,
                },
            )
            db.rollback()
            outcome, reason = "failed", "stop_failed"
        # The single stop commits. Persist its receipt before the next
        # command, so resuming after a disconnect skips completed work.
        crud_work_selection.record_receipt(
            db, item=item, outcome=outcome, reason=reason, at=_now()
        )
        _audit(db, user, selection, item, outcome, reason)
        db.commit()


async def _stop_one(
    db: Session, user: Any, item: Any, nats_client: Any
) -> tuple[str, str | None]:
    """Recheck the current attempt, its visibility and permission before Stop."""
    from preloop.api.endpoints.flows import stop_execution_for_user

    if not holds_permission(db, user, "execute_flows"):
        return "rejected", "no_permission"
    execution = crud_flow_execution.get(
        db=db, id=item.target_id, account_id=user.account_id, refresh=True
    )
    if execution is None:
        return "failed", "not_found"
    flow = crud_flow.get(db, id=str(execution.flow_id), account_id=user.account_id)
    owner = own_work_user_id(db, user)
    if (
        flow is None
        or flow.builtin_agent
        or (owner is not None and flow.created_by_user_id != owner)
        or not console_groups.filter_viewable(
            db, user, console_groups.VISIBLE_FLOW, [flow]
        )
    ):
        return "rejected", "no_permission"
    if str(execution.status).upper() in TERMINAL:
        return "already", "already_finished"
    if (
        str(execution.status) != item.revision
        or str(execution.status) not in STOPPABLE_RUN_STATES
    ):
        return "changed", "revision_changed"
    reply = await stop_execution_for_user(db, execution, user, nats_client=nats_client)
    if reply.get("status") == "stopped":
        return "applied", None
    if reply.get("status") == "not_running":
        return "already", "already_finished"
    return "failed", "stop_failed"


def apply(
    db: Session,
    user: Any,
    selection_id: Any,
    idempotency_key: str,
    *,
    run_async: Callable[[Any], Any] = asyncio.run,
) -> Any:
    """Apply a selection's eligible items once, or replay its receipts.

    Args:
        db: Database session.
        user: The caller (must be the one who previewed it).
        selection_id: Selection id.
        idempotency_key: Caller's key; the same key resumes or replays.
        run_async: Runs the async stop batch (a sync handler has no loop).

    Returns:
        The selection after apply.

    Raises:
        SelectionError: 404 unknown, 409 expired or applied with another key.
    """
    selection = crud_work_selection.get_for_actor(
        db, selection_id=selection_id, account_id=user.account_id, user_id=user.id
    )
    if selection is None:
        raise SelectionError(404, "Selection not found")
    selection = crud_work_selection.lock(db, selection_id=selection.id)
    if selection is None:
        raise SelectionError(404, "Selection not found")
    if selection.idempotency_key is not None:
        if selection.idempotency_key != idempotency_key:
            db.rollback()
            raise SelectionError(409, "already_applied")
        if selection.state == "applied":
            db.rollback()
            return selection
    elif selection_state(selection) == "expired":
        db.rollback()
        raise SelectionError(409, "expired")
    # Stops and lifecycle operations may commit inside a batch, releasing
    # row locks. Serialize same-key resumes across those commits.
    with crud_flow_execution.runtime_lease(
        db, key=f"work-selection:{selection.id}"
    ) as acquired:
        if not acquired:
            db.rollback()
            return selection
        return _apply_pending(db, user, selection, idempotency_key, run_async)


def _apply_pending(
    db: Session,
    user: Any,
    selection: Any,
    idempotency_key: str,
    run_async: Callable[[Any], Any],
) -> Any:
    """Finish only unreceipted work while holding the selection lease."""
    selection = crud_work_selection.set_state(
        db, selection=selection, state="applying", idempotency_key=idempotency_key
    )
    permission = PERMISSION[selection.kind]
    flow_scope = None
    if selection.kind == "flow":
        scope = selection.filters["scope"]
        if scope["type"] == "query":
            flow_scope = SelectionQueryScope.model_validate(scope)
    selected: set[str] = set()
    if selection.kind == "runner" and selection.action == "retire":
        selected = {
            str(item.target_id)
            for item in crud_work_selection.list_items(
                db, selection_id=selection.id, limit=MAX_SELECTION_TARGETS
            )
        }
    while True:
        batch = crud_work_selection.pending_items(
            db, selection_id=selection.id, limit=APPLY_BATCH_SIZE
        )
        if not batch:
            break
        decisions: dict[Any, tuple[str, str | None]]
        if selection.kind == "run":
            run_async(_stop_runs(db, user, selection, batch))
            continue
        else:
            decisions = {}
            # Run history and inherited pools can change membership without
            # touching config_revision. Never add ids from a refreshed query.
            matches = None
            if flow_scope is not None:
                matches = set(
                    _matching_flows(
                        db, user, flow_scope, ids=[item.target_id for item in batch]
                    )
                )
            for item in batch:
                if not holds_permission(db, user, permission):
                    decisions[item.id] = ("rejected", "no_permission")
                elif selection.kind == "flow":
                    decisions[item.id] = _apply_flow(db, user, selection, item, matches)
                else:
                    decisions[item.id] = _apply_runner(
                        db, user, selection, item, selected
                    )
        at = _now()
        for item in batch:
            outcome, reason = decisions[item.id]
            crud_work_selection.record_receipt(
                db, item=item, outcome=outcome, reason=reason, at=at
            )
            _audit(db, user, selection, item, outcome, reason)
        db.commit()
    selection = crud_work_selection.lock(db, selection_id=selection.id)
    if selection is None:
        raise SelectionError(404, "Selection not found")
    return crud_work_selection.set_state(
        db, selection=selection, state="applied", applied_at=_now()
    )


def progress(db: Session, selection: Any) -> Dict[str, Any]:
    """The progress read of a selection."""
    counts = crud_work_selection.counts(db, selection_id=selection.id)
    return {
        "id": selection.id,
        "kind": selection.kind,
        "action": selection.action,
        "state": selection_state(selection),
        "counts": {
            key: counts.get(key, 0)
            for key in (
                "eligible",
                "applied",
                "already",
                "changed",
                "failed",
                "rejected",
                "blocked",
            )
        },
        "expires_at": selection.expires_at,
    }


def receipt_views(
    db: Session, user: Any, kind: str, items: list[Any]
) -> list[dict[str, Any]]:
    """Preserve outcomes but redact names and subjects outside the current scope."""
    views = [item_view(item) for item in items]
    if kind in ("run", "flow"):
        resolve = _visible_run_targets if kind == "run" else _visible_flow_targets
        visible = resolve(db, user, [item.target_id for item in items])
        for view in views:
            if view["target_id"] not in visible:
                view.update(name=None, subject=None)
    return views


def item_view(item: Any) -> Dict[str, Any]:
    """An item's current outcome: the receipt after apply, else the preview."""
    return {
        "target_id": item.target_id,
        "name": item.name,
        "subject": item.subject,
        "outcome": item.apply_outcome or item.preview_outcome,
        "reason": item.apply_reason if item.apply_outcome else item.preview_reason,
    }


__all__ = [
    "SelectionError",
    "apply",
    "holds_permission",
    "item_view",
    "preview",
    "receipt_views",
    "progress",
    "selection_state",
]

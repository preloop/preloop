"""Grouped reads, lifecycle and scoped bulk actions for the console (work-02).

``flow_router`` is included into the flows router and ``runner_router`` into
the runners router before their ``/{id}`` routes, so ``/flows/groups`` and
``/runners/groups`` are not read as ids. Only people call these: the
dependency is the human ``get_current_active_user``, never a CI context.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, cast
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models.crud import (
    crud_flow_execution,
    crud_flow_runner,
    crud_work_selection,
)
from preloop.models.crud.flow import CRUDFlow
from preloop.models.crud.flow_execution import (
    RUN_OUTCOME_STATUSES,
    STOPPABLE_RUN_STATES,
    RunGroupFilter,
    RunGroupRow,
)
from preloop.models.crud.work_selection import selection_id_or_none
from preloop.models.db.session import get_db_session as get_db
from preloop.models.models.flow_runner import MAX_RUNNER_CONCURRENCY
from preloop.models.models.user import User
from preloop.plugins.account_hooks import VISIBLE_FLOW, VISIBLE_RUNNER, filter_viewable
from preloop.schemas import run_groups as rg
from preloop.schemas import work_selection as ws
from preloop.services import console_groups, runner_impact, work_selection
from preloop.services.execution_visibility import mask_execution_usage
from preloop.services.run_limits import cause_key, cause_label
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

flow_router = APIRouter()
runner_router = APIRouter()
crud_flow = CRUDFlow()

LIMIT = Query(50, ge=1, le=100)
TERMINAL = work_selection.TERMINAL


def _offset(cursor: Optional[str]) -> int:
    """Offset position of a group-list cursor (422 when malformed)."""
    try:
        value = rg.decode_cursor(cursor)
    except ValueError as exc:
        raise HTTPException(422, "Invalid cursor") from exc
    offset = (value or {}).get("o", 0)
    if not isinstance(offset, int) or offset < 0:
        raise HTTPException(422, "Invalid cursor")
    return offset


def _page(rows: List[Any], offset: int, limit: int) -> tuple[List[Any], Optional[str]]:
    """Slice an in-memory list and build the next cursor."""
    page = rows[offset : offset + limit]
    more = offset + limit < len(rows)
    return page, rg.encode_cursor({"o": offset + limit}) if more else None


def _http_url(value: Optional[str]) -> Optional[str]:
    """Keep only http(s) subject links."""
    if not value or "\\" in value or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
        if (
            parts.scheme in ("http", "https")
            and parts.hostname
            and parts.username is None
        ):
            # Accessing port also validates its range and syntax.
            if parts.port is None or parts.port > 0:
                return value
    except ValueError:
        return None
    return None


# -- Runs ------------------------------------------------------------------


def _run_filter(
    db: Session,
    user: User,
    *,
    search: Optional[str],
    flow_id: Optional[UUID],
    runner_id: Optional[UUID],
    tracker_id: Optional[str],
    status: Optional[List[str]],
    exact_status: str | None,
    cause: str | None,
    include_skipped: bool,
    started_after: Optional[datetime],
    started_before: Optional[datetime],
    as_of: Optional[datetime],
) -> RunGroupFilter:
    try:
        return console_groups.build_run_filter(
            db,
            user,
            as_of=as_of,
            search=search,
            flow_id=flow_id,
            runner_id=runner_id,
            tracker_id=tracker_id,
            status=status,
            exact_status=exact_status,
            cause=cause,
            include_skipped=include_skipped,
            started_after=started_after,
            started_before=started_before,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _check_by(by: str) -> None:
    try:
        console_groups.check_run_dimension(by)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class _RunQuery:
    """The shared run filter query parameters."""

    def __init__(
        self,
        search: Optional[str] = None,
        flow_id: Optional[UUID] = None,
        runner_id: Optional[UUID] = None,
        tracker_id: Optional[str] = None,
        status: Optional[List[str]] = Query(default=None),
        exact_status: str | None = None,
        cause: str | None = None,
        include_skipped: bool = True,
        started_after: Optional[datetime] = None,
        started_before: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
    ) -> None:
        self.params: Dict[str, Any] = {
            "search": search,
            "flow_id": flow_id,
            "runner_id": runner_id,
            "tracker_id": tracker_id,
            "status": status,
            "exact_status": exact_status,
            "cause": cause,
            "include_skipped": include_skipped,
            "started_after": started_after,
            "started_before": started_before,
            "as_of": as_of,
        }


def _group_label(by: str, row: RunGroupRow) -> str:
    if by == "flow":
        return row.latest_flow_name or "Flow"
    if by == "outcome":
        return row.key.capitalize()
    return cause_label(row.key)


@flow_router.get("/runs/groups", response_model=rg.RunGroupPage)
@require_permission("view_flows")
def read_run_groups(
    by: str,
    cursor: Optional[str] = None,
    limit: int = LIMIT,
    query: _RunQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunGroupPage:
    """Group runs by flow, outcome or cause under one snapshot.

    The response's ``as_of`` is the snapshot; send it back on every later
    read of the same view so counts and pages agree.
    """
    _check_by(by)
    run_filter = _run_filter(db, current_user, **query.params)
    offset = _offset(cursor)
    rows = crud_flow_execution.run_groups(
        db, run_filter=run_filter, by=by, offset=offset, limit=limit + 1
    )
    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    items = [
        rg.RunGroup(
            key=row.key,
            label=_group_label(by, row),
            runs=row.runs,
            failed=row.failed,
            affected_flows=row.affected_flows,
            latest=(
                rg.RunGroupLatest(
                    id=row.latest_id,
                    flow_id=row.latest_flow_id,
                    flow_name=row.latest_flow_name,
                    subject=row.latest_subject,
                    subject_url=_http_url(row.latest_subject_url),
                    start_time=row.latest_start_time,
                )
                if row.latest_id
                else None
            ),
            estimated_cost_usd=round(row.estimated_cost, 6) if cost_visible else None,
            priced_runs=row.priced_runs if cost_visible else None,
        )
        for row in rows[:limit]
    ]
    return rg.RunGroupPage(
        as_of=run_filter.as_of,
        items=items,
        next_cursor=(
            rg.encode_cursor({"o": offset + limit}) if len(rows) > limit else None
        ),
    )


@flow_router.get("/runs/count", response_model=rg.RunCount)
@require_permission("view_flows")
def read_run_count(
    query: _RunQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunCount:
    """Matched runs, all runs in the same range and groups per dimension."""
    run_filter = _run_filter(db, current_user, **query.params)
    counts = crud_flow_execution.run_group_counts(db, run_filter=run_filter)
    total = crud_flow_execution.run_group_counts(
        db, run_filter=run_filter.range_only()
    )["matched"]
    return rg.RunCount(
        matched=counts["matched"],
        total=total,
        groups=rg.RunGroupCounts(
            flow=counts["flow"], outcome=counts["outcome"], cause=counts["cause"]
        ),
    )


def _outcome_of(row: Any) -> str:
    """The bucket the grouped read files this run under."""
    upper = str(row.continuation_status or row.status).upper()
    for key, values in RUN_OUTCOME_STATUSES.items():
        if upper in values:
            return key
    return "waiting"


def _run_member(row: Any, may_execute: bool) -> rg.RunGroupMember:
    """Expose the same batched facts as a case, without session credentials."""
    outcome = _outcome_of(row)
    cause = (
        cause_key(row.failure_category, row.error_message) or "unknown"
        if outcome == "failed"
        else "none"
    )
    runner = rg.ExecutionRunnerSummary.model_validate(row.runner)
    return rg.RunGroupMember.model_validate(
        {
            **vars(row),
            "flow_name": row.flow.name,
            "outcome": outcome,
            "cause_label": cause_label(cause),
            "subject": row.trigger_subject,
            "subject_url": _http_url(row.trigger_subject_url),
            "trigger_subject_ci_url": _http_url(row.trigger_subject_ci_url),
            "estimated_cost_usd": row.estimated_cost
            if getattr(row, "token_usage", None)
            else row.estimated_cost or None,
            "runner_name": runner.name if runner.kind != "unknown" else None,
            "waiting_for_owner": row.error_message == "Waiting for runner owner",
            "has_session": bool(row.agent_session_reference),
            "can_stop": may_execute and row.status in STOPPABLE_RUN_STATES,
            "can_retry": may_execute
            and row.status in TERMINAL
            and row.flow.retired_at is None
            and row.flow.publication_mode != "read_only"
            and not row.park_resume_of
            and (
                (row.retry_kind == "ordinary" and not row.resume_of)
                or (row.retry_kind == "manual_repair" and row.flow.is_enabled)
            ),
        }
    )


@flow_router.get("/runs/groups/{by}/{key}/runs", response_model=rg.RunGroupMemberPage)
@require_permission("view_flows")
def read_run_group_members(
    by: str,
    key: str,
    cursor: Optional[str] = None,
    sort: str = "-started",
    limit: int = LIMIT,
    query: _RunQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunGroupMemberPage:
    """One group's runs, newest first, keyset paged."""
    _check_by(by)
    run_filter = _run_filter(db, current_user, **query.params)
    from preloop.api.endpoints.flows import (
        _project_execution_runners,
        _project_models_used,
    )
    from preloop.services.execution_metrics import (
        project_execution_totals,
        project_resume_lineage,
    )

    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    if not cost_visible and any(
        part.removeprefix("-")
        in {"cost", "tokens", "tokens-in", "tokens-out", "tokens-cached"}
        for part in sort.split(",")
    ):
        raise HTTPException(403, "Cost access required")
    try:
        position = rg.decode_cursor(cursor)
        if position and position.get("sort", "-started") != sort:
            raise ValueError("Sort changed")
        offset = _offset(cursor) if sort != "-started" else 0
        after = (
            (datetime.fromisoformat(position["t"]), UUID(position["i"]))
            if position and sort == "-started"
            else None
        )
        rows = crud_flow_execution.run_group_members(
            db,
            run_filter=run_filter,
            by=by,
            key=key,
            after=after,
            limit=limit + 1,
            sort=sort,
            offset=offset,
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(422, "Invalid cursor or sort") from exc
    page = rows[:limit]
    _project_models_used(db, page, account_id=current_user.account_id)
    _project_execution_runners(db, page)
    project_execution_totals(db, page)
    project_resume_lineage(
        db, page, account_id=current_user.account_id, include_totals=cost_visible
    )
    may_execute = work_selection.holds_permission(db, current_user, "execute_flows")
    items = [_run_member(row, may_execute) for row in page]
    if not cost_visible:
        for item in items:
            mask_execution_usage(item)
    next_cursor = None
    if len(rows) > limit and page:
        last = page[-1]
        next_cursor = rg.encode_cursor(
            {"t": last.start_time.isoformat(), "i": str(last.id)}
            if sort == "-started"
            else {"sort": sort, "o": offset + limit}
        )
    return rg.RunGroupMemberPage(items=items, next_cursor=next_cursor)


@flow_router.get("/runs/groups/{by}/{key}/count", response_model=rg.MatchedCount)
@require_permission("view_flows")
def read_run_group_count(
    by: str,
    key: str,
    query: _RunQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.MatchedCount:
    """How many runs one group holds under the shared filter."""
    _check_by(by)
    run_filter = _run_filter(db, current_user, **query.params)
    return rg.MatchedCount(
        matched=crud_flow_execution.count_run_group_members(
            db, run_filter=run_filter, by=by, key=key
        )
    )


# -- Flows -----------------------------------------------------------------


class _FlowQuery:
    """Flow list filters."""

    def __init__(
        self,
        types: list[console_groups.FlowType] | None = Query(None, alias="type"),
        statuses: list[console_groups.FlowStatus] | None = Query(None, alias="status"),
        stats_since: datetime | None = None,
        search: Optional[str] = None,
        state: console_groups.FlowState | None = None,
        tracker_id: Optional[str] = None,
        pool: Optional[str] = None,
        last_run_before: Optional[datetime] = None,
        never_run: Optional[bool] = None,
        include_retired: bool = False,
    ) -> None:
        self.filter = console_groups.FlowFilter(
            type=types or [],
            status=statuses or [],
            stats_since=stats_since,
            search=search,
            state=state,
            tracker_id=tracker_id,
            pool=pool,
            last_run_before=last_run_before,
            never_run=never_run,
            include_retired=include_retired,
        )


def _check_flow_by(by: str) -> None:
    if by not in console_groups.FLOW_GROUP_DIMENSIONS:
        raise HTTPException(422, f"Unknown grouping {by!r}")


@flow_router.get("/flows/groups", response_model=rg.FlowGroupPage)
@require_permission("view_flows")
def read_flow_groups(
    by: str,
    cursor: Optional[str] = None,
    limit: int = LIMIT,
    query: _FlowQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.FlowGroupPage:
    """Group flows by preset, tracker, pool or state; one group per flow."""
    _check_flow_by(by)
    entries, _ = console_groups.flow_entries(db, current_user, query.filter)
    page, next_cursor = _page(
        console_groups.flow_groups(entries, by), _offset(cursor), limit
    )
    return rg.FlowGroupPage(
        items=[rg.FlowGroup(**group) for group in page], next_cursor=next_cursor
    )


@flow_router.get("/flows/count", response_model=rg.FlowCount)
@require_permission("view_flows")
def read_flow_count(
    query: _FlowQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.FlowCount:
    """Flows matching the filters, and all unretired visible flows."""
    entries, total = console_groups.flow_entries(db, current_user, query.filter)
    return rg.FlowCount(matched=len(entries), total=total)


@flow_router.get(
    "/flows/groups/{by}/{key}/flows", response_model=rg.FlowGroupMemberPage
)
@require_permission("view_flows")
def read_flow_group_members(
    by: str,
    key: str,
    cursor: Optional[str] = None,
    limit: int = LIMIT,
    query: _FlowQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.FlowGroupMemberPage:
    """One group's flows, by name."""
    _check_flow_by(by)
    entries, _ = console_groups.flow_entries(db, current_user, query.filter)
    members = [entry for entry in entries if entry.keys[by][0] == key]
    page, next_cursor = _page(members, _offset(cursor), limit)
    return rg.FlowGroupMemberPage(
        items=[rg.FlowGroupMember(**console_groups.flow_member(e)) for e in page],
        next_cursor=next_cursor,
    )


def _lifecycle(
    db: Session, user: User, flow_id: UUID, body: rg.FlowLifecycleRequest, retire: bool
) -> rg.FlowLifecycleResponse:
    ensure_permission_in_oss(db, user, "edit_flows")
    flow = crud_flow.get(db, id=flow_id, account_id=user.account_id, for_update=True)
    if flow is None or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        raise HTTPException(404, "Flow not found")
    if (
        body.config_revision is not None
        and body.config_revision != flow.config_revision
    ):
        db.rollback()
        raise HTTPException(412, {"current_revision": flow.config_revision})
    if retire and flow.retired_at is None:
        dependents = crud_flow.dependents(db, flow=flow)
        if dependents:
            db.rollback()
            raise HTTPException(
                409,
                {
                    "code": "has_dependents",
                    "message": "Other flows depend on this flow.",
                    "flows": [{"id": str(d.id), "name": d.name} for d in dependents],
                },
            )
    changed = (flow.retired_at is None) == retire
    if changed:
        flow = crud_flow.set_lifecycle(db, flow=flow, retired=retire, user_id=user.id)
        log_config_change(
            db,
            user=user,
            config_type="flow",
            action="retired" if retire else "restored",
            new_value={"id": str(flow.id), "name": flow.name},
        )
    else:
        db.rollback()
    return rg.FlowLifecycleResponse(
        id=flow.id,
        is_enabled=bool(flow.is_enabled),
        retired_at=cast(datetime | None, flow.retired_at),
        config_revision=int(flow.config_revision),
    )


@flow_router.post("/flows/{flow_id}/retire", response_model=rg.FlowLifecycleResponse)
@require_permission("edit_flows")
def retire_flow(
    flow_id: UUID,
    body: rg.FlowLifecycleRequest = Body(default_factory=rg.FlowLifecycleRequest),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.FlowLifecycleResponse:
    """Retire a flow: paused, refused by every start path, history kept.

    409 ``has_dependents`` while another flow chains on it or may call it.
    """
    return _lifecycle(db, current_user, flow_id, body, retire=True)


@flow_router.post("/flows/{flow_id}/restore", response_model=rg.FlowLifecycleResponse)
@require_permission("edit_flows")
def restore_flow(
    flow_id: UUID,
    body: rg.FlowLifecycleRequest = Body(default_factory=rg.FlowLifecycleRequest),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.FlowLifecycleResponse:
    """Restore a retired flow. It stays paused until explicitly resumed."""
    return _lifecycle(db, current_user, flow_id, body, retire=False)


# -- Work selections -------------------------------------------------------


def _selection(db: Session, user: User, selection_id: str) -> Any:
    parsed = selection_id_or_none(selection_id)
    selection = (
        crud_work_selection.get_for_actor(
            db, selection_id=parsed, account_id=user.account_id, user_id=user.id
        )
        if parsed
        else None
    )
    if selection is None:
        raise HTTPException(404, "Selection not found")
    return selection


def _item_page(
    db: Session,
    selection_id: Any,
    cursor: Optional[str],
    limit: int,
    outcome: Any,
    *,
    viewer: User | None = None,
    kind: str = "",
) -> tuple[List[ws.SelectionItem], Optional[str]]:
    try:
        position = rg.decode_cursor(cursor)
        after = int((position or {}).get("p", -1))
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "Invalid cursor") from exc
    rows = crud_work_selection.list_items(
        db,
        selection_id=selection_id,
        after_position=after,
        limit=limit + 1,
        outcome=outcome,
    )
    page = rows[:limit]
    next_cursor = (
        rg.encode_cursor({"p": page[-1].position}) if len(rows) > limit else None
    )
    views = (
        work_selection.receipt_views(db, viewer, kind, page)
        if viewer is not None
        else [work_selection.item_view(r) for r in page]
    )
    return [ws.SelectionItem(**view) for view in views], next_cursor


@flow_router.post("/work-selections/preview", response_model=ws.SelectionPreview)
@require_permission("view_flows")
def preview_work_selection(
    body: ws.SelectionPreviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> ws.SelectionPreview:
    """Freeze a bulk action's targets with their revisions for 15 minutes."""
    try:
        selection = work_selection.preview(db, current_user, body)
    except work_selection.SelectionError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    counts = crud_work_selection.counts(db, selection_id=selection.id)
    items, next_cursor = _item_page(db, selection.id, None, 50, None)
    return ws.SelectionPreview(
        id=selection.id,
        kind=selection.kind,
        action=selection.action,
        expires_at=selection.expires_at,
        query_hash=selection.query_hash,
        eligible_count=counts["eligible"],
        already_count=counts["already"],
        blocked_count=counts["blocked"],
        changed_count=0,
        items_preview=items,
        next_cursor=next_cursor,
    )


@flow_router.get("/work-selections/{selection_id}", response_model=ws.SelectionProgress)
@require_permission("view_flows")
def read_work_selection(
    selection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> ws.SelectionProgress:
    """A selection's state and item counts."""
    selection = _selection(db, current_user, selection_id)
    return ws.SelectionProgress(**work_selection.progress(db, selection))


@flow_router.get(
    "/work-selections/{selection_id}/items", response_model=ws.SelectionItemPage
)
@require_permission("view_flows")
def read_work_selection_items(
    selection_id: str,
    cursor: Optional[str] = None,
    limit: int = LIMIT,
    outcome: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> ws.SelectionItemPage:
    """A page of a selection's items with their current outcome."""
    selection = _selection(db, current_user, selection_id)
    items, next_cursor = _item_page(
        db,
        selection.id,
        cursor,
        limit,
        outcome,
        viewer=current_user,
        kind=selection.kind,
    )
    return ws.SelectionItemPage(items=items, next_cursor=next_cursor)


@flow_router.post(
    "/work-selections/{selection_id}/apply", response_model=ws.SelectionProgress
)
@require_permission("view_flows")
def apply_work_selection(
    selection_id: str,
    body: ws.SelectionApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> ws.SelectionProgress:
    """Apply the eligible items, rechecking each one; replay by key.

    409 ``expired`` after 15 minutes, 409 ``already_applied`` for another
    key on an applied selection. Per-item permissions are rechecked here.
    """
    selection = _selection(db, current_user, selection_id)
    try:
        selection = work_selection.apply(
            db, current_user, selection.id, body.idempotency_key
        )
    except work_selection.SelectionError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    return ws.SelectionProgress(**work_selection.progress(db, selection))


# -- Runners ---------------------------------------------------------------


class _RunnerQuery:
    """Runner list filters."""

    def __init__(
        self,
        search: Optional[str] = None,
        state: Optional[str] = Query(None, pattern="^(online|offline|paused|retired)$"),
        pool: Optional[str] = None,
        owner_id: Optional[UUID] = None,
        include_retired: bool = False,
        availability: Optional[str] = Query(None, pattern="^(available|busy|unknown)$"),
    ) -> None:
        self.filter = console_groups.RunnerFilter(
            search=search,
            state=state,
            pool=pool,
            owner_id=str(owner_id) if owner_id else None,
            include_retired=include_retired,
            availability=availability,
        )


def _check_runner_by(by: str) -> None:
    if by not in console_groups.RUNNER_GROUP_DIMENSIONS:
        raise HTTPException(422, f"Unknown grouping {by!r}")


@runner_router.get("/runners/groups", response_model=rg.RunnerGroupPage)
@require_permission("view_flows")
def read_runner_groups(
    by: str,
    cursor: Optional[str] = None,
    limit: int = LIMIT,
    query: _RunnerQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunnerGroupPage:
    """Group runners by pool (first label) or owner; one group per runner."""
    _check_runner_by(by)
    runners, _, owners = console_groups.runner_entries(db, current_user, query.filter)
    flow_pools = (
        console_groups.flows_by_pool(db, current_user.account_id)
        if by == "pool"
        else None
    )
    page, next_cursor = _page(
        console_groups.runner_groups(runners, by, owners, flow_pools),
        _offset(cursor),
        limit,
    )
    return rg.RunnerGroupPage(
        items=[rg.RunnerGroup(**group) for group in page], next_cursor=next_cursor
    )


@runner_router.get("/runners/count", response_model=rg.RunnerCount)
@require_permission("view_flows")
def read_runner_count(
    query: _RunnerQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunnerCount:
    """Matched runners, all unretired visible runners and distinct pools."""
    runners, total, _ = console_groups.runner_entries(db, current_user, query.filter)
    pools = {console_groups.runner_pool_key(row) for row in runners}
    return rg.RunnerCount(matched=len(runners), total=total, pools=len(pools))


@runner_router.get(
    "/runners/groups/{by}/{key}/runners", response_model=rg.RunnerGroupMemberPage
)
@require_permission("view_flows")
def read_runner_group_members(
    by: str,
    key: str,
    cursor: Optional[str] = None,
    limit: int = LIMIT,
    detail: bool = False,
    query: _RunnerQuery = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunnerGroupMemberPage:
    """One group's runners, by name."""
    _check_runner_by(by)
    runners, _, owners = console_groups.runner_entries(db, current_user, query.filter)
    members = [
        row
        for row in runners
        if console_groups.runner_group_key(row, by, owners)[0] == key
    ]
    page, next_cursor = _page(members, _offset(cursor), limit)
    records = _runner_records(db, current_user, page) if detail else {}
    return rg.RunnerGroupMemberPage(
        items=[
            rg.RunnerGroupMember(
                **console_groups.runner_member(row, current_user, owners),
                record=records.get(str(row.id)),
            )
            for row in page
        ],
        next_cursor=next_cursor,
    )


def _runner_records(db: Session, user: User, rows: List[Any]) -> Dict[str, Any]:
    """Full runner responses for one page, as ``GET /runners`` builds them."""
    from preloop.api.endpoints.runners import (
        _can_manage_runner_fingerprints,
        _to_response,
    )
    from preloop.services.harness_inventory import viewer_is_account_admin

    is_admin = (
        viewer_is_account_admin(db, user)
        if any(row.harness_inventory is not None for row in rows)
        else False
    )
    can_manage = (
        _can_manage_runner_fingerprints(db, user)
        if any(row.workstation_fingerprint for row in rows)
        else False
    )
    return {
        str(row.id): _to_response(
            row,
            db,
            user,
            viewer_is_admin=is_admin,
            viewer_can_manage_agents=can_manage,
        )
        for row in rows
    }


def _owned_runner(db: Session, user: User, runner_id: UUID) -> Any:
    row = crud_flow_runner.get(db, id=runner_id, account_id=str(user.account_id))
    if row is None or not filter_viewable(db, user, VISIBLE_RUNNER, [row]):
        raise HTTPException(404, "Runner not found")
    return row


@runner_router.post("/runners/{runner_id}/retire")
@require_permission("execute_flows")
def retire_runner(
    runner_id: UUID,
    expected_revision: int | None = Body(None, embed=True, ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> Any:
    """Retire a runner you own: no new leases; assigned work finishes.

    409 ``last_eligible_runner`` while an enabled flow's pool has no other
    runner. Once its work has finished, the runner's reconnects are refused.
    """
    from preloop.api.endpoints.runners import _check_expected_revision, _to_response
    from preloop.models.crud import crud_account, crud_audit_log

    ensure_permission_in_oss(db, current_user, "execute_flows")
    # Serialize the last-eligible check across simultaneous retirements.
    crud_account.lock_for_update(db, account_id=current_user.account_id)
    row = crud_flow_runner.lock_for_change(
        db, id=runner_id, account_id=str(current_user.account_id)
    )
    if row is None or not filter_viewable(db, current_user, VISIBLE_RUNNER, [row]):
        raise HTTPException(404, "Runner not found")
    if str(row.registered_by_user_id) != str(current_user.id):
        raise HTTPException(403, "Only the runner owner can retire it")
    _check_expected_revision(row, expected_revision)
    if row.retired_at is None:
        if work_selection.last_eligible(db, row, set()):
            raise HTTPException(
                409,
                {
                    "code": "last_eligible_runner",
                    "message": "An enabled flow has no other runner in this pool.",
                },
            )
        row = crud_flow_runner.retire(db, runner=row, user_id=current_user.id)
        crud_audit_log.log_action(
            db,
            account_id=current_user.account_id,
            user_id=current_user.id,
            action="runner_retired",
            resource_type="flow_runner",
            resource_id=str(row.id),
            status="success",
            details={
                "running_execution_ids": [str(v) for v in row.running_execution_ids]
            },
        )
    return _to_response(row, db, current_user)


@runner_router.get("/runners/default-pool/impact", response_model=rg.DefaultPoolImpact)
@require_permission("view_flows")
def read_default_pool_impact(
    pool: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.DefaultPoolImpact:
    """Flows that follow the account default and the runners of ``pool``.

    Read before changing the default runner pool; changing it still needs
    ``manage_account`` on the account settings write.
    """
    return rg.DefaultPoolImpact(
        **runner_impact.default_pool_impact(db, current_user, pool)
    )


@runner_router.get("/runners/{runner_id}/impact", response_model=rg.RunnerImpact)
@require_permission("view_flows")
def read_runner_impact(
    runner_id: UUID,
    change: str = Query("retire", pattern="^(retire|pause|consent|concurrency)$"),
    consent: Optional[str] = Query(None, pattern="^(always|ask_me|never)$"),
    concurrency: Optional[int] = Query(None, ge=1, le=MAX_RUNNER_CONCURRENCY),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> rg.RunnerImpact:
    """What a retire, pause, consent or concurrency change would touch.

    Names the enabled visible flows routed to this runner's pools and what
    the change does to each, counts flows the viewer cannot see, and reports
    held and waiting work, live sessions, the heartbeat and capacity. The
    returned ``revision`` is what the change endpoints accept as
    ``expected_revision``.
    """
    if change == "consent" and consent is None:
        raise HTTPException(422, "Choose the consent to preview")
    if change == "concurrency" and concurrency is None:
        raise HTTPException(422, "Choose the slot limit to preview")
    row = _owned_runner(db, current_user, runner_id)
    return rg.RunnerImpact(
        **runner_impact.runner_change_impact(
            db,
            current_user,
            row,
            runner_impact.RunnerChange(
                kind=change, consent=consent, concurrency=concurrency
            ),
        )
    )

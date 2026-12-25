"""Account-scoped reads behind the cost per work item report.

A work item is a tracker issue or a pull/merge request. Two sources say which
spend worked on one:

* ``issue_cost_execution``: a flow execution attributed to an issue rollup
  and/or a pull request.
* ``runtime_session_activity`` tool calls carrying a classified ``work_ref``
  (built-in tools, GitHub/GitLab MCP servers, ``gh``/``glab`` through a native
  hook), for flow runs and for agentic sessions outside any flow.

Every read is bounded by the account, a closed ``[since, until]`` window and
a row limit. Naive timestamp columns store UTC.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, and_, case, cast, false, func, or_, outerjoin, select
from sqlalchemy.engine import Row, RowMapping
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.console_read import report_memory
from preloop.models.crud.spend_visibility import slice_visibility
from preloop.models.crud.api_usage import (
    exclude_customer_overhead_condition,
    gateway_action_condition,
)
from preloop.models.crud.fleet_activity import _missing_cost, _naive
from preloop.models.crud.fleet_map import WORK_REF_STATUSES
from preloop.models.crud.pull_request_cost import coverage_columns
from preloop.models.crud.fleet_work import ASSIGNED_LINKS


def execution_links(
    db: Session,
    *,
    account_id: uuid.UUID,
    since: datetime,
    until: datetime,
    limit: int,
) -> list[Row[Any]]:
    """Flow executions attributed to an issue or a pull request in the window.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        since: Inclusive window start (execution start time).
        until: Inclusive window end.
        limit: Maximum rows.

    Returns:
        Rows of ``execution_id``, ``pr_key``, ``issue_key``, ``issue_url``
        and ``issue_title``; the issue columns are NULL without a rollup.
    """
    x, r = models.IssueCostExecution, models.IssueCostRollup
    return list(
        db.execute(
            select(
                x.execution_id,
                x.pr_key,
                r.issue_key,
                r.issue_url,
                r.title.label("issue_title"),
            )
            .select_from(x)
            .outerjoin(r, (r.id == x.rollup_id) & (r.account_id == account_id))
            .where(
                x.account_id == account_id,
                x.link.in_(ASSIGNED_LINKS),
                or_(x.rollup_id.is_not(None), x.pr_key.is_not(None)),
                x.start_time >= since,
                x.start_time <= until,
            )
            .order_by(x.start_time.desc())
            .limit(limit)
        ).all()
    )


def work_ref_calls(
    db: Session,
    *,
    account_id: uuid.UUID,
    since: datetime,
    until: datetime,
    limit: int,
) -> list[Row[Any]]:
    """Classified work tool calls in the window, newest first.

    Served by ``ix_runtime_session_activity_work_ref``.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        since: Inclusive window start.
        until: Inclusive window end.
        limit: Maximum rows.

    Returns:
        Rows of ``runtime_session_id``, ``flow_execution_id`` and
        ``work_ref`` (the stored dictionary).
    """
    a = models.RuntimeSessionActivity
    return list(
        db.execute(
            select(
                a.runtime_session_id,
                a.flow_execution_id,
                a.metadata_["work_ref"].label("work_ref"),
            )
            .where(
                a.account_id == account_id,
                a.activity_type == "tool_call",
                a.metadata_.has_key("work_ref"),
                a.status.in_(WORK_REF_STATUSES),
                a.timestamp >= _naive(since),
                a.timestamp <= _naive(until),
            )
            .order_by(a.timestamp.desc())
            .limit(limit)
        ).all()
    )


def work_ref_call_count(
    db: Session,
    *,
    account_id: uuid.UUID,
    since: datetime,
    until: datetime,
    cap: int,
) -> int:
    """Count the rows :func:`work_ref_calls` would read, stopping at ``cap``.

    Same selection and index as :func:`work_ref_calls`, without the stored
    dictionaries, so the count reads the index alone.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        since: Inclusive window start.
        until: Inclusive window end.
        cap: Most rows counted.

    Returns:
        The number of rows, at most ``cap``.
    """
    a = models.RuntimeSessionActivity
    rows = (
        # An indexed column, so no heap row is visited for its value.
        select(a.timestamp)
        .where(
            a.account_id == account_id,
            a.activity_type == "tool_call",
            a.metadata_.has_key("work_ref"),
            a.status.in_(WORK_REF_STATUSES),
            a.timestamp >= _naive(since),
            a.timestamp <= _naive(until),
        )
        .limit(cap)
        .subquery()
    )
    return db.scalar(select(func.count()).select_from(rows)) or 0


def contributor_usage(
    db: Session,
    *,
    account_id: uuid.UUID,
    execution_ids: Collection[uuid.UUID],
    session_ids: Collection[uuid.UUID],
    since: datetime,
    until: datetime,
    limit: int,
    identify: bool = True,
) -> list[RowMapping]:
    """Gateway spend of the given executions and sessions, one row per slice.

    A slice is one contributor (its flow execution, else its runtime session)
    by flow, model, user and runtime principal, so a caller can split the
    contributor's spend over its work items and still drill down.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        execution_ids: Flow executions whose rows count.
        session_ids: Runtime sessions whose rows outside a flow run count.
        since: Inclusive window start.
        until: Inclusive window end.
        limit: Maximum slices.
        identify: Resolve the visibility of the named dimensions. Without
            it the slices and amounts are the same and every named column
            (``flow_id``, ``principal_type``, ``principal_id``,
            ``principal_name``) is NULL. Visibility never drops a receipt,
            so a caller that reads only contributors and amounts skips the
            per-receipt history checks.

    Returns:
        Mappings with ``flow_execution_id``, ``runtime_session_id``,
        ``flow_id``, ``model``, ``user_id``, ``principal_type``,
        ``principal_id``, ``principal_name`` and the ``_totals`` columns
        (``request_count``, token sums, ``estimated_cost``, ``currency``,
        ``partial``).
    """
    if not execution_ids and not session_ids:
        return []
    usage, execution = models.ApiUsage, models.FlowExecution
    owner: list[Any] = []
    if execution_ids:
        owner.append(usage.flow_execution_id.in_(list(execution_ids)))
    if session_ids:
        owner.append(
            usage.flow_execution_id.is_(None)
            & usage.runtime_session_id.in_(list(session_ids))
        )
    # Outside a flow run the execution join cannot match: skip it there.
    joined = bool(execution_ids)
    flow_id = (
        func.coalesce(usage.flow_id, execution.flow_id) if joined else usage.flow_id
    )
    model = func.coalesce(usage.model_alias, "unknown")
    selection = and_(
        usage.account_id == account_id,
        gateway_action_condition(),
        exclude_customer_overhead_condition(),
        # Implied by the owner filter; stated so the planner can use
        # ix_api_usage_customer_session_keys for the account range.
        or_(
            usage.runtime_session_id.is_not(None),
            usage.flow_execution_id.is_not(None),
        ),
        or_(*owner),
        usage.timestamp >= _naive(since),
        usage.timestamp <= _naive(until),
    )
    source = (
        outerjoin(usage, execution, execution.id == usage.flow_execution_id)
        if joined
        else usage
    )
    # First fold the receipts into slices, also keyed by every input of the
    # visibility check, so that check runs once per slice. Checked receipt by
    # receipt, PostgreSQL estimated a few dozen rows where a large account has
    # about a hundred thousand: it probed each receipt again by primary key,
    # compared each with every visible session and sorted the wide rows.
    missing = _missing_cost(usage, lookup_budget=False)
    currency = func.coalesce(usage.currency, "USD")
    slices = (
        select(
            usage.flow_execution_id,
            usage.runtime_session_id,
            flow_id.label("flow_key"),
            model.label("model"),
            usage.user_id,
            usage.runtime_principal_type,
            usage.runtime_principal_id,
            usage.api_key_id,
            usage.flow_id,
            func.max(usage.runtime_principal_name).label("principal_name"),
            func.sum(usage.total_tokens).label("total_tokens"),
            *coverage_columns(usage)[1:],
            func.count().label("request_count"),
            func.sum(usage.prompt_tokens).label("input_tokens"),
            func.sum(usage.completion_tokens).label("output_tokens"),
            func.sum(usage.cache_read_tokens).label("cache_read_tokens"),
            func.sum(usage.cache_creation_tokens).label("cache_write_tokens"),
            func.min(currency).label("low_currency"),
            func.max(currency).label("high_currency"),
            func.sum(case((missing, None), else_=usage.estimated_cost)).label("known"),
            func.bool_or(
                or_(
                    usage.prompt_tokens.is_(None),
                    usage.completion_tokens.is_(None),
                    missing,
                )
            ).label("gaps"),
        )
        .select_from(source)
        .where(selection)
        .group_by(
            usage.flow_execution_id,
            usage.runtime_session_id,
            flow_id,
            model,
            usage.user_id,
            usage.runtime_principal_type,
            usage.runtime_principal_id,
            usage.api_key_id,
            usage.flow_id,
        )
        .subquery()
    )
    visible: Any = false()
    if identify:
        visible = slice_visibility(account_id, selection, slices)
    checked = select(slices, visible.label("identifiable")).subquery()
    s = checked.c
    identifiable = s.identifiable
    one_currency = func.min(s.low_currency) == func.max(s.high_currency)

    def total(column: Any, label: str) -> Any:
        """Add up a slice count, keeping the integer type of a row count."""
        return cast(func.sum(column), BigInteger).label(label)

    statement = (
        select(
            s.flow_execution_id.label("flow_execution_id"),
            identifiable.label("identifiable"),
            s.runtime_session_id.label("runtime_session_id"),
            s.flow_key.label("flow_id"),
            s.model.label("model"),
            s.user_id.label("user_id"),
            s.runtime_principal_type.label("principal_type"),
            s.runtime_principal_id.label("principal_id"),
            func.max(s.principal_name).label("principal_name"),
            total(s.total_tokens, "total_tokens"),
            total(s.unpriced_requests, "unpriced_requests"),
            total(s.subscription_requests, "subscription_requests"),
            func.sum(s.api_equivalent_cost).label("api_equivalent_cost"),
            func.sum(s.usd).label("usd"),
            total(s.request_count, "request_count"),
            total(s.input_tokens, "input_tokens"),
            total(s.output_tokens, "output_tokens"),
            total(s.cache_read_tokens, "cache_read_tokens"),
            total(s.cache_write_tokens, "cache_write_tokens"),
            case((one_currency, func.sum(s.known))).label("estimated_cost"),
            case((one_currency, func.min(s.low_currency))).label("currency"),
            (func.bool_or(s.gaps) | ~one_currency).label("partial"),
        )
        .group_by(
            identifiable,
            s.flow_execution_id,
            s.runtime_session_id,
            s.flow_key,
            s.model,
            s.user_id,
            s.runtime_principal_type,
            s.runtime_principal_id,
        )
        .limit(limit)
    )
    # Keep internal contributor keys for the even split. Only the named
    # dimensions are optional, so every request still pays into its work item.
    rows = statement.subquery()
    named = {"flow_id", "principal_type", "principal_id", "principal_name"}
    projection = select(
        *(
            case((rows.c.identifiable, column)).label(column.key)
            if column.key in named
            else column
            for column in rows.c
            if column.key != "identifiable"
        )
    )
    with report_memory(db):
        return list(db.execute(projection).mappings())


def pull_request_details(
    db: Session, *, account_id: uuid.UUID, pr_keys: Collection[str]
) -> list[Row[Any]]:
    """Title, state and attributed issue of known pull requests.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        pr_keys: Normalized pull request URLs.

    Returns:
        Rows of ``pr_key``, ``title``, ``state`` and ``issue_key`` (the
        attributed rollup's key, NULL when none).
    """
    if not pr_keys:
        return []
    p, r = models.IssueCostPullRequest, models.IssueCostRollup
    return list(
        db.execute(
            select(p.pr_key, p.title, p.state, r.issue_key)
            .select_from(p)
            .outerjoin(r, (r.id == p.rollup_id) & (r.account_id == account_id))
            .where(p.account_id == account_id, p.pr_key.in_(list(pr_keys)))
        ).all()
    )


def issue_titles(
    db: Session, *, account_id: uuid.UUID, issue_keys: Collection[str]
) -> list[Row[Any]]:
    """Title and URL of issues that have a cost rollup.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        issue_keys: Canonical issue keys (``owner/repo#N`` or ``PROJ-N``).

    Returns:
        Rows of ``issue_key``, ``title`` and ``issue_url``.
    """
    if not issue_keys:
        return []
    r = models.IssueCostRollup
    return list(
        db.execute(
            select(r.issue_key, r.title, r.issue_url).where(
                r.account_id == account_id, r.issue_key.in_(list(issue_keys))
            )
        ).all()
    )


def flow_names(
    db: Session, *, account_id: uuid.UUID, flow_ids: Collection[uuid.UUID]
) -> dict[str, str]:
    """Names of the account's flows by id.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        flow_ids: Flow ids.

    Returns:
        ``{flow id: name}``.
    """
    if not flow_ids:
        return {}
    f = models.Flow
    rows = db.execute(
        select(f.id, f.name).where(f.account_id == account_id, f.id.in_(list(flow_ids)))
    ).all()
    return {str(row.id): str(row.name) for row in rows}


def user_names(
    db: Session, *, account_id: uuid.UUID, user_ids: Collection[uuid.UUID]
) -> dict[str, str]:
    """Display names of the account's users by id.

    Args:
        db: Request database session.
        account_id: Selected membership's owning tenant.
        user_ids: User ids.

    Returns:
        ``{user id: full name, else username}``.
    """
    if not user_ids:
        return {}
    u = models.User
    rows = db.execute(
        select(u.id, u.full_name, u.username).where(
            u.account_id == account_id, u.id.in_(list(user_ids))
        )
    ).all()
    return {str(row.id): str(row.full_name or row.username) for row in rows}

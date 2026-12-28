"""Account-scoped session aggregates for reporting, analysis and controls."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session, session_discovery
from preloop.schemas.gateway_usage import GatewayTokenUsage, RuntimeSessionSummary
from preloop.services.analytics_history import (
    AnalyticsHistoryWindow,
    history_cutoff,
    require_session_history,
    resolve_history_window,
    restrict_history_window,
)


@dataclass(frozen=True)
class SessionReport:
    """The reader's summary and the same bounds to apply to related queries."""

    session: RuntimeSessionSummary
    history: AnalyticsHistoryWindow
    start_date: datetime | None
    end_date: datetime | None


def _require_row(
    db: Session,
    *,
    account: models.Account,
    runtime_session_id: str,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] | None = crud_runtime_session.get_account_session_summary(
        db,
        account_id=str(account.id),
        runtime_session_id=runtime_session_id,
        start_date=start_date,
        end_date=end_date,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Runtime session not found")
    return row


def read_session_report(
    db: Session,
    *,
    account: models.Account,
    runtime_session_id: str,
    can_view_cost: bool,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    include_opening_prompt: bool = False,
) -> SessionReport:
    """Apply one history decision and the authorized reader's cost visibility."""
    history = resolve_history_window(db, account=account)
    start_date, end_date = restrict_history_window(
        db,
        account=account,
        start_date=start_date,
        end_date=end_date,
        history_window=history,
    )
    row = _require_row(
        db,
        account=account,
        runtime_session_id=runtime_session_id,
        start_date=start_date,
        end_date=end_date,
    )
    require_session_history(db, account=account, summary=row, history_window=history)
    if include_opening_prompt:
        row["first_prompt"] = session_discovery.opening_prompts(
            db,
            account_id=str(account.id),
            session_ids=[runtime_session_id],
            since=history.cutoff,
        ).get(runtime_session_id)
    session = summary_from_row(row).with_cost_visibility(can_view_cost=can_view_cost)
    return SessionReport(session, history, start_date, end_date)


def read_optimization_summary(
    db: Session, *, account: models.Account, runtime_session_id: str
) -> RuntimeSessionSummary:
    """Recheck history after reading the optimizer's internal cost inputs."""
    row = _require_row(
        db,
        account=account,
        runtime_session_id=runtime_session_id,
        start_date=history_cutoff(db, account=account),
    )
    require_session_history(db, account=account, summary=row)
    return summary_from_row(row)


def read_control_summary(
    db: Session, *, account: models.Account, runtime_session_id: str
) -> RuntimeSessionSummary:
    """Read after action authorization. Controls are independent of report history.

    The caller must project costs separately for each response and broadcast.
    """
    return summary_from_row(
        _require_row(db, account=account, runtime_session_id=runtime_session_id)
    )


def summary_from_row(row: dict[str, Any]) -> RuntimeSessionSummary:
    """Project a CRUD summary or list row before any caller-specific enrichment."""
    from preloop.services.agent_session_lineage import title_from_prompt

    return RuntimeSessionSummary(
        id=row["id"],
        session_source_type=row["session_source_type"],
        session_source_id=row["session_source_id"],
        session_reference=row["session_reference"],
        # Absent for callers that build a row without lineage, and None
        # for the many sessions whose harness never names a parent.
        alias=row.get("alias"),
        parent_session_id=row.get("parent_session_id"),
        subagent_role=row.get("subagent_role"),
        runtime_principal_type=row["runtime_principal_type"],
        runtime_principal_id=row["runtime_principal_id"],
        runtime_principal_name=row["runtime_principal_name"],
        title=row.get("title")
        or (
            title_from_prompt(row.get("first_prompt"))
            if row.get("parent_session_id")
            else None
        ),
        first_prompt=row.get("first_prompt"),
        summary=row.get("summary"),
        summary_updated_at=row.get("summary_updated_at"),
        summary_failure_reason=row.get("summary_failure_reason"),
        started_at=row["started_at"],
        last_activity_at=row["last_activity_at"],
        ended_at=row["ended_at"],
        flow_href=f"/console/flows/{row['flow_id']}" if row["flow_id"] else None,
        flow_id=row["flow_id"],
        flow_name=row["flow_name"],
        flow_execution_id=row["flow_execution_id"],
        latest_model_alias=row["latest_model_alias"],
        latest_provider_name=row["latest_provider_name"],
        is_active_now=row.get("is_active_now", False),
        activity_status=row.get("activity_status", "idle"),
        turn_state=row.get("turn_state"),
        turn_started_at=row.get("turn_started_at"),
        turn_ended_at=row.get("turn_ended_at"),
        turn_interrupted=row.get("turn_interrupted"),
        cwd=row.get("cwd"),
        terminal_location=row.get("terminal_location"),
        start_directory=row.get("start_directory"),
        total_requests=row["total_requests"],
        usage_source=row.get("usage_source", "gateway"),
        cost_is_known=row.get("cost_is_known", True),
        cost_withheld=row.get("cost_withheld", False),
        successful_requests=row["successful_requests"],
        failed_requests=row["failed_requests"],
        token_usage=GatewayTokenUsage.from_row(row),
        estimated_cost=row["estimated_cost"],
        last_request_at=row["last_request_at"],
        legal_hold=bool(row.get("legal_hold", False)),
    )

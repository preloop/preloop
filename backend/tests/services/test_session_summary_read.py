"""Reporting, optimization and session controls use different history rules."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session, session_discovery
from preloop.services import analytics_history, session_summary_read as summaries


def test_report_restricts_period_and_checks_history_before_fetching_content() -> None:
    db = Mock(spec=Session)
    account = models.Account(id=uuid4())
    now = datetime.now(UTC)
    old = now - timedelta(days=200)
    with (
        patch.object(analytics_history, "history_cutoff", return_value=now) as policy,
        patch.object(
            crud_runtime_session,
            "get_account_session_summary",
            return_value={"started_at": old, "last_activity_at": old},
        ) as query,
        patch.object(session_discovery, "opening_prompts") as prompts,
        pytest.raises(HTTPException) as denied,
    ):
        summaries.read_session_report(
            db,
            account=account,
            runtime_session_id="session",
            can_view_cost=True,
            start_date=old,
            end_date=now + timedelta(days=1),
            include_opening_prompt=True,
        )
    assert denied.value.status_code == 403
    assert denied.value.detail["code"] == "analytics_history_unavailable"
    policy.assert_called_once()
    query.assert_called_once_with(
        db,
        account_id=str(account.id),
        runtime_session_id="session",
        start_date=now,
        end_date=now + timedelta(days=1),
    )
    prompts.assert_not_called()


def test_optimization_rechecks_policy_but_control_does_not_read_history() -> None:
    db = Mock(spec=Session)
    account = models.Account(id=uuid4())
    old = datetime.now(UTC) - timedelta(days=200)
    row = {"started_at": old, "ended_at": old}
    with (
        patch.object(
            analytics_history, "analytics_history_days", side_effect=[365, 90]
        ) as policy,
        patch.object(
            crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ) as query,
        patch.object(summaries, "summary_from_row") as project,
    ):
        with pytest.raises(HTTPException) as denied:
            summaries.read_optimization_summary(
                db, account=account, runtime_session_id="session"
            )
        assert denied.value.status_code == 403
        assert query.call_args.kwargs["start_date"] < old
        project.assert_not_called()

        summaries.read_control_summary(
            db, account=account, runtime_session_id="session"
        )
        assert query.call_args.kwargs["start_date"] is None
        project.assert_called_once_with(row)
        assert policy.call_count == 2

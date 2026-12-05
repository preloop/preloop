"""``record_summary_outcome`` stores summaries and failure reasons."""

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from preloop.utils.execution_credentials import CredentialMasker

from preloop.models.crud import crud_runtime_session, crud_session_search_document
from preloop.models.models.session_search_document import (
    SOURCE_KIND_SESSION_SUMMARY,
)


def _session(db_session: Any, account_id: Any) -> Any:
    return crud_runtime_session.upsert_by_source(
        db_session,
        account_id=account_id,
        session_source_type="model_gateway",
        session_source_id=str(uuid4()),
        last_activity_at=datetime.now(timezone.utc),
    )


def test_failure_keeps_last_summary_and_success_clears_reason(
    db_session: Any, test_user: Any
) -> None:
    session = _session(db_session, test_user.account_id)
    first = datetime.now(timezone.utc) - timedelta(minutes=5)
    crud_runtime_session.record_summary_outcome(
        db_session,
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
        summary="Fixing the login redirect",
        failure_reason=None,
        observed_at=first,
    )
    crud_runtime_session.record_summary_outcome(
        db_session,
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
        summary=None,
        failure_reason="output_budget_exhausted",
        observed_at=datetime.now(timezone.utc),
    )
    db_session.refresh(session)
    assert session.summary == "Fixing the login redirect"
    assert session.summary_failure_reason == "output_budget_exhausted"
    row = crud_runtime_session.get_account_session_summary(
        db_session,
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
    )
    assert row is not None
    assert row["summary_failure_reason"] == "output_budget_exhausted"

    # Same text again: reason clears, timestamp and search chunk stay put.
    crud_runtime_session.record_summary_outcome(
        db_session,
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
        summary="Fixing the login redirect",
        failure_reason=None,
        observed_at=datetime.now(timezone.utc),
    )
    db_session.refresh(session)
    assert session.summary_failure_reason is None
    assert session.summary_updated_at == first
    chunks = crud_session_search_document.list_for_source(
        db_session,
        source_kind=SOURCE_KIND_SESSION_SUMMARY,
        source_id=str(session.id),
    )
    assert len(chunks) == 1
    assert "Fixing the login redirect" in chunks[0].content


def test_missing_session_is_a_no_op(db_session: Any, test_user: Any) -> None:
    assert (
        crud_runtime_session.record_summary_outcome(
            db_session,
            account_id=str(test_user.account_id),
            runtime_session_id=str(uuid4()),
            summary=None,
            failure_reason="empty_output",
            observed_at=datetime.now(timezone.utc),
        )
        is None
    )


def test_credential_crossing_the_cap_is_masked_not_cut(
    db_session: Any, test_user: Any
) -> None:
    """Masking runs before the length cap, so no credential prefix is stored."""
    token = "pl_exec_" + "s" * 40
    prefix = "x" * 990
    session = _session(db_session, test_user.account_id)
    with patch(
        "preloop.models.crud.execution_credentials.for_session",
        return_value=CredentialMasker.from_values([token]),
    ):
        crud_runtime_session.record_summary_outcome(
            db_session,
            account_id=str(test_user.account_id),
            runtime_session_id=str(session.id),
            summary=prefix + token,
            failure_reason=None,
            observed_at=datetime.now(timezone.utc),
            max_chars=1_000,
        )
    db_session.refresh(session)
    assert len(session.summary) <= 1_000
    assert session.summary.startswith(prefix + "[REDACTED")
    assert "pl_exec_" not in session.summary

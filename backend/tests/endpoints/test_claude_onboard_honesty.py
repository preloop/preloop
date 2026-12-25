"""Gateway evidence and offboard metadata must agree with actual access."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_key, crud_managed_agent_enrollment
from tests.endpoints.test_account_agents import (
    _post_anthropic_message,
    _seed_anthropic_gateway_model,
    _seed_pauseable_agent,
)


def _failed_enrollment(db: Session, user: models.User, agent_id: str) -> Any:
    """Persist the CLI's failed probe without a working model route."""
    return crud_managed_agent_enrollment.create_for_agent(
        db,
        account_id=user.account_id,
        agent_id=agent_id,
        created_by_user_id=user.id,
        enrollment_type="cli_managed_config",
        validation_result={
            "preloop_server_present": True,
            "mcp_server_url_ok": True,
            "mcp_server_auth_ok": True,
            "live_validation_supported": True,
            "live_validation_status": "failed",
            "live_validation_attempted": True,
            "gateway_model_configured": False,
        },
    )


@pytest.mark.parametrize("inactive", ["revoked", "expired"])
def test_gateway_success_reconciles_console_state(
    client: Any, db_session: Session, test_user: models.User, inactive: str
) -> None:
    """An authenticated request with mocked upstream supersedes a failed probe."""
    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="gateway-evidence"
    )
    _seed_anthropic_gateway_model(db_session, test_user.account_id)
    _failed_enrollment(db_session, test_user, agent_id)
    before = client.get(f"/api/v1/agents/{agent_id}").json()["agent"]
    assert before["model_gateway_configured"] is False
    assert _post_anthropic_message(client, token).status_code == 200
    after = client.get(f"/api/v1/agents/{agent_id}").json()["agent"]
    assert after["model_gateway_configured"] is True
    assert after["onboarding_state"] == "fully_onboarded"
    # Retain the probe's historical result, but do not let it mislabel routing.
    assert after["live_validation_status"] == "failed"

    # A rollback revokes the probe key but can keep the agent and usage row.
    key = crud_api_key.get_by_key(db_session, key=token)
    if inactive == "revoked":
        crud_api_key.deactivate(db_session, key_id=key.id)
    else:
        key.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
        db_session.commit()
    rolled_back = client.get(f"/api/v1/agents/{agent_id}").json()["agent"]
    assert rolled_back["model_gateway_configured"] is False
    assert rolled_back["onboarding_state"] != "fully_onboarded"


@pytest.mark.parametrize(
    "kind", ["failed", "imported", "older", "reapplied", "sibling"]
)
def test_only_current_server_gateway_success_proves_route(
    client: Any, db_session: Session, test_user: models.User, kind: str
) -> None:
    """Telemetry, old requests, other agents and errors cannot bless a route."""
    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="gateway-evidence-negative"
    )
    enrollment = _failed_enrollment(db_session, test_user, agent_id)
    if kind == "reapplied":
        enrollment.last_applied_at = datetime.now(UTC) + timedelta(seconds=1)
        db_session.flush()
    if kind == "sibling":
        _, token = _seed_pauseable_agent(
            client, db_session, test_user, source_id="gateway-evidence-sibling"
        )
    key = crud_api_key.get_by_key(db_session, key=token)
    db_session.add(
        models.ApiUsage(
            account_id=test_user.account_id,
            api_key_id=key.id,
            endpoint="/anthropic/v1/messages",
            method="POST",
            status_code=500 if kind == "failed" else 200,
            duration=0.01,
            action_type="imported_usage" if kind == "imported" else "model_gateway",
            timestamp=(enrollment.created_at - timedelta(seconds=1))
            if kind == "older"
            else datetime.now(UTC),
        )
    )
    db_session.commit()
    after = client.get(f"/api/v1/agents/{agent_id}").json()["agent"]
    assert after["model_gateway_configured"] is False


@pytest.mark.parametrize("operation", ["issue", "decommission"])
def test_credential_lifecycle_uses_account_then_agent_lock(
    client: Any, db_session: Session, test_user: models.User, operation: str
) -> None:
    """Issuance must serialize with decommission before inserting an active key."""
    agent_id, _ = _seed_pauseable_agent(
        client, db_session, test_user, source_id="credential-serialization"
    )
    statements: list[str] = []
    connection = db_session.connection()

    def record_statement(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        """Record SQL structure without retaining parameter values."""
        statements.append(statement.lower())

    event.listen(connection, "before_cursor_execute", record_statement)
    try:
        if operation == "issue":
            response = client.post(
                f"/api/v1/agents/{agent_id}/credentials",
                json={"name": "serialized-credential", "scopes": ["mcp:read"]},
            )
        else:
            response = client.patch(
                f"/api/v1/agents/{agent_id}",
                json={"lifecycle_action": "decommission"},
            )
    finally:
        event.remove(connection, "before_cursor_execute", record_statement)
    assert response.status_code == (201 if operation == "issue" else 200)
    lock_indexes = [
        index
        for index, statement in enumerate(statements)
        if "from managed_agent " in statement and "for update" in statement
    ]
    assert lock_indexes, "credential creation did not lock the agent lifecycle row"
    account_lock = next(
        index
        for index, statement in enumerate(statements)
        if "from account " in statement and "for update" in statement
    )
    assert account_lock < lock_indexes[0], (
        "lock account before agent, as decommission does"
    )
    write_statement = (
        "insert into api_key "
        if operation == "issue"
        else "update managed_agent_credential "
    )
    credential_write = next(
        index
        for index, statement in enumerate(statements)
        if write_statement in statement
    )
    assert lock_indexes[0] < credential_write


def test_offboard_revokes_credential_metadata_and_audits(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """Revocation, credential summaries and the operator audit commit together."""
    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="offboard-metadata"
    )
    assert (
        client.patch(
            f"/api/v1/agents/{agent_id}",
            json={"lifecycle_action": "decommission", "reason": "offboarded"},
        ).status_code
        == 200
    )
    credentials = client.get(f"/api/v1/agents/{agent_id}/credentials").json()
    assert credentials
    assert all(row["status"] == "revoked" for row in credentials)
    assert all(row["revoked_at"] for row in credentials)
    assert all(row["revoked_reason"] for row in credentials)
    assert _post_anthropic_message(client, token).status_code == 401
    audit = (
        db_session.query(models.AuditLog)
        .filter_by(resource_id=agent_id, action="managed_agent_updated")
        .one()
    )
    assert audit.details["lifecycle_action"] == "decommission"
    assert audit.details["revoked_count"] == len(credentials)
    timestamps = [row["revoked_at"] for row in credentials]
    assert (
        client.patch(
            f"/api/v1/agents/{agent_id}",
            json={"lifecycle_action": "decommission"},
        ).status_code
        == 200
    )
    assert [
        row["revoked_at"]
        for row in client.get(f"/api/v1/agents/{agent_id}/credentials").json()
    ] == timestamps


def test_pending_usage_confirms_only_matching_live_attempt(
    client: Any, db_session: Session, test_user: models.User
) -> None:
    """A late receipt for this key can confirm the pending attempt exactly once."""
    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="pending-receipt"
    )
    row = _failed_enrollment(db_session, test_user, agent_id)
    marker = "preloop-validation-1234567890123456789"
    key = crud_api_key.get_by_key(db_session, key=token)
    usage = models.ApiUsage(
        account_id=test_user.account_id,
        api_key_id=key.id,
        endpoint="/anthropic/v1/messages",
        method="POST",
        status_code=200,
        duration=0.01,
        action_type="model_gateway",
        runtime_principal_id="pending-receipt",
        model_alias="example/model",
        timestamp=datetime.now(UTC),
    )
    db_session.add(usage)
    db_session.flush()
    scope = dict(
        account_id=str(test_user.account_id),
        agent_id=agent_id,
        enrollment_id=str(row.id),
    )
    crud_managed_agent_enrollment.mark_validated(
        db_session,
        **scope,
        status="validation_inconclusive",
        validation_result={"live_validation_status": "usage_pending"},
    )
    kwargs: dict[str, Any] = dict(
        **scope,
        checked_at=row.last_validated_at,
        alias="example/model",
        principal="pending-receipt",
    )
    confirm = crud_managed_agent_enrollment.confirm_pending_receipt
    assert confirm(db_session, **kwargs, marker=marker) is None
    db_session.add(
        models.GatewayUsageSearchDocument(
            api_usage_id=usage.id, searchable_text=marker, content_hash="a" * 64
        )
    )
    db_session.flush()
    assert confirm(db_session, **kwargs, marker=marker[:-1]) is None
    assert confirm(db_session, **kwargs, marker=marker + "0") is None
    assert confirm(db_session, **kwargs, marker=marker) is row
    assert row.status == "validated"
    assert row.validation_result["live_validation_passed"] is True
    assert confirm(db_session, **kwargs, marker=marker) is None


@pytest.mark.parametrize("valid", [False, True])
def test_pending_usage_schedules_and_recovers_after_restart(
    client: Any,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    valid: bool,
) -> None:
    """Only a valid probe schedules a retry and survives a lost background task."""
    from unittest.mock import AsyncMock
    from preloop.api.endpoints import account
    from preloop.sync import tasks

    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="restart"
    )
    row = _failed_enrollment(db_session, test_user, agent_id)
    marker = "preloop-validation-1234567890123456789"
    lost_task = AsyncMock()
    monkeypatch.setattr(account, "_retry_usage_receipt", lost_task)
    response = client.post(
        f"/api/v1/agents/{agent_id}/enrollments/{row.id}/validate",
        json={
            "status": "validation_inconclusive",
            "validation_result": {
                "live_validation_status": "usage_pending",
                "live_validation_token": marker if valid else "invalid",
                "usage_receipt_marker": marker,
                "live_validation_model_alias": "example/model",
                "live_validation_runtime_source": "restart",
            },
        },
    )
    assert response.status_code == 200, response.text
    assert lost_task.await_count == int(valid)
    db_session.refresh(row)
    assert row.status == "validation_inconclusive"
    assert row.validation_result.get("usage_receipt_marker") == (
        marker if valid else None
    )
    row.last_validated_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        minutes=2
    )
    key = crud_api_key.get_by_key(db_session, key=token)
    usage = models.ApiUsage(
        account_id=test_user.account_id,
        api_key_id=key.id,
        endpoint="/anthropic/v1/messages",
        method="POST",
        status_code=200,
        duration=0.01,
        action_type="model_gateway",
        runtime_principal_id="restart",
        model_alias="example/model",
        timestamp=datetime.now(UTC),
    )
    db_session.add(usage)
    db_session.flush()
    db_session.add(
        models.GatewayUsageSearchDocument(
            api_usage_id=usage.id, searchable_text=marker, content_hash="b" * 64
        )
    )
    db_session.commit()
    assert "recover_usage_receipts" in tasks.DISPATCHABLE_TASKS
    assert tasks.recover_usage_receipts_once(db_session) == int(valid)
    assert tasks.recover_usage_receipts_once(db_session) == 0
    assert row.status == ("validated" if valid else "validation_inconclusive")


def test_receipt_sweep_pages_oldest_first_with_tied_timestamps(
    client: Any,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing receipt must not hide another probe on the next page."""
    from preloop.sync import tasks

    agent_id, _ = _seed_pauseable_agent(
        client, db_session, test_user, source_id="pages"
    )
    recent = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=2)
    rows = [
        models.ManagedAgentEnrollment(
            account_id=test_user.account_id,
            managed_agent_id=agent_id,
            status="validation_inconclusive",
            last_validated_at=recent if index else recent - timedelta(minutes=10),
            validation_result={
                "live_validation_status": "usage_pending",
                "usage_receipt_marker": "preloop-validation-1234567890123456789",
                "live_validation_model_alias": "example/model",
                "live_validation_runtime_source": "pages",
            },
        )
        for index in range(52)
    ]
    db_session.add_all(rows)
    db_session.flush()
    expected = [
        str(row.id)
        for row in sorted(rows, key=lambda row: (row.last_validated_at, row.id))
    ]
    seen: list[str] = []

    def missing(db: Session, **kwargs: Any) -> None:
        seen.append(kwargs["enrollment_id"])

    monkeypatch.setattr(
        crud_managed_agent_enrollment, "confirm_pending_receipt", missing
    )
    assert tasks.recover_usage_receipts_once(db_session) == 0
    assert seen == expected

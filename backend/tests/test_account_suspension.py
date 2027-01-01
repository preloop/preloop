"""Suspension is reversible and takes effect without changing configuration."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows, runners
from preloop.models import models
from preloop.models.crud import crud_api_key, crud_flow, crud_flow_runner
from preloop.models.crud.billing import billing
from preloop.services.flow_trigger_service import FlowTriggerService
from preloop.services.model_gateway_auth import (
    authenticate_bearer_token,
    build_runtime_key_auth_context,
)
from preloop.services.runner_service import hash_runner_token


def test_suspension_persists_without_autoflush(
    db_session: Session, test_user: models.User
) -> None:
    """The seat-sync update must not overwrite the locked account."""
    account_id = test_user.account_id
    with db_session.no_autoflush:
        billing.deactivate_account_users(db_session, str(account_id))
    db_session.expire_all()
    account = db_session.get(models.Account, account_id)
    assert account and not account.is_active
    assert not test_user.is_active
    assert account.billing_seat_sync_pending and account.billing_seat_sync_generation


@pytest.fixture
def account(db_session: Session, test_user: models.User) -> models.Account:
    """Keep the owner active to test the account boundary independently."""
    row = db_session.get(models.Account, test_user.account_id)
    assert row
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["schedule", "webhook", "tracker"])
async def test_trigger(
    db_session: Session, account: models.Account, source: str
) -> None:
    """Reject new and queued triggers while keeping the flow enabled."""
    db = db_session
    flow = models.Flow(
        account_id=account.id,
        name="Example",
        prompt_template="Example",
        agent_config={},
        trigger_event_source=source,
        trigger_event_types=["issue"],
        schedule_config={"cron": "0 1 * * *"} if source == "schedule" else None,
        webhook_config={"webhook_secret": "example"} if source == "webhook" else None,
    )
    db.add(flow)
    for active in (False, True):
        account.is_active = active
        db.flush()
        if source == "schedule":
            assert (flow in crud_flow.get_scheduled(db)) == active
            if not active:
                assert (
                    await FlowTriggerService(db).run_scheduled_tick(str(flow.id))
                    == "not_scheduled"
                )
        elif source == "webhook":
            request = AsyncMock(spec=Request)
            request.body.side_effect = AssertionError("Unexpected payload read")
            with pytest.raises(HTTPException) as error:
                await flows.trigger_flow_via_webhook(
                    db=db,
                    request=request,
                    flow_id=flow.id,
                    webhook_secret="wrong" if active else "example",
                )
            assert error.value.status_code == (403 if active else 404)
        else:
            assert (
                flow
                in crud_flow.get_by_trigger(
                    db, account_id=account.id, event_source=source, event_type="issue"
                )
            ) == active
        assert flow.is_enabled


def test_runner(db_session: Session, account: models.Account) -> None:
    """Both fresh connections and open sockets lose access to jobs."""
    db = db_session
    token = uuid4().hex
    runner = models.FlowRunner(
        name="Example",
        account_id=account.id,
        token_hash=hash_runner_token(token),
        publication_capabilities={"connection_id": "example"},
        status="online",
        last_heartbeat=datetime.now(UTC),
    )
    db.add(runner)
    for active in (False, True):
        account.is_active = active
        db.flush()
        if not active:
            with pytest.raises(HTTPException):
                runners._authenticate_runner(db, runner.id, token)
        else:
            assert runners._authenticate_runner(db, runner.id, token) == runner
        row, _ = runners._check_runner_connection(
            db, runner.id, runner.token_hash, "example"
        )
        assert bool(row) == active
        assert (
            bool(
                crud_flow_runner.find_matching(
                    db, account_id=account.id, pool=runner.name
                )
            )
            == active
        )


@pytest.mark.asyncio
async def test_gateway_key(
    db_session: Session, account: models.Account, test_user: models.User
) -> None:
    """The same key works again after reactivation."""
    token = uuid4().hex
    key = crud_api_key.create_with_owner(
        db_session, obj_in={}, owner_username=test_user.username, key_value=token
    )
    for active in (False, True):
        account.is_active = active
        db_session.flush()
        assert bool(await authenticate_bearer_token(token, db_session)) == active
        assert (
            bool(
                build_runtime_key_auth_context(
                    db_session, token=token, api_key_id=str(key.id)
                )
            )
            == active
        )
        assert key.is_active

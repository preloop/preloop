from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.model_gateway_auth import authenticate_bearer_token
from tests.flow_fixtures import flow_run


@pytest.mark.asyncio
async def test_bearer_token_end_to_end(
    db_session: Session, test_user: models.User
) -> None:
    """Authenticate a runtime key for the account's active user."""
    test_flow, execution = flow_run(db_session, test_user.account_id)
    orch = FlowExecutionOrchestrator(
        db_session, test_flow.id, trigger_event_data={}, nats_client=AsyncMock()
    )
    orch.flow = test_flow
    with patch.object(orch, "execution_log", execution):
        token, key_id = orch._create_temporary_api_token()
    assert token is not None
    assert key_id is not None

    res = await authenticate_bearer_token(token, db_session)
    assert res is not None
    assert res.user.id == test_user.id
    assert res.account_id == test_user.account_id
    assert res.api_key_id == key_id

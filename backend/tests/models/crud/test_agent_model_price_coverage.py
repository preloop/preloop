"""Per-model rows of an agent say how much of their spend is priced.

The agent detail Models tab showed each model's summed ``estimated_cost``. A
model whose requests carry no price summed to zero there, which read as free
usage. The rows now count unpriced, zero-priced and subscription-covered
requests, the way the account's model rows already do, so the console can
tell a real zero from a missing price and from subscription traffic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage, crud_managed_agent
from preloop.services.model_gateway_usage import ModelGatewayUsageService

NOW = datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture
def agent(db_session: Session, test_user: Any) -> models.ManagedAgent:
    """One agent with its own principal and bound session."""
    base = f"claude-code-{uuid4().hex[:12]}"
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=base,
        runtime_principal_type="claude_code",
        runtime_principal_id=base,
        started_at=NOW - timedelta(days=1),
        last_activity_at=NOW - timedelta(days=1),
    )
    db_session.add(session)
    db_session.flush()
    row = models.ManagedAgent(
        id=uuid4(),
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=base,
        display_name="Agent",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=NOW,
        last_seen_at=NOW,
    )
    db_session.add(row)
    db_session.flush()
    return row


def _use(
    db: Session,
    agent: models.ManagedAgent,
    *,
    model: str,
    cost: Optional[float],
    cost_source: Optional[str] = None,
    tokens: int = 100,
) -> None:
    row = crud_api_usage.log_gateway_request(
        db,
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.1,
        account_id=str(agent.account_id),
        runtime_session_id=str(agent.runtime_session_id),
        model_alias=model,
        provider_name="provider-a",
        prompt_tokens=tokens,
        completion_tokens=0,
        total_tokens=tokens,
        estimated_cost=cost,
        cost_source=cost_source,
        runtime_principal_type="claude_code",
        runtime_principal_id=agent.session_source_id,
    )
    row.timestamp = NOW - timedelta(hours=1)
    db.flush()


def _rows(db: Session, agent: models.ManagedAgent) -> dict[str, Any]:
    rows = crud_managed_agent.get_usage_by_model_for_account(
        db,
        account_id=str(agent.account_id),
        agent_id=str(agent.id),
        start_date=NOW - timedelta(days=7),
        limit=100,
    )
    return {
        row["model_alias"]: ModelGatewayUsageService._model_row_to_schema(row)
        for row in rows
    }


def test_per_model_rows_count_unpriced_zero_and_subscription(
    db_session: Session, agent: models.ManagedAgent
) -> None:
    _use(db_session, agent, model="priced", cost=0.25)
    _use(db_session, agent, model="unpriced", cost=None)
    _use(db_session, agent, model="unpriced", cost=None)
    _use(db_session, agent, model="mixed", cost=0.10)
    _use(db_session, agent, model="mixed", cost=None)
    _use(db_session, agent, model="zero", cost=0.0)
    _use(db_session, agent, model="covered", cost=0.0, cost_source="subscription")
    # A request with no tokens has nothing to price; it is not a gap.
    _use(db_session, agent, model="priced", cost=None, tokens=0)

    rows = _rows(db_session, agent)

    assert rows["priced"].estimated_cost == pytest.approx(0.25)
    assert rows["priced"].unpriced_request_count == 0
    assert rows["unpriced"].estimated_cost == 0.0
    assert rows["unpriced"].unpriced_request_count == 2
    assert rows["mixed"].estimated_cost == pytest.approx(0.10)
    assert rows["mixed"].unpriced_request_count == 1
    assert rows["zero"].unpriced_request_count == 0
    assert rows["zero"].zero_priced_request_count == 1
    assert rows["covered"].unpriced_request_count == 0
    assert rows["covered"].zero_priced_request_count == 0
    assert rows["covered"].subscription_request_count == 1
    assert rows["priced"].subscription_request_count == 0


def test_rows_from_an_older_reader_leave_coverage_unknown() -> None:
    """A row without the counts does not claim it was checked."""
    row = {
        "ai_model_id": None,
        "model_alias": "m",
        "provider_name": "p",
        "request_count": 1,
        "prompt_tokens": 1,
        "completion_tokens": 0,
        "total_tokens": 1,
        "estimated_cost": 0.0,
    }
    schema = ModelGatewayUsageService._model_row_to_schema(row)
    assert schema.subscription_request_count is None

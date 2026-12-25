"""Pricing questions retain cancellation totals and distinguish absent prices."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import crud
from preloop.models.crud.managed_agent import _AgentSessionOwnership


def test_cancellation_totals_and_pricing_questions(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compare agent and gateway counts on the same synthetic customer rows."""
    # No account, agent or key is provisioned. The temporary table uses the
    # mapped column types without any live principal relationships.
    db_session.connection().exec_driver_sql(
        "CREATE TEMP TABLE api_usage (LIKE api_usage INCLUDING DEFAULTS) ON COMMIT DROP"
    )
    account = uuid4()
    principal = str(uuid4())
    agent = SimpleNamespace(session_source_type="example", session_source_id=principal)
    monkeypatch.setattr(
        crud.crud_managed_agent, "get_for_account", lambda *a, **k: agent
    )
    for alias, status, amount, source, tokens in [
        ("cancelled", 499, 0, "catalog", 10),
        ("mixed", 499, 0.25, "provider", 10),
        ("mixed", 499, 0, None, 10),
        ("mixed", 200, 0, "subscription", 10),
        ("mixed", 200, 0, "catalog", 0),
        ("mixed", 200, 0, None, 10),
        ("mixed", 500, 0, "override", 10),
        ("unknown", 200, None, None, 10),
    ]:
        crud.crud_api_usage.create(
            db_session,
            commit=False,
            obj_in=dict(
                account_id=account,
                endpoint="/example",
                method="POST",
                status_code=status,
                duration=0.1,
                action_type="model_gateway",
                runtime_principal_type=agent.session_source_type,
                runtime_principal_id=principal,
                model_alias=alias,
                estimated_cost=amount,
                cost_source=source,
                total_tokens=tokens,
            ),
        )
    gateway = crud.crud_api_usage.get_gateway_usage_by_model(
        db_session, account_id=str(account), require_complete_cost=True
    )
    managed = crud.crud_managed_agent.get_usage_by_model_for_account(
        db_session,
        account_id=str(account),
        agent_id=str(uuid4()),
        ownership=_AgentSessionOwnership(),
    )
    for rows in (gateway, managed):
        by_alias = {row["model_alias"]: row for row in rows}
        assert set(by_alias) == {"cancelled", "mixed", "unknown"}
        assert by_alias["cancelled"]["request_count"] == 1
        assert by_alias["cancelled"]["zero_priced_request_count"] == 0
        assert by_alias["cancelled"]["unpriced_request_count"] == 0
        assert by_alias["cancelled"]["estimated_cost"] == 0
        assert by_alias["mixed"]["zero_priced_request_count"] == 2
        assert by_alias["mixed"]["estimated_cost"] == 0.25
        assert by_alias["mixed"]["request_count"] == 6
        assert by_alias["mixed"]["total_tokens"] == 50
        assert by_alias["unknown"]["unpriced_request_count"] == 1
        assert by_alias["unknown"]["zero_priced_request_count"] == 0
        assert by_alias["unknown"]["estimated_cost"] is None
    assert {row["model_alias"]: row["failed_request_count"] for row in gateway} == {
        "cancelled": 1,
        "mixed": 3,
        "unknown": 0,
    }

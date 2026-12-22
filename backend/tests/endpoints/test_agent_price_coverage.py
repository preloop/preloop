"""Agent spend tells a real zero from unpriced and partly priced usage.

``SUM(estimated_cost)`` skips unpriced requests, so before this an agent
whose requests had no price reported ``0.0``: free, to a reader who may see
cost. These tests pin the contract on the list, directory, detail and the
account events, on both the live and the stored-counter read paths.
"""

from __future__ import annotations

from typing import Any, Iterator, Optional
from unittest.mock import patch
from uuid import uuid4

import pytest

from preloop.models import models
from preloop.models.crud import (
    crud_api_usage,
    crud_managed_agent,
    crud_runtime_session,
)
from tests.api.test_console_preferences import _save


def _agent(client: Any, db_session: Any, test_user: Any) -> tuple[str, Any]:
    """Enrol one synthetic agent; return its source id and runtime session."""
    source = f"price-{uuid4().hex[:8]}"
    created = client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": source,
            "runtime_principal_name": "Synthetic worker",
        },
    )
    assert created.status_code == 201
    session = crud_runtime_session.get_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=source,
    )
    return source, session


def _log(
    db_session: Any,
    test_user: Any,
    source: str,
    session: Any,
    *,
    cost: Optional[float],
    cost_source: Optional[str] = None,
    currency: Optional[str] = None,
    tokens: int = 160,
    principal: Optional[str] = None,
) -> None:
    """Record one synthetic gateway request with ``tokens`` and ``cost``."""
    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
        model_alias="example/model",
        provider_name="example",
        prompt_tokens=tokens * 3 // 4,
        completion_tokens=tokens // 4,
        total_tokens=tokens,
        estimated_cost=cost,
        cost_source=cost_source,
        currency=currency,
        runtime_principal_type="claude_code",
        runtime_principal_id=principal or source,
        runtime_principal_name="Synthetic worker",
    )


@pytest.fixture(params=["live", "stored"])
def read_path(request: Any, db_session: Any) -> Iterator[str]:
    """Run each case on the live sums and on the stored counters."""
    state = db_session.get(models.AgentUsageBackfill, "agents")
    if state is None:
        state = models.AgentUsageBackfill(id="agents")
        db_session.add(state)
    state.ready = request.param == "stored"
    db_session.flush()
    yield request.param


def _views(client: Any, source: str) -> list[dict[str, Any]]:
    """The agent's summary from the list, the directory and the detail."""
    listed = client.get("/api/v1/agents").json()["items"]
    item = next(i for i in listed if i["session_source_id"] == source)
    directory = client.get("/api/v1/agents/directory").json()["items"]
    entry = next(
        row["agent"]
        for row in directory
        if row.get("agent") and row["agent"]["session_source_id"] == source
    )
    detail = client.get(f"/api/v1/agents/{item['id']}").json()
    return [item, entry, detail["agent"]]


def _aggregate(client: Any, source: str) -> dict[str, Any]:
    listed = client.get("/api/v1/agents").json()["items"]
    agent_id = next(i["id"] for i in listed if i["session_source_id"] == source)
    body = client.get(
        f"/api/v1/agents/{agent_id}?lightweight=true&include=aggregate"
    ).json()
    return body["aggregate"]


def test_real_zero_stays_zero(
    client: Any, db_session: Any, test_user: Any, read_path: str
) -> None:
    """A request priced at zero is a confirmed zero, not unknown."""
    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=0.0)
    for view in _views(client, source):
        assert view["estimated_cost"] == 0.0
        assert view["cost_unpriced_requests"] == 0
        assert view["cost_withheld"] is False
    assert _aggregate(client, source)["unpriced_requests"] == 0


def test_no_usage_is_a_confirmed_zero(
    client: Any, db_session: Any, test_user: Any, read_path: str
) -> None:
    """An agent with no requests spent nothing."""
    source, _ = _agent(client, db_session, test_user)
    for view in _views(client, source):
        assert view["total_requests"] == 0
        assert view["estimated_cost"] == 0.0
        assert view["cost_unpriced_requests"] == 0


def test_unpriced_usage_is_unknown_not_zero(
    client: Any, db_session: Any, test_user: Any, read_path: str
) -> None:
    """Only unpriced requests: the spend is unknown and the count says why."""
    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=None)
    _log(db_session, test_user, source, session, cost=None, cost_source="unpriced")
    for view in _views(client, source):
        assert view["total_requests"] == 2
        assert view["estimated_cost"] is None
        assert view["cost_unpriced_requests"] == 2
        assert view["cost_withheld"] is False
    assert _aggregate(client, source)["unpriced_requests"] == 2


def test_mixed_usage_is_partial(
    client: Any, db_session: Any, test_user: Any, read_path: str
) -> None:
    """Priced and unpriced requests: the priced sum plus the missing count."""
    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=0.12)
    _log(db_session, test_user, source, session, cost=None)
    for view in _views(client, source):
        assert view["estimated_cost"] == pytest.approx(0.12)
        assert view["cost_unpriced_requests"] == 1
    aggregate = _aggregate(client, source)
    assert aggregate["estimated_cost"] == pytest.approx(0.12)
    assert aggregate["unpriced_requests"] == 1


def test_subscription_requests_are_not_unpriced(
    client: Any, db_session: Any, test_user: Any, read_path: str
) -> None:
    """Subscription traffic has its own block; it is not a missing price."""
    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=None, cost_source="subscription")
    for view in _views(client, source):
        assert view["cost_unpriced_requests"] == 0
        assert view["estimated_cost"] == 0.0


def test_subscription_and_unpriced_requests_count_apart(
    client: Any, db_session: Any, test_user: Any, read_path: str
) -> None:
    """Only the uncovered request with no cost counts as unpriced."""
    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=None, cost_source="subscription")
    _log(db_session, test_user, source, session, cost=None, cost_source="subscription")
    _log(db_session, test_user, source, session, cost=None)
    for view in _views(client, source):
        assert view["total_requests"] == 3
        assert view["cost_unpriced_requests"] == 1
        assert view["estimated_cost"] is None
    assert _aggregate(client, source)["unpriced_requests"] == 1


#: One request of each kind: cost, source, currency, tokens, and whether it is
#: in the spend or among the requests that miss a price.
KINDS: dict[str, tuple[Optional[float], Optional[str], Optional[str], int, str]] = {
    "priced": (0.12, "catalog", "USD", 160, "spend"),
    "priced_before_sources": (0.12, None, None, 160, "spend"),
    "real_zero": (0.0, "catalog", "USD", 160, "neither"),
    "no_cost": (None, None, None, 160, "missing"),
    "unpriced": (None, "unpriced", None, 160, "missing"),
    "unpriced_with_a_cost": (0.05, "unpriced", "USD", 160, "missing"),
    "unpriced_at_zero": (0.0, "unpriced", "USD", 160, "missing"),
    "other_currency": (0.07, "model_config", "EUR", 160, "missing"),
    "subscription": (None, "subscription", None, 160, "neither"),
    "failed_without_tokens": (None, None, None, 0, "neither"),
    "untrusted_without_tokens": (0.05, "unpriced", "USD", 0, "neither"),
}


@pytest.mark.parametrize("own_principal", [True, False])
def test_home_and_agents_miss_no_request(
    client: Any, db_session: Any, test_user: Any, read_path: str, own_principal: bool
) -> None:
    """A request is in the spend or counted as missing, alike on both pages.

    One agent per kind of request and one with all of them; requests are under
    the agent's own principal, or under a run's in a session the agent owns.
    """
    _save(client, new_console=True)
    agents: dict[str, tuple[str, list[Any]]] = {}
    for kind in [*KINDS, "all"]:
        source, session = _agent(client, db_session, test_user)
        rows = list(KINDS.values()) if kind == "all" else [KINDS[kind]]
        agents[kind] = (source, rows)
        for cost, cost_source, currency, tokens, _ in rows:
            _log(
                db_session,
                test_user,
                source,
                session,
                cost=cost,
                cost_source=cost_source,
                currency=currency,
                tokens=tokens,
                principal=None if own_principal else f"{source}:run-1",
            )
    # The writer fills in USD; older rows can hold no currency at all.
    db_session.query(models.ApiUsage).filter(
        models.ApiUsage.account_id == test_user.account_id,
        models.ApiUsage.cost_source.is_(None),
    ).update({"currency": None})
    db_session.flush()

    listed = {
        item["session_source_id"]: item
        for item in client.get("/api/v1/agents").json()["items"]
    }
    home = {
        row["id"]: row
        for row in client.get(
            "/api/v1/console/briefing/inventory/page?tab=agents&limit=50"
        ).json()["items"]
    }
    for kind, (source, rows) in agents.items():
        spend = sum(row[0] or 0 for row in rows if row[4] == "spend")
        missing = sum(row[4] == "missing" for row in rows)
        expected = None if missing and not spend else pytest.approx(spend)
        item = listed[source]
        assert item["total_requests"] == len(rows), kind
        assert item["cost_unpriced_requests"] == missing, kind
        assert item["estimated_cost"] == expected, kind
        if own_principal:
            row = home[item["id"]]
            assert (row["requests"], row["unpriced"]) == (len(rows), missing), kind
            assert (row["spend"] or 0) == pytest.approx(spend), kind
    # The agent page: its total, and the models that add up to it.
    source, rows = agents["all"]
    agent_id = listed[source]["id"]
    for view in _views(client, source):
        assert view["cost_unpriced_requests"] == 5
        assert view["estimated_cost"] == pytest.approx(0.24)
    assert _aggregate(client, source)["unpriced_requests"] == 5
    (model,) = crud_managed_agent.get_usage_by_model_for_account(
        db_session, account_id=str(test_user.account_id), agent_id=agent_id
    )
    assert model["request_count"] == len(rows)
    assert model["estimated_cost"] == pytest.approx(0.24)
    assert model["subscription_request_count"] == 1
    assert model["zero_priced_request_count"] == 1
    # This count keeps the covered request, which it lists beside it.
    assert model["unpriced_request_count"] == 6


def test_withheld_reader_gets_no_price_coverage(
    client: Any, db_session: Any, test_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without view_cost neither the amount nor the unpriced count is sent."""
    from preloop.utils import permissions

    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=0.12)
    _log(db_session, test_user, source, session, cost=None)
    monkeypatch.setattr(
        permissions, "user_holds_permission", lambda db, user, name: name != "view_cost"
    )
    for view in _views(client, source):
        assert view["cost_withheld"] is True
        assert view["estimated_cost"] is None
        assert view["cost_unpriced_requests"] is None


def test_agent_update_event_carries_no_spend(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Every topic subscriber gets one payload, so it carries no cost at all.

    The sender here may see cost; readers of the topic who may not would
    otherwise receive it. Subscribers re-read the agent under their own scope.
    """
    source, session = _agent(client, db_session, test_user)
    _log(db_session, test_user, source, session, cost=0.12)
    agent_id = next(
        i["id"]
        for i in client.get("/api/v1/agents").json()["items"]
        if i["session_source_id"] == source
    )
    with patch("preloop.api.endpoints.account.emit_account_event") as emitted:
        response = client.patch(
            f"/api/v1/agents/{agent_id}", json={"display_name": "Renamed worker"}
        )
    assert response.status_code == 200, response.text
    # The sender's own reply keeps its permitted figure.
    assert response.json()["estimated_cost"] == pytest.approx(0.12)
    events = [call.args[0] for call in emitted.call_args_list]
    agent_events = [e for e in events if e["topic"] == "managed_agents"]
    assert agent_events
    for event in agent_events:
        payload = event["payload"]
        assert payload["display_name"] == "Renamed worker"
        for key in (
            "estimated_cost",
            "cost_unpriced_requests",
            "cost_withheld",
            "subscription_usage",
            "subscription_usage_computed",
        ):
            assert key not in payload


def test_uncounted_stored_coverage_is_not_a_zero(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Stored totals from before the counter: no confirmed zero, no count."""
    from sqlalchemy import text

    state = db_session.get(models.AgentUsageBackfill, "agents")
    state.ready = True
    db_session.flush()
    free, free_session = _agent(client, db_session, test_user)
    _log(db_session, test_user, free, free_session, cost=0.0)
    paid, paid_session = _agent(client, db_session, test_user)
    _log(db_session, test_user, paid, paid_session, cost=0.12)
    db_session.execute(
        text(
            "UPDATE agent_usage_total SET unpriced_requests=NULL "
            "WHERE account_id=:a AND principal_id IN (:f, :p)"
        ),
        {"a": test_user.account_id, "f": free, "p": paid},
    )
    listed = client.get("/api/v1/agents").json()["items"]
    by_source = {i["session_source_id"]: i for i in listed}
    assert by_source[free]["estimated_cost"] is None
    assert by_source[free]["cost_unpriced_requests"] is None
    assert by_source[paid]["estimated_cost"] == pytest.approx(0.12)
    assert by_source[paid]["cost_unpriced_requests"] is None


def test_event_payload_drops_spend_fields_by_name() -> None:
    """Spend fields added to the summary later are dropped too."""
    from preloop.api.endpoints.account import _agent_event_payload

    payload = _agent_event_payload(
        {
            "id": "a",
            "display_name": "Synthetic",
            "estimated_cost": 1.0,
            "monthly_spend": 2.0,
            "budget_remaining": 3.0,
            "price_coverage": 0.5,
            "credential_count": 1,
        }
    )
    assert payload == {"id": "a", "display_name": "Synthetic", "credential_count": 1}

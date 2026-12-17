"""Agent lists withhold spend exactly where the agent detail page does."""

from __future__ import annotations

from typing import Any, Iterator
from uuid import uuid4

import pytest

from preloop.models.crud import crud_api_usage, crud_runtime_session
from preloop.plugins import account_hooks
from preloop.utils import permissions


@pytest.fixture
def priced_agent(client: Any, db_session: Any, test_user: Any) -> str:
    """One synthetic agent with one priced request; returns its source id."""
    source = f"cost-{uuid4().hex[:8]}"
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
    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
        model_alias="openai/example-model",
        provider_name="openai",
        prompt_tokens=120,
        completion_tokens=40,
        total_tokens=160,
        estimated_cost=0.12,
        runtime_principal_type="claude_code",
        runtime_principal_id=source,
        runtime_principal_name="Synthetic worker",
    )
    return source


@pytest.fixture
def restricted_authorizer() -> Iterator[None]:
    """An account restriction (RBAC on) that denies only view_cost."""

    def authorizer(ctx: Any, action: str, resource: Any = None) -> Any:
        if action == "view_cost":
            return account_hooks.Decision("deny", reason="restricted")
        return None

    account_hooks.register_authorizer(authorizer)
    try:
        yield
    finally:
        account_hooks.register_authorizer(None)


def _listed(client: Any, source: str) -> dict[str, Any]:
    body = client.get("/api/v1/agents").json()
    return next(i for i in body["items"] if i["session_source_id"] == source)


def _directory(client: Any, source: str) -> dict[str, Any]:
    body = client.get("/api/v1/agents/directory").json()
    agents = [row["agent"] for row in body["items"] if row.get("agent")]
    return next(a for a in agents if a["session_source_id"] == source)


def _assert_withheld(item: dict[str, Any]) -> None:
    assert item["cost_withheld"] is True
    assert item["estimated_cost"] is None
    assert item["subscription_usage"] is None
    assert item["subscription_usage_computed"] is False
    # Operational metrics are separately permitted and stay.
    assert item["total_requests"] == 1
    assert item["token_usage"]["total_tokens"] == 160


def test_authorized_reader_sees_spend(client: Any, priced_agent: str) -> None:
    """With view_cost the list and directory carry the real figure."""
    for item in (_listed(client, priced_agent), _directory(client, priced_agent)):
        assert item["estimated_cost"] == pytest.approx(0.12)
        assert item["cost_withheld"] is False


def test_missing_grant_withholds_spend(
    client: Any, priced_agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the view_cost grant (no restriction plugin) spend is withheld."""
    monkeypatch.setattr(
        permissions,
        "user_holds_permission",
        lambda db, user, name: name != "view_cost",
    )
    _assert_withheld(_listed(client, priced_agent))
    _assert_withheld(_directory(client, priced_agent))
    detail = client.get(
        f"/api/v1/agents/{_listed(client, priced_agent)['id']}"
        "?lightweight=true&include=aggregate"
    ).json()
    assert detail["aggregate"] is None


def test_account_restriction_withholds_spend(
    client: Any, priced_agent: str, restricted_authorizer: None
) -> None:
    """A deny from the account authorizer withholds spend on every list."""
    _assert_withheld(_listed(client, priced_agent))
    _assert_withheld(_directory(client, priced_agent))


def test_own_work_scope_withholds_others_spend(
    client: Any, priced_agent: str, test_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside the reader's own-work scope spend is withheld, as on detail."""
    from preloop.api.endpoints import account

    monkeypatch.setattr(account, "own_work_user_id", lambda db, user: uuid4())
    _assert_withheld(_listed(client, priced_agent))
    owner = _listed(client, priced_agent)["owner_user_id"]
    monkeypatch.setattr(account, "own_work_user_id", lambda db, user: owner)
    assert _listed(client, priced_agent)["estimated_cost"] == pytest.approx(0.12)

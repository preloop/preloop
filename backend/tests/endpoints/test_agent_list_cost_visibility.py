"""Agent lists withhold spend exactly where the agent detail page does."""

from __future__ import annotations

from typing import Any, Iterator
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_usage,
    crud_managed_agent,
    crud_runtime_session,
)
from preloop.plugins import account_hooks
from preloop.schemas.gateway_usage import AccountManagedAgentListResponse
from preloop.schemas.resource_share import SharedResourceRead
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
    assert session is not None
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
    assert item["cost_unpriced_requests"] is None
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


@pytest.mark.parametrize("path", ["/agents", "/agents/control", "/agents/directory"])
def test_withholding_preserves_shared_projection(
    client: Any,
    db_session: Any,
    priced_agent: str,
    restricted_authorizer: None,
    path: str,
) -> None:
    """Redacting a local agent must keep shared rows valid and free of spend."""
    owner = crud_account.create(db_session, obj_in={"organization_name": "Parent"})
    shared = crud_managed_agent.create_custom_agent(
        db_session, account_id=owner.id, display_name="Shared", commit=False
    )
    with (
        patch.object(account_hooks, "extra_visible_ids", return_value=[shared.id]),
        patch(
            "preloop.services.agent_control_dispatch.agent_has_control_config",
            return_value=True,
        ),
    ):
        response = client.get(f"/api/v1{path}")
    assert response.status_code == 200
    items = response.json()["items"]
    if path == "/agents/directory":
        items = [row["agent"] for row in items if row.get("agent_id")]
    else:
        AccountManagedAgentListResponse.model_validate_json(
            response.content, strict=True
        )
    public = next(item for item in items if item["id"] == str(shared.id))
    assert public["is_shared"] is True and public["read_only"] is True
    assert SharedResourceRead.model_validate(public).id == shared.id
    assert public["price"] is None
    assert "estimated_cost" not in public
    if path != "/agents/control":
        local = next(i for i in items if i.get("session_source_id") == priced_agent)
        _assert_withheld(local)


def test_shared_flag_cannot_exempt_private_usage(
    db_session: Any, test_user: Any, no_cost_grant: None
) -> None:
    """A malformed projection must fail closed even with a shared marker."""
    from preloop.services.agent_visibility import AgentAccess

    row = SharedResourceRead(
        id=uuid4(), resource_type="managed_agent", name="Shared", owner_name="Parent"
    ).model_dump(mode="json")
    row["estimated_cost"] = 0.25
    with pytest.raises(ValidationError) as exc:
        AgentAccess.for_reader(db_session, test_user).list_item(row)
    assert exc.value.errors()[0]["loc"] == ("estimated_cost",)


def test_own_work_scope_withholds_others_spend(
    client: Any, priced_agent: str, test_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside the reader's own-work scope spend is withheld, as on detail."""
    from preloop.services import agent_visibility

    monkeypatch.setattr(agent_visibility, "own_work_user_id", lambda db, user: uuid4())
    _assert_withheld(_listed(client, priced_agent))
    _assert_withheld(_directory(client, priced_agent))
    owner = _listed(client, priced_agent)["owner_user_id"]
    monkeypatch.setattr(agent_visibility, "own_work_user_id", lambda db, user: owner)
    assert _listed(client, priced_agent)["estimated_cost"] == pytest.approx(0.12)


@pytest.fixture
def no_cost_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader holds every grant except view_cost."""
    monkeypatch.setattr(
        permissions,
        "user_holds_permission",
        lambda db, user, name: name != "view_cost",
    )


def test_detail_reports_withheld_not_zero(
    client: Any, priced_agent: str, no_cost_grant: None
) -> None:
    """Full detail marks refused spend as withheld instead of a false zero."""
    agent_id = _listed(client, priced_agent)["id"]
    body = client.get(f"/api/v1/agents/{agent_id}").json()
    assert body["agent"]["cost_withheld"] is True
    assert body["agent"]["estimated_cost"] is None
    assert body["agent"]["subscription_usage"] is None


def test_detail_keeps_spend_for_authorized_reader(
    client: Any, priced_agent: str
) -> None:
    """Detail still carries the real figure for a reader with view_cost."""
    agent_id = _listed(client, priced_agent)["id"]
    body = client.get(f"/api/v1/agents/{agent_id}").json()
    assert body["agent"]["cost_withheld"] is False
    assert body["agent"]["estimated_cost"] == pytest.approx(0.12)


def test_update_response_withholds_spend(
    client: Any, priced_agent: str, no_cost_grant: None
) -> None:
    """Renaming an agent does not hand back spend the reader may not see."""
    agent_id = _listed(client, priced_agent)["id"]
    response = client.patch(
        f"/api/v1/agents/{agent_id}", json={"display_name": "Renamed worker"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "Renamed worker"
    assert response.json()["cost_withheld"] is True
    assert response.json()["estimated_cost"] is None


def test_register_and_merge_preview_withhold_spend(
    client: Any, db_session: Any, test_user: Any, no_cost_grant: None
) -> None:
    """Register and merge preview responses carry no spend for this reader."""
    from tests.endpoints.test_managed_agent_identity import _make_agent

    created = client.post("/api/v1/agents", json={"display_name": "Registered"})
    assert created.status_code == 201, created.text
    assert created.json()["cost_withheld"] is True
    assert created.json()["estimated_cost"] is None
    survivor = _make_agent(db_session, test_user, source_id="codex-keep")
    duplicate = _make_agent(db_session, test_user, source_id="codex-dupe")
    response = client.post(
        f"/api/v1/agents/{survivor.id}/merge",
        json={"duplicate_agent_id": str(duplicate.id), "dry_run": True},
    )
    assert response.status_code == 200, response.text
    for key in ("survivor", "duplicate"):
        assert response.json()[key]["cost_withheld"] is True
        assert response.json()[key]["estimated_cost"] is None


@pytest.fixture
def ranked_agents(client: Any, db_session: Any, test_user: Any) -> dict[str, str]:
    """Three agents whose requests, tokens and spend rank differently."""
    names: dict[str, str] = {}
    for name, requests, tokens, cost in (
        ("busy", 3, 10, 0.02),
        ("large", 1, 900, 12.5),
        ("unpriced", 2, 200, None),
    ):
        agent = crud_managed_agent.create_custom_agent(
            db_session, account_id=test_user.account_id, display_name=name, commit=False
        )
        agent.owner_user_id = test_user.id
        db_session.flush()
        names[str(agent.id)] = name
        for _ in range(requests):
            crud_api_usage.log_gateway_request(
                db_session,
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=200,
                duration=0.1,
                user_id=str(test_user.id),
                account_id=str(test_user.account_id),
                model_alias="example-model",
                prompt_tokens=tokens,
                completion_tokens=0,
                total_tokens=tokens,
                estimated_cost=cost,
                runtime_principal_type=agent.session_source_type,
                runtime_principal_id=agent.session_source_id,
                runtime_principal_name=name,
            )
    state = db_session.get(models.AgentUsageBackfill, "agents")
    if state is None:
        state = models.AgentUsageBackfill(id="agents")
        db_session.add(state)
    state.ready = True
    db_session.commit()
    return names


def _order(client: Any, names: dict[str, str], sort: str) -> list[str]:
    """Read every page of two rows, so the cursor is part of the check."""
    found: list[str] = []
    cursor = None
    while True:
        params = {"sort": sort, "limit": 2, **({"cursor": cursor} if cursor else {})}
        page = client.get("/api/v1/agents/directory", params=params)
        assert page.status_code == 200, page.text
        body = page.json()
        found += [names[r["id"]] for r in body["items"] if r["id"] in names]
        cursor = body["nextCursor"]
        if not cursor:
            return found


def test_directory_orders_by_the_usage_it_prints(
    client: Any, ranked_agents: dict[str, str]
) -> None:
    """Each usage column sorts both ways, and unknown spend stays last."""
    path = "/api/v1/agents/directory?count=true"
    assert client.get(path).json()["usage_sort"] == [
        "requests",
        "tokens",
        "spend",
        "unsubscribed",
    ]
    assert _order(client, ranked_agents, "-requests") == ["busy", "unpriced", "large"]
    assert _order(client, ranked_agents, "requests") == ["large", "unpriced", "busy"]
    assert _order(client, ranked_agents, "-tokens") == ["large", "unpriced", "busy"]
    assert _order(client, ranked_agents, "-spend") == ["large", "busy", "unpriced"]
    assert _order(client, ranked_agents, "spend") == ["busy", "large", "unpriced"]
    assert _order(client, ranked_agents, "-unsubscribed")[0] == "large"


def test_order_never_reveals_withheld_spend(
    client: Any, ranked_agents: dict[str, str], restricted_authorizer: None
) -> None:
    """Without view_cost the list refuses to rank by an amount."""
    path = "/api/v1/agents/directory"
    assert client.get(path + "?count=true").json()["usage_sort"] == [
        "requests",
        "tokens",
    ]
    for sort in ("spend", "-spend", "-unsubscribed"):
        assert client.get(path, params={"sort": sort}).status_code == 400
    assert _order(client, ranked_agents, "-requests")[0] == "busy"


def test_usage_order_waits_for_complete_totals(
    client: Any, db_session: Any, ranked_agents: dict[str, str]
) -> None:
    """Partial totals are never ranked, and the list says no order is offered."""
    db_session.get(models.AgentUsageBackfill, "agents").ready = False
    db_session.commit()
    path = "/api/v1/agents/directory"
    assert client.get(path + "?count=true").json()["usage_sort"] == []
    assert client.get(path, params={"sort": "-tokens"}).status_code == 400

"""An agent's list may allow a model for its session summaries and nothing else."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.api.endpoints.anthropic_gateway import (
    get_anthropic_gateway_auth_context,
)
from preloop.api.gateway_auth_dependency import get_model_gateway_auth_context
from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_api_key
from preloop.models.crud.resource_share import crud_resource_share
from preloop.plugins import account_hooks
from preloop.services import runtime_session_summary as summary_job
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.subject_governance import (
    governance_revision,
    sanitize_subject_governance_config,
    set_subject_governance,
)
from tests.services import test_session_summary_model_list as model_list

world = model_list.world
_refresh = model_list._refresh

LARGE, SMALL = "openai/example-large", "openai/example-small"


def _store(world: Any, kind: str, subject: Any, **config: Any) -> None:
    account = world.db.get(models.Account, world.user.account_id)
    account.meta_data = set_subject_governance(
        account.meta_data, subject_type=kind, subject_id=str(subject), config=config
    )
    world.db.flush()


def _allow(world: Any, model: Any = None) -> None:
    _store(
        world,
        "managed_agents",
        world.agent.id,
        allowed_models=[LARGE],
        session_summary_models=[str((model or world.model).id)],
    )


def _reason(world: Any) -> str | None:
    world.db.refresh(world.session)
    return world.session.summary_failure_reason


@pytest.fixture
def url(world: Any) -> str:
    return f"/api/v1/agents/{world.agent.id}/governance"


def _other_model(world: Any, **extra: Any) -> models.AIModel:
    return crud_ai_model.create_with_account(
        world.db,
        obj_in={
            "name": "Example next",
            "provider_name": "openai",
            "model_identifier": "example-next",
            "api_key": "example-key",
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "openai/example-next"}
            },
            **extra,
        },
        account_id=world.user.account_id,
    )


def test_the_choice_lets_the_model_write_the_summary(world: Any) -> None:
    _allow(world)
    _refresh(world)
    world.backend.completion.assert_called_once()
    assert _reason(world) is None
    assert world.session.summary == "Checked the form"


def test_a_changed_default_model_stops_summaries_again(world: Any) -> None:
    _allow(world)
    world.model.is_default = False
    _other_model(world, is_default=True)
    _refresh(world)
    world.backend.completion.assert_not_called()
    assert _reason(world) == "model_not_allowed:openai/example-next"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/openai/v1/chat/completions", {"messages": []}),
        ("/openai/v1/responses", {"input": "hello"}),
        ("/anthropic/v1/messages", {"messages": [], "max_tokens": 5}),
    ],
)
@pytest.mark.parametrize(
    "spelling", [SMALL, "example-small", "Example small", "{id}", "default"]
)
def test_the_agent_itself_still_may_not_use_the_model(
    world: Any,
    app: FastAPI,
    client: TestClient,
    path: str,
    body: dict[str, Any],
    spelling: str,
) -> None:
    """No route and no spelling reaches the provider, whatever the caller claims."""
    _allow(world)
    key, token = crud_api_key.create_runtime_key(
        world.db,
        name="Example runtime key",
        account_id=world.user.account_id,
        user_id=world.user.id,
        context_data={"managed_agent_id": str(world.agent.id)},
    )
    for dependency in (
        get_model_gateway_auth_context,
        get_anthropic_gateway_auth_context,
    ):
        app.dependency_overrides[dependency] = lambda: ModelGatewayAuthContext(
            token=token, user=world.user, api_key=key
        )
    if "messages" in body:
        body = {**body, "messages": [{"role": "user", "content": "hello"}]}
    claims = {"purpose": "session_summary", "session_summary": True}
    with patch("preloop.services.openai_gateway.litellm.completion") as completion:
        response = client.post(
            path,
            headers={"Authorization": "Bearer ignored"},
            json={
                **body,
                "model": spelling.format(id=world.model.id),
                "metadata": {"purpose": "session_summary"},
                **claims,
            },
        )
    completion.assert_not_called()
    assert response.status_code in (400, 403, 404), response.text
    if spelling == SMALL:
        assert "is not in this agent's allowed models" in response.text

    listed = client.get("/openai/v1/models", headers={"Authorization": "Bearer x"})
    assert SMALL not in listed.text


def test_only_the_summary_call_is_exempt_from_the_check(world: Any) -> None:
    """The same service, asked for the agent's own request, refuses the model."""
    _allow(world)
    payload = {"model": SMALL, "messages": []}
    own = world.service._check_budget(world.model, payload)
    assert own.enforcement_reason == "subject_model_not_allowed"
    summary = world.service._check_budget(world.model, payload, session_summary=True)
    assert not summary.hard_limit_exceeded


def test_a_failing_summary_call_stays_on_the_allowed_model(world: Any) -> None:
    """A fallback in the model's own parameters does not reach the provider."""
    world.model.model_parameters = {
        "fallbacks": [LARGE],
        "context_window_fallbacks": [{SMALL: [LARGE]}],
        "models": [LARGE],
    }
    world.db.flush()
    _allow(world)
    world.backend.completion.side_effect = RuntimeError("Example outage")
    _refresh(world)
    assert _reason(world).startswith("provider_error:")
    assert world.backend.completion.call_count >= 1
    for call in world.backend.completion.call_args_list:
        assert "example-small" in call.kwargs["model"]
        assert "example-large" not in str(call.kwargs)
        assert not {"fallbacks", "context_window_fallbacks", "models"} & set(
            call.kwargs
        )


@pytest.mark.parametrize(
    ("kind", "name"),
    [("api_keys", "by_key"), ("flows", "by_flow"), ("gateway_subjects", "elsewhere")],
)
@pytest.mark.parametrize("chosen", [True, False])
def test_every_other_list_still_refuses(
    world: Any, kind: str, name: str, chosen: bool
) -> None:
    if chosen:
        _allow(world)
    else:
        _store(world, "managed_agents", world.agent.id, allowed_models=[LARGE])
    subject = uuid4()
    if kind == "api_keys":
        subject = world.key.id
    elif kind == "flows":
        world.key.context_data |= {
            "flow_id": str(subject),
            "flow_execution_id": str(uuid4()),
        }
    else:
        object.__setattr__(
            world.service.auth_context, "gateway_subject", SimpleNamespace(id=subject)
        )
    _store(world, kind, subject, allowed_models=[LARGE])
    refusal = world.service._summary_model_refusal(world.model)
    also = "" if chosen else "also_"
    assert refusal == f"model_not_allowed_{also}{name}:{SMALL}"
    checked = world.service._check_budget(
        world.model, {"messages": []}, session_summary=True
    )
    assert checked.enforcement_reason == "subject_model_not_allowed"


def test_the_owners_list_of_a_shared_agent_is_not_opened(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither side's choice on the borrowed agent changes the owner's list."""
    _allow(world)
    owner = {
        "allowed_models": [LARGE],
        "session_summary_models": [str(world.model.id)],
    }
    monkeypatch.setattr(
        crud_resource_share, "shared_agent_governance", MagicMock(return_value=owner)
    )
    _refresh(world)
    world.backend.completion.assert_not_called()
    assert _reason(world) == f"model_not_allowed_elsewhere:{SMALL}"
    checked = world.service._check_budget(
        world.model, {"messages": []}, session_summary=True
    )
    assert checked.enforcement_reason == "subject_model_not_allowed"


@pytest.mark.parametrize("prefix", ["", "also_"])
def test_a_reason_names_a_list_only_to_who_may_see_it(prefix: str) -> None:
    flow = f"model_not_allowed_{prefix}by_flow:m:1"
    key = f"model_not_allowed_{prefix}by_key:m:1"
    hidden = f"model_not_allowed_{prefix}elsewhere:m:1"
    readable = summary_job.readable_refusal_reason
    assert readable(flow) == readable(key) == hidden
    assert readable(flow, key=True) == readable(key, flow=True) == hidden
    assert readable(flow, flow=True) == flow
    assert readable(key, key=True) == key
    for other in (None, "budget_denied", "model_not_allowed:m", hidden):
        assert readable(other) == other


@pytest.mark.parametrize("own", [True, False])
def test_a_key_is_named_to_its_holder_only(
    world: Any, client: TestClient, test_viewer_user: models.User, own: bool
) -> None:
    from preloop.models.crud import crud_api_usage

    holder = world.user
    if not own:
        holder = test_viewer_user
        holder.account_id = world.user.account_id
        world.db.flush()
    key, _ = crud_api_key.create_runtime_key(
        world.db,
        name="Example runtime key",
        account_id=world.user.account_id,
        user_id=holder.id,
        context_data={},
    )
    crud_api_usage.log_gateway_request(
        world.db,
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.1,
        account_id=str(world.user.account_id),
        runtime_session_id=str(world.session.id),
        api_key_id=str(key.id),
        model_alias=LARGE,
        provider_name="openai",
    )
    world.session.summary_failure_reason = f"model_not_allowed_by_key:{SMALL}"
    world.db.flush()
    body = client.get(f"/api/v1/cases/session/{world.session.id}").json()
    name = "by_key" if own else "elsewhere"
    assert (
        body["result"]["summary_failure_reason"] == f"model_not_allowed_{name}:{SMALL}"
    )


def test_the_choice_is_off_by_default_and_kept_from_an_older_client(
    world: Any, client: TestClient, url: str
) -> None:
    listed = {"allowed_models": [LARGE]}
    first = client.put(url, json=listed).json()
    assert first["config"]["session_summary_models"] == []
    assert first["summary_model"] == {
        "id": str(world.model.id),
        "name": "Example small",
        "refused": True,
    }
    chosen = [str(world.model.id)]
    put = client.put(url, json={**listed, "session_summary_models": chosen})
    assert put.status_code == 200, put.text
    # The list still refuses the model: the choice is an exception, not an entry.
    assert put.json()["summary_model"]["refused"] is True
    assert put.json()["config"]["allowed_models"] == [LARGE]

    later = client.put(url, json=listed).json()
    assert later["config"]["session_summary_models"] == chosen
    assert client.get(url).json()["config"]["session_summary_models"] == chosen
    # Without a list there is nothing to make an exception from.
    client.put(url, json={"allowed_models": []})
    again = client.put(url, json=listed).json()
    assert again["config"]["session_summary_models"] == []

    rows = world.db.scalars(
        select(models.AuditLog)
        .where(models.AuditLog.action == "agent.session_summary_models_updated")
        .order_by(models.AuditLog.timestamp)
    ).all()
    assert [
        (row.resource_id, row.user_id, row.details["added"], row.details["removed"])
        for row in rows
    ] == [
        (str(world.agent.id), world.user.id, chosen, []),
        (str(world.agent.id), world.user.id, [], chosen),
    ]


def test_a_config_without_the_choice_keeps_its_revision() -> None:
    config = {"allowed_models": [LARGE]}
    stored = sanitize_subject_governance_config(config)
    assert "session_summary_models" not in stored
    assert governance_revision(config) == governance_revision(
        {**config, "session_summary_models": []}
    )
    assert governance_revision(config) != governance_revision(
        {**config, "session_summary_models": ["x"]}
    )
    for kind in ("flows", "api_keys", "gateway_subjects", "members"):
        meta = set_subject_governance(
            None,
            subject_type=kind,
            subject_id="x",
            config={**config, "session_summary_models": ["x"]},
        )
        saved = meta["subject_governance"][kind]["x"]
        assert "session_summary_models" not in saved, kind


def test_an_unknown_or_foreign_model_is_refused(
    world: Any, client: TestClient, url: str, test_viewer_user: models.User
) -> None:
    foreign = crud_ai_model.create_with_account(
        world.db,
        obj_in={
            "name": "Example foreign",
            "provider_name": "openai",
            "model_identifier": "example-foreign",
            "api_key": "example-key",
        },
        account_id=test_viewer_user.account_id,
    )
    for item in (str(foreign.id), str(uuid4()), SMALL):
        response = client.put(
            url, json={"allowed_models": [LARGE], "session_summary_models": [item]}
        )
        assert response.status_code == 400, item
    assert client.get(url).json()["config"]["allowed_models"] == []


class _Deny:
    """Authorizer that denies some actions, or some rows of a kind."""

    def __init__(self, *actions: str, kind: str = "", ids: Any = ()) -> None:
        self.actions, self.kind, self.ids = actions, kind, {str(i) for i in ids}

    def __call__(self, ctx: Any, action: str, resource: Any = None) -> Any:
        hidden = (
            ctx.attributes.get("resource_type") == self.kind
            and str(getattr(resource, "id", "")) in self.ids
        )
        denied = action in self.actions or hidden
        return account_hooks.Decision("deny" if denied else "allow")


@pytest.fixture
def deny(monkeypatch: pytest.MonkeyPatch) -> Any:
    return lambda *actions, **rows: monkeypatch.setattr(
        account_hooks, "_authorizer", _Deny(*actions, **rows)
    )


def test_a_model_the_reader_may_not_see_is_neither_named_nor_chosen(
    world: Any, client: TestClient, url: str, deny: Any
) -> None:
    client.put(url, json={"allowed_models": [LARGE]})
    deny(kind="ai_model", ids=[world.model.id])
    assert client.get(url).json()["summary_model"] is None
    response = client.put(
        url,
        json={
            "allowed_models": [LARGE],
            "session_summary_models": [str(world.model.id)],
        },
    )
    assert response.status_code == 400


def test_the_choice_needs_the_permission_of_the_model_list(
    world: Any, client: TestClient, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    from preloop.api.endpoints import account as endpoint

    checked: list[str] = []

    def refuse(_db: Session, _user: Any, permission: str) -> None:
        checked.append(permission)
        if permission == "manage_policies":
            raise HTTPException(403, "Permission denied")

    monkeypatch.setattr(endpoint, "ensure_permission_in_oss", refuse)
    body = {
        "allowed_models": [LARGE],
        "session_summary_models": [str(world.model.id)],
    }
    assert client.put(url, json=body).status_code == 403
    assert checked == ["manage_own_agents", "manage_policies"]
    assert client.get(url).json()["config"]["session_summary_models"] == []


def _notice(client: TestClient, **params: Any) -> Any:
    response = client.get(
        "/api/v1/ai-models/directory", params={"include_usage": False, **params}
    )
    assert response.status_code == 200, response.text
    return response.json().get("summary_refusals")


def test_models_names_the_agents_that_do_not_allow_the_default_model(
    world: Any, client: TestClient, deny: Any
) -> None:
    assert _notice(client) is None
    second = models.ManagedAgent(
        **{
            field: getattr(world.agent, field)
            for field in (
                "account_id",
                "owner_user_id",
                "agent_kind",
                "session_source_type",
                "enrolled_via",
                "lifecycle_state",
                "lifecycle_updated_at",
                "last_seen_at",
            )
        },
        session_source_id=f"claude-code-{uuid4().hex[:12]}",
        display_name="Another agent",
    )
    world.db.add(second)
    world.db.flush()
    for agent in (world.agent, second):
        _store(world, "managed_agents", agent.id, allowed_models=[LARGE])
    # A setting left behind by an agent that is gone counts for nobody.
    _store(world, "managed_agents", uuid4(), allowed_models=[LARGE])

    notice = _notice(client)
    assert (notice["model_name"], notice["count"]) == ("Example small", 2)
    assert [a["name"] for a in notice["agents"]] == ["Another agent", "Example agent"]
    assert _notice(client, group=True, include_usage=True) is None

    deny(kind="managed_agent", ids=[second.id])
    seen = _notice(client)
    assert (seen["count"], [a["id"] for a in seen["agents"]]) == (
        1,
        [str(world.agent.id)],
    )
    deny("view_agents")
    assert _notice(client) is None
    deny(kind="ai_model", ids=[world.model.id])
    assert _notice(client) is None
    deny()

    _allow(world)
    assert _notice(client)["count"] == 1
    second.lifecycle_state = "decommissioned"
    world.db.flush()
    assert _notice(client) is None

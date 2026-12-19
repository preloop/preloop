"""Per-reader cost visibility on the standalone session explorer."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import account, ai_models, session_search
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.services import cache_accounting
from preloop.utils import permissions

BASE = "/runtime-sessions"


def _reader(db: Session, user: models.User) -> TestClient:
    """Exercise registered handlers and response validation without app startup."""
    app = FastAPI()
    app.include_router(session_search.router)
    app.include_router(ai_models.router)
    app.include_router(account.router)
    app.dependency_overrides[account.get_current_active_user] = lambda: user
    app.dependency_overrides[account.get_db_session] = lambda: db
    return TestClient(app)


def _session(
    db: Session,
    user: models.User,
    title: str,
    *,
    parent: models.RuntimeSession | None = None,
    principal: str | None = None,
) -> models.RuntimeSession:
    """Create an ordinary named session without triggering title generation."""
    row = crud.crud_runtime_session.upsert_by_source(
        db,
        account_id=user.account_id,
        session_source_type="test",
        session_source_id=str(uuid4()),
        last_activity_at=datetime.now(UTC) - timedelta(minutes=5),
        parent_session_id=parent.id if parent else None,
        runtime_principal_type="custom" if principal else None,
        runtime_principal_id=principal,
    )
    crud.crud_runtime_session.update_session_title(
        db,
        account_id=str(user.account_id),
        runtime_session_id=str(row.id),
        title=title,
    )
    return row


def _repricing() -> dict[str, Any]:
    """Synthetic repricing provenance for a stored usage or event."""
    return {
        "previous_estimated_cost": 2.71,
        "provider_cost_lookup": {
            "total_cost": 3.14,
            "upstream_inference_cost": 2.92,
            "method": "generation_metadata",
            "is_byok": False,
        },
        "pricing_snapshot": {
            "input_cost_per_token": 0.12345,
            "provider": "example",
            "rate_band": "day",
        },
    }


def _usage(
    db: Session,
    row: models.RuntimeSession,
    amount: float | None,
    *,
    subscription: bool = False,
    model_id: str | None = None,
) -> None:
    """Store measured and unpriced rows with a searchable usage envelope."""
    usage = crud.crud_api_usage.log_gateway_request(
        db,
        account_id=str(row.account_id),
        runtime_session_id=str(row.id),
        model_alias="example",
        ai_model_id=model_id,
        provider_name="example",
        endpoint="/v1/example",
        method="POST",
        status_code=200,
        duration=0.1,
        prompt_tokens=30,
        cache_read_tokens=20,
        completion_tokens=4,
        total_tokens=34,
        estimated_cost=amount,
        cost_source="subscription" if subscription else None,
        meta_data={
            "api_equivalent_cost": 8.76 if subscription else None,
            **_repricing(),
            "budget": {
                "pricing_available": True,
                "enforcement_reason": "example",
                "account_current_spend_usd": 45.67,
                "hard_limit_exceeded": False,
            },
            "usage_details": {"total_tokens": 34, "cost": 3.21},
            "request": {"invoice_usd": 78, "cost": 91},
        },
    )
    crud.crud_gateway_usage_search_document.upsert_for_api_usage(
        db, api_usage=usage, searchable_text="Application budget $19"
    )


@pytest.mark.parametrize("access", ["viewer", "veto", "owner", "oss"])
def test_session_cost_visibility(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """Gate every copy without losing work, counts or user-provided content."""
    db = db_session
    user = test_viewer_user if access in {"viewer", "oss"} else test_user
    if access != "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    else:
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    assert has_permission(user, "view_runtime_sessions", db)
    assert has_permission(user, "view_cost", db) == (access != "viewer")
    allowed = access in {"owner", "oss"}
    checks: list[str] = []

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Independently veto prices, checking thread and account binding."""
        assert context.account_id == user.account_id
        assert context.user is user and context.db is db
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        checks.append(action)
        return account_hooks.Decision(
            "deny" if access == "veto" and action == "view_cost" else "allow"
        )

    if access != "oss":
        monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    monkeypatch.setattr(
        cache_accounting, "_catalog_cache_read_prices_per_1k", lambda **kw: (4.0, 1.0)
    )
    root = _session(db, user, "Project budget $19")
    child = _session(db, user, "Another task", parent=root)
    _usage(db, root, 12.34)
    _usage(db, root, 0.0, subscription=True)
    _usage(db, child, 9.87)
    crud.crud_runtime_session_optimization_result.upsert(
        db,
        account_id=user.account_id,
        runtime_session_id=root.id,
        scope_hash="example",
        model_id=None,
        response={"potential_savings_usd": 5.43, "potential_savings_tokens": 11},
    )
    activity = crud.crud_runtime_session_activity.log_model_gateway_call(
        db,
        account_id=user.account_id,
        runtime_session_id=root.id,
        status="success",
        metadata={
            "total_tokens": 34,
            "estimated_cost": 7.65,
            **_repricing(),
            "budget": {
                "account_limit_usd": 98.76,
                "soft_limit_exceeded": False,
                "pricing_available": True,
            },
            "response": {
                "usage": {"total_tokens": 34, "cost": 6.54},
                "content": {"cost": 71, "invoice_usd": 81},
            },
            "request": {"cost": 91, "budget": 19},
        },
    )
    client = _reader(db, user)
    path = f"{BASE}/{root.id}"
    replies = {
        "list": client.get(BASE, params={"query": "Project", "include_related": True}),
        "identity": client.post(BASE, json={"query": "Project"}),
        "find": client.post(f"{BASE}/find", json={"session_ids": [str(root.id)]}),
        "detail": client.get(path),
        "interactions": client.get(f"{path}/interactions"),
        "timeline": client.get(f"{path}/activity"),
        "turns": client.get(f"{path}/activity?page_by_turn=true"),
        "requests": client.get(f"{path}/requests"),
        "events": client.get(f"{path}/gateway-events?history=full"),
        "compact": client.get(f"{path}/gateway-events?metadata_only=true"),
        "event": client.get(f"{path}/gateway-events/{activity.id}"),
        "insight": client.post(f"{path}/summaries"),
    }
    for name, response in replies.items():
        assert response.status_code == 200, (name, response.text)
        assert "no-store" in response.headers["cache-control"]
    if not allowed:
        amounts = (
            "12.34",
            "9.87",
            "5.43",
            "8.76",
            "7.65",
            "6.54",
            "45.67",
            "98.76",
            "3.21",
            "0.12345",
            "2.71",
            "3.14",
            "2.92",
        )
        leaked = {
            name: hits
            for name, response in replies.items()
            if (
                hits := [
                    amount
                    for amount in amounts
                    if any(
                        prefix + amount in response.text for prefix in (":", "$", '"')
                    )
                ]
            )
        }
        assert not leaked, str(leaked)
    bodies = {key: value.json() for key, value in replies.items()}
    for key in ("list", "identity", "find", "detail"):
        page = bodies[key]
        item = page["session"] if key == "detail" else page["items"][0]
        assert item["title"] == "Project budget $19"
        assert item["token_usage"]["total_tokens"] == 68
        assert item["total_requests"] == 2
        assert item["estimated_cost"] == (12.34 if allowed else None)
        assert item["cost_is_known"] is allowed
        assert item.get("cost_withheld", False) is not allowed
        if key != "detail":
            assert item["optimization_potential_savings_tokens"] == 11
            assert item["optimization_potential_savings_usd"] == (
                5.43 if allowed else None
            )
        if key != "identity":
            (related,) = page["related_sessions"]
            assert related["id"] == str(child.id)
            assert related["estimated_cost"] == (9.87 if allowed else None)
    (model,) = bodies["detail"]["usage_by_model"]
    assert model["token_usage"]["total_tokens"] == 68
    assert model["estimated_cost"] == (12.34 if allowed else None)
    assert model["zero_priced_request_count"] == (0 if allowed else None)
    hits = bodies["interactions"]["items"]
    assert len(hits) == 2
    for hit in hits:
        assert hit["excerpt"] == "Application budget $19"
        assert hit["estimated_cost"] in ((12.34, 0.0) if allowed else (None,))
        assert hit["meta_data"]["request"] == {"invoice_usd": 78, "cost": 91}
        assert hit["meta_data"]["usage_details"]["total_tokens"] == 34
        assert hit["meta_data"]["budget"]["hard_limit_exceeded"] is False
    for key in ("timeline", "turns"):
        event = next(item for item in bodies[key]["items"] if item["activity_id"])
        assert event["total_tokens"] == 34
        assert event.get("estimated_cost") == (7.65 if allowed else None)
    compact = bodies["compact"]["logs"][0]["payload"]
    assert compact.get("estimated_cost") == ("7.65" if allowed else None)
    for event in (bodies["events"]["logs"][0], bodies["event"]):
        payload = event["payload"]
        assert payload["budget"]["soft_limit_exceeded"] is False
        assert payload.get("estimated_cost") == (7.65 if allowed else None)
    for metadata in (
        hits[0]["meta_data"],
        bodies["event"]["payload"],
        bodies["events"]["logs"][0]["payload"],
    ):
        assert metadata["budget"]["pricing_available"] is True
        assert metadata["provider_cost_lookup"]["method"] == "generation_metadata"
        assert metadata["provider_cost_lookup"]["is_byok"] is False
        assert metadata["pricing_snapshot"]["rate_band"] == "day"
        assert metadata["pricing_snapshot"]["provider"] == "example"
        if allowed:
            assert {key: metadata[key] for key in _repricing()} == _repricing()
    assert hits[0]["meta_data"]["budget"]["enforcement_reason"] == "example"
    payload = bodies["event"]["payload"]
    assert payload["request"] == {"cost": 91, "budget": 19}
    assert payload["response"]["content"] == {"cost": 71, "invoice_usd": 81}
    assert payload["response"]["usage"]["total_tokens"] == 34
    assert payload["response"]["usage"].get("cost") == (6.54 if allowed else None)
    requests = bodies["requests"]
    assert requests["total"] == 2
    for key in ("interactions", "requests", "timeline", "events", "event", "insight"):
        assert bodies[key]["cost_withheld"] is not allowed
    assert requests["cache_summary"]["cached_prompt_tokens"] == 40
    assert requests["cache_summary"]["estimated_cache_savings_usd"] == (
        0.12 if allowed else None
    )
    assert requests["subscription_usage"]["request_count"] == 1
    assert requests["subscription_usage"].get("api_equivalent_cost") == (
        8.76 if allowed else None
    )
    assert [row.get("estimated_cost") for row in requests["items"]] == (
        [12.34, 0.0] if allowed else [None, None]
    )
    insight = bodies["insight"]
    assert "68 total tokens" in insight["highlights"]
    assert insight["risk_level"] == ("medium" if allowed else "low")
    assert ("$12.3400 estimated spend" in insight["highlights"]) is allowed
    expected = len(replies) if access in {"owner", "veto"} else 0
    assert checks.count("view_cost") == expected


def test_cost_sort_and_revocation(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later veto affects ordering before paging and cannot poison a reread."""
    older = _session(db_session, test_user, "Older")
    _usage(db_session, older, 12.34)
    newer = _session(db_session, test_user, "Newer")
    _usage(db_session, newer, 0.0)
    client = _reader(db_session, test_user)
    deny = False
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if deny and action == "view_cost" else "allow"
        ),
    )
    for deny in (False, True, False):
        options: dict[str, int | str] = {"limit": 1, "sort": "cost"}
        for reply in (
            client.get(BASE, params=options),
            client.post(f"{BASE}/find", json=options),
        ):
            assert reply.status_code == 200
            assert reply.json()["has_more"]
            (first,) = reply.json()["items"]
            assert first["id"] == str(newer.id if deny else older.id)
            assert first.get("estimated_cost") == (None if deny else 12.34)
            assert "no-store" in reply.headers["cache-control"]


def test_zero_and_unknown(db_session: Session, test_user: models.User) -> None:
    """A missing gateway price does not become a measured zero."""
    client = _reader(db_session, test_user)
    for amount in (0.0, None):
        session = _session(db_session, test_user, "Example")
        _usage(db_session, session, amount)
        path = f"{BASE}/{session.id}"
        detail = client.get(path).json()
        row = detail["session"]
        assert row["cost_is_known"] is (amount is not None)
        assert not row.get("cost_withheld")
        for value in (
            row,
            detail["usage_by_model"][0],
            client.get(f"{path}/requests").json()["items"][0],
            client.get(f"{path}/interactions").json()["items"][0],
        ):
            assert value.get("estimated_cost") == amount


def test_own_work_and_account_boundaries(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Family context must not make another member's session visible."""
    db = db_session
    user = test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    organization = crud.crud_account.get(db, id=user.account_id)
    assert organization is not None
    crud.crud_account.update(
        db, db_obj=organization, obj_in={"members_view_others_work": False}
    )
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Example", owner_user_id=user.id
    )
    mine = _session(db, user, "Example task", principal=agent.session_source_id)
    _usage(db, mine, 12.34)
    hidden = _session(db, user, "Example hidden", parent=mine)
    foreign = _session(db, test_user, "Example foreign")
    client = _reader(db, user)
    for row in (hidden, foreign):
        for suffix in (
            "",
            "/activity",
            "/requests",
            "/interactions",
            "/gateway-events",
        ):
            assert client.get(f"{BASE}/{row.id}{suffix}").status_code == 404
    for reply in (
        client.get(
            BASE, params={"owner_user_id": str(test_user.id), "include_related": True}
        ),
        client.post(BASE, json={"query": "Example"}),
        client.post(f"{BASE}/find", json={}),
        client.post(f"{BASE}/find", json={"query": "Example", "limit": 1}),
        client.get(f"{BASE}/{mine.id}"),
    ):
        assert reply.status_code == 200
        assert str(mine.id) in reply.text
        assert str(hidden.id) not in reply.text and str(foreign.id) not in reply.text
        assert "12.34" not in reply.text
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == "view_runtime_sessions" else "allow"
        ),
    )
    assert client.get(BASE).status_code == 403
    assert client.post(BASE, json={"query": "Example"}).status_code == 403
    assert client.get(f"{BASE}/{mine.id}").status_code == 403


def test_model_session_list(
    db_session: Session,
    test_viewer_user: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model drill-down serves the same rows under its existing model scope."""
    db = db_session
    user = test_viewer_user
    model = crud.crud_ai_model.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "name": "Example",
            "provider_name": "example",
            "model_identifier": "example",
        },
    )
    item = _session(db, user, "Test")
    _usage(db, item, 12.34, model_id=str(model.id))
    path = f"/ai-models/{model.id}/runtime-sessions"
    assert _reader(db, test_user).get(path).status_code == 404
    client = _reader(db, user)
    # Compare OSS membership and the viewer role on the same model.
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    listed = client.get(path).json()
    assert listed["items"][0]["estimated_cost"] == 12.34
    assert listed["items"][0]["cost_is_known"] and not listed["cost_withheld"]
    count = client.get(path, params={"limit": 0}).json()
    assert count["total"] == 1 and not count["items"] and not count["cost_withheld"]
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert has_permission(user, "view_ai_models", db)
    assert client.get(path, params={"limit": 0}).json()["cost_withheld"]
    assert client.get(path, params={"sort": "-cost"}).status_code == 403
    reply = client.get(path)
    assert reply.status_code == 200
    (row,) = reply.json()["items"]
    assert row["token_usage"]["total_tokens"] == 34
    assert row["estimated_cost"] is None and row["cost_withheld"]
    with monkeypatch.context() as grants:
        # A session-only role cannot use this model-specific entry point.
        grants.setattr(
            permissions,
            "user_holds_permission",
            lambda db, user, action: action == "view_runtime_sessions",
        )
        assert client.get(path).status_code == 403
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == "view_runtime_sessions" else "allow"
        ),
    )
    assert client.get(path).status_code == 403
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == account_hooks.ACTION_RESOURCE_VIEW else "allow"
        ),
    )
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("allowed", [True, False])
def test_end_event_never_inherits_actor_cost_permission(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    allowed: bool,
) -> None:
    """Intercept the transition and all delivery sinks before they run."""
    from preloop.services import operator_notes

    db = db_session
    item = _session(db, test_user, "Test")
    _usage(db, item, 12.34)
    events: list[dict[str, Any]] = []
    transition = Mock(return_value=(item, True))
    monkeypatch.setattr(crud.crud_runtime_session, "mark_ended_by_hook", transition)
    monkeypatch.setattr(operator_notes, "undeliver_session_notes", Mock())
    monkeypatch.setattr(account.crud_audit_log, "log_action", Mock())
    monkeypatch.setattr(account, "emit_session_ended", Mock())
    monkeypatch.setattr(
        account.crud_api_key, "deactivate_runtime_keys_for_session", Mock()
    )
    monkeypatch.setattr(account, "_stop_runner_session_on_end", Mock())
    monkeypatch.setattr(account, "emit_account_event", events.append)
    monkeypatch.setattr(db, "commit", Mock())
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if not allowed and action == "view_cost" else "allow"
        ),
    )
    reply = _reader(db, test_user).patch(f"{BASE}/{item.id}", json={"action": "end"})
    assert reply.status_code == 200
    assert "no-store" in reply.headers["cache-control"]
    transition.assert_called_once()
    assert reply.json()["estimated_cost"] == (12.34 if allowed else None)
    ended, audit = events
    assert audit["type"] == "audit_event"
    assert ended["type"] == "runtime_session_ended"
    assert ended["payload"]["token_usage"]["total_tokens"] == 34
    assert ended["payload"]["estimated_cost"] is None
    assert ended["payload"]["cost_withheld"] is True


def test_family_ownership_is_batched(
    db_session: Session, test_viewer_user: models.User
) -> None:
    """Distinct sources in a family do not cause a lookup for each row."""
    from sqlalchemy import event

    db = db_session
    user = test_viewer_user
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Example", owner_user_id=user.id
    )
    ids = [
        str(_session(db, user, "Example", principal=agent.session_source_id).id)
        for _ in range(10)
    ]
    account_id, owner = user.account_id, user.id
    statements = 0

    def count(*args: Any) -> None:
        nonlocal statements
        statements += 1

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        actual = crud.crud_runtime_session.owner_user_ids_for(
            db, account_id=account_id, session_ids=ids
        )
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert actual == dict.fromkeys(ids, owner)
    assert statements <= 3


def test_nested_provider_metering_and_application_data() -> None:
    """Project only a gateway's known metering envelopes and leave input intact."""
    from copy import deepcopy

    from preloop.services.runtime_session_visibility import gateway_metadata

    payload: dict[str, Any] = {
        "invoice_usd": 78,
        "provider_usage": {"upstream_inference_cost": 3.25, "total_tokens": 2},
        "request": {"tools": [{"cost": 91, "budget": 18}]},
        "prompt_tokens_details": {"cached_tokens": 87, "cost": 4.56},
        "response": {
            "stream_events": [{"data": {"usage": {"cost": 4.56, "input_tokens": 87}}}],
            "choices": [{"message": {"content": {"invoice_usd": 19, "cost": 73}}}],
        },
        "meta_data": {
            "api_equivalent_cost": 4.56,
            "transport": "http",
            "pricing_snapshot": {"input_cost_per_token": 0.12345},
        },
    }
    source = deepcopy(payload)
    public = gateway_metadata(source, can_view_cost=False)
    assert source == payload
    assert gateway_metadata(source, can_view_cost=True) == payload
    assert public["invoice_usd"] == 78
    assert public["provider_usage"] == {"total_tokens": 2}
    assert public["request"] == payload["request"]
    assert public["response"]["choices"] == payload["response"]["choices"]
    assert public["response"]["stream_events"][0]["data"]["usage"] == {
        "input_tokens": 87
    }
    assert public["prompt_tokens_details"] == {"cached_tokens": 87}
    assert public["meta_data"] == {"transport": "http"}


@pytest.mark.parametrize(
    ("gateway", "imported", "source", "expected"),
    [
        ([], [], "none", None),
        ([None], [], "gateway", None),
        ([0.0], [], "gateway", 0.0),
        ([2.5, None], [], "gateway", None),
        ([], [3.25], "imported", 3.25),
        ([], [None], "imported", None),
        ([2.5], [3.25], "mixed", 5.75),
        ([None], [3.25], "mixed", None),
        ([2.5], [None], "mixed", None),
    ],
)
def test_summary_coverage(
    db_session: Session,
    test_user: models.User,
    gateway: list[float | None],
    imported: list[float | None],
    source: str,
    expected: float | None,
) -> None:
    """List and detail agree on measured, subscription and missing prices."""
    db = db_session
    row = _session(db, test_user, "Comparison")
    for amount in gateway:
        _usage(db, row, amount, subscription=amount == 0)
    for amount in imported:
        crud.crud_api_usage.create(
            db,
            obj_in={
                "account_id": test_user.account_id,
                "runtime_session_id": row.id,
                "action_type": "imported_usage",
                "cost_basis": "estimated",
                "usage_source": "imported",
                "total_tokens": 12,
                "timestamp": datetime.now(UTC),
                "estimated_cost": amount,
                "endpoint": "/example",
                "method": "POST",
                "duration": 0.1,
                "status_code": 200,
            },
        )
    client = _reader(db, test_user)
    for item in (
        client.get(BASE).json()["items"][0],
        client.get(f"{BASE}/{row.id}").json()["session"],
    ):
        assert item["usage_source"] == source
        assert item["estimated_cost"] == expected
        assert item["cost_is_known"] == (expected is not None)
        assert not item["cost_withheld"]
        assert item["total_requests"] == (None if imported else len(gateway))
        assert (
            item["token_usage"]["total_tokens"]
            == len(gateway) * 34 + len(imported) * 12
        )


def test_session_model_response_validation() -> None:
    """A session row validates withheld costs without changing other readers."""
    from pydantic import ValidationError

    from preloop.schemas.gateway_usage import (
        RuntimeSessionUsageByModel,
        GatewayUsageByModel,
        ManagedAgentUsageByModel,
    )

    assert (
        RuntimeSessionUsageByModel.model_fields.keys()
        == GatewayUsageByModel.model_fields.keys()
    )
    withheld = {
        "token_usage": {"total_tokens": 12},
        "request_count": 1,
        "estimated_cost": None,
        "zero_priced_request_count": None,
    }
    assert RuntimeSessionUsageByModel.model_validate(withheld).estimated_cost is None
    with pytest.raises(ValidationError):
        GatewayUsageByModel.model_validate({**withheld, "zero_priced_request_count": 0})
    with pytest.raises(ValidationError):
        ManagedAgentUsageByModel.model_validate(withheld)


def test_session_grant_required_with_role_checks(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a role resolver installed, a member without a role cannot read work."""
    db = db_session
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    user = crud.crud_user.create(
        db,
        obj_in={
            "account_id": test_user.account_id,
            "username": "example-member",
            "email": "member@example.com",
            "is_active": True,
            "email_verified": True,
            "user_source": "local",
        },
    )
    assert not has_permission(user, "view_runtime_sessions", db)
    row = _session(db, test_user, "Example task")
    client = _reader(db, user)
    assert client.get(BASE).status_code == 403
    assert client.post(BASE, json={"query": "Example"}).status_code == 403
    assert client.post(f"{BASE}/find", json={}).status_code == 403
    for suffix in ("", "/activity", "/requests", "/interactions", "/gateway-events"):
        assert client.get(f"{BASE}/{row.id}{suffix}").status_code == 403


def test_missing_price_without_tokens(
    db_session: Session, test_user: models.User
) -> None:
    """An unmetered request with no amount does not establish a zero price."""
    db = db_session
    row = _session(db, test_user, "Unknown")
    crud.crud_api_usage.log_gateway_request(
        db,
        account_id=str(row.account_id),
        runtime_session_id=str(row.id),
        model_alias="example",
        provider_name="example",
        endpoint="/v1/example",
        method="POST",
        status_code=500,
        duration=0.1,
        total_tokens=None,
        estimated_cost=None,
    )
    client = _reader(db, test_user)
    for result in (
        client.get(BASE).json()["items"][0],
        client.get(f"{BASE}/{row.id}").json()["session"],
    ):
        assert result["total_requests"] == 1
        assert result["failed_requests"] == 1
        assert result["estimated_cost"] is None
        assert not result["cost_is_known"]
    (split,) = client.get(f"{BASE}/{row.id}").json()["usage_by_model"]
    assert split["estimated_cost"] is None
    assert split["unpriced_request_count"] == 0


@pytest.mark.parametrize("allowed", [True, False])
def test_indexed_gateway_prices(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    allowed: bool,
) -> None:
    """Check both stored copies, search matches, headlines and similarity previews."""
    from preloop.models.crud.session_search_document import SessionSearchChunk
    from preloop.models.models.session_search_document import EMBEDDING_DIMENSIONS
    from preloop.services.gateway_usage_search import GatewayUsageSearchService

    db = db_session
    row = _session(db, test_user, "Comparison")
    probe = _session(db, test_user, "Probe")
    usage = crud.crud_api_usage.log_gateway_request(
        db,
        account_id=str(row.account_id),
        runtime_session_id=str(row.id),
        model_alias="example",
        provider_name="example",
        endpoint="/v1/example",
        method="POST",
        status_code=200,
        duration=0.1,
        total_tokens=12,
        estimated_cost=27.89,
    )
    text = GatewayUsageSearchService(db).build_searchable_text(
        usage=usage,
        request_payload={"cost": 86.41},
        response_payload={
            "content": {"cost": 74.26, "text": "ordinary"},
            "usage": {
                "cost": 27.89,
                "cost_details": {"upstream_inference_cost": 23.67},
            },
        },
        newest_first=True,
    )
    assert "response.usage.cost: 27.89" in text
    crud.crud_gateway_usage_search_document.upsert_for_api_usage(
        db, api_usage=usage, searchable_text=text
    )
    corpus = crud.crud_session_search_document
    vector = [1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1)
    for session, source, value in (
        (row, "gateway_interaction", text),
        (probe, "transcript_message", "A different prompt"),
    ):
        (document,) = corpus.replace_source_chunks(
            db,
            account_id=test_user.account_id,
            runtime_session_id=session.id,
            source_kind=source,
            source_id=str(usage.id if session == row else uuid4()),
            occurred_at=datetime.now(UTC),
            chunks=[SessionSearchChunk(content=value, role="assistant")],
        )
        corpus.store_embeddings(
            db,
            vectors=[(document, vector)],
            model_identity=f"local:example@{EMBEDDING_DIMENSIONS}",
        )

    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if not allowed and action == "view_cost" else "allow"
        ),
    )
    client = _reader(db, test_user)
    path = f"{BASE}/{row.id}/interactions"
    replies = {
        "interactions": client.get(path),
        "find": client.post(f"{BASE}/find", json={"query": "ordinary"}),
        "search": client.post(
            f"{BASE}/search", json={"query": "ordinary", "mode": "keyword"}
        ),
        "similar": client.get(f"{BASE}/{probe.id}/similar"),
    }
    for key, response in replies.items():
        assert response.status_code == 200, key
        assert "ordinary" in response.text, key
    prices = {
        key
        for key, response in replies.items()
        if "27.89" in response.text or "23.67" in response.text
    }
    matches = {
        "interactions": client.get(path, params={"interaction_query": "27.89"}).json()[
            "total"
        ],
        "find": len(
            client.post(f"{BASE}/find", json={"query": "27.89"}).json()["items"]
        ),
        "search": client.post(
            f"{BASE}/search", json={"query": "27.89", "mode": "keyword"}
        ).json()["total"],
    }
    assert (prices, matches) == (
        set(replies) if allowed else set(),
        dict.fromkeys(matches, int(allowed)),
    )
    assert "86.41" in replies["interactions"].text
    assert "74.26" in replies["interactions"].text

    for keyword, expected in (
        ("ordinary -27.89", not allowed),
        ("86.41", True),
        ("74.26", True),
    ):
        interaction = client.get(path, params={"interaction_query": keyword})
        assert interaction.json()["total"] == int(expected)
        result = client.post(f"{BASE}/find", json={"query": keyword})
        assert len(result.json()["items"]) == int(expected)
        assert not result.json().get("search_warning")
    for response in replies.values():
        assert "no-store" in response.headers["cache-control"]


def test_overlapping_gateway_excerpt(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repeated amount loses its generated path at an overlap boundary."""
    from preloop.models.crud.session_search_document import SessionSearchChunk
    from preloop.services.session_search_index import chunk_text

    db = db_session
    corpus = crud.crud_session_search_document
    rows = []
    for field in ("response.usage.cost", "request.custom.cost"):
        session = _session(db, test_user, "Comparison")
        pieces = chunk_text(
            "response.content: "
            + "x" * 958
            + f"\n{field}: 27.89\nrequest.comment: "
            + "z " * 200
        )
        assert pieces[1].startswith("27.89\n")
        rows.extend(
            corpus.replace_source_chunks(
                db,
                account_id=test_user.account_id,
                runtime_session_id=session.id,
                source_kind="gateway_interaction",
                source_id=str(uuid4()),
                occurred_at=datetime.now(UTC),
                chunks=[
                    SessionSearchChunk(
                        content=value, chunk_index=index, role="assistant"
                    )
                    for index, value in enumerate(pieces)
                ],
            )
        )
    client = _reader(db, test_user)
    query = {"query": "27.89", "mode": "keyword"}
    assert client.post(f"{BASE}/search", json=query).json()["total"] == 2
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == "view_cost" else "allow"
        ),
    )
    result = client.post(f"{BASE}/search", json=query).json()
    assert result["total"] == 1
    assert result["results"][0]["runtime_session_id"] == str(
        rows[-1].runtime_session_id
    )


@pytest.mark.parametrize(
    ("prices", "subtotal", "complete"),
    [
        ([None], None, None),
        ([None, None], None, None),
        ([0.0], 0.0, 0.0),
        ([2.5, None], 2.5, None),
        ([2.5, 1.0], 3.5, 3.5),
    ],
)
def test_model_and_session_subtotals(
    db_session: Session,
    test_user: models.User,
    prices: list[float | None],
    subtotal: float | None,
    complete: float | None,
) -> None:
    """Compare model totals, session subtotals and legacy gateway defaults."""
    session = _session(db_session, test_user, "Comparison")
    for price in prices:
        _usage(db_session, session, price)
    grouped = crud.crud_api_usage.get_gateway_usage_by_model
    account_id = str(test_user.account_id)
    (legacy,) = grouped(db_session, account_id=account_id)
    (model,) = grouped(db_session, account_id=account_id, require_complete_cost=True)
    (scoped,) = grouped(
        db_session, account_id=account_id, runtime_session_id=str(session.id)
    )
    assert legacy["estimated_cost"] == (subtotal if subtotal is not None else 0.0)
    assert model["estimated_cost"] == complete
    assert scoped["cost_is_known"] is (subtotal is not None)
    client = _reader(db_session, test_user)
    detail = client.get(f"{BASE}/{session.id}").json()
    (split,) = detail["usage_by_model"]
    assert split["estimated_cost"] == subtotal
    assert split["unpriced_request_count"] == prices.count(None)
    for row in (detail["session"], client.get(BASE).json()["items"][0]):
        assert row["estimated_cost"] == complete
        assert row["cost_is_known"] is (complete is not None)
        assert row["total_requests"] == len(prices)

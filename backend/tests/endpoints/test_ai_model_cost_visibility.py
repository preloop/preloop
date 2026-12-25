"""Model usage visibility at the Classic HTTP response boundary."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import ai_models
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.plugins import account_hooks
from preloop.services.gateway_usage_search import GatewayUsageSearchService
from preloop.utils import permissions

ROOT = "/ai-models"
OVERVIEW = "/overview?include_prior_period=true"


def _reader(db: Session, user: models.User) -> TestClient:
    """Use the registered routes and validators without starting services."""
    app = FastAPI()
    app.include_router(ai_models.router)
    app.dependency_overrides[ai_models.get_db_session] = lambda: db
    app.dependency_overrides[ai_models.get_current_active_user] = lambda: user
    return TestClient(app)


def _model(db: Session, user: models.User) -> models.AIModel:
    """Create an ordinary model with a locally defined tariff."""
    model = CRUDBase(models.AIModel).create(
        db,
        obj_in=dict(
            name="Example model",
            provider_name="example",
            model_identifier="standard",
            account_id=user.account_id,
        ),
    )
    CRUDBase(models.ModelPriceOverride).create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            ai_model_id=model.id,
            model_alias="standard",
            provider_name="example",
            input_price_per_1k=0.002,
            output_price_per_1k=0.004,
            currency="USD",
            is_active=True,
        ),
    )
    return model


def _receipt(
    db: Session,
    user: models.User,
    model: models.AIModel,
    amount: float | None,
    *,
    days: int = 1,
    alias: str = "standard",
) -> None:
    """Index a synthetic receipt without calling a gateway or billing service."""
    session = CRUDBase(models.RuntimeSession).create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            session_source_type="example",
            session_source_id=str(uuid4()),
            runtime_principal_type="example",
            runtime_principal_id="reader",
            started_at=datetime.now(UTC) - timedelta(days=days),
            last_activity_at=datetime.now(UTC) - timedelta(days=days),
        ),
    )
    usage = CRUDBase(models.ApiUsage).create(
        db,
        obj_in=dict(
            user_id=user.id,
            account_id=user.account_id,
            runtime_session_id=session.id,
            endpoint="/chat",
            method="POST",
            status_code=429,
            duration=0.2,
            action_type="model_gateway",
            ai_model_id=model.id,
            model_alias=alias,
            provider_name="example",
            prompt_tokens=34,
            completion_tokens=21,
            total_tokens=55,
            estimated_cost=amount,
            timestamp=datetime.now(UTC) - timedelta(days=days),
            meta_data={
                "api_equivalent_cost": 7.65,
                "previous_estimated_cost": 8.76,
                "provider_cost_lookup": {
                    "method": "generation_metadata",
                    "total_cost": 7.89,
                    "upstream_inference_cost": 7.88,
                },
                "budget": {
                    "account_current_spend_usd": 43.21,
                    "hard_limit_exceeded": False,
                    "soft_limit_exceeded": True,
                    "pricing_available": True,
                },
                "pricing_snapshot": {"estimated_cost": 6.78, "input_per_1m": 2.0},
                "usage_details": {"cost": 9.87, "total_tokens": 55},
                "response_payload": {
                    "usage": {"cost": 1.23, "input_tokens": 34},
                    "content": {"cost": "invoice amount"},
                },
                "request_payload": {"cost": "invoice amount"},
            },
        ),
    )
    CRUDBase(models.GatewayUsageSearchDocument).create(
        db,
        obj_in=dict(
            api_usage_id=usage.id,
            content_hash="a" * 64,
            searchable_text=GatewayUsageSearchService().build_searchable_text(
                usage=usage,
                request_payload={
                    "input": "Synthetic invoice",
                    "cost": "invoice amount",
                },
                response_payload={
                    "usage": {
                        "cost": 123.456,
                        "cost_details": {"upstream_inference_cost": 456.789},
                    },
                    "output_text": "The invoice cost was 765.43",
                },
            ),
        ),
    )


def _read(client: TestClient, suffix: str) -> dict[str, Any]:
    """Collect a serialized response."""
    response = client.get(ROOT + suffix)
    assert response.status_code == 200, response.text
    result = response.json()
    assert isinstance(result, dict)
    return result


def _custom_grant(db: Session, user: models.User, account: models.User) -> None:
    """Attach an account role, including a deliberately foreign control."""
    role = crud.crud_role.create(
        db, obj_in=dict(account_id=account.account_id, name="Usage reader")
    )
    permission = crud.crud_permission.get_by_name(db, name="view_cost")
    assert permission
    crud.crud_role.assign_permission(db, role_id=role.id, permission_id=permission.id)
    crud.crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)


@pytest.mark.parametrize(
    "access", ["viewer", "veto", "foreign", "local", "owner", "oss"]
)
def test_model_usage_projections(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """Role and policy govern every spend field independently of model reads."""
    if access != "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    else:
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    user = test_user if access in {"owner", "veto"} else test_viewer_user
    if access in {"foreign", "local"}:
        _custom_grant(db_session, user, test_user if access == "foreign" else user)
    assert has_permission(user, "view_ai_models", db_session)
    assert has_permission(user, "view_cost", db_session) == (
        access not in {"viewer", "foreign"}
    )
    if access == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    model = _model(db_session, user)
    _receipt(db_session, user, model, 16.78)
    _receipt(db_session, user, model, 8.90, days=40)
    prior = Mock(wraps=crud.crud_api_usage.sum_gateway_model_cost)
    monkeypatch.setattr(crud.crud_api_usage, "sum_gateway_model_cost", prior)
    client = _reader(db_session, user)
    overview = _read(client, OVERVIEW)
    usage = _read(client, "/overview/usage")
    summary = _read(client, f"/{model.id}/summary")
    page = _read(client, f"/{model.id}/interactions")
    search = _read(client, f"/{model.id}/interactions?query=invoice")
    assert _read(client, f"/{model.id}/pricing")["source"] == "override"
    assert overview["models"][0]["pricing_source"] == "override"
    assert overview["models"][0]["failed_requests"] == summary["failed_requests"] == 1
    assert summary["alias_failures"][0]["alias"] == "standard"
    for row in [overview["models"][0], usage["models"][0], summary, page["items"][0]]:
        assert row["token_usage"]["total_tokens"] == 55

    denied = access in {"viewer", "veto", "foreign"}
    directory = _read(client, "/directory")
    assert directory["items"][0]["cost"] == summary["estimated_cost"]
    for result in (
        directory,
        directory["items"][0],
        page,
        search,
        _read(client, "/directory?count_only=true"),
        _read(client, f"/{model.id}/interactions?limit=0"),
        _read(client, f"/{model.id}/interactions?query=absent"),
    ):
        assert result["cost_withheld"] is denied
    rows = [
        overview["models"][0],
        usage["models"][0],
        summary,
        summary["requests_by_day"][0],
        summary["usage_by_session"][0],
        page["items"][0],
        search["items"][0],
    ]
    assert [row["estimated_cost"] for row in rows] == [None if denied else 16.78] * len(
        rows
    )
    assert overview["prior_period_estimated_cost"] == (None if denied else 8.90)
    assert prior.call_count == int(not denied)
    for row in [overview, usage, page, search, *rows]:
        assert row["cost_withheld"] is denied
    for hit in [page["items"][0], search["items"][0]]:
        assert "invoice" in hit["excerpt"]
        meta = hit["meta_data"]
        assert meta["request_payload"]["cost"] == "invoice amount"
        assert meta["response_payload"]["content"]["cost"] == "invoice amount"
        assert meta["response_payload"]["usage"]["input_tokens"] == 34
        assert meta["usage_details"]["total_tokens"] == 55
        assert ("cost" in meta["usage_details"]) is not denied
        assert ("cost" in meta["response_payload"]["usage"]) is not denied
        for key in ("api_equivalent_cost", "previous_estimated_cost"):
            assert (key in meta) is not denied
        lookup = meta["provider_cost_lookup"]
        assert lookup["method"] == "generation_metadata"
        for key in ("total_cost", "upstream_inference_cost"):
            assert (key in lookup) is not denied
        assert meta["budget"]["pricing_available"]
        assert not meta["budget"]["hard_limit_exceeded"]
        assert meta["budget"]["soft_limit_exceeded"]
        assert ("account_current_spend_usd" in meta["budget"]) is not denied
        assert meta["pricing_snapshot"]["input_per_1m"] == 2.0
        assert ("estimated_cost" in meta["pricing_snapshot"]) is not denied


@pytest.mark.parametrize("amount", [None, 0.0])
def test_model_price_coverage(
    db_session: Session, test_user: models.User, amount: float | None
) -> None:
    """Distinguish an unknown price from a measured zero in every group."""
    model = _model(db_session, test_user)
    _receipt(db_session, test_user, model, amount)
    _receipt(db_session, test_user, model, amount, days=40)
    client = _reader(db_session, test_user)
    overview = _read(client, OVERVIEW)
    assert overview["prior_period_estimated_cost"] == amount
    summary = _read(client, f"/{model.id}/summary")
    for row in [
        overview["models"][0],
        _read(client, "/overview/usage")["models"][0],
        summary,
        summary["requests_by_day"][0],
        summary["usage_by_session"][0],
        _read(client, f"/{model.id}/interactions")["items"][0],
    ]:
        assert row["estimated_cost"] == amount
        assert row["cost_withheld"] is False


def test_model_scope(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No amount or lookup on an invisible model or missing membership."""
    model = _model(db_session, test_user)
    user = test_viewer_user
    client = _reader(db_session, user)
    for model_id in (model.id, uuid4()):
        for suffix in ("summary", "interactions"):
            assert client.get(f"{ROOT}/{model_id}/{suffix}").status_code == 404
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    empty = _read(client, OVERVIEW)
    assert empty["models"] == []
    assert empty["prior_period_estimated_cost"] is None
    assert empty["cost_withheld"]
    for scope in (None, model.account_id):
        invalid = models.User(id=user.id, account_id=scope, is_active=True)
        for path in (
            OVERVIEW,
            "/overview/usage",
            f"/{model.id}/summary",
            f"/{model.id}/interactions",
            f"/{model.id}/runtime-sessions",
        ):
            assert _reader(db_session, invalid).get(ROOT + path).status_code in {
                403,
                404,
            }

    # A spend grant alone cannot open a model when the decorator is disabled.
    own_model = _model(db_session, user)
    monkeypatch.setattr(permissions, "_rbac_checks_enabled", lambda: False)
    monkeypatch.setattr(
        permissions,
        "user_holds_permission",
        lambda db, user, action: action != "view_ai_models",
    )
    for path in (
        OVERVIEW,
        "/overview/usage",
        f"/{own_model.id}/summary",
        f"/{own_model.id}/interactions",
        f"/{own_model.id}/runtime-sessions",
    ):
        assert client.get(ROOT + path).status_code == 403


@pytest.mark.parametrize("restricted", [True, False])
def test_model_interaction_excerpts(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    restricted: bool,
) -> None:
    """Search and excerpt only permitted lines from an existing indexed reply."""
    if restricted:
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    else:
        # The same viewer sees generated charges only under OSS membership.
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    model = _model(db_session, test_viewer_user)
    _receipt(db_session, test_viewer_user, model, 16.78)
    client = _reader(db_session, test_viewer_user)
    path = f"/{model.id}/interactions"
    hit = _read(client, path + "?query=invoice")["items"][0]
    assert "invoice amount" in hit["excerpt"]
    assert "765.43" in hit["excerpt"]
    assert ("123.456" in hit["excerpt"]) is not restricted
    for term in ("123.456", "456.789"):
        result = _read(client, path + "?query=" + term)
        assert result["total"] == int(not restricted)
        assert bool(result["items"]) is not restricted


def test_model_alias_coverage(db_session: Session, test_user: models.User) -> None:
    """Partial totals remain unknown across aliases, with all traffic counted."""
    model = _model(db_session, test_user)
    client = _reader(db_session, test_user)
    assert _read(client, OVERVIEW)["prior_period_estimated_cost"] == 0
    for days in (1, 40):
        _receipt(db_session, test_user, model, 12.34, days=days)
        _receipt(db_session, test_user, model, None, days=days, alias="former")
    overview = _read(client, OVERVIEW)
    assert overview["prior_period_estimated_cost"] is None
    summary = _read(client, f"/{model.id}/summary")
    for row in (
        overview["models"][0],
        _read(client, "/overview/usage")["models"][0],
        summary,
    ):
        assert row["estimated_cost"] is None
        assert not row["cost_withheld"]
        assert row["total_requests"] == 2
        assert row["token_usage"]["total_tokens"] == 110
    assert summary["unpriced_request_count"] == 1
    assert summary["requests_by_day"][0]["estimated_cost"] is None
    assert {row["estimated_cost"] for row in summary["usage_by_session"]} == {
        12.34,
        None,
    }


def test_model_visibility_ceiling(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spend permission cannot grant a model read or bypass row visibility."""
    model = _model(db_session, test_user)
    client = _reader(db_session, test_user)
    for action in ("view_ai_models", account_hooks.ACTION_RESOURCE_VIEW):
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, name, resource, denied=action: account_hooks.Decision(
                "deny" if name == denied else "allow"
            ),
        )
        for path in (OVERVIEW, "/overview/usage"):
            response = client.get(ROOT + path)
            if action == "view_ai_models":
                assert response.status_code == 403
            else:
                assert response.status_code == 200 and not response.json()["models"]
        for path in ("summary", "interactions"):
            response = client.get(f"{ROOT}/{model.id}/{path}")
            assert response.status_code == (403 if action == "view_ai_models" else 404)


@pytest.mark.parametrize("access", ["viewer", "veto", "owner"])
def test_model_cost_order_requires_cost_access(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """Refuse explicit cost ordering independently of ordinary model reads."""
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    user = test_viewer_user if access == "viewer" else test_user
    if access == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    model = _model(db_session, user)
    client = _reader(db_session, user)
    for path in ("/overview", "/overview/usage", f"/{model.id}/runtime-sessions"):
        assert client.get(ROOT + path).status_code == 200
        ordered = client.get(ROOT + path, params={"sort": "cost"})
        assert ordered.status_code == (200 if access == "owner" else 403)

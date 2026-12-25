"""Model directory spend requires its own current, account-scoped grant."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.services.model_directory import DirectoryCount, DirectoryPage
from preloop.utils import permissions
from tests.endpoints.test_model_directory import PATH, register


def _receipt(
    db: Session,
    model: models.AIModel,
    amount: float | None,
    *,
    prior: bool = False,
    source: str | None = None,
) -> None:
    """Store a synthetic receipt without calling a gateway."""
    crud.crud_api_usage.create(
        db,
        obj_in={
            "account_id": model.account_id,
            "ai_model_id": model.id,
            "model_alias": model.name,
            "action_type": "model_gateway",
            "endpoint": "/example",
            "method": "POST",
            "status_code": 200,
            "duration": 0.1,
            "estimated_cost": amount,
            "cost_source": source,
            "total_tokens": 55,
            "timestamp": datetime.now(UTC) - timedelta(days=31 if prior else 1),
        },
    )


@pytest.fixture
def viewer(
    app: FastAPI,
    test_viewer_user: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> models.User:
    """Use the seeded role resolver in core with a synthetic authenticated member."""
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert permissions.user_holds_permission(
        db_session, test_viewer_user, "view_ai_models"
    )
    assert not permissions.user_holds_permission(
        db_session, test_viewer_user, "view_cost"
    )
    return test_viewer_user


def test_directory_viewer(
    client: TestClient, db_session: Session, viewer: models.User
) -> None:
    """No grouping, filter, tariff capability or sorting path can recover spend."""
    model = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=str(viewer.account_id),
        obj_in={
            "name": "priced",
            "provider_name": "openrouter",
            "model_identifier": "synthetic",
            "meta_data": {"pricing": {"input_price_per_1k": 0.001}},
        },
    )
    _receipt(db_session, model, 16.78)
    _receipt(db_session, model, 8.90, prior=True)
    usage = crud.crud_api_usage
    with patch.object(
        usage, "get_gateway_usage_by_model", wraps=usage.get_gateway_usage_by_model
    ) as reader:
        page = client.get(PATH)
        row = page.json()["items"][0]
        assert row["cost"] is None
        assert (row["requests"], row["tokens"]) == (1, 55)
        assert page.json()["usage_available"] is True
        filters_to_check: list[dict[str, Any]] = [
            {},
            {"group": True},
            {"provider": row["provider"]},
            {"connection": row["connection"], "sort": "quote"},
        ]
        for filters in filters_to_check:
            result = DirectoryPage.model_validate_json(
                client.get(PATH, params=filters).content, strict=True
            )
            assert result.cost_withheld and result.items[0].cost_withheld
            assert result.items[0].cost is result.items[0].known_cost is None
            assert result.items[0].price == "model_config" and result.items[0].quote
            count = DirectoryCount.model_validate_json(
                client.get(PATH, params={**filters, "count_only": True}).content,
                strict=True,
            )
            assert count.matched == count.total == 1
            assert (count.requests, count.tokens) == (1, 55)
            assert count.cost_withheld and count.cost is count.prior_cost is None
            assert count.known_cost is None
        for sort in ("cost", "-cost"):
            for count_only in (True, False):
                params = {"sort": sort, "count_only": count_only}
                assert client.get(PATH, params=params).status_code == 403
        # One current window per successful read. No prior or cost sort probe.
        assert reader.call_count == 1 + 2 * len(filters_to_check)
        assert all(
            call.kwargs["start_date"] > datetime.now(UTC) - timedelta(days=31)
            for call in reader.call_args_list
        )
    empty = client.get(PATH + "?count_only=true&q=no-match").json()
    assert empty["matched"] == 0 and empty["cost"] is None


def test_directory_states_the_priced_part_of_an_unknown_cost(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """One request without a price hides the total, not what is known."""
    model = register(db_session, test_user, "mixed")
    _receipt(db_session, model, 16.78)
    _receipt(db_session, model, None)
    row = client.get(PATH).json()["items"][0]
    assert row["cost"] is None and row["known_cost"] == 16.78
    count = client.get(PATH + "?count_only=true").json()
    assert count["cost"] is None and count["known_cost"] == 16.78


def test_directory_account_veto(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Account restrictions can separately veto model access and cost access."""
    model = register(db_session, test_user, "metered")
    _receipt(db_session, model, 16.78)
    _receipt(db_session, model, 8.90, prior=True)
    _receipt(db_session, register(db_session, test_user, "other"), 25)
    filtered = client.get(PATH + "?count_only=true&q=metered").json()
    assert filtered["cost"] == 16.78 and filtered["prior_cost"] is None
    ranked = client.get(PATH + "?sort=-cost&limit=1").json()
    assert ranked["items"][0]["name"] == "other"
    first = client.get(PATH + "?limit=1").json()
    denied = "view_cost"

    def veto(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        assert ctx.account_id == test_user.account_id
        if action == denied:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    with patch.object(account_hooks, "_authorizer", veto):
        count = client.get(PATH + "?count_only=true&group=true").json()
        assert (count["cost"], count["prior_cost"]) == (None, None)
        assert count["cost_withheld"]
        assert client.get(PATH).json()["items"][0]["cost"] is None
        last = client.get(PATH, params={"cursor": first["next_cursor"]}).json()
        assert last["items"][0]["cost"] is None and last["cost_withheld"]
        params = {"sort": "-cost", "cursor": ranked["next_cursor"]}
        assert client.get(PATH, params=params).status_code == 403
        denied = "view_ai_models"
        assert client.get(PATH).status_code == 403
        assert client.get(PATH + "?count_only=true").status_code == 403


def test_directory_rejects_missing_or_foreign_account(
    client: TestClient, db_session: Session, test_viewer_user: models.User
) -> None:
    """Do not combine a missing or mismatched account with another member's grants."""
    other = crud.crud_account.get(db_session, id=test_viewer_user.account_id)
    assert other
    for account in (None, other):
        with patch.object(crud.crud_account, "get", return_value=account):
            assert client.get(PATH).status_code == 404
            assert client.get(PATH + "?count_only=true").status_code == 404


def test_directory_member_scope(
    client: TestClient, db_session: Session, viewer: models.User
) -> None:
    """A local cost grant cannot turn own-work access into account-wide spend."""
    model = register(db_session, viewer, "local")
    _receipt(db_session, model, 2)
    _receipt(db_session, model, 3, prior=True)
    role = crud.crud_role.create(
        db_session, obj_in={"account_id": viewer.account_id, "name": "Usage"}
    )
    crud.crud_user_role.assign_role(db_session, user_id=viewer.id, role_id=role.id)
    permission = crud.crud_permission.get_by_name(db_session, name="view_cost")
    assert permission
    crud.crud_role.assign_permission(
        db_session, role_id=role.id, permission_id=permission.id
    )
    account = crud.crud_account.get(db_session, id=viewer.account_id)
    assert account
    crud.crud_account.update(
        db_session, db_obj=account, obj_in={"members_view_others_work": False}
    )
    url = PATH + "?count_only=true"
    count = client.get(url).json()
    assert count["cost_withheld"] and count["cost"] is count["prior_cost"] is None
    assert (count["requests"], count["tokens"]) == (1, 55)
    permission = crud.crud_permission.get_by_name(db_session, name="view_others_work")
    assert permission
    crud.crud_role.assign_permission(
        db_session, role_id=role.id, permission_id=permission.id
    )
    count = client.get(url).json()
    assert (count["cost"], count["prior_cost"]) == (2, 3)


def test_team_cost_access(
    client: TestClient,
    db_session: Session,
    viewer: models.User,
    test_user: models.User,
) -> None:
    """Recheck real local team grants and membership on each request."""
    model = register(db_session, viewer, "local")
    _receipt(db_session, model, 16.78)
    _receipt(db_session, model, 8.90, prior=True)
    _receipt(db_session, register(db_session, test_user, "foreign"), 75)
    permission = crud.crud_permission.get_by_name(db_session, name="view_cost")
    assert permission
    for account_id in (test_user.account_id, viewer.account_id):
        role = crud.crud_role.create(
            db_session, obj_in={"account_id": account_id, "name": "Usage reader"}
        )
        crud.crud_role.assign_permission(
            db_session, role_id=role.id, permission_id=permission.id
        )
        team = crud.crud_team.create(
            db_session, obj_in={"name": "Usage", "account_id": account_id}
        )
        crud.crud_team_role.assign_role(db_session, role_id=role.id, team_id=team.id)
        crud.crud_team.add_member(db_session, team_id=team.id, user_id=viewer.id)
        count = client.get(PATH + "?count_only=true&group=true").json()
        assert count["total"] == 1
        if account_id != viewer.account_id:
            assert count["cost"] is count["prior_cost"] is None
        else:
            assert (count["cost"], count["prior_cost"]) == (16.78, 8.90)
            assert not count["cost_withheld"]
            assert client.get(PATH + "?sort=-cost").json()["items"][0]["cost"] == 16.78
            crud.crud_team.remove_member(db_session, team_id=team.id, user_id=viewer.id)
            assert client.get(PATH).json()["items"][0]["cost"] is None


def test_directory_oss_zero_and_unknown(
    client: TestClient,
    db_session: Session,
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core without RBAC retains actual zero and does not invent missing amounts."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    model = register(db_session, viewer, "metered")
    _receipt(db_session, model, 0)
    _receipt(db_session, model, 0, prior=True)
    url = PATH + "?count_only=true"
    count = client.get(url).json()
    assert (count["cost"], count["prior_cost"]) == (0, 0)
    assert not count["cost_withheld"]
    assert client.get(PATH).json()["items"][0]["cost"] == 0
    _receipt(db_session, model, None)
    _receipt(db_session, model, None, prior=True)
    count = client.get(url).json()
    assert count["cost"] is count["prior_cost"] is None
    assert not count["cost_withheld"] and count["unpriced"] == 1


def test_directory_says_why_a_cost_is_zero(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covered use is not a cost of zero, and too much use to check is said so."""
    covered, free, mixed, idle = [
        register(db_session, test_user, name)
        for name in ("covered", "free", "mixed", "idle")
    ]
    _receipt(db_session, covered, 0, source="provider")
    _receipt(db_session, covered, 0, source="subscription")
    _receipt(db_session, free, 0, source="model_config")
    _receipt(db_session, free, 0, source="subscription", prior=True)
    _receipt(db_session, mixed, 0, source="subscription")
    _receipt(db_session, mixed, 3, source="provider")

    def reasons(**query: Any) -> dict[str, str | None]:
        items = client.get(PATH, params=query).json()["items"]
        return {row["name"]: row["zero_cost"] for row in items}

    def count(**query: Any) -> str | None:
        params = {**query, "count_only": True}
        return client.get(PATH, params=params).json()["zero_cost"]

    expected = {"covered": "covered", "free": None, "mixed": None, "idle": None}
    assert reasons() == expected
    assert (count(), count(q="covered"), count(q="free")) == (None, "covered", None)

    def summary(model: models.AIModel) -> str | None:
        path = f"/api/v1/ai-models/{model.id}/summary"
        return client.get(path).json()["zero_cost"]

    assert [summary(m) for m in (covered, free, idle)] == ["covered", None, None]

    # Only the newest requests are read. A model with more is not called free.
    monkeypatch.setattr("preloop.models.crud.api_usage._COVERED_SAMPLE", 0)
    assert reasons() == {**expected, "free": "unclear"}
    assert count(q="free") == "unclear"


def test_directory_keeps_the_reason_of_a_zero_with_the_cost(
    client: TestClient, db_session: Session, viewer: models.User
) -> None:
    """How use was paid belongs to spend, so it needs the spend grant."""
    model = register(db_session, viewer, "covered")
    _receipt(db_session, model, 0, source="subscription")
    row = client.get(PATH).json()["items"][0]
    assert row["cost_withheld"] and row["requests"] == 1
    assert row["zero_cost"] is None
    count = client.get(PATH, params={"count_only": True}).json()
    assert count["cost_withheld"] and count["zero_cost"] is None

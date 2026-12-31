"""Invalid rule index filters are refused before they reach the database."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_rules
from preloop.models.db.session import get_db_session


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, MagicMock]:
    """Serve the rule router with access granted and the query replaced."""
    query = MagicMock(return_value={"items": []})
    monkeypatch.setattr(console_rules.store, "rule_index", query)
    for name in ("require", "may", "account_for", "caller_rules"):
        monkeypatch.setattr(console_rules, name, MagicMock())
    app = FastAPI()
    app.include_router(console_rules.router)
    for dependency in (
        console_rules.enabled,
        get_db_session,
        get_current_active_user,
    ):
        app.dependency_overrides[dependency] = lambda: None
    app.dependency_overrides[get_current_active_user] = lambda: MagicMock()
    return TestClient(app), query


@pytest.mark.parametrize(
    "name", ["q", "source", "scope", "action", "workflow", "route"]
)
@pytest.mark.parametrize("count", [False, True])
def test_nul_filter_is_invalid_input(
    index: tuple[TestClient, MagicMock], name: str, count: bool
) -> None:
    """The refusal names the field and never runs the query."""
    client, query = index
    response = client.get(
        "/console/rules/index", params={name: "a\x00b", "count": count}
    )
    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [["query", name]]
    query.assert_not_called()

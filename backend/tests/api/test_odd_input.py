"""Input that no record can match gets a 4xx or an empty result, never a 500."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import fastapi
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_managed_agent, crud_oauth_app_installation
from tests.api.test_console_preferences import _save
from tests.permission_helpers import grant_permission

CONSOLE = "/api/v1/console"
OPTIONS = f"{CONSOLE}/briefing/delivery/options"
TEXTS = {
    "nul": "\x00",
    "nul-inside": "a\x00b",
    "long": "x" * 5000,
    "digits": "9" * 200,
    "wildcards": "%_\\",
    "emoji": "💥" * 50,
    "quote": "'\"",
    "spaces": "   ",
}
UNKNOWN = "00000000-0000-4000-8000-000000000001"
odd = pytest.mark.parametrize("text", TEXTS.values(), ids=list(TEXTS))


@pytest.fixture
def scope(client: TestClient, db_session: Session, test_user: models.User) -> str:
    """Turn the new console on for an account without data; return its scope."""
    for permission in ("view_agents", "view_flows", "manage_account"):
        grant_permission(db_session, test_user, permission)
    _save(client, new_console=True)
    return str(client.get(f"{CONSOLE}/navigation").json()["scope"])


@pytest.fixture
def quiet(app: fastapi.FastAPI) -> TestClient:
    """Answer with the 500 a caller would see instead of raising."""
    return TestClient(app, raise_server_exceptions=False)


@odd
def test_find(quiet: TestClient, scope: str, text: str) -> None:
    """Only a readable question is searched."""
    response = quiet.post(f"{CONSOLE}/search", json={"scope": scope, "query": text})
    unreadable = "\x00" in text or len(text) > 256
    assert response.status_code == (422 if unreadable else 200), response.text
    if not unreadable:
        assert response.json() == []


@pytest.mark.parametrize("body", [None, [], "x", {"query": 7}, {"query": ["x"]}])
def test_find_with_a_wrong_type(quiet: TestClient, body: Any) -> None:
    """A wrong shape is the caller's mistake."""
    assert quiet.post(f"{CONSOLE}/search", json=body).status_code == 422


@odd
@pytest.mark.parametrize("path", [OPTIONS, f"{OPTIONS}/count"])
@pytest.mark.parametrize("kind", ["tool", "session", "issue"])
def test_delivery_options(
    quiet: TestClient, scope: str, path: str, kind: str, text: str
) -> None:
    """Both reads answer alike, for fixed and for stored choices."""
    response = quiet.get(path, params={"kind": kind, "search": text})
    unreadable = "\x00" in text or len(text) > 100
    assert response.status_code == (422 if unreadable else 200), response.text


@pytest.mark.parametrize("name", ["kind", "offset", "range", "scope"])
@odd
def test_delivery_option_fields(
    quiet: TestClient, scope: str, name: str, text: str
) -> None:
    """Every other field is checked too."""
    response = quiet.get(OPTIONS, params={"kind": "tool", name: text})
    assert response.status_code == 422, response.text


@odd
def test_a_delivery_rule_target(quiet: TestClient, scope: str, text: str) -> None:
    """The draft uses the same stored choices."""
    response = quiet.post(
        f"{CONSOLE}/briefing/delivery/preview",
        json={
            "scope": scope,
            "revision": 0,
            "rules": [{"kind": "session", "target": text}],
        },
    )
    assert 400 <= response.status_code < 500, response.text


@pytest.mark.parametrize("text", [*TEXTS.values(), "not-a-uuid", "-1", UNKNOWN])
def test_an_agent_that_cannot_exist(quiet: TestClient, scope: str, text: str) -> None:
    """A malformed id is answered like an unknown one."""
    path = f"/api/v1/agents/{quote(text, safe='')}"
    for response in (quiet.get(path), quiet.patch(path, json={"display_name": "x"})):
        assert response.status_code == 404, response.text


@pytest.mark.parametrize(
    "text", [*TEXTS.values(), "not-a-uuid", f"urn:uuid:{UNKNOWN}", UNKNOWN]
)
def test_lookups_by_a_malformed_id_find_nothing(
    db_session: Session, test_user: models.User, text: str
) -> None:
    """Route handlers in this repository and in plugins pass the id as typed."""
    account = test_user.account_id
    assert (
        crud_oauth_app_installation.get_by_id_provider_and_account(
            db_session, id=text, provider="github", account_id=account
        )
        is None
    )
    assert (
        crud_managed_agent.get_for_account(
            db_session, account_id=str(account), agent_id=text
        )
        is None
    )
    # The session is still usable.
    assert db_session.get(models.Account, account) is not None

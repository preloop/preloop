"""Input that no record can match gets a 4xx or an empty result, never a 500.

Cases share one app per test: starting it takes seconds, a request does not.
"""

from __future__ import annotations

from itertools import product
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


def test_find(quiet: TestClient, scope: str) -> None:
    """Only a readable question is searched."""
    for name, text in TEXTS.items():
        response = quiet.post(f"{CONSOLE}/search", json={"scope": scope, "query": text})
        unreadable = "\x00" in text or len(text) > 256
        assert response.status_code == (422 if unreadable else 200), name
        if not unreadable:
            assert response.json() == [], name


def test_find_with_a_wrong_type(quiet: TestClient) -> None:
    """A wrong shape is the caller's mistake."""
    bodies: list[Any] = [None, [], "x", {"query": 7}, {"query": ["x"]}]
    for body in bodies:
        response = quiet.post(f"{CONSOLE}/search", json=body)
        assert response.status_code == 422, body


@pytest.mark.parametrize("path", [OPTIONS, f"{OPTIONS}/count"])
def test_delivery_options(quiet: TestClient, scope: str, path: str) -> None:
    """Both reads answer alike, for fixed and for stored choices."""
    for kind, (name, text) in product(("tool", "session", "issue"), TEXTS.items()):
        response = quiet.get(path, params={"kind": kind, "search": text})
        unreadable = "\x00" in text or len(text) > 100
        assert response.status_code == (422 if unreadable else 200), (kind, name)


def test_delivery_option_fields(quiet: TestClient, scope: str) -> None:
    """Every other field is checked too."""
    fields = ("kind", "offset", "range", "scope")
    for field, (name, text) in product(fields, TEXTS.items()):
        response = quiet.get(OPTIONS, params={"kind": "tool", field: text})
        assert response.status_code == 422, (field, name)


def test_a_delivery_rule_target(quiet: TestClient, scope: str) -> None:
    """The draft uses the same stored choices."""
    for name, text in TEXTS.items():
        response = quiet.post(
            f"{CONSOLE}/briefing/delivery/preview",
            json={
                "scope": scope,
                "revision": 0,
                "rules": [{"kind": "session", "target": text}],
            },
        )
        assert 400 <= response.status_code < 500, name


def test_an_agent_that_cannot_exist(quiet: TestClient, scope: str) -> None:
    """A malformed id is answered like an unknown one."""
    for text in (*TEXTS.values(), "not-a-uuid", "-1", UNKNOWN):
        path = f"/api/v1/agents/{quote(text, safe='')}"
        read = quiet.get(path)
        write = quiet.patch(path, json={"display_name": "x"})
        assert (read.status_code, write.status_code) == (404, 404), text[:40]


def test_lookups_by_a_malformed_id_find_nothing(
    db_session: Session, test_user: models.User
) -> None:
    """Route handlers in this repository and in plugins pass the id as typed."""
    account = test_user.account_id
    for text in (*TEXTS.values(), "not-a-uuid", f"urn:uuid:{UNKNOWN}", UNKNOWN):
        installation = crud_oauth_app_installation.get_by_id_provider_and_account(
            db_session, id=text, provider="github", account_id=account
        )
        agent = crud_managed_agent.get_for_account(
            db_session, account_id=str(account), agent_id=text
        )
        assert (installation, agent) == (None, None), text[:40]
    # The session is still usable.
    assert db_session.get(models.Account, account) is not None

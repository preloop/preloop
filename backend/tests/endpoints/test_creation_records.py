"""Creating something in the console leaves one record, without its secret.

The Preloop agent shows a step as done from these records alone. Each case
saves through the route the console's own form uses.
"""

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.api.auth import router as auth
from preloop.api.endpoints import agent_access, budget
from preloop.models import models
from sqlalchemy.orm import Session

from tests.api.test_agent_access import ROOT as AGENTS
from tests.api.test_agent_access import draft  # noqa: F401

KEYS = "/api/v1/auth/api-keys"


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Collect what each handler hands to the audit trail."""
    found: list[dict[str, Any]] = []
    for module in (auth, agent_access, budget):
        monkeypatch.setattr(
            module, "log_config_change", lambda _db, **kwargs: found.append(kwargs)
        )
    return found


def test_a_reviewed_key_is_recorded_without_the_key(
    client: TestClient, test_user: models.User, records: list[dict[str, Any]]
) -> None:
    """The review writes nothing. The one disclosure records the name only."""
    vars(test_user)["_auth_session_digest"] = "browser"
    body = {"name": "Report reader", "access": "read", "days": 30}
    review = client.post(f"{KEYS}/review", json=body)
    assert review.is_success and records == []
    issued = client.post(f"{KEYS}/reveal", json={**body, **review.json()}).json()
    (record,) = records
    assert record["config_type"] == "api_key" and record["action"] == "created"
    assert record["user"].id == test_user.id
    assert record["new_value"] == {"id": issued["id"], "name": "Report reader"}
    assert issued["key"] not in repr(record["new_value"])


def test_an_agent_with_access_is_recorded_once(
    client: TestClient,
    draft: dict[str, Any],  # noqa: F811
    records: list[dict[str, Any]],
) -> None:
    """Repeating the same creation adds no second record."""
    view = client.post(AGENTS + "/preview", json=draft).json()
    payload = {**draft, "revision": view["revision"]}
    assert records == []
    created = client.post(AGENTS, json=payload)
    assert created.status_code == 200, created.text
    assert client.post(AGENTS, json=payload).status_code == 200
    (record,) = records
    assert record["config_type"] == "agent" and record["action"] == "created"
    assert record["new_value"] == {
        "id": created.json()["agent_id"],
        "name": "Test agent",
    }


def test_a_confirmed_budget_is_recorded(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    records: list[dict[str, Any]],
) -> None:
    """Reviewing a budget records nothing. Confirming it does."""
    body = {
        "subject_type": "account",
        "period": "monthly",
        "hard_limit_usd": 25,
        "without_warning": True,
        "request_id": str(uuid4()),
    }
    review = client.post("/api/v1/budget/review", json=body)
    assert review.status_code == 200, review.text
    assert records == [] and review.json()["saved"] is None
    saved = client.post(
        "/api/v1/budget/review", json={**body, "token": review.json()["token"]}
    )
    assert saved.status_code == 200, saved.text
    (record,) = records
    assert record["config_type"] == "budget" and record["action"] == "created"
    assert record["new_value"]["id"] == saved.json()["saved"]["id"]
